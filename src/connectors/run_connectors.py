"""Run the API connectors from start to finish.

  python -m src.connectors.run_connectors          mock APIs on this computer: no account, no cost
  python -m src.connectors.run_connectors --live   real APIs, for each platform whose keys are in .env

Mock run: ads go into the campaigns table of data/leads.db (the same synthetic data as the CSV source) and CRM
leads go into data/crm_leads.db. Counts are saved to results/connector_report.json.

Live run: ads are saved to data/live_ads.csv, not joined to the synthetic leads, because real spend divided by
invented leads means nothing. CRM leads go into data/crm_leads.db. Only reading is done; nothing is changed in
the ad accounts or the CRM.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import dotenv_values

from data.generate_leads import generate_leads
from src.config import DATA_DIR, DB_PATH, ENV_PATH, REFERENCE_DATE, RESULTS_DIR
from src.connectors.ads_api import CombinedAdsSource, GoogleAdsApiSource, MetaAdsApiSource
from src.connectors.ads_connector import HISTORY_DAYS, clean_ads, generate_sample_ads, load_campaigns
from src.connectors.crm_connector import CRM_DB_PATH, HubSpotContactsSource, load_crm_leads
from src.connectors.http_client import ApiClient, ApiError
from src.connectors.mock_server import MOCK_REFRESH_TOKEN, MOCK_TOKEN, mock_apis

GOOGLE_KEYS = ("GOOGLE_ADS_CUSTOMER_ID", "GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN")
META_KEYS = ("META_AD_ACCOUNT_ID", "META_ACCESS_TOKEN")
HUBSPOT_KEYS = ("HUBSPOT_ACCESS_TOKEN",)


def _usage(client: ApiClient) -> dict[str, int]:
    return {"api_requests": client.requests_sent, "retries": client.retries}


def run_mock(ads_db: Path = DB_PATH, crm_db: Path = CRM_DB_PATH, client: ApiClient | None = None,
             leads: pd.DataFrame | None = None) -> dict[str, Any]:
    """Pull everything from the local mock APIs, clean it and load it."""
    client = client or ApiClient()
    today = REFERENCE_DATE
    start = today - timedelta(days=HISTORY_DAYS - 1)
    with tempfile.TemporaryDirectory() as tmp:
        ads = generate_sample_ads(Path(tmp) / "ads.csv")
    leads = generate_leads()[0] if leads is None else leads
    with mock_apis(ads, leads, today) as url:
        ads_source = CombinedAdsSource([
            GoogleAdsApiSource("123-456-7890", "mock-id", "mock-secret", MOCK_REFRESH_TOKEN, start, today,
                               base_url=f"{url}/v26", token_url=f"{url}/token", client=client),
            MetaAdsApiSource("1234567890", MOCK_TOKEN, start, today, base_url=f"{url}/v27.0", client=client),
        ])
        campaigns, ads_stats = clean_ads(ads_source.fetch())
        contacts = HubSpotContactsSource(MOCK_TOKEN, f"{url}/crm/objects/2026-09", client).fetch()
    load_campaigns(campaigns, ads_db)
    return {"mode": "mock: synthetic data from a local server, no live account", "as_of": today.isoformat(),
            "ads": ads_stats, "crm": load_crm_leads(contacts, today, crm_db), **_usage(client)}


def run_live(env: dict[str, str | None], today: date, client: ApiClient | None = None,
             ads_csv: Path = DATA_DIR / "live_ads.csv", crm_db: Path = CRM_DB_PATH) -> dict[str, Any]:
    """Read from each real platform whose keys are set."""
    client = client or ApiClient()
    start = today - timedelta(days=HISTORY_DAYS - 1)
    ready = {name: all((env.get(k) or "").strip() for k in keys)
             for name, keys in (("google", GOOGLE_KEYS), ("meta", META_KEYS), ("hubspot", HUBSPOT_KEYS))}
    if not any(ready.values()):
        raise ApiError("No API keys in .env. See .env.example, or run without --live to use the free mock APIs.")
    report: dict[str, Any] = {"mode": "live", "as_of": today.isoformat()}
    sources: list[GoogleAdsApiSource | MetaAdsApiSource] = []
    if ready["google"]:
        sources.append(GoogleAdsApiSource(*(env[k] for k in GOOGLE_KEYS), start, today,
                                          login_customer_id=env.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID") or "", client=client))
    if ready["meta"]:
        sources.append(MetaAdsApiSource(*(env[k] for k in META_KEYS), start, today, client=client))
    if sources:
        campaigns, report["ads"] = clean_ads(CombinedAdsSource(sources).fetch())
        campaigns.to_csv(ads_csv, index=False)
    if ready["hubspot"]:
        contacts = HubSpotContactsSource(env["HUBSPOT_ACCESS_TOKEN"], client=client).fetch()
        ids = sorted({str(c.get("properties", {}).get("salesperson_id") or "").strip() for c in contacts})
        people = pd.DataFrame({"salesperson_id": ids, "salesperson_name": ids})
        report["crm"] = load_crm_leads(contacts, today, crm_db, people)
    return {**report, **_usage(client)}


def main(argv: list[str] | None = None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description="Run the ads and CRM API connectors.")
    parser.add_argument("--live", action="store_true", help="use the real APIs whose keys are in .env")
    args = parser.parse_args(argv)
    try:
        report = run_live(dotenv_values(ENV_PATH), date.today()) if args.live else run_mock()
    except (ApiError, FileNotFoundError, ValueError) as exc:
        print(f"Connector run stopped: {exc}")
        return 1
    print(json.dumps(report, indent=2))
    path = RESULTS_DIR / ("connector_report_live.json" if args.live else "connector_report.json")
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
