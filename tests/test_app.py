"""Tests for the Streamlit app with AppTest. The agent is never run: no LLM, no network.

The app is pointed at the small test database, never at data/leads.db.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

import src.config
from src.agent import DEFAULT_QUESTION, AgentResult
from src.db import read_table

APP = Path(__file__).resolve().parents[1] / "src" / "app.py"


@pytest.fixture()
def app(small_project: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> AppTest:
    """The app, reading the small test database."""
    monkeypatch.setattr(src.config, "DB_PATH", small_project.db_path)
    return AppTest.from_file(str(APP), default_timeout=60)


def _all_markdown(at: AppTest) -> str:
    return "\n".join(m.value for m in at.markdown)


def test_app_renders_header_and_overview(app: AppTest, small_project: SimpleNamespace) -> None:
    at = app.run()
    assert not at.exception
    text = _all_markdown(at)
    assert "Dealer Lead Agent" in text and text.count('class="hero-step"') == 3
    assert [m.label for m in at.metric] == ["Open enquiries", "Conversion rate", "Open with test drive",
                                            "Quiet for over a week"]
    open_leads = int((read_table(small_project.db_path, "leads")["outcome"] == "not_bought").sum())
    assert at.metric[0].value == f"{open_leads:,}"
    # With a .env the question box is shown; without one a friendly setup error is shown instead.
    assert at.text_input[0].disabled is False or at.error


def test_quick_question_fills_the_box(app: AppTest) -> None:
    at = app.run()
    if at.button(key="quick_1").disabled:
        pytest.skip("no .env: quick questions are disabled")
    first_key = at.text_input[0].key
    assert at.text_input[0].value == DEFAULT_QUESTION
    at.button(key="quick_1").click().run()
    assert at.text_input[0].value.startswith("Which 10 open leads")
    # A new box each time: reusing it made the browser submit the old, unsent text instead of the one shown.
    assert at.text_input[0].key != first_key


def test_results_render_from_a_finished_run(app: AppTest, small_project: SimpleNamespace) -> None:
    lead_ids = read_table(small_project.db_path, "leads")["lead_id"].head(2).tolist()
    result = AgentResult(
        question="Which leads?", answer=f"1. {lead_ids[0]} - hot\n2. {lead_ids[1]} - warm",
        provider="groq", model="fake", steps=2, llm_requests=2,
        tokens={"prompt": 100, "completion": 20, "total": 120},
        tool_calls=[{"step": 1, "name": "run_sql", "arguments": {"query": "SELECT 1"}, "result": '{"rows": []}'}],
    )
    app.session_state["run"] = {"question": "Which leads?", "result": result, "seconds": 3.2}
    at = app.run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Call list", "Agent answer", "How the agent worked"]
    text = _all_markdown(at)
    assert "2 leads, best chance first" in text and "Tokens **120**" in text
    assert "Steps **2**" in text and "Tool calls **1**" in text and "LLM requests **2**" in text
    assert 'class="call-table"' in text and text.index(lead_ids[0]) < text.index(lead_ids[1])
    assert '<td class="reason">hot</td>' in text and '<td class="reason">warm</td>' in text


def test_answer_without_leads_has_no_call_list(app: AppTest) -> None:
    result = AgentResult(question="q", answer="Referral converts best.", provider="groq", model="fake")
    app.session_state["run"] = {"question": "<b>q</b>", "result": result, "seconds": 1.0}
    at = app.run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Agent answer", "How the agent worked"]
    assert "&lt;b&gt;q&lt;/b&gt;" in _all_markdown(at)
