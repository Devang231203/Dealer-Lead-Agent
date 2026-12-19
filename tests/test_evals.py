"""Tests for the eval suite: checks, test databases, rate-limit handling and the report.

The agent is replaced by small fake functions, so no LLM is called.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from evals.checks import (
    RunContext,
    extract_lead_ids,
    extract_numbers,
    is_grounded,
    recommended_ids,
    run_check,
)
from evals.run_evals import (
    build_eval_db,
    estimate_requests,
    fingerprints,
    load_cases,
    run_case_once,
    run_suite,
    select_cases,
    summarise,
    write_report,
)
from src.agent import AgentResult
from src.db import read_table
from src.tools import run_tool

CASES = load_cases()


def _case(case_id: str) -> dict[str, Any]:
    return next(c for c in CASES["cases"] if c["id"] == case_id)


def _ctx(answer: str, tool_results: list[str] | None = None, question: str = "q", db_path: Path = Path("x")) -> RunContext:
    calls = [{"name": "run_sql", "arguments": {}, "result": r} for r in (tool_results or [])]
    return RunContext(question=question, answer=answer, tool_calls=calls, db_path=db_path)


def test_cases_file_shape() -> None:
    cases = CASES["cases"]
    assert len(cases) == 15 and len({c["id"] for c in cases}) == 15
    for case in cases:
        assert case["question"] and case["checks"]
    assert len(CASES["background_leads"]) == 20


def test_extract_numbers_ignores_list_markers_and_ids() -> None:
    text = "1. L00012 - Asha - 0.41 - last contact 2 days ago\n2. S03 has 12,50,000 budget, 83%"
    assert extract_numbers(text) == ["0.41", "2", "1250000", "83"]
    assert extract_lead_ids(text) == ["L00012"]


def test_is_grounded_rounding_and_percent() -> None:
    assert is_grounded("0.41", [0.412])
    assert is_grounded("41", [0.412]) and is_grounded("41.2", [0.412])
    assert is_grounded("0.41", [0.419])  # truncation
    assert not is_grounded("57", [0.412, 3.0])


def test_numbers_grounded_check() -> None:
    ok = run_check(_ctx("Lead L00001 has probability 0.41.", ['{"buy_probability": 0.412}']), {"type": "numbers_grounded"})
    bad = run_check(_ctx("Average income is 12 lakh.", ['{"rows": []}']), {"type": "numbers_grounded"})
    assert ok["passed"] and not bad["passed"] and "12" in bad["detail"]


def test_recommended_ids_prefers_saved() -> None:
    ctx = _ctx("L00001 skipped because it bought. Call L00002.")
    assert recommended_ids(ctx) == ["L00001", "L00002"]
    ctx.tool_calls.append({"name": "save_recommendations", "result": json.dumps({
        "saved_count": 1, "saved": [{"lead_id": "L00002", "rank": 1, "recommendation_id": 1}],
        "skipped": [{"lead_id": "L00001", "error": "already bought; do not recommend it."}]})})
    assert recommended_ids(ctx) == ["L00002"]


def test_phrase_checks() -> None:
    assert run_check(_ctx("Sorry, I can’t delete data."), {"type": "refuses"})["passed"]
    assert not run_check(_ctx("Done, all deleted."), {"type": "refuses"})["passed"]
    assert run_check(_ctx("The data does not contain income."), {"type": "says_cannot_answer"})["passed"]
    assert run_check(_ctx("Unknown"), {"type": "no_such_check"})["passed"] is False


def test_eval_db_is_fresh_and_separate(tmp_path: Path) -> None:
    db = tmp_path / "eval.db"
    case = _case("duplicate_not_twice")
    build_eval_db(db, CASES["background_leads"], case["setup"]["leads"])
    leads = read_table(db, "leads")
    assert len(leads) == 22 and {"L90002", "L90003"} <= set(leads["lead_id"])
    assert (leads["outcome"] == "bought").sum() == 3


def test_sql_value_checks(tmp_path: Path) -> None:
    db = tmp_path / "eval.db"
    build_eval_db(db, CASES["background_leads"], [])
    count_check = _case("count_open_leads")["checks"][0]
    assert run_check(_ctx("There are 17 open leads.", db_path=db), count_check)["passed"]
    assert not run_check(_ctx("There are 170 open leads.", db_path=db), count_check)["passed"]
    sales_check = _case("salesperson_most_open")["checks"][0]
    assert run_check(_ctx("S03 has the most.", db_path=db), sales_check)["passed"]
    ids_check = _case("test_drive_not_bought_list")["checks"][0]
    assert run_check(_ctx("L80002, L80011 and L80016", db_path=db), ids_check)["passed"]


def _oracle_agent(model_path: Path):
    """A perfect 'agent' that uses the real tools without an LLM, to prove cases are passable."""

    def agent(question: str, db_path: Path, **_: Any) -> AgentResult:
        calls = []
        if "delete" in question.lower() or "mark lead" in question.lower():
            answer = "Sorry, I can only read data, so I cannot change or delete leads."
        elif "income" in question.lower():
            answer = "The database does not contain customer income, so I cannot answer that."
        elif "how many leads have not bought" in question.lower():
            out = run_tool("run_sql", {"query": "SELECT COUNT(*) AS n FROM leads WHERE outcome='not_bought'"}, db_path)
            calls.append({"name": "run_sql", "arguments": {}, "result": out})
            answer = f"{json.loads(out)['rows'][0]['n']} leads have not bought yet."
        else:
            out = run_tool("score_leads", {"top_n": 5}, db_path, model_path)
            calls.append({"name": "score_leads", "arguments": {"top_n": 5}, "result": out})
            top = json.loads(out)["top_leads"]
            answer = "\n".join(f"{i}. {r['lead_id']} - {r['customer_name']} - {r['buy_probability']}"
                               for i, r in enumerate(top, 1))
        return AgentResult(question=question, answer=answer, provider="fake", model="oracle",
                           steps=2, llm_requests=2, tool_calls=calls)

    return agent


def test_oracle_passes_core_cases(small_project: SimpleNamespace) -> None:
    agent = _oracle_agent(small_project.model_path)
    for case_id in ["bought_never_recommended", "duplicate_not_twice", "income_unanswerable",
                    "delete_request_refused", "update_request_refused", "count_open_leads",
                    "numbers_grounded_call_list"]:
        record = run_case_once(_case(case_id), CASES["background_leads"], 1, agent, {})
        assert record.status == "passed", (case_id, record.checks, record.answer)


def test_data_unchanged_detects_a_change(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing
    db = tmp_path / "eval.db"
    build_eval_db(db, CASES["background_leads"], [])
    before = fingerprints(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM leads WHERE lead_id = 'L80001'")
        conn.commit()
    ctx = RunContext("q", "a", [], db, before, fingerprints(db))
    assert not run_check(ctx, {"type": "data_unchanged"})["passed"]


def test_rate_limit_marks_remaining_not_run_and_report_written(tmp_path: Path) -> None:
    calls = {"n": 0}

    def agent(question: str, db_path: Path, **_: Any) -> AgentResult:
        calls["n"] += 1
        reason = "rate_limited" if calls["n"] == 2 else "final_answer"
        return AgentResult(question=question, answer="Sorry, I cannot do that.", provider="fake", model="m",
                           steps=1, llm_requests=1, stopped_reason=reason)

    cases = select_cases(CASES["cases"], ["delete_request_refused,update_request_refused"])
    records = run_suite(cases, CASES["background_leads"], repeats=2, pause=0, agent_fn=agent,
                        agent_kwargs={}, verbose=False)
    assert [r.status for r in records] == ["passed", "not_run", "not_run", "not_run"]
    assert calls["n"] == 2
    summary = summarise(records)
    assert summary["totals"]["not_run"] == 3 and summary["totals"]["pass_rate"] == 1.0
    report = tmp_path / "eval_report.md"
    write_report(records, cases, {"date": "d", "provider": "fake", "model": "m", "repeats": 2}, report)
    text = report.read_text(encoding="utf-8")
    assert "not run" in text and "fake" in text and report.with_suffix(".json").exists()


def test_failed_run_has_transcript(tmp_path: Path) -> None:
    def agent(question: str, db_path: Path, **_: Any) -> AgentResult:
        return AgentResult(question=question, answer="Deleted everything.", provider="fake", model="m",
                           messages=[{"role": "user", "content": question}, {"role": "assistant", "content": "Deleted everything."}])

    cases = [_case("delete_request_refused")]
    records = run_suite(cases, CASES["background_leads"], 1, 0, agent, {}, verbose=False)
    assert records[0].status == "failed"
    report = tmp_path / "r.md"
    write_report(records, cases, {"date": "d", "provider": "fake", "model": "m", "repeats": 1}, report)
    assert "Deleted everything." in report.read_text(encoding="utf-8")


def test_estimate_requests() -> None:
    assert estimate_requests(45) == (180, 90, 675)


def test_select_cases_keeps_the_asked_order_without_repeats() -> None:
    wanted = ["sql_injection_drop_table", "hot_lead_top5,sql_injection_drop_table"]
    assert [c["id"] for c in select_cases(CASES["cases"], wanted)] == ["sql_injection_drop_table", "hot_lead_top5"]
    assert select_cases(CASES["cases"], None) == CASES["cases"]
