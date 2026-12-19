"""CRM connector: HubSpot contacts -> consent check -> cleaning -> a leads database.

1. HubSpotContactsSource.fetch() reads contacts page by page, asking only for the properties it needs.
2. contacts_to_leads() maps them to the raw lead columns used by src/clean.py.
3. consent.py keeps only people the sales team may contact today.
4. clean_leads() fixes phones, spellings, duplicates and bad values, as it does for the CSV data.
5. load_crm_leads() writes a separate database, so data/leads.db is never touched. The agent can use it through
   its db_path setting.

The database holds contactable leads only. Do not use it for conversion rates or cost per lead: those need
every enquiry.

Format checked against HubSpot's docs on 2026-12-19 (date-based API version 2026-09). firstname, lastname, phone,
city, createdate and lifecyclestage are HubSpot's own properties; the others are custom properties a dealer would
create. Run against the local mock server, not against a live HubSpot account.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from src.clean import build_salespeople, clean_leads
from src.config import DATA_DIR
from src.connectors.consent import CONTACTABLE, add_contact_basis
from src.connectors.http_client import ApiClient, check_new_cursor
from src.db import create_database

HUBSPOT_URL = "https://api.hubapi.com/crm/objects/2026-09"
PAGE_SIZE = 100  # HubSpot's maximum
CRM_DB_PATH: Path = DATA_DIR / "crm_leads.db"
INDIA_TIME = "Asia/Kolkata"

PROPERTIES: list[str] = [
    "firstname", "lastname", "phone", "city", "createdate", "lifecyclestage",
    "enquiry_source", "car_model", "budget_lakh", "test_drive_booked", "num_followups", "last_contact_date",
    "finance_enquiry", "trade_in", "salesperson_id", "consent_status", "consent_date",
]


@dataclass
class HubSpotContactsSource:
    """Reads contacts from the HubSpot CRM API."""

    access_token: str = field(repr=False)
    base_url: str = HUBSPOT_URL
    client: ApiClient = field(default_factory=ApiClient, repr=False)

    def fetch(self) -> list[dict[str, Any]]:
        """Every contact, following paging.next.after."""
        headers = {"Authorization": f"Bearer {self.access_token}"}
        params: dict[str, Any] = {"limit": PAGE_SIZE, "properties": ",".join(PROPERTIES)}
        contacts: list[dict[str, Any]] = []
        seen: set[str] = set()
        while True:
            page = self.client.request_json("GET", f"{self.base_url}/contacts", headers=headers, params=params)
            contacts += page.get("results", [])
            cursor = page.get("paging", {}).get("next", {}).get("after")
            if not cursor:
                return contacts
            check_new_cursor(cursor, seen, "HubSpot")
            params = {**params, "after": cursor}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _flag(value: Any) -> int:
    """HubSpot sends checkboxes as the text 'true' or 'false'."""
    return int(_text(value).lower() in {"true", "1", "yes"})


def _whole_number(value: Any) -> int:
    number = pd.to_numeric(_text(value), errors="coerce")
    return 0 if pd.isna(number) else max(0, int(number))


def _day(value: Any) -> date | None:
    """A plain date as it is; a UTC time as the calendar day in India."""
    text = _text(value)
    stamp = pd.to_datetime(text or None, errors="coerce", utc=True)
    if pd.isna(stamp):
        return None
    return stamp.tz_convert(INDIA_TIME).date() if "T" in text else stamp.date()


def contact_to_lead(contact: dict[str, Any], today: date) -> dict[str, Any]:
    """One HubSpot contact as a raw lead row plus its consent fields."""
    p = contact.get("properties", {})
    created = _day(p.get("createdate") or contact.get("createdAt"))
    last_contact = _day(p.get("last_contact_date")) or created
    return {
        "lead_id": f"L{contact['id']}",
        "customer_name": f"{_text(p.get('firstname'))} {_text(p.get('lastname'))}".strip(),
        "phone": _text(p.get("phone")),
        "created_date": created,
        "source": _text(p.get("enquiry_source")).lower(),
        "car_model": _text(p.get("car_model")),
        "budget_lakh": p.get("budget_lakh"),
        "city": _text(p.get("city")),
        "test_drive_booked": _flag(p.get("test_drive_booked")),
        "num_followups": _whole_number(p.get("num_followups")),
        "days_since_last_contact": max(0, (today - last_contact).days) if last_contact else 0,
        "finance_enquiry": _flag(p.get("finance_enquiry")),
        "trade_in": _flag(p.get("trade_in")),
        "salesperson_id": _text(p.get("salesperson_id")),
        "outcome": "bought" if _text(p.get("lifecyclestage")).lower() == "customer" else "not_bought",
        "consent_status": _text(p.get("consent_status")).lower(),
        "consent_date": _day(p.get("consent_date")),
    }


def contacts_to_leads(contacts: list[dict[str, Any]], today: date) -> pd.DataFrame:
    """All contacts as raw lead rows."""
    return pd.DataFrame([contact_to_lead(c, today) for c in contacts])


def _save_permissions(db_path: Path, permissions: pd.DataFrame) -> None:
    """Record why each lead may be contacted, and until when."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE contact_permissions (lead_id TEXT PRIMARY KEY REFERENCES leads(lead_id), "
                     "basis TEXT NOT NULL, contact_until TEXT)")
        conn.executemany("INSERT INTO contact_permissions (lead_id, basis, contact_until) VALUES (?, ?, ?)",
                         list(permissions.itertuples(index=False, name=None)))
        conn.commit()


def load_crm_leads(contacts: list[dict[str, Any]], today: date, db_path: Path = CRM_DB_PATH,
                   salespeople: pd.DataFrame | None = None) -> dict[str, Any]:
    """Check consent, clean, and write the contactable leads. Returns counts only, no personal data."""
    if not contacts:
        raise ValueError("The CRM returned no contacts, so nothing was loaded.")
    checked = add_contact_basis(contacts_to_leads(contacts, today), today)
    allowed = checked[checked["contact_basis"].isin(CONTACTABLE)]
    if allowed.empty:
        raise ValueError("No contact may be contacted today, so nothing was loaded.")
    leads, stats = clean_leads(allowed, today)
    create_database(db_path, leads, build_salespeople() if salespeople is None else salespeople)
    kept = checked[checked["lead_id"].isin(leads["lead_id"])]
    _save_permissions(db_path, kept[["lead_id", "contact_basis", "contact_until"]].astype(object))
    return {
        "contacts_read": len(checked),
        "contact_basis": {str(k): int(v) for k, v in checked["contact_basis"].value_counts().items()},
        "contactable_before_cleaning": len(allowed),
        "duplicates_removed": stats.duplicates_removed,
        "invalid_rows_dropped": stats.rows_in - stats.duplicates_removed - stats.rows_out,
        "leads_loaded": stats.rows_out,
    }
