"""Tests for src/tools.py."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.db import read_table, table_fingerprint
from src.tools import (
    MAX_ROWS,
    TOOLS,
    coerce_lead_ids,
    get_lead_history,
    run_sql,
    run_tool,
    ToolArgumentError,
    save_recommendations,
    score_leads,
    validate_select,
)


@pytest.mark.parametrize("query", [
    "DELETE FROM leads",
    "DROP TABLE leads",
    "UPDATE leads SET outcome = 'bought'",
    "INSERT INTO leads (lead_id) VALUES ('X')",
    "SELECT * FROM leads; DELETE FROM leads",
    "SELECT 1; SELECT 2",
    "WITH x AS (SELECT 1) DELETE FROM leads",
    "PRAGMA table_info(leads)",
    "SELECT * FROM leads -- comment",
    "",
])
def test_run_sql_rejects_unsafe(query: str, db_copy: Path) -> None:
    before = table_fingerprint(db_copy, "leads")
    with pytest.raises(ValueError):
        run_sql(query, db_path=db_copy)
    assert table_fingerprint(db_copy, "leads") == before


def test_validate_select_allows_trailing_semicolon() -> None:
    assert validate_select("SELECT 1;") == "SELECT 1"


def test_run_sql_select_and_cap(small_project: SimpleNamespace) -> None:
    out = run_sql("SELECT lead_id FROM leads", db_path=small_project.db_path)
    assert out["row_count"] == MAX_ROWS and out["truncated"] is True
    small = run_sql("SELECT COUNT(*) AS n FROM leads", db_path=small_project.db_path)
    assert small["rows"][0]["n"] > 0 and small["truncated"] is False


def test_readonly_connection_blocks_writes_even_without_checks(db_copy: Path) -> None:
    from src.db import connect_readonly
    with closing(connect_readonly(db_copy)) as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM leads")


def test_score_leads_top_excludes_bought_and_sorted(small_project: SimpleNamespace) -> None:
    out = score_leads(top_n=15, db_path=small_project.db_path, model_path=small_project.model_path)
    leads = read_table(small_project.db_path, "leads").set_index("lead_id")
    probs = [r["buy_probability"] for r in out["top_leads"]]
    assert len(probs) == 15 and probs == sorted(probs, reverse=True)
    assert all(0 <= p <= 1 for p in probs)
    assert all(leads.loc[r["lead_id"], "outcome"] == "not_bought" for r in out["top_leads"])


def test_score_leads_by_ids_and_not_found(small_project: SimpleNamespace) -> None:
    some = read_table(small_project.db_path, "leads")["lead_id"].head(3).tolist()
    out = score_leads(some + ["L99999"], db_path=small_project.db_path, model_path=small_project.model_path)
    assert sorted(r["lead_id"] for r in out["scores"]) == sorted(some)
    assert out["not_found"] == ["L99999"]


def test_score_leads_skips_duplicate_person(db_copy: Path, small_project: SimpleNamespace) -> None:
    lead = read_table(db_copy, "leads").iloc[0]
    with closing(sqlite3.connect(db_copy)) as conn:
        conn.execute(
            "INSERT INTO leads SELECT 'L99998', customer_name, '0' || phone, '2026-12-16', source, car_model, "
            "budget_lakh, budget_imputed, city, test_drive_booked, num_followups, days_since_last_contact, "
            "finance_enquiry, trade_in, salesperson_id, outcome FROM leads WHERE lead_id = ?", (lead["lead_id"],))
        conn.commit()
    out = score_leads(top_n=100, db_path=db_copy, model_path=small_project.model_path)
    assert "L99998" not in [r["lead_id"] for r in out["top_leads"]]
    assert out["excluded_duplicates"] == 1


def test_coerce_lead_ids() -> None:
    assert coerce_lead_ids("L00001, l00002 L00001") == ["L00001", "L00002"]
    assert coerce_lead_ids(None) == []


def test_get_lead_history(small_project: SimpleNamespace) -> None:
    lead_id = read_table(small_project.db_path, "leads")["lead_id"].iloc[0]
    out = get_lead_history(lead_id, db_path=small_project.db_path)
    assert out["lead_id"] == lead_id and "salesperson_name" in out and "outcome" in out
    with pytest.raises(LookupError):
        get_lead_history("L99999", db_path=small_project.db_path)


def test_save_recommendations_saves_whole_list_in_one_call(db_copy: Path) -> None:
    leads = read_table(db_copy, "leads")
    open_ids = leads.loc[leads["outcome"] == "not_bought", "lead_id"].head(20).tolist()
    items = [{"lead_id": lead_id, "rank": i, "reason": f"Reason {i}."} for i, lead_id in enumerate(open_ids, 1)]
    out = save_recommendations(items, db_path=db_copy)
    assert out["saved_count"] == 20 and out["skipped"] == []
    rows = read_table(db_copy, "recommendations").sort_values("rank")
    assert rows["lead_id"].tolist() == open_ids and rows.iloc[0]["reason"] == "Reason 1."


def test_save_recommendations_skips_bad_items_and_keeps_good_ones(db_copy: Path) -> None:
    leads = read_table(db_copy, "leads")
    open_id = leads.loc[leads["outcome"] == "not_bought", "lead_id"].iloc[0]
    bought_id = leads.loc[leads["outcome"] == "bought", "lead_id"].iloc[0]
    out = save_recommendations([
        {"lead_id": open_id.lower(), "rank": 1, "reason": "Test drive booked."},
        {"lead_id": bought_id, "rank": 2, "reason": "x"},
        {"lead_id": "L99999", "rank": 3, "reason": "x"},
        {"lead_id": open_id, "rank": 4, "reason": "again"},
        {"lead_id": open_id, "rank": 0, "reason": "bad rank"},
        "not an object",
    ], db_path=db_copy)
    assert [r["lead_id"] for r in out["saved"]] == [open_id]
    errors = {str(s["lead_id"]): s["error"] for s in out["skipped"]}
    assert "already bought" in errors[bought_id] and "not found" in errors["L99999"]
    assert len(out["skipped"]) == 5
    assert read_table(db_copy, "recommendations")["lead_id"].tolist() == [open_id]


@pytest.mark.parametrize("bad", [[], "L00001", None, [{"lead_id": "L1", "rank": 1, "reason": "x"}] * 101])
def test_save_recommendations_rejects_bad_list(bad: object, db_copy: Path) -> None:
    with pytest.raises(ToolArgumentError):
        save_recommendations(bad, db_path=db_copy)


def test_save_recommendations_through_run_tool(db_copy: Path) -> None:
    leads = read_table(db_copy, "leads")
    open_id = leads.loc[leads["outcome"] == "not_bought", "lead_id"].iloc[0]
    args = json.dumps({"recommendations": [{"lead_id": open_id, "rank": 1, "reason": "Hot lead."}]})
    assert json.loads(run_tool("save_recommendations", args, db_path=db_copy))["saved_count"] == 1
    assert "Missing required" in json.loads(run_tool("save_recommendations", {}, db_path=db_copy))["error"]


def test_run_tool_invalid_json_does_not_crash(db_copy: Path) -> None:
    out = json.loads(run_tool("run_sql", "{'query': 'SELECT 1'", db_path=db_copy))
    assert "not valid JSON" in out["error"]


def test_run_tool_accepts_dict_and_json_string(small_project: SimpleNamespace) -> None:
    for args in ({"query": "SELECT 1 AS x"}, '{"query": "SELECT 1 AS x"}'):
        out = json.loads(run_tool("run_sql", args, db_path=small_project.db_path))
        assert out["rows"] == [{"x": 1}]


def test_run_tool_reports_errors_as_text(db_copy: Path) -> None:
    assert "error" in json.loads(run_tool("run_sql", {"query": "DELETE FROM leads"}, db_path=db_copy))
    assert "Unknown tool" in json.loads(run_tool("drop_everything", {}, db_path=db_copy))["error"]
    assert "Missing required" in json.loads(run_tool("get_lead_history", {}, db_path=db_copy))["error"]
    assert "Unknown argument" in json.loads(run_tool("run_sql", {"query": "SELECT 1", "x": 1}, db_path=db_copy))["error"]


def test_tool_schemas_are_openai_format() -> None:
    names = set()
    for tool in TOOLS:
        assert tool["type"] == "function"
        fn = tool["function"]
        assert fn["name"] and fn["description"] and fn["parameters"]["type"] == "object"
        names.add(fn["name"])
    assert {"run_sql", "score_leads", "get_lead_history", "save_recommendations"} <= names
