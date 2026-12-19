"""Tests for src/agent.py with a fake client (no network, no real LLM)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agent import (
    BACKOFF_SECONDS,
    REPEATED_RESULT_NOTE,
    ConfigError,
    LLMSettings,
    extract_recommendations,
    load_backups,
    load_settings,
    provider_name,
    run_agent,
)
from tests.fakes import FakeBadRequestError, FakeClient, FakeRateLimitError, response, tool_call

FAKE_KEY = "TEST_SECRET_123"  # not shaped like a real key, so searching the repo for leaked keys stays clean
SETTINGS = LLMSettings(base_url="https://api.groq.com/openai/v1", api_key=FAKE_KEY, model="fake-model")


def _run(client: FakeClient, db_path: Path, tmp_path: Path, sleeps: list[float] | None = None, **kwargs):
    sleeps = sleeps if sleeps is not None else []
    return run_agent("Which leads should we call?", client=client, settings=SETTINGS, db_path=db_path,
                     sleep=sleeps.append, log_dir=tmp_path / "logs", **kwargs)


def test_loop_runs_tool_and_sends_result_back(small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([
        response(tool_calls=[tool_call("call_1", "run_sql", {"query": "SELECT COUNT(*) AS n FROM leads"})]),
        response(content="There are some leads."),
    ])
    result = _run(client, small_project.db_path, tmp_path)
    assert result.stopped_reason == "final_answer" and result.answer == "There are some leads."
    assert result.steps == 2 and result.llm_requests == 2 and len(result.tool_calls) == 1
    second_call_messages = client.completions.calls[1]["messages"]
    assistant, tool_msg = second_call_messages[-2], second_call_messages[-1]
    assert assistant["role"] == "assistant" and assistant["tool_calls"][0]["id"] == "call_1"
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_1"
    assert json.loads(tool_msg["content"])["rows"][0]["n"] > 0
    assert client.completions.calls[0]["temperature"] == 0
    assert client.completions.calls[0]["tools"]


def test_multiple_tool_calls_in_one_reply(small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([
        response(tool_calls=[tool_call("a", "run_sql", {"query": "SELECT 1 AS x"}),
                             tool_call("b", "run_sql", {"query": "SELECT 2 AS x"})]),
        response(content="done"),
    ])
    _run(client, small_project.db_path, tmp_path)
    tool_ids = [m["tool_call_id"] for m in client.completions.calls[1]["messages"] if m["role"] == "tool"]
    assert tool_ids == ["a", "b"]


@pytest.mark.parametrize("error", [
    FakeBadRequestError("Failed to parse tool call arguments as JSON"),  # seen from Groq on 2026-12-17
    FakeBadRequestError("tool call failed", body={"error": {"code": "tool_use_failed"}}),
])
def test_broken_tool_call_is_retried(error: Exception, small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([error, response(content="Recovered.")])
    result = _run(client, small_project.db_path, tmp_path)
    assert result.stopped_reason == "final_answer" and result.answer == "Recovered."
    assert result.llm_requests == 2
    retry_note = client.completions.calls[1]["messages"][-1]
    assert retry_note["role"] == "user" and "valid JSON" in retry_note["content"]


def test_other_400_errors_stop_the_run(small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([FakeBadRequestError("model not found")])
    result = _run(client, small_project.db_path, tmp_path)
    assert result.stopped_reason == "error" and "model not found" in result.answer


def test_stops_at_15_steps(small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([response(tool_calls=[tool_call("loop", "run_sql", {"query": "SELECT 1"})])])
    result = _run(client, small_project.db_path, tmp_path)
    assert result.stopped_reason == "max_steps"
    assert result.steps == 15 and result.llm_requests == 15 and len(client.completions.calls) == 15


def test_429_is_retried_with_retry_after(small_project: SimpleNamespace, tmp_path: Path) -> None:
    sleeps: list[float] = []
    client = FakeClient([FakeRateLimitError(retry_after="2"), response(content="ok")])
    result = _run(client, small_project.db_path, tmp_path, sleeps)
    assert result.answer == "ok" and result.stopped_reason == "final_answer"
    assert sleeps == [2.0] and result.llm_requests == 2 and result.rate_limit_waits == 1


def test_429_backoff_then_gives_up(small_project: SimpleNamespace, tmp_path: Path) -> None:
    sleeps: list[float] = []
    client = FakeClient([FakeRateLimitError()])
    result = _run(client, small_project.db_path, tmp_path, sleeps)
    assert sleeps == list(BACKOFF_SECONDS)
    assert result.stopped_reason == "rate_limited" and "limit" in result.answer.lower()
    assert result.llm_requests == 4


def test_429_with_huge_retry_after_stops_at_once(small_project: SimpleNamespace, tmp_path: Path) -> None:
    sleeps: list[float] = []
    result = _run(FakeClient([FakeRateLimitError(retry_after="3600")]), small_project.db_path, tmp_path, sleeps)
    assert result.stopped_reason == "rate_limited" and sleeps == [] and result.llm_requests == 1


def test_invalid_tool_arguments_go_back_to_model(small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([
        response(tool_calls=[tool_call("bad", "run_sql", "{query: SELECT 1")]),
        response(content="fixed"),
    ])
    result = _run(client, small_project.db_path, tmp_path)
    tool_msg = client.completions.calls[1]["messages"][-1]
    assert "not valid JSON" in json.loads(tool_msg["content"])["error"]
    assert result.answer == "fixed"


def test_repeated_tool_result_is_kept_once(small_project: SimpleNamespace, tmp_path: Path) -> None:
    query = {"query": "SELECT * FROM leads ORDER BY lead_id LIMIT 5"}
    client = FakeClient([response(tool_calls=[tool_call("call_1", "run_sql", query)]),
                         response(tool_calls=[tool_call("call_2", "run_sql", query)]),
                         response(content="done")])
    result = _run(client, small_project.db_path, tmp_path)
    first, second = [m for m in client.completions.calls[2]["messages"] if m["role"] == "tool"]
    assert first["content"] == REPEATED_RESULT_NOTE and len(json.loads(second["content"])["rows"]) == 5
    assert [first["tool_call_id"], second["tool_call_id"]] == ["call_1", "call_2"]
    # The run log still holds both full results.
    assert result.tool_calls[0]["result"] == result.tool_calls[1]["result"] == second["content"]


def test_request_too_large_gives_a_clear_message(small_project: SimpleNamespace, tmp_path: Path) -> None:
    error = FakeBadRequestError("Request too large for model in organization org_123")
    error.status_code = 413
    result = _run(FakeClient([error]), small_project.db_path, tmp_path)
    assert result.stopped_reason == "too_large" and result.llm_requests == 1
    assert "fewer leads" in result.answer and "org_123" not in result.answer


BACKUP = LLMSettings(base_url=SETTINGS.base_url, api_key=FAKE_KEY, model="backup-model")
OTHER = LLMSettings(base_url="https://generativelanguage.googleapis.com/v1beta/openai/", api_key="K2", model="gemini-x")


@pytest.mark.parametrize(("error", "reason"), [
    (FakeRateLimitError(retry_after="900"), "free limit reached"), (FakeRateLimitError(retry_after="30"), "free limit reached"),
    (ConnectionError("refused"), "no connection")])
def test_backup_takes_over_and_keeps_the_conversation(error: Exception, reason: str, small_project: SimpleNamespace,
                                                      tmp_path: Path) -> None:
    main = FakeClient([response(tool_calls=[tool_call("call_1", "run_sql", {"query": "SELECT 1 AS n"})]), error])
    backup, sleeps = FakeClient([response(content="from backup")]), []
    result = _run(main, small_project.db_path, tmp_path, sleeps, backups=[BACKUP], client_factory=lambda s: backup)
    assert result.answer == "from backup" and result.model == "backup-model" and sleeps == []
    sent = backup.completions.calls[0]
    assert sent["model"] == "backup-model" and sent["messages"][-1]["tool_call_id"] == "call_1"
    assert len(result.switches) == 1 and result.switches[0].endswith(reason) and "refused" not in result.switches[0]
    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    assert log["model"] == "backup-model" and log["switches"] == result.switches


def test_other_provider_gets_earlier_results_as_text(small_project: SimpleNamespace, tmp_path: Path) -> None:
    main = FakeClient([response(tool_calls=[tool_call("call_1", "run_sql", {"query": "SELECT 41+1 AS n"})]),
                       FakeRateLimitError(retry_after="900")])
    gemini = FakeClient([response(content="42")])
    result = _run(main, small_project.db_path, tmp_path, backups=[OTHER], client_factory=lambda s: gemini)
    messages = gemini.completions.calls[0]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "user"] and not any("tool_calls" in m for m in messages)
    assert "run_sql" in messages[2]["content"] and '"n": 42' in messages[2]["content"]
    assert result.provider == "gemini"


def test_gemini_tool_call_extras_are_sent_back(small_project: SimpleNamespace, tmp_path: Path) -> None:
    call = tool_call("c1", "run_sql", {"query": "SELECT 1"})
    call.model_extra = {"extra_content": {"signature": "abc"}}
    for settings, kept in ((OTHER, True), (SETTINGS, False)):
        client = FakeClient([response(tool_calls=[call]), response(content="ok")])
        run_agent("q", client=client, settings=settings, db_path=small_project.db_path, log_dir=None)
        assert ("extra_content" in client.completions.calls[1]["messages"][2]["tool_calls"][0]) is kept


def test_every_model_failing_gives_one_clear_error(small_project: SimpleNamespace, tmp_path: Path) -> None:
    limited = FakeRateLimitError(retry_after="900")
    result = _run(FakeClient([limited]), small_project.db_path, tmp_path, backups=[BACKUP, OTHER],
                  client_factory=lambda s: FakeClient([limited]))
    assert result.stopped_reason == "rate_limited" and len(result.switches) == 2 and result.llm_requests == 3


def test_load_backups_never_shares_a_key_between_providers(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    main = "LLM_BASE_URL=https://api.groq.com/openai/v1\nLLM_API_KEY=groq-key\nLLM_MODEL=a\n"
    env.write_text(main, encoding="utf-8")
    assert load_backups(env) == []
    other = "LLM_BACKUP1_MODEL=b\nLLM_BACKUP2_BASE_URL=https://other.test/v1\nLLM_BACKUP2_MODEL=c\nLLM_BACKUP2_API_KEY="
    env.write_text(main + other, encoding="utf-8")
    assert [(b.model, b.api_key) for b in load_backups(env)] == [("b", "groq-key")]
    env.write_text(main + other + "own-key", encoding="utf-8")
    assert [(b.model, b.api_key) for b in load_backups(env)] == [("b", "groq-key"), ("c", "own-key")]


def test_other_errors_stop_cleanly(small_project: SimpleNamespace, tmp_path: Path) -> None:
    result = _run(FakeClient([ConnectionError("refused")]), small_project.db_path, tmp_path)
    assert result.stopped_reason == "error" and "refused" in result.answer


def test_log_written_without_key(small_project: SimpleNamespace, tmp_path: Path) -> None:
    client = FakeClient([
        response(tool_calls=[tool_call("c", "run_sql", {"query": "SELECT 1 AS x"})]),
        response(content="answer"),
    ])
    result = _run(client, small_project.db_path, tmp_path)
    text = result.log_path.read_text(encoding="utf-8")
    log = json.loads(text)
    assert result.log_path.name.startswith("run_")
    assert log["provider"] == "groq" and log["model"] == "fake-model" and log["llm_requests"] == 2
    assert log["tokens"]["total"] == 240 and log["tool_calls"][0]["arguments"] == {"query": "SELECT 1 AS x"}
    assert FAKE_KEY not in text
    assert FAKE_KEY not in repr(SETTINGS)


def test_load_settings(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("LLM_BASE_URL=http://localhost:11434/v1\nLLM_API_KEY=ollama\nLLM_MODEL=llama3.1:8b\n")
    settings = load_settings(env)
    assert settings.provider == "ollama" and settings.model == "llama3.1:8b"
    env.write_text("LLM_BASE_URL=http://x\n")
    with pytest.raises(ConfigError):
        load_settings(env)
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "missing.env")


def test_system_prompt_forbids_own_arithmetic() -> None:
    """P10 fix: the model computed '4 days ago' from two dates, a number no tool returned."""
    from src.agent import SYSTEM_PROMPT
    assert "Do not calculate new numbers yourself" in SYSTEM_PROMPT
    assert "get it with run_sql" in SYSTEM_PROMPT


def test_provider_name() -> None:
    assert provider_name("https://api.groq.com/openai/v1") == "groq"
    assert provider_name("http://localhost:11434/v1") == "ollama"
    assert provider_name("https://example.org/v1") == "example.org"


def test_extract_recommendations_prefers_saved(small_project: SimpleNamespace, tmp_path: Path) -> None:
    from src.db import read_table
    leads = read_table(small_project.db_path, "leads")
    open_ids = leads.loc[leads["outcome"] == "not_bought", "lead_id"].head(2).tolist()
    import shutil
    db = tmp_path / "db.db"
    shutil.copy(small_project.db_path, db)
    client = FakeClient([
        response(tool_calls=[tool_call("s", "score_leads", {"lead_ids": open_ids})]),
        response(tool_calls=[tool_call("r", "save_recommendations", {"recommendations": [
            {"lead_id": open_ids[1], "rank": 2, "reason": "B"},
            {"lead_id": open_ids[0], "rank": 1, "reason": "A"},
        ]})]),
        response(content=f"1. {open_ids[0]} A\n2. {open_ids[1]} B"),
    ])
    result = run_agent("q", client=client, settings=SETTINGS, db_path=db, model_path=small_project.model_path,
                       sleep=lambda s: None, log_dir=None)
    rows = extract_recommendations(result)
    assert [r["lead_id"] for r in rows] == open_ids and rows[0]["reason"] == "A"
    assert all(r["buy_probability"] is not None for r in rows)


def test_extract_recommendations_from_text() -> None:
    from src.agent import AgentResult
    result = AgentResult(question="q", answer="1. L00002 - Asha - 0.41 - test drive\n2. L00001 - Ravi - old lead",
                         provider="groq", model="m")
    rows = extract_recommendations(result)
    assert [r["lead_id"] for r in rows] == ["L00002", "L00001"] and "test drive" in rows[0]["reason"]
