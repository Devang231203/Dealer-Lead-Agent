"""A local stand-in for the Google Ads, Meta Ads and HubSpot APIs, for demos and tests.

It runs on this computer only (127.0.0.1), needs no account and costs nothing. It serves the project's synthetic
data in each API's documented format: sign-in, pages, numbers sent as text, and one planted rate-limit reply per
API, so the connectors' retry code really runs.

Consent values are invented for the demo: 60% granted, 5% withdrawn, 35% not recorded.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pandas as pd

from src.config import SEED

MOCK_TOKEN = "mock-access-token"
MOCK_REFRESH_TOKEN = "mock-refresh-token"
GOOGLE_PAGE_SIZE = 200
CONTACT_ID_START = 151_000_000  # real HubSpot ids are long numbers, not L00001


def google_rows(ads: pd.DataFrame) -> list[dict[str, Any]]:
    """Campaign rows in the Google Ads REST format."""
    ids = {name: str(9000 + i) for i, name in enumerate(sorted(ads["campaign_name"].unique()))}
    return [{"segments": {"date": r.date}, "campaign": {"id": ids[r.campaign_name], "name": r.campaign_name},
             "customer": {"currencyCode": "INR"},
             "metrics": {"impressions": str(r.impressions), "clicks": str(r.clicks),
                         "costMicros": str(round(r.cost_inr * 1_000_000))}}
            for r in ads.itertuples(index=False)]


def meta_rows(ads: pd.DataFrame) -> list[dict[str, Any]]:
    """Campaign rows in the Meta insights format."""
    ids = {name: str(7000 + i) for i, name in enumerate(sorted(ads["campaign_name"].unique()))}
    return [{"campaign_id": ids[r.campaign_name], "campaign_name": r.campaign_name, "account_currency": "INR",
             "date_start": r.date, "date_stop": r.date, "impressions": str(r.impressions), "clicks": str(r.clicks),
             "spend": str(r.cost_inr)}
            for r in ads.itertuples(index=False)]


def hubspot_contacts(leads: pd.DataFrame, today: date, seed: int = SEED) -> list[dict[str, Any]]:
    """Raw synthetic leads as HubSpot contacts, with invented consent values."""
    rng = np.random.default_rng(seed)
    statuses = rng.choice(["granted", "withdrawn", ""], size=len(leads), p=[0.60, 0.05, 0.35])
    contacts = []
    for i, (r, status) in enumerate(zip(leads.itertuples(index=False), statuses)):
        first, _, last = r.customer_name.partition(" ")
        contacts.append({
            "id": str(CONTACT_ID_START + i),
            "createdAt": f"{r.created_date}T06:30:00Z",
            "archived": False,
            "properties": {
                "firstname": first, "lastname": last, "phone": r.phone, "city": r.city,
                "createdate": f"{r.created_date}T06:30:00Z",
                "lifecyclestage": "customer" if r.outcome == "bought" else "lead",
                "enquiry_source": r.source, "car_model": r.car_model,
                "budget_lakh": None if pd.isna(r.budget_lakh) else str(r.budget_lakh),
                "test_drive_booked": str(bool(r.test_drive_booked)).lower(),
                "num_followups": str(r.num_followups),
                "last_contact_date": (today - timedelta(days=int(r.days_since_last_contact))).isoformat(),
                "finance_enquiry": str(bool(r.finance_enquiry)).lower(), "trade_in": str(bool(r.trade_in)).lower(),
                "salesperson_id": r.salesperson_id, "consent_status": status or None,
                "consent_date": r.created_date if status == "granted" else None,
            },
        })
    return contacts


class _Handler(BaseHTTPRequestHandler):
    """Routes requests to the three mock APIs."""

    server: "_MockServer"

    def log_message(self, *args: Any) -> None:
        """Stay silent."""

    def _reply(self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)),
                            **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self) -> bool:
        if self.headers.get("Authorization") == f"Bearer {MOCK_TOKEN}":
            return True
        self._reply(401, {"error": {"message": "Invalid access token."}})
        return False

    def _first_time(self, api: str) -> bool:
        """True once per API, to plant one rate-limit reply."""
        with self.server.lock:
            new = api not in self.server.limited
            self.server.limited.add(api)
            return new

    def do_POST(self) -> None:  # noqa: N802 - name set by http.server
        """Google sign-in and Google Ads search."""
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        if self.path == "/token":
            ok = parse_qs(body).get("refresh_token") == [MOCK_REFRESH_TOKEN]
            self._reply(200, {"access_token": MOCK_TOKEN, "expires_in": 3599}) if ok else \
                self._reply(400, {"error": "invalid_grant"})
        elif self.path.endswith("/googleAds:search") and self._authorised():
            if self._first_time("google"):
                self._reply(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, {"retry-after": "1"})
                return
            rows = self.server.data["google"]
            start = int(json.loads(body).get("pageToken", 0))
            end = start + GOOGLE_PAGE_SIZE
            page: dict[str, Any] = {"results": rows[start:end]}
            if end < len(rows):
                page["nextPageToken"] = str(end)
            self._reply(200, page)

    def do_GET(self) -> None:  # noqa: N802 - name set by http.server
        """Meta insights and HubSpot contacts."""
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if not self._authorised():
            return
        start, limit = int(query.get("after", 0)), int(query.get("limit", 10))
        end = start + limit
        if parts.path.endswith("/insights"):
            if self._first_time("meta"):
                self._reply(400, {"error": {"code": 4, "message": "Too many API requests"}}, {"retry-after": "1"})
                return
            rows = self.server.data["meta"]
            paging: dict[str, Any] = {"cursors": {"before": str(start), "after": str(end)}}
            if end < len(rows):
                paging["next"] = "link-with-token-not-used"
            self._reply(200, {"data": rows[start:end], "paging": paging})
        elif parts.path.endswith("/contacts"):
            if self._first_time("hubspot"):
                self._reply(429, {"status": "error", "errorType": "RATE_LIMIT", "policyName": "SECONDLY"},
                            {"retry-after": "1"})
                return
            contacts, wanted = self.server.data["hubspot"], query.get("properties", "").split(",")
            page = [{**c, "properties": {k: c["properties"].get(k) for k in wanted}} for c in contacts[start:end]]
            body: dict[str, Any] = {"results": page}
            if end < len(contacts):
                body["paging"] = {"next": {"after": str(end)}}
            self._reply(200, body)
        else:
            self._reply(404, {"message": "Not found"})


class _MockServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, data: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.data = data
        self.limited: set[str] = set()
        self.lock = threading.Lock()


@contextmanager
def mock_apis(ads: pd.DataFrame, leads: pd.DataFrame, today: date) -> Iterator[str]:
    """Serve the data while the block runs. Gives the server's base URL."""
    platform = ads["source"].str.strip().str.lower()
    server = _MockServer({"google": google_rows(ads[platform == "google_ads"]),
                          "meta": meta_rows(ads[platform == "meta_ads"]),
                          "hubspot": hubspot_contacts(leads, today)})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
