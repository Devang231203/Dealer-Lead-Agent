"""Decides which CRM contacts the sales team may contact, and why.

Rules, from docs/data_sources_india.md (a careful reading of the rules, not legal advice):
1. Consent withdrawn: never contact. It covers every record with the same phone number, because the person
   withdrew, not the record.
2. Consent given for sales contact, with a recorded date: may contact.
3. No consent recorded: may contact for 7 days after a written or digital enquiry. This follows TRAI's
   September 2026 rule on commercial communication based on an enquiry. Walk-ins and referrals leave no written
   enquiry, so they need consent.
4. Anything else: do not contact until consent is recorded.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from src.clean import normalize_phone

ENQUIRY_WINDOW_DAYS = 7
WRITTEN_SOURCES = {"google_ads", "meta_ads", "website", "dealer_portal"}

CONSENT = "consent"
RECENT_ENQUIRY = "recent_enquiry"
WITHDRAWN = "withdrawn"
NO_PERMISSION = "no_permission"
CONTACTABLE = {CONSENT, RECENT_ENQUIRY}


def contact_basis(status: str, consent_date: date | None, source: str, created: date | None, today: date) -> str:
    """The reason one contact may or may not be contacted today."""
    if status == "withdrawn":
        return WITHDRAWN
    if status == "granted" and consent_date is not None and consent_date <= today:
        return CONSENT
    if source in WRITTEN_SOURCES and created is not None and 0 <= (today - created).days <= ENQUIRY_WINDOW_DAYS:
        return RECENT_ENQUIRY
    return NO_PERMISSION


def add_contact_basis(contacts: pd.DataFrame, today: date) -> pd.DataFrame:
    """Add contact_basis and contact_until (the last allowed day, only for recent enquiries)."""
    out = contacts.copy()
    out["contact_basis"] = [
        contact_basis(r.consent_status, r.consent_date, r.source, r.created_date, today)
        for r in out.itertuples(index=False)
    ]
    phones = out["phone"].map(normalize_phone)
    withdrawn = set(phones[out["contact_basis"] == WITHDRAWN].dropna())
    out.loc[phones.isin(withdrawn), "contact_basis"] = WITHDRAWN
    out["contact_until"] = [
        (r.created_date + timedelta(days=ENQUIRY_WINDOW_DAYS)).isoformat() if r.contact_basis == RECENT_ENQUIRY else None
        for r in out.itertuples(index=False)
    ]
    return out
