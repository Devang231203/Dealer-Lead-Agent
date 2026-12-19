"""Ads data connector: load daily ad-campaign data into a campaigns table.

What it does
1. generate_sample_ads() writes data/sample_ads.csv: synthetic daily campaign
   data shaped like a Google Ads / Meta Ads campaign report (date,
   campaign_name, source, impressions, clicks, cost_inr) for the same 180 days
   as the leads. It plants a few export problems on purpose: source written in
   mixed case with spaces, one exact duplicate row, one negative cost and one
   row with more clicks than impressions.
2. CsvAdsSource reads that file. validate_columns() checks the columns,
   clean_ads() fixes the problems, load_campaigns() writes the campaigns table.
3. campaign_performance() joins campaigns to leads by source and date. On
   each day, the leads and sales of a source are shared between that source's
   campaigns in proportion to their clicks. That gives cost per lead and
   cost per sale by campaign.

Other sources
The rest of the pipeline only depends on the AdsSource interface: an object
with fetch() that returns a DataFrame with REQUIRED_COLUMNS. ads_api.py has
two more: the Google Ads API and the Meta Marketing API. A real setup would
also store a campaign id on each lead (UTM tags), so leads can be joined to the
exact campaign instead of shared by clicks.

Run: python -m src.connectors.ads_connector
"""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.config import DB_PATH, REFERENCE_DATE, RESULTS_DIR, SAMPLE_ADS_CSV, SEED  # noqa: E402
from src.db import connect_readonly, table_exists  # noqa: E402

REQUIRED_COLUMNS: list[str] = ["date", "campaign_name", "source", "impressions", "clicks", "cost_inr"]
AD_SOURCES = {"google_ads", "meta_ads"}
HISTORY_DAYS = 180

# campaign name -> (source, mean daily impressions, click-through rate, cost per click INR)
SAMPLE_CAMPAIGNS: dict[str, tuple[str, int, float, float]] = {
    "GA_Search_Brand": ("google_ads", 2500, 0.060, 18.0),
    "GA_Search_SUV": ("google_ads", 4000, 0.035, 32.0),
    "GA_Display_Remarketing": ("google_ads", 12000, 0.006, 9.0),
    "Meta_LeadForm_Hatch": ("meta_ads", 15000, 0.009, 7.0),
    "Meta_Reels_SUV": ("meta_ads", 20000, 0.005, 11.0),
    "Meta_Retargeting": ("meta_ads", 6000, 0.012, 6.0),
}


class AdsSource(Protocol):
    """Anything that can return campaign rows with REQUIRED_COLUMNS."""

    def fetch(self) -> pd.DataFrame:
        """Return the raw campaign report."""
        ...


@dataclass
class CsvAdsSource:
    """Reads a campaign report exported as CSV."""

    path: Path = SAMPLE_ADS_CSV

    def fetch(self) -> pd.DataFrame:
        """Read the CSV as text columns; cleaning converts the types."""
        return pd.read_csv(self.path, dtype=str)


def generate_sample_ads(path: Path = SAMPLE_ADS_CSV, seed: int = SEED,
                        reference_date: date = REFERENCE_DATE) -> pd.DataFrame:
    """Write synthetic daily campaign data for the 180 days up to reference_date."""
    rng = np.random.default_rng(seed)
    rows: list[dict[str, Any]] = []
    for offset in range(HISTORY_DAYS - 1, -1, -1):
        day = reference_date - timedelta(days=offset)
        weekend = 1.25 if day.weekday() >= 5 else 1.0
        for name, (source, impressions, ctr, cpc) in SAMPLE_CAMPAIGNS.items():
            imp = int(rng.poisson(impressions * weekend))
            clicks = int(rng.binomial(imp, ctr))
            cost = round(clicks * cpc * rng.uniform(0.85, 1.15), 2)
            rows.append({"date": day.isoformat(), "campaign_name": name, "source": source,
                         "impressions": imp, "clicks": clicks, "cost_inr": cost})
    df = pd.DataFrame(rows)
    # Planted export problems, fixed by clean_ads().
    df.loc[df.index[::37], "source"] = df.loc[df.index[::37], "source"].map(lambda s: f" {s.upper()} ")
    df.loc[5, "cost_inr"] = -abs(df.loc[5, "cost_inr"])
    df.loc[11, "clicks"] = df.loc[11, "impressions"] + 50
    df = pd.concat([df, df.iloc[[20]]], ignore_index=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    return df


def validate_columns(df: pd.DataFrame) -> None:
    """Raise ValueError if any required column is missing."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Campaign data is missing columns: {missing}. Expected: {REQUIRED_COLUMNS}.")


def clean_ads(raw: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    """Fix types and export problems. Returns the clean data and counts of each fix."""
    validate_columns(raw)
    df = raw[REQUIRED_COLUMNS].copy()
    stats = {"rows_in": len(df)}
    df["source"] = df["source"].astype(str).str.strip().str.lower()
    df["campaign_name"] = df["campaign_name"].astype(str).str.strip()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    for column in ["impressions", "clicks", "cost_inr"]:
        df[column] = pd.to_numeric(df[column], errors="coerce")

    bad = df["date"].isna() | df[["impressions", "clicks", "cost_inr"]].isna().any(axis=1)
    bad |= ~df["source"].isin(AD_SOURCES)
    bad |= (df[["impressions", "clicks", "cost_inr"]] < 0).any(axis=1)
    stats["invalid_rows_dropped"] = int(bad.sum())
    df = df[~bad].copy()

    too_many = df["clicks"] > df["impressions"]
    stats["clicks_capped_to_impressions"] = int(too_many.sum())
    df.loc[too_many, "clicks"] = df.loc[too_many, "impressions"]

    before = len(df)
    df = df.drop_duplicates(subset=["date", "campaign_name"], keep="last")
    stats["duplicates_removed"] = before - len(df)

    df["impressions"] = df["impressions"].astype(int)
    df["clicks"] = df["clicks"].astype(int)
    df["cost_inr"] = df["cost_inr"].astype(float).round(2)
    df["date"] = df["date"].map(lambda d: d.isoformat())
    stats["rows_out"] = len(df)
    return df.sort_values(["date", "campaign_name"]).reset_index(drop=True), stats


def load_campaigns(df: pd.DataFrame, db_path: Path = DB_PATH) -> None:
    """Replace the campaigns table in the database with df."""
    if not Path(db_path).exists():
        raise FileNotFoundError(f"Database not found: {db_path}. Run python src/clean.py first.")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE IF EXISTS campaigns")
        conn.execute(
            "CREATE TABLE campaigns (date TEXT NOT NULL, campaign_name TEXT NOT NULL, source TEXT NOT NULL, "
            "impressions INTEGER NOT NULL, clicks INTEGER NOT NULL, cost_inr REAL NOT NULL, "
            "PRIMARY KEY (date, campaign_name))"
        )
        conn.executemany(
            "INSERT INTO campaigns (date, campaign_name, source, impressions, clicks, cost_inr) VALUES (?,?,?,?,?,?)",
            [tuple(r) for r in df[REQUIRED_COLUMNS].itertuples(index=False, name=None)],
        )
        conn.commit()


def ingest(source: AdsSource, db_path: Path = DB_PATH) -> dict[str, int]:
    """Fetch, validate, clean and load campaign data from any AdsSource."""
    clean, stats = clean_ads(source.fetch())
    load_campaigns(clean, db_path)
    return stats


CAMPAIGN_PERFORMANCE_SQL = """
WITH daily_leads AS (
    SELECT source, created_date AS date, COUNT(*) AS leads,
           SUM(CASE WHEN outcome = 'bought' THEN 1 ELSE 0 END) AS sales
    FROM leads
    WHERE source IN ('google_ads', 'meta_ads')
    GROUP BY source, created_date
),
daily_clicks AS (
    SELECT source, date, SUM(clicks) AS total_clicks
    FROM campaigns
    GROUP BY source, date
)
SELECT
    c.campaign_name,
    c.source,
    SUM(c.impressions) AS impressions,
    SUM(c.clicks) AS clicks,
    SUM(c.cost_inr) AS cost_inr,
    SUM(CASE WHEN dc.total_clicks > 0
             THEN COALESCE(dl.leads, 0) * 1.0 * c.clicks / dc.total_clicks ELSE 0 END) AS attributed_leads,
    SUM(CASE WHEN dc.total_clicks > 0
             THEN COALESCE(dl.sales, 0) * 1.0 * c.clicks / dc.total_clicks ELSE 0 END) AS attributed_sales
FROM campaigns AS c
JOIN daily_clicks AS dc ON dc.source = c.source AND dc.date = c.date
LEFT JOIN daily_leads AS dl ON dl.source = c.source AND dl.date = c.date
GROUP BY c.campaign_name, c.source
"""


def campaign_performance(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Cost per lead and cost per sale by campaign, best cost per sale first."""
    if not table_exists(db_path, "campaigns"):
        raise LookupError("No campaigns table. Run: python -m src.connectors.ads_connector")
    with closing(connect_readonly(db_path)) as conn:
        df = pd.read_sql_query(CAMPAIGN_PERFORMANCE_SQL, conn)
    rows = []
    for r in df.itertuples(index=False):
        leads, sales = float(r.attributed_leads), float(r.attributed_sales)
        rows.append({
            "campaign_name": r.campaign_name,
            "source": r.source,
            "impressions": int(r.impressions),
            "clicks": int(r.clicks),
            "cost_inr": round(float(r.cost_inr), 2),
            "attributed_leads": round(leads, 1),
            "attributed_sales": round(sales, 2),
            "conversion_pct": round(100 * sales / leads, 1) if leads else None,
            "cost_per_lead_inr": round(float(r.cost_inr) / leads, 2) if leads else None,
            "cost_per_sale_inr": round(float(r.cost_inr) / sales, 2) if sales else None,
        })
    return sorted(rows, key=lambda x: (x["cost_per_sale_inr"] is None, x["cost_per_sale_inr"] or 0))


def main() -> None:
    """Generate the sample CSV, load it, print campaign performance and save it to results/."""
    generate_sample_ads()
    stats = ingest(CsvAdsSource(SAMPLE_ADS_CSV))
    rows = campaign_performance()
    print(f"Loaded {SAMPLE_ADS_CSV.name} into campaigns table: {stats}")
    print(pd.DataFrame(rows).to_string(index=False))
    out = RESULTS_DIR / "campaign_performance.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"data": "synthetic sample export (data/sample_ads.csv), not a live ad account",
               "cleaning": stats, "campaigns": rows}
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
