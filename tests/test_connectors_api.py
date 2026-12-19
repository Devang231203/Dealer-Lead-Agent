"""Tests for the API connectors. A fake session or the mock server on 127.0.0.1 is used, never the internet."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
import requests

from data.generate_leads import generate_leads
from src.clean import normalize_phone
from src.config import REFERENCE_DATE
from src.connectors.ads_api import GoogleAdsApiSource, MetaAdsApiSource, to_report
from src.connectors.ads_connector import CsvAdsSource, clean_ads, generate_sample_ads
from src.connectors.consent import add_contact_basis, contact_basis
from src.connectors.crm_connector import HubSpotContactsSource, contact_to_lead, load_crm_leads
from src.connectors.http_client import ApiClient, ApiError, ApiRateLimitError
from src.connectors.run_connectors import run_live, run_mock
from src.db import read_table
from src.tools import score_leads

TODAY = date(2026, 12, 17)
SECRET = "super-secret-token"


def reply(status: int = 200, body: Any = None, headers: dict[str, str] | None = None) -> SimpleNamespace:
    """A response in the shape the requests library returns."""
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: body)


class FakeSession:
    """Returns scripted replies in order and records each call."""

    def __init__(self, *script: Any) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(*script: Any) -> tuple[ApiClient, FakeSession, list[float]]:
    session, waits = FakeSession(*script), []
    return ApiClient(session, sleep=waits.append), session, waits


# ------------------------------------------------------------------ HTTP client


def test_client_waits_for_retry_after_then_backs_off() -> None:
    client, _, waits = make_client(reply(429, {}, {"retry-after": "7"}), reply(503), reply(200, {"ok": 1}))
    assert client.request_json("GET", "https://x.test/a") == {"ok": 1}
    assert waits == [7.0, 15.0] and client.requests_sent == 3 and client.retries == 2


def test_client_gives_up_after_three_retries() -> None:
    client, _, waits = make_client(*[reply(429, {})] * 4)
    with pytest.raises(ApiRateLimitError):
        client.request_json("GET", "https://x.test/a")
    assert waits == [5.0, 15.0, 45.0]


def test_client_stops_at_once_on_a_daily_limit() -> None:
    client, _, waits = make_client(reply(429, {}, {"retry-after": "3600"}))
    with pytest.raises(ApiRateLimitError):
        client.request_json("GET", "https://x.test/a")
    assert waits == []


@pytest.mark.parametrize("failure", [reply(401, {"error": {"message": "bad token"}}), reply(400, {"error": "invalid_grant"}), reply(200, [1]), reply(200, None),
                                     requests.ConnectionError(f"https://x.test/a?token={SECRET}")])
def test_client_errors_never_show_the_token(failure: Any) -> None:
    client, _, _ = make_client(failure)
    with pytest.raises(ApiError) as error:
        client.request_json("GET", f"https://x.test/a?token={SECRET}", headers={"Authorization": SECRET})
    assert SECRET not in str(error.value) and error.value.__cause__ is None


# ------------------------------------------------------------------ ads sources


def google_item(name: str = "A", campaign_id: str = "1", currency: str = "INR") -> dict[str, Any]:
    return {"segments": {"date": "2026-12-01"}, "campaign": {"id": campaign_id, "name": name},
            "customer": {"currencyCode": currency},
            "metrics": {"impressions": "100", "clicks": "5", "costMicros": "12340000"}}


def google_source(client: ApiClient) -> GoogleAdsApiSource:
    return GoogleAdsApiSource("123-456", "id", SECRET, SECRET, TODAY, TODAY, client=client)


def test_google_signs_in_follows_pages_and_converts_micros() -> None:
    client, session, _ = make_client(
        reply(200, {"access_token": "t"}), reply(200, {"results": [google_item()], "nextPageToken": "p2"}),
        reply(200, {"results": [google_item("B", "2")]}))
    source = google_source(client)
    df = source.fetch()
    assert list(df["campaign_name"]) == ["A", "B"] and df["cost_inr"].iloc[0] == pytest.approx(12.34)
    assert session.calls[1]["url"].endswith("/customers/123456/googleAds:search")
    assert "pageToken" not in session.calls[1]["json"] and session.calls[2]["json"]["pageToken"] == "p2"
    assert "developer-token" not in session.calls[1]["headers"]
    assert SECRET not in repr(source)


def test_google_rejects_other_currency() -> None:
    client, _, _ = make_client(reply(200, {"access_token": "t"}), reply(200, {"results": [google_item(currency="USD")]}))
    with pytest.raises(ApiError, match="USD"):
        google_source(client).fetch()


def test_repeated_page_cursor_stops_instead_of_looping() -> None:
    page = reply(200, {"results": [google_item()], "nextPageToken": "same"})
    client, _, _ = make_client(reply(200, {"access_token": "t"}), page, page)
    with pytest.raises(ApiError, match="cursor"):
        google_source(client).fetch()


def test_meta_retries_error_code_and_keeps_token_out_of_url() -> None:
    item = {"campaign_id": "7", "campaign_name": "M", "account_currency": "INR", "date_start": "2026-12-01",
            "impressions": "50", "clicks": "2", "spend": "9.5"}
    client, session, waits = make_client(
        reply(400, {"error": {"code": 4, "message": "Too many API requests"}}),
        reply(200, {"data": [item], "paging": {"cursors": {"after": "c1"}, "next": f"https://x?access_token={SECRET}"}}),
        reply(200, {"data": [item], "paging": {"cursors": {"after": "c2"}}}))
    df = MetaAdsApiSource("act_99", SECRET, TODAY, TODAY, client=client).fetch()
    assert len(df) == 2 and waits == [5.0]
    assert session.calls[2]["params"]["after"] == "c1"
    assert all(SECRET not in c["url"] + json.dumps(c["params"]) for c in session.calls)


def test_campaigns_sharing_a_name_are_not_merged() -> None:
    row = {"date": "2026-12-01", "campaign_name": "Diwali", "impressions": 10, "clicks": 1, "cost_inr": 5}
    df = to_report([{**row, "source": "google_ads", "campaign_id": "1"}, {**row, "source": "meta_ads", "campaign_id": "1"},
                    {**row, "source": "meta_ads", "campaign_id": "2"}])
    cleaned, stats = clean_ads(df)
    assert stats["duplicates_removed"] == 0
    assert set(cleaned["campaign_name"]) == {"Diwali [google_ads:1]", "Diwali [meta_ads:1]", "Diwali [meta_ads:2]"}


# ------------------------------------------------------------------ consent


@pytest.mark.parametrize(("status", "consent_day", "source", "created", "expected"), [
    ("granted", date(2026, 1, 1), "walk_in", date(2026, 1, 1), "consent"),
    ("granted", None, "walk_in", date(2026, 12, 16), "no_permission"),
    ("granted", date(2027, 1, 1), "walk_in", date(2026, 12, 16), "no_permission"),
    ("withdrawn", date(2026, 1, 1), "website", date(2026, 12, 17), "withdrawn"),
    ("", None, "website", date(2026, 12, 10), "recent_enquiry"),
    ("", None, "website", date(2026, 12, 9), "no_permission"),
    ("", None, "website", date(2026, 12, 18), "no_permission"),
    ("", None, "walk_in", date(2026, 12, 17), "no_permission"),
    ("", None, "website", None, "no_permission"),
])
def test_contact_basis(status: str, consent_day: date | None, source: str, created: date | None, expected: str) -> None:
    assert contact_basis(status, consent_day, source, created, TODAY) == expected


def test_withdrawal_covers_every_record_of_the_person() -> None:
    base = {"source": "website", "created_date": TODAY, "consent_date": TODAY}
    out = add_contact_basis(pd.DataFrame([
        {**base, "phone": "+91 98765 43210", "consent_status": "granted"},
        {**base, "phone": "09876543210", "consent_status": "withdrawn"},
        {**base, "phone": "9123456789", "consent_status": ""}]), TODAY)
    assert list(out["contact_basis"]) == ["withdrawn", "withdrawn", "recent_enquiry"]
    assert out["contact_until"].iloc[2] == "2026-12-24"


# ------------------------------------------------------------------ CRM


def test_contact_to_lead_uses_india_date_and_safe_defaults() -> None:
    lead = contact_to_lead({"id": "151", "properties": {
        "firstname": "Asha", "lastname": None, "createdate": "2026-12-10T20:00:00Z", "test_drive_booked": "true",
        "lifecyclestage": "customer", "num_followups": None}}, TODAY)
    assert lead["created_date"] == date(2026, 12, 11)  # 01:30 the next day in India
    assert lead["days_since_last_contact"] == 6 and lead["test_drive_booked"] == 1 and lead["num_followups"] == 0
    assert (lead["lead_id"], lead["customer_name"], lead["outcome"]) == ("L151", "Asha", "bought")


def test_hubspot_pages_and_asks_only_for_needed_properties() -> None:
    client, session, _ = make_client(reply(200, {"results": [{"id": "1"}], "paging": {"next": {"after": "1"}}}),
                                     reply(200, {"results": [{"id": "2"}]}))
    assert [c["id"] for c in HubSpotContactsSource(SECRET, client=client).fetch()] == ["1", "2"]
    assert session.calls[1]["params"]["after"] == "1" and "email" not in session.calls[0]["params"]["properties"]


def test_empty_crm_does_not_replace_the_database(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        load_crm_leads([], TODAY, tmp_path / "crm.db")
    assert not (tmp_path / "crm.db").exists()


# ------------------------------------------------------------------ whole run over local HTTP


def test_full_mock_run(db_copy: Path, small_project: SimpleNamespace, tmp_path: Path) -> None:
    crm_db, waits = tmp_path / "crm.db", []
    client = ApiClient(sleep=waits.append)
    raw, _ = generate_leads(n_unique=600, n_duplicates=20)
    report = run_mock(db_copy, crm_db, client, raw)

    # The ads read through the two APIs are exactly the ads in the CSV export.
    generate_sample_ads(tmp_path / "ads.csv")
    expected, _ = clean_ads(CsvAdsSource(tmp_path / "ads.csv").fetch())
    actual = read_table(db_copy, "campaigns")
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)
    assert waits == [1.0, 1.0, 1.0] and report["retries"] == 3

    # Only people who may be contacted reach the database the agent would use.
    leads, permissions = read_table(crm_db, "leads"), read_table(crm_db, "contact_permissions")
    assert 0 < len(leads) == report["crm"]["leads_loaded"] < report["crm"]["contacts_read"] == 620
    assert set(leads["lead_id"]) == set(permissions["lead_id"])
    assert set(permissions["basis"]) <= {"consent", "recent_enquiry"}
    recent = permissions[permissions["basis"] == "recent_enquiry"]["contact_until"]
    assert (recent >= REFERENCE_DATE.isoformat()).all()
    top = score_leads(top_n=5, db_path=crm_db, model_path=small_project.model_path)["top_leads"]
    assert len(top) == 5 and {t["lead_id"] for t in top} <= set(permissions["lead_id"])
    assert leads["phone"].map(normalize_phone).notna().all()


def test_live_run_without_keys_explains_what_to_do() -> None:
    with pytest.raises(ApiError, match="mock"):
        run_live({}, TODAY)
