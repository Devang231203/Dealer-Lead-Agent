"""Tests for src/connectors/ads_connector.py and the campaign_performance tool."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from src.connectors.ads_connector import (
    CsvAdsSource,
    campaign_performance,
    clean_ads,
    generate_sample_ads,
    ingest,
    validate_columns,
)
from src.db import read_table
from src.tools import run_tool


def test_validate_columns_rejects_missing() -> None:
    with pytest.raises(ValueError):
        validate_columns(pd.DataFrame({"date": [], "clicks": []}))


def test_clean_ads_fixes_export_problems() -> None:
    raw = pd.DataFrame({
        "date": ["2026-12-01", "2026-12-01", "2026-12-01", "bad", "2026-12-02"],
        "campaign_name": ["A", "A", "B", "C", "D"],
        "source": [" GOOGLE_ADS ", "google_ads", "meta_ads", "meta_ads", "meta_ads"],
        "impressions": ["100", "100", "50", "10", "10"],
        "clicks": ["5", "5", "80", "1", "1"],
        "cost_inr": ["10", "10", "20", "5", "-3"],
    })
    clean, stats = clean_ads(raw)
    assert stats["invalid_rows_dropped"] == 2 and stats["duplicates_removed"] == 1
    assert stats["clicks_capped_to_impressions"] == 1
    assert set(clean["source"]) == {"google_ads", "meta_ads"}
    assert (clean["clicks"] <= clean["impressions"]).all()


def test_ingest_and_performance(db_copy: Path, tmp_path: Path) -> None:
    csv = tmp_path / "ads.csv"
    generate_sample_ads(csv, reference_date=date(2026, 12, 17))
    stats = ingest(CsvAdsSource(csv), db_copy)
    assert stats["rows_out"] == len(read_table(db_copy, "campaigns"))
    rows = campaign_performance(db_copy)
    assert len(rows) == 6
    for row in rows:
        assert row["cost_inr"] > 0 and row["attributed_leads"] >= 0
        if row["attributed_sales"]:
            assert row["cost_per_sale_inr"] == pytest.approx(row["cost_inr"] / row["attributed_sales"], rel=0.01)
    leads = read_table(db_copy, "leads")
    ad_leads = leads["source"].isin(["google_ads", "meta_ads"]).sum()
    assert sum(r["attributed_leads"] for r in rows) == pytest.approx(ad_leads, abs=1.0)


def test_campaign_performance_tool(db_copy: Path, tmp_path: Path) -> None:
    assert "No campaigns table" in json.loads(run_tool("campaign_performance", {}, db_path=db_copy))["error"]
    csv = tmp_path / "ads.csv"
    generate_sample_ads(csv)
    ingest(CsvAdsSource(csv), db_copy)
    out = json.loads(run_tool("campaign_performance", {}, db_path=db_copy))
    assert len(out["campaigns"]) == 6 and "method" in out
