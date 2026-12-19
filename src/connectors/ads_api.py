"""Google Ads and Meta Ads API sources for the ads connector.

Both follow the AdsSource interface in ads_connector.py: fetch() returns a DataFrame with
REQUIRED_COLUMNS, so validation, cleaning, loading and campaign_performance() are shared with the CSV source.

Request formats were checked against the official docs on 2026-12-19:
- Google Ads API v26, REST googleAds:search. Pages of up to 10,000 rows. Developer tokens were retired on
  2026-09-09, so no developer-token header is sent. Cost comes in micros (1,000,000 = 1 currency unit).
- Meta Marketing API v27.0, ad account insights, one row per campaign per day. Numbers arrive as strings.

Known limit: Meta's "clicks" counts every click on an ad, not only clicks to the website, so it is not a
like-for-like match with Google's clicks.

These sources have been run against the local mock server (mock_server.py), not against a live ad account.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from src.connectors.ads_connector import REQUIRED_COLUMNS
from src.connectors.http_client import ApiClient, ApiError, check_new_cursor

GOOGLE_ADS_URL = "https://googleads.googleapis.com/v26"
GOOGLE_TOKEN_URL = "https://www.googleapis.com/oauth2/v3/token"
META_URL = "https://graph.facebook.com/v27.0"
META_FIELDS = "campaign_id,campaign_name,account_currency,impressions,clicks,spend"
META_PAGE_SIZE = 500
META_RATE_LIMIT_CODES = {4, 17, 80000}  # app, ad account and business limits; not always sent as HTTP 429
ROW_COLUMNS = [*REQUIRED_COLUMNS, "campaign_id"]


def require_inr(currency: Any, platform: str) -> None:
    """The pipeline reports rupees, so refuse other currencies instead of mislabelling them."""
    if currency != "INR":
        raise ApiError(f"{platform}: the account currency is {currency}, but this pipeline expects INR.")


def make_names_unique(df: pd.DataFrame) -> pd.DataFrame:
    """Add platform and campaign id to names shared by different campaigns, so cleaning does not merge them."""
    out = df.copy()
    owner = out["source"] + ":" + out["campaign_id"]
    shared = owner.groupby(out["campaign_name"]).transform("nunique") > 1
    out.loc[shared, "campaign_name"] += " [" + owner[shared] + "]"
    return out


def to_report(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Rows from one or more platforms as a campaign report with REQUIRED_COLUMNS."""
    return make_names_unique(pd.DataFrame(rows, columns=ROW_COLUMNS))[REQUIRED_COLUMNS]


@dataclass
class GoogleAdsApiSource:
    """Daily campaign report from the Google Ads API."""

    customer_id: str
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str = field(repr=False)
    start: date
    end: date
    login_customer_id: str = ""
    base_url: str = GOOGLE_ADS_URL
    token_url: str = GOOGLE_TOKEN_URL
    client: ApiClient = field(default_factory=ApiClient, repr=False)

    def _headers(self) -> dict[str, str]:
        """Swap the refresh token for a short-lived access token."""
        form = {"grant_type": "refresh_token", "client_id": self.client_id,
                "client_secret": self.client_secret, "refresh_token": self.refresh_token}
        token = self.client.request_json("POST", self.token_url, data=form).get("access_token")
        if not token:
            raise ApiError("Google Ads: the sign-in reply has no access_token.")
        headers = {"Authorization": f"Bearer {token}"}
        if self.login_customer_id:
            headers["login-customer-id"] = self.login_customer_id.replace("-", "")
        return headers

    def query(self) -> str:
        """The GAQL query: one row per campaign per day."""
        return ("SELECT segments.date, campaign.id, campaign.name, customer.currency_code, metrics.impressions, "
                "metrics.clicks, metrics.cost_micros FROM campaign "
                f"WHERE segments.date BETWEEN '{self.start.isoformat()}' AND '{self.end.isoformat()}'")

    def rows(self) -> list[dict[str, Any]]:
        """Every row of the report, following nextPageToken."""
        url = f"{self.base_url}/customers/{self.customer_id.replace('-', '')}/googleAds:search"
        headers, body, seen = self._headers(), {"query": self.query()}, set()
        rows: list[dict[str, Any]] = []
        while True:
            page = self.client.request_json("POST", url, headers=headers, json=body)
            rows += [self._row(item) for item in page.get("results", [])]
            cursor = page.get("nextPageToken")
            if not cursor:
                return rows
            check_new_cursor(cursor, seen, "Google Ads")
            body = {**body, "pageToken": cursor}

    @staticmethod
    def _row(item: dict[str, Any]) -> dict[str, Any]:
        require_inr(item["customer"]["currencyCode"], "Google Ads")
        metrics = item.get("metrics", {})
        return {"date": item["segments"]["date"], "campaign_name": item["campaign"]["name"], "source": "google_ads",
                "impressions": metrics.get("impressions", 0), "clicks": metrics.get("clicks", 0),
                "cost_inr": int(metrics.get("costMicros", 0)) / 1_000_000, "campaign_id": str(item["campaign"]["id"])}

    def fetch(self) -> pd.DataFrame:
        """The campaign report as a DataFrame."""
        return to_report(self.rows())


def meta_rate_limited(status: int, body: Any) -> bool:
    """Meta reports rate limits through an error code in the body, not only through HTTP 429."""
    error = body.get("error") if isinstance(body, dict) else None
    return status == 429 or (isinstance(error, dict) and error.get("code") in META_RATE_LIMIT_CODES)


@dataclass
class MetaAdsApiSource:
    """Daily campaign report from the Meta Marketing API."""

    ad_account_id: str
    access_token: str = field(repr=False)
    start: date
    end: date
    base_url: str = META_URL
    client: ApiClient = field(default_factory=ApiClient, repr=False)

    def rows(self) -> list[dict[str, Any]]:
        """Every row of the report.

        Pages with the "after" cursor. The ready-made paging.next link is not used, because it carries the
        access token in the URL.
        """
        url = f"{self.base_url}/act_{self.ad_account_id.removeprefix('act_')}/insights"
        headers = {"Authorization": f"Bearer {self.access_token}"}
        params: dict[str, Any] = {
            "level": "campaign", "time_increment": 1, "fields": META_FIELDS, "limit": META_PAGE_SIZE,
            "time_range": json.dumps({"since": self.start.isoformat(), "until": self.end.isoformat()}),
        }
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        while True:
            page = self.client.request_json("GET", url, headers=headers, params=params,
                                            is_rate_limited=meta_rate_limited)
            rows += [self._row(item) for item in page.get("data", [])]
            paging = page.get("paging", {})
            if not paging.get("next"):
                return rows
            cursor = paging["cursors"]["after"]
            check_new_cursor(cursor, seen, "Meta Ads")
            params = {**params, "after": cursor}

    @staticmethod
    def _row(item: dict[str, Any]) -> dict[str, Any]:
        require_inr(item.get("account_currency"), "Meta Ads")
        return {"date": item["date_start"], "campaign_name": item["campaign_name"], "source": "meta_ads",
                "impressions": item.get("impressions", 0), "clicks": item.get("clicks", 0),
                "cost_inr": item.get("spend", 0), "campaign_id": str(item["campaign_id"])}

    def fetch(self) -> pd.DataFrame:
        """The campaign report as a DataFrame."""
        return to_report(self.rows())


@dataclass
class CombinedAdsSource:
    """Several API sources read as one report, with campaign names kept unique across platforms."""

    sources: list[GoogleAdsApiSource | MetaAdsApiSource]

    def fetch(self) -> pd.DataFrame:
        """All rows of all sources."""
        return to_report([row for source in self.sources for row in source.rows()])


