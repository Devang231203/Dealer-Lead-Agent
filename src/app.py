"""Streamlit app for the dealer lead agent.

Run: streamlit run src/app.py

Layout, top to bottom: header, question box with one-click questions, the agent's results
(call list, answer, how it worked), then the pipeline overview (headline numbers and two
charts). Every number shown comes from the database or the agent run
itself; nothing is typed in by hand. Colours for light and dark are in .streamlit/config.toml.
"""

from __future__ import annotations

import html
import sys
from pathlib import Path
from time import perf_counter
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import altair as alt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from src.agent import (  # noqa: E402
    DEFAULT_QUESTION,
    AgentResult,
    ConfigError,
    LLMSettings,
    extract_recommendations,
    load_backups,
    load_settings,
    run_agent,
)
from src.app_data import (  # noqa: E402
    call_list_html,
    call_list_table,
    conversion_by_source,
    open_leads_by_salesperson,
    pipeline_overview,
)
from src.config import DB_PATH, REFERENCE_DATE  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

PREVIEW_CHARS = 600
CHART_HEIGHT = 300  # both overview charts share it, so their panels line up and every label fits
ACCENT_LIGHT = "#257de0"  # one series per chart, so one hue (light and dark steps of the same blue)
ACCENT_DARK = "#338ced"

QUICK_QUESTIONS: dict[str, str] = {
    "Today's 20 calls": DEFAULT_QUESTION,
    "Test drives gone quiet": "Which 10 open leads booked a test drive but have not been contacted for over a week?",
    "Best lead source": "Which lead source converts best, and what is its conversion rate?",
    "Most open leads": "Which salesperson has the most open leads?",
    "Cheapest ad campaign": "Which ad campaign has the lowest cost per sale?",
}

HERO_STEPS: list[tuple[str, str]] = [
    ("Ask", "Type a question about your leads in plain English."),
    ("Score", "Each open lead gets a chance of buying, learned from past leads."),
    ("Call", "Get a ranked call list, with a reason for every lead."),
]

# light-dark() follows the theme Streamlit applies to the page, so one rule serves both palettes.
CSS = """
<style>
.stApp { --panel: light-dark(#ffffff, #16202f); --line: light-dark(#d9e1ec, #27344a);
         --muted: light-dark(#52607a, #9dabc2); --accent: light-dark(#257de0, #338ced);
         --track: light-dark(#e3e9f2, #27344a); --head: light-dark(#eef2f8, #1b2739);
         --tint: light-dark(#e8f0fb, #1b2e4a);
         --tint-text: light-dark(#1a5cae, #9cc6fa); }
.stMainBlockContainer { padding-top: 2rem; padding-bottom: 3rem; max-width: 1340px; }

.hero { background: linear-gradient(115deg, #0d2140 0%, #14366a 60%, #1c56a6 100%); border-radius: 16px;
        padding: 1.8rem 1.9rem; margin-bottom: 1rem; color: #ffffff; }
.hero h1 { color: #ffffff; font-size: 2.2rem; font-weight: 750; letter-spacing: -.02em; margin: 0; padding: 0; }
.hero p { color: #d5e1f4; font-size: 1.1rem; line-height: 1.5; margin: .3rem 0 1.3rem; max-width: 46rem; }
.hero-steps { display: grid; grid-template-columns: repeat(3, 1fr); gap: .9rem; }
.hero-step { display: flex; gap: .8rem; align-items: flex-start; background: rgba(255, 255, 255, .09);
             border: 1px solid rgba(255, 255, 255, .16); border-radius: 12px; padding: .9rem 1rem; }
.hero-num { flex: none; width: 1.9rem; height: 1.9rem; border-radius: 50%; background: #ffffff; color: #14366a;
            font-weight: 700; display: flex; align-items: center; justify-content: center; }
.hero-step b { display: block; color: #ffffff; font-size: 1.02rem; font-weight: 650; line-height: 1.35; }
.hero-step span { color: #d5e1f4; font-size: .92rem; line-height: 1.4; }

.section-title { font-size: 1.2rem; font-weight: 650; margin: 1.1rem 0 .1rem; }
.section-note { color: var(--muted); font-size: .92rem; margin: 0 0 .5rem; }

.st-key-ask_panel, .st-key-chart_source, .st-key-chart_people, div[data-testid="stMetric"] {
  background: var(--panel); border-color: var(--line); }
.st-key-ask_panel { padding: 1.15rem 1.25rem; }
.st-key-ask_panel input { font-size: 1.05rem; }
.st-key-chips button { border-radius: 999px; min-height: 2rem; padding: .15rem .85rem;
                       background: var(--tint); border-color: transparent; color: var(--tint-text); }
.st-key-chips button:hover { border-color: var(--accent); color: var(--tint-text); }
.st-key-answer { max-width: 50rem; }

.call-table { overflow-x: auto; background: var(--panel); border: 1px solid var(--line); border-radius: 12px; }
.call-table table { width: 100%; margin: 0; border-collapse: collapse; font-size: .9rem; }
.call-table th, .call-table td { border: 0; border-bottom: 1px solid var(--line); padding: .65rem .7rem;
                                 text-align: left; vertical-align: middle; white-space: nowrap; }
.call-table th { background: var(--head); color: var(--muted); font-size: .84rem; font-weight: 600; }
.call-table tr:last-child td { border-bottom: 0; }
.call-table td:nth-child(3) { font-weight: 650; }
.call-table td.reason { white-space: normal; min-width: 15rem; line-height: 1.4; overflow-wrap: anywhere; }
.score { display: flex; align-items: center; gap: .55rem; font-weight: 650; font-variant-numeric: tabular-nums; }
.score-bar { width: 3.2rem; height: 6px; border-radius: 3px; background: var(--track); overflow: hidden; }
.score-bar > div { height: 100%; border-radius: 3px; background: var(--accent); }
.footnote { color: var(--muted); font-size: .85rem; margin-top: .4rem; overflow-wrap: anywhere; }

@media (max-width: 700px) {
  .hero { padding: 1.2rem; }
  .hero h1 { font-size: 1.6rem; }
  .hero-steps { grid-template-columns: 1fr; gap: .6rem; }
}
</style>
"""


def accent_color() -> str:
    """The chart hue for the viewer's current theme (light or dark step of the same blue)."""
    theme = getattr(getattr(st, "context", None), "theme", None)
    return ACCENT_DARK if getattr(theme, "type", None) == "dark" else ACCENT_LIGHT


def db_version() -> float:
    """Database file time, so cached overview numbers refresh after the pipeline is rerun."""
    return DB_PATH.stat().st_mtime if DB_PATH.exists() else 0.0


@st.cache_data(show_spinner=False)
def cached_overview(db_path: str, _version: float) -> tuple[dict[str, Any], pd.DataFrame, pd.DataFrame]:
    """Pipeline numbers and chart data for one database, cached until the file changes."""
    path = Path(db_path)
    return pipeline_overview(path), conversion_by_source(path), open_leads_by_salesperson(path)


def render_header() -> None:
    """Title band: what the app does, in three steps."""
    steps = "".join(
        f'<div class="hero-step"><div class="hero-num">{number}</div><div><b>{title}</b><span>{text}</span></div></div>'
        for number, (title, text) in enumerate(HERO_STEPS, start=1)
    )
    st.markdown(
        '<div class="hero"><h1>Dealer Lead Agent</h1>'
        "<p>Know which customers to call today, and why.</p>"
        f'<div class="hero-steps">{steps}</div></div>',
        unsafe_allow_html=True,
    )


def section(title: str, note: str = "") -> None:
    """Section heading with an optional one-line note. Text must already be HTML-safe."""
    st.markdown(f'<div class="section-title">{title}</div>'
                + (f'<div class="section-note">{note}</div>' if note else ""), unsafe_allow_html=True)


def set_question(question: str) -> None:
    """Callback for the one-click questions: show the question in a brand-new box.

    The box lives in a form, and the browser keeps unsent edits of a form. Changing the text of the same box
    would show the new question but still submit the old edit, so each click gets a box with a new key.
    """
    st.session_state["question_preset"] = question
    st.session_state["question_box"] = st.session_state.get("question_box", 0) + 1


def render_ask(enabled: bool) -> str | None:
    """Question box and one-click questions. Returns the question when the user submits it."""
    with st.container(border=True, key="ask_panel"):
        with st.form("ask", border=False):
            box, action = st.columns([4, 1], vertical_alignment="bottom")
            question = box.text_input("Ask about your leads", key=f"question_{st.session_state.get('question_box', 0)}",
                                      value=st.session_state.get("question_preset", DEFAULT_QUESTION),
                                      placeholder="For example: Which 20 leads should we call today and why?")
            submitted = action.form_submit_button("Ask the agent", type="primary", width="stretch", disabled=not enabled)
        with st.container(horizontal=True, gap="small", key="chips"):
            for i, (label, text) in enumerate(QUICK_QUESTIONS.items()):
                st.button(label, key=f"quick_{i}", on_click=set_question, args=(text,), disabled=not enabled)
    if submitted and not question.strip():
        st.warning("Type a question first.")
    return question.strip() if submitted and question.strip() else None


def bar_chart(data: pd.DataFrame, category: str, value: str, value_title: str, value_format: str) -> alt.Chart:
    """Thin horizontal bars, sorted, one hue, hover tooltips, recessive axes."""
    return (
        alt.Chart(data)
        .mark_bar(color=accent_color(), cornerRadiusEnd=4, size=16)
        .encode(
            y=alt.Y(f"{category}:N", sort="-x", title=None,
                    axis=alt.Axis(labelLimit=180, labelOverlap=False, ticks=False, domain=False)),
            x=alt.X(f"{value}:Q", title=value_title, axis=alt.Axis(grid=True, gridOpacity=0.35, domain=False,
                                                                  ticks=False, tickCount=5)),
            tooltip=[alt.Tooltip(f"{category}:N"), alt.Tooltip(f"{value}:Q", format=value_format)]
                    + [alt.Tooltip(f"{c}:Q") for c in data.columns if c not in (category, value)],
        )
        .properties(height=CHART_HEIGHT)
        .configure(background="transparent")  # show the panel behind it
    )


def render_overview() -> None:
    """Headline pipeline numbers and two charts, straight from the database."""
    if not DB_PATH.exists():
        st.warning("No database yet. Run `python data/generate_leads.py` and `python src/clean.py` first.")
        return
    overview, by_source, by_person = cached_overview(str(DB_PATH), db_version())
    section("Pipeline overview", f"All {overview['total_leads']:,} enquiries in the database, as of {REFERENCE_DATE:%d %b %Y}.")
    tiles = st.columns(4)
    tiles[0].metric("Open enquiries", f"{overview['open_leads']:,}", border=True,
                    help="Leads that have not bought yet (includes duplicate enquiries from the same person).")
    tiles[1].metric("Conversion rate", f"{overview['conversion_rate']:.1%}", border=True,
                    help=f"{overview['bought']:,} of {overview['total_leads']:,} leads bought.")
    tiles[2].metric("Open with test drive", f"{overview['open_test_drive']:,}", border=True,
                    help="Open leads that booked a test drive.")
    tiles[3].metric("Quiet for over a week", f"{overview['open_stale']:,}", border=True,
                    help="Open leads whose last contact was more than 7 days ago.")

    left, right = st.columns(2)
    with left.container(border=True, key="chart_source"):
        st.markdown("**Conversion rate by lead source**")
        st.altair_chart(bar_chart(by_source, "Source", "Conversion %", "Bought (%)", ".1f"), width="stretch",
                        height=CHART_HEIGHT)
    with right.container(border=True, key="chart_people"):
        st.markdown("**Open leads by salesperson**")
        st.altair_chart(bar_chart(by_person, "Salesperson", "Open leads", "Open leads", ",d"), width="stretch",
                        height=CHART_HEIGHT)


def run_question(question: str, settings: LLMSettings) -> None:
    """Run the agent behind a status box and keep the result for later reruns (tabs, download)."""
    slot = st.empty()
    with slot.status("Scoring leads and checking the database..."):
        start = perf_counter()
        result = run_agent(question, settings=settings, backups=load_backups())
        seconds = perf_counter() - start
    slot.empty()
    st.session_state["run"] = {"question": question, "result": result, "seconds": seconds}


def render_stop_reason(result: AgentResult) -> None:
    """Friendly message when the run did not end with a final answer."""
    if result.stopped_reason == "rate_limited":
        st.warning("Every free model set up in `.env` has reached its limit. Wait a minute (or until the daily "
                   "limits reset) and try again, or add another backup model.", icon=":material/hourglass:")
        st.caption(result.answer)
    elif result.stopped_reason == "error":
        st.error("The LLM request failed. Check that the provider is reachable and the `.env` values are right.",
                 icon=":material/error:")
        st.code(result.answer, language=None)
    elif result.stopped_reason in ("max_steps", "too_large"):
        st.warning(result.answer, icon=":material/warning:")


def render_call_list(table: pd.DataFrame) -> None:
    """Ranked call list as a table, plus a CSV download."""
    st.markdown(call_list_html(table), unsafe_allow_html=True)
    st.download_button("Download call list (CSV)", table.to_csv(index=False).encode("utf-8"),
                       file_name=f"call_list_{REFERENCE_DATE.isoformat()}.csv", mime="text/csv",
                       icon=":material/download:")


def render_trace(result: AgentResult, seconds: float) -> None:
    """Run statistics, then every tool call with its arguments and the start of its result."""
    st.markdown(f"Time **{seconds:.0f} s** · Steps **{result.steps}** · Tool calls **{len(result.tool_calls)}** · "
                f"LLM requests **{result.llm_requests}** · Rate-limit waits **{result.rate_limit_waits}** · Tokens **{result.tokens['total']:,}**")
    st.markdown(f"Answered by **{result.model}** on {result.provider}")
    for switch in result.switches:
        st.caption(f"Switched model: {switch}")
    if not result.tool_calls:
        st.info("The agent answered without calling any tool.")
    for i, call in enumerate(result.tool_calls, start=1):
        with st.expander(f"{i}. `{call['name']}`  ·  step {call['step']}"):
            st.markdown("**Arguments**")
            st.json(call["arguments"] if isinstance(call["arguments"], (dict, list))
                    else {"raw_arguments": call["arguments"]})
            st.markdown("**Result** (first characters)")
            preview = call["result"][:PREVIEW_CHARS] + ("…" if len(call["result"]) > PREVIEW_CHARS else "")
            st.code(preview, language="json")


def render_results(run: dict[str, Any]) -> None:
    """The question, then the result tabs: call list (if any), answer, and how the agent worked."""
    result: AgentResult = run["result"]
    recommendations = extract_recommendations(result)
    table = call_list_table(recommendations, DB_PATH) if DB_PATH.exists() else pd.DataFrame()

    count = f"{len(table)} lead{'s' if len(table) != 1 else ''}, best chance first" if not table.empty else ""
    section(html.escape(run["question"]), count)
    render_stop_reason(result)

    names = (["Call list"] if not table.empty else []) + ["Agent answer", "How the agent worked"]
    tabs = dict(zip(names, st.tabs(names)))
    if not table.empty:
        with tabs["Call list"]:
            render_call_list(table)
    with tabs["Agent answer"], st.container(key="answer"):
        if result.stopped_reason == "final_answer":
            st.markdown(result.answer)
        else:
            st.info("No final answer for this run. See the message above.")
    with tabs["How the agent worked"]:
        render_trace(result, run["seconds"])
        if result.log_path:
            log_path = Path(result.log_path)
            shown = log_path.relative_to(ROOT) if log_path.is_relative_to(ROOT) else log_path
            st.markdown(f'<div class="footnote">Full log: {html.escape(shown.as_posix())}</div>', unsafe_allow_html=True)


def main() -> None:
    """Render the page."""
    st.set_page_config(page_title="Dealer Lead Agent", page_icon=":material/directions_car:", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)

    settings: LLMSettings | None
    try:
        settings = load_settings()
        setup_error = None
    except ConfigError as exc:
        settings, setup_error = None, str(exc)

    render_header()
    if setup_error:
        st.error(f"Setup needed: {setup_error}", icon=":material/settings:")

    question = render_ask(enabled=settings is not None)
    if question and settings is not None:
        run_question(question, settings)
    if "run" in st.session_state:
        render_results(st.session_state["run"])

    render_overview()


main()
