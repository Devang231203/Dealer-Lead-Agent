"""Tests for src/clean.py: duplicates removed, names standardised, no impossible values."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from src.clean import (
    CleaningStats,
    clean_leads,
    impute_budget,
    normalize_phone,
    remove_duplicates,
    standardize_car_model,
)
from src.config import CAR_MODELS, REFERENCE_DATE
from src.db import read_table


def _raw_row(**overrides: object) -> dict[str, object]:
    row = {
        "lead_id": "L00001", "customer_name": "Asha Rao", "phone": "+91 98765 43210",
        "created_date": "2026-12-01", "source": "website", "car_model": "Terra SUV", "budget_lakh": 15.0,
        "city": "Pune", "test_drive_booked": 1, "num_followups": 2, "days_since_last_contact": 3,
        "finance_enquiry": 0, "trade_in": 0, "salesperson_id": "S01", "outcome": "not_bought",
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize("raw, expected", [
    ("+91 98765 43210", "9876543210"),
    ("09876543210", "9876543210"),
    ("+91-98765-43210", "9876543210"),
    ("919876543210", "9876543210"),
    ("98765 43210", "9876543210"),
    ("12345", None),
    (None, None),
])
def test_normalize_phone(raw: object, expected: str | None) -> None:
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize("raw", ["Terra SUV", "terra suv", "TERRA SUV", "TerraSUV", "Terra  SUV", " Terra SUV "])
def test_standardize_car_model(raw: str) -> None:
    assert standardize_car_model(raw) == "Terra SUV"


def test_unknown_model_is_none() -> None:
    assert standardize_car_model("Flying Carpet") is None


def test_duplicates_removed_keeps_earliest() -> None:
    raw = pd.DataFrame([
        _raw_row(lead_id="L00001", phone="+91 98765 43210", created_date="2026-12-01"),
        _raw_row(lead_id="L00002", phone="09876543210", created_date="2026-12-03"),
        _raw_row(lead_id="L00003", customer_name="Other Person", phone="9123456789"),
    ])
    clean, stats = clean_leads(raw)
    assert stats.duplicates_removed == 1
    assert sorted(clean["lead_id"]) == ["L00001", "L00003"]


def test_remove_duplicates_counts() -> None:
    df = pd.DataFrame({"lead_id": ["A", "B"], "customer_name": ["X", "x"], "phone": ["9876543210"] * 2,
                       "created_date": ["2026-01-01", "2026-01-02"]})
    stats = CleaningStats()
    out = remove_duplicates(df, stats)
    assert list(out["lead_id"]) == ["A"] and stats.duplicates_removed == 1


def test_negative_budget_and_future_dates_dropped() -> None:
    raw = pd.DataFrame([
        _raw_row(lead_id="L00001"),
        _raw_row(lead_id="L00002", customer_name="B", phone="9000000001", budget_lakh=-5.0),
        _raw_row(lead_id="L00003", customer_name="C", phone="9000000002", created_date="2027-01-10"),
    ])
    clean, stats = clean_leads(raw, REFERENCE_DATE)
    assert list(clean["lead_id"]) == ["L00001"]
    assert stats.dropped_negative_budget == 1 and stats.dropped_future_date == 1


def test_impute_budget_uses_model_median() -> None:
    df = pd.DataFrame({"car_model": ["Terra SUV"] * 3, "budget_lakh": [10.0, 20.0, None]})
    stats = CleaningStats()
    out = impute_budget(df, stats)
    assert out["budget_lakh"].tolist() == [10.0, 20.0, 15.0]
    assert out["budget_imputed"].tolist() == [0, 0, 1] and stats.budget_imputed == 1


def test_full_pipeline_on_generated_data(small_project: SimpleNamespace) -> None:
    leads = read_table(small_project.db_path, "leads")
    keys = leads["customer_name"].str.lower() + "|" + leads["phone"]
    assert not keys.duplicated().any(), "duplicates remain"
    assert set(leads["car_model"]) <= set(CAR_MODELS), "non-standard car model names remain"
    assert (leads["budget_lakh"] >= 0).all() and leads["budget_lakh"].notna().all()
    assert (leads["created_date"] <= REFERENCE_DATE.isoformat()).all(), "future dates remain"
    assert small_project.stats.duplicates_removed > 0
    assert len(leads) < len(small_project.raw)
    assert (small_project.results_dir / "cleaning_report.md").exists()


def test_salespeople_table(small_project: SimpleNamespace) -> None:
    people = read_table(small_project.db_path, "salespeople")
    assert len(people) == 10 and people["salesperson_name"].notna().all()
