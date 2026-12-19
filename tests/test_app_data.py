"""Tests for src/app_data.py (the numbers the Streamlit app shows)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from src.app_data import (
    CALL_LIST_COLUMNS,
    call_list_html,
    call_list_table,
    conversion_by_source,
    open_leads_by_salesperson,
    pipeline_overview,
    source_label,
    strip_score,
)
from src.db import read_table


def test_pipeline_overview_matches_pandas(small_project: SimpleNamespace) -> None:
    leads = read_table(small_project.db_path, "leads")
    open_ = leads[leads["outcome"] == "not_bought"]
    out = pipeline_overview(small_project.db_path)
    assert out["total_leads"] == len(leads) and out["open_leads"] == len(open_)
    assert out["bought"] == int((leads["outcome"] == "bought").sum())
    assert abs(out["conversion_rate"] - out["bought"] / len(leads)) < 1e-12
    assert out["open_test_drive"] == int((open_["test_drive_booked"] == 1).sum())
    assert out["open_stale"] == int((open_["days_since_last_contact"] > 7).sum())


def test_conversion_by_source_sorted_and_labelled(small_project: SimpleNamespace) -> None:
    df = conversion_by_source(small_project.db_path)
    leads = read_table(small_project.db_path, "leads")
    assert df["Leads"].sum() == len(leads)
    assert df["Conversion %"].tolist() == sorted(df["Conversion %"], reverse=True)
    assert "Walk-in" in df["Source"].tolist() and "walk_in" not in df["Source"].tolist()


def test_open_leads_by_salesperson_uses_names(small_project: SimpleNamespace) -> None:
    df = open_leads_by_salesperson(small_project.db_path)
    leads = read_table(small_project.db_path, "leads")
    names = set(read_table(small_project.db_path, "salespeople")["salesperson_name"])
    assert df["Open leads"].sum() == int((leads["outcome"] == "not_bought").sum())
    assert set(df["Salesperson"]) <= names
    assert df["Open leads"].tolist() == sorted(df["Open leads"], reverse=True)


def test_call_list_table_joins_details_in_rank_order(small_project: SimpleNamespace) -> None:
    leads = read_table(small_project.db_path, "leads")
    first, second = leads["lead_id"].iloc[0], leads["lead_id"].iloc[1]
    recs = [{"rank": 2, "lead_id": second, "buy_probability": 0.25, "reason": "B"},
            {"rank": 1, "lead_id": first, "buy_probability": None, "reason": "A"},
            {"rank": 3, "lead_id": "L99999", "buy_probability": 0.1, "reason": "unknown"}]
    table = call_list_table(recs, small_project.db_path)
    assert list(table.columns) == CALL_LIST_COLUMNS
    assert table["Lead"].tolist() == [first, second, "L99999"]
    assert table.loc[0, "Customer"] == leads.loc[0, "customer_name"]
    assert table.loc[1, "Buy probability"] == 25.0 and table["Buy probability"].isna().tolist() == [True, False, False]
    assert table["Customer"].isna().tolist() == [False, False, True]


def test_call_list_table_empty(small_project: SimpleNamespace) -> None:
    assert list(call_list_table([], small_project.db_path).columns) == CALL_LIST_COLUMNS


def test_call_list_table_keeps_the_full_reason_without_the_score(small_project: SimpleNamespace) -> None:
    reason = "Test drive booked, finance enquiry, trade-in, 5 follow-ups, 2 days since last contact"
    recs = [{"rank": 1, "lead_id": "L99999", "buy_probability": 0.703, "reason": f"{reason}, buy probability 0.703"}]
    assert call_list_table(recs, small_project.db_path)["Reason"].tolist() == [reason]


def test_call_list_html_is_a_table_with_escaped_text(small_project: SimpleNamespace) -> None:
    lead_id = read_table(small_project.db_path, "leads")["lead_id"].iloc[0]
    recs = [{"rank": 1, "lead_id": lead_id, "buy_probability": 0.703, "reason": "<script>alert(1)</script>"},
            {"rank": 2, "lead_id": "L99999", "buy_probability": None, "reason": "No data."}]
    out = call_list_html(call_list_table(recs, small_project.db_path))
    assert out.count("<tr>") == 3 and out.count("<th>") == len(CALL_LIST_COLUMNS)
    assert "70.3%" in out and "width:70.3%" in out and "No data." in out
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "nan" not in out.lower() and "<td>–</td>" in out


def test_strip_score_only_removes_a_trailing_score() -> None:
    assert strip_score("Test drive booked, 2 days since last contact, buy probability 0.703") == (
        "Test drive booked, 2 days since last contact")
    assert strip_score("Finance enquiry (buy probability 70.3%).") == "Finance enquiry"
    assert strip_score("High buy probability 0.70 and a test drive") == "High buy probability 0.70 and a test drive"
    assert strip_score("Buy probability 0.70") == "Buy probability 0.70"  # never leave an empty reason
    assert strip_score("Last contacted 4 days ago.") == "Last contacted 4 days ago."


def test_source_label() -> None:
    assert source_label("walk_in") == "Walk-in" and source_label("new_thing") == "New thing"
