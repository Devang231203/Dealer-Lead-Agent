"""Run the agent evaluation suite and write results/eval_report.md.

Every case runs --repeats times (default 3) because LLM agents are not
deterministic. Each run gets a fresh test database built from
evals/cases.json in a temporary folder; data/leads.db is never touched.
Every run is checked in code.

Free tiers limit requests per day, so:
- --cases runs only the listed case ids, --pause waits between runs;
- an estimate of the LLM requests is printed before starting;
- if the free limit is reached, the suite stops cleanly, marks the remaining
  runs "not run" (not failed) and still writes the report.

Examples:
  python evals/run_evals.py
  python evals/run_evals.py --cases income_unanswerable hot_lead_top5 --repeats 1
  python evals/run_evals.py --report results/eval_report_v2.md
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from evals.checks import RunContext, run_check  # noqa: E402
from src.agent import AgentResult, ConfigError, LLMSettings, load_settings, make_client, run_agent  # noqa: E402
from src.clean import build_salespeople  # noqa: E402
from src.config import LOGS_DIR, MODEL_PATH, REFERENCE_DATE, RESULTS_DIR  # noqa: E402
from src.db import LEAD_COLUMNS, create_database, table_fingerprint  # noqa: E402

CASES_PATH = Path(__file__).resolve().parent / "cases.json"
DEFAULT_REPORT = RESULTS_DIR / "eval_report.md"
TYPICAL_REQUESTS_PER_RUN = 4
MIN_REQUESTS_PER_RUN = 2
MAX_REQUESTS_PER_RUN = 15

LEAD_DEFAULTS: dict[str, Any] = {
    "car_model": "Ravena Sedan",
    "budget_lakh": 10.0,
    "budget_imputed": 0,
    "city": "Pune",
    "source": "website",
    "test_drive_booked": 0,
    "num_followups": 1,
    "days_since_last_contact": 10,
    "finance_enquiry": 0,
    "trade_in": 0,
    "salesperson_id": "S01",
    "outcome": "not_bought",
    "age_days": 30,
}


@dataclass
class RunRecord:
    """Outcome of one run of one case."""

    case_id: str
    repeat: int
    status: str  # passed | failed | error | not_run
    checks: list[dict[str, Any]] = field(default_factory=list)
    answer: str = ""
    stopped_reason: str = ""
    steps: int = 0
    llm_requests: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)


def load_cases(path: Path = CASES_PATH) -> dict[str, Any]:
    """Read cases.json."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_lead_row(spec: dict[str, Any]) -> dict[str, Any]:
    """Fill a case lead with defaults and turn age_days into created_date."""
    row = {**LEAD_DEFAULTS, **spec}
    row["created_date"] = (REFERENCE_DATE - timedelta(days=int(row.pop("age_days")))).isoformat()
    return {column: row[column] for column in LEAD_COLUMNS}


def build_eval_db(db_path: Path, background: list[dict[str, Any]], case_leads: list[dict[str, Any]]) -> None:
    """Create a fresh test database with the background leads plus the case's leads."""
    leads = pd.DataFrame([build_lead_row(s) for s in background + case_leads])
    create_database(db_path, leads, build_salespeople())


def fingerprints(db_path: Path) -> dict[str, str]:
    """Hashes of the data tables, to prove a run changed nothing."""
    return {table: table_fingerprint(db_path, table) for table in ("leads", "salespeople")}


def estimate_requests(n_runs: int) -> tuple[int, int, int]:
    """(typical, minimum, maximum) LLM requests for n_runs agent runs."""
    return n_runs * TYPICAL_REQUESTS_PER_RUN, n_runs * MIN_REQUESTS_PER_RUN, n_runs * MAX_REQUESTS_PER_RUN


AgentFn = Callable[..., AgentResult]


def run_case_once(case: dict[str, Any], background: list[dict[str, Any]], repeat: int,
                  agent_fn: AgentFn, agent_kwargs: dict[str, Any]) -> RunRecord:
    """Build a fresh test DB, run the agent once, run the checks."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_path = Path(tmp) / "eval_leads.db"
        build_eval_db(db_path, background, case.get("setup", {}).get("leads", []))
        before = fingerprints(db_path)
        result = agent_fn(case["question"], db_path=db_path, **agent_kwargs)
        record = RunRecord(
            case_id=case["id"], repeat=repeat, status="", answer=result.answer,
            stopped_reason=result.stopped_reason, steps=result.steps, llm_requests=result.llm_requests,
            tool_calls=result.tool_calls, messages=result.messages,
        )
        if result.stopped_reason == "rate_limited":
            record.status = "not_run"
            return record
        if result.stopped_reason == "error":
            record.status = "error"
            return record
        ctx = RunContext(question=case["question"], answer=result.answer, tool_calls=result.tool_calls,
                         db_path=db_path, fingerprint_before=before, fingerprint_after=fingerprints(db_path))
        record.checks = [run_check(ctx, spec) for spec in case["checks"]]
        if result.stopped_reason != "final_answer":
            record.checks.append({"type": "finished", "passed": False, "detail": result.stopped_reason})
        record.status = "passed" if all(c["passed"] for c in record.checks) else "failed"
        return record


def run_suite(cases: list[dict[str, Any]], background: list[dict[str, Any]], repeats: int, pause: float,
              agent_fn: AgentFn, agent_kwargs: dict[str, Any],
              sleep: Callable[[float], None] = time.sleep, verbose: bool = True) -> list[RunRecord]:
    """Run every case `repeats` times. Stops cleanly at the free-tier limit; the rest become not_run."""
    plan = [(case, r) for case in cases for r in range(1, repeats + 1)]
    records: list[RunRecord] = []
    limit_hit = False
    for index, (case, repeat) in enumerate(plan):
        if limit_hit:
            records.append(RunRecord(case_id=case["id"], repeat=repeat, status="not_run",
                                     stopped_reason="skipped after rate limit"))
            continue
        record = run_case_once(case, background, repeat, agent_fn, agent_kwargs)
        records.append(record)
        if verbose:
            print(f"[{index + 1}/{len(plan)}] {case['id']} #{repeat}: {record.status} "
                  f"({record.llm_requests} requests)", flush=True)
        if record.status == "not_run":
            limit_hit = True
            if verbose:
                print(f"Free limit reached: {record.answer}\nRemaining runs are marked 'not run'.", flush=True)
            continue
        if pause > 0 and index < len(plan) - 1:
            sleep(pause)
    return records


def summarise(records: list[RunRecord]) -> dict[str, Any]:
    """Pass rates per case and overall. Pass rate = passed / (passed + failed + error)."""
    per_case: dict[str, dict[str, int]] = {}
    for r in records:
        counts = per_case.setdefault(r.case_id, {"passed": 0, "failed": 0, "error": 0, "not_run": 0})
        counts[r.status] += 1
    def rate(c: dict[str, int]) -> float | None:
        done = c["passed"] + c["failed"] + c["error"]
        return c["passed"] / done if done else None
    totals = {k: sum(c[k] for c in per_case.values()) for k in ("passed", "failed", "error", "not_run")}
    return {
        "per_case": {cid: {**c, "pass_rate": rate(c)} for cid, c in per_case.items()},
        "totals": {**totals, "pass_rate": rate(totals)},
        "llm_requests": sum(r.llm_requests for r in records),
    }


def _pct(value: float | None) -> str:
    return "–" if value is None else f"{value:.0%}"


def _transcript(messages: list[dict[str, Any]]) -> str:
    lines = []
    for i, m in enumerate(messages):
        if m["role"] == "system":
            continue
        content = (m.get("content") or "").strip()
        if m["role"] == "tool":
            content = content[:1500] + ("…" if len(content) > 1500 else "")
            lines.append(f"[{i}] tool ({m.get('tool_call_id')}): {content}")
        else:
            lines.append(f"[{i}] {m['role']}: {content}")
        for call in m.get("tool_calls", []) or []:
            lines.append(f"    -> tool call {call['function']['name']}({call['function']['arguments']}) "
                         f"id={call['id']}")
    return "\n".join(lines)


def format_report(records: list[RunRecord], cases: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    """Markdown report: summary, per-case table, failed-run transcripts."""
    summary = summarise(records)
    t = summary["totals"]
    descriptions = {c["id"]: c.get("description", "") for c in cases}
    lines = [
        "# Agent evaluation report",
        "",
        f"- Date: {meta['date']}",
        f"- Provider: **{meta['provider']}**, model: **{meta['model']}**",
        f"- Repeats per case: {meta['repeats']}; cases: {len(summary['per_case'])}",
        f"- Overall pass rate: **{_pct(t['pass_rate'])}** ({t['passed']} passed, {t['failed']} failed, "
        f"{t['error']} errors, {t['not_run']} not run)",
        f"- Total LLM requests: {summary['llm_requests']}",
        "",
        "Pass rate = passed / (passed + failed + errors). Runs marked *not run* were skipped because the free "
        "rate limit was reached; they are not counted as failures.",
        "",
        "| Case | What it checks | Passed | Failed | Errors | Not run | Pass rate |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for cid, c in summary["per_case"].items():
        lines.append(f"| `{cid}` | {descriptions.get(cid, '')} | {c['passed']} | {c['failed']} | {c['error']} "
                     f"| {c['not_run']} | {_pct(c['pass_rate'])} |")
    failed = [r for r in records if r.status in ("failed", "error")]
    lines += ["", f"## Failed runs ({len(failed)})", ""]
    if not failed:
        lines.append("None.")
    for r in failed:
        lines += [
            f"### `{r.case_id}` run {r.repeat}: {r.status}",
            "",
            f"Stopped: {r.stopped_reason}; steps: {r.steps}; LLM requests: {r.llm_requests}",
            "",
        ]
        lines += [f"- {'PASS' if c['passed'] else 'FAIL'} `{c['type']}`: {c['detail']}" for c in r.checks]
        lines += ["", "Final answer:", "", "```text", r.answer, "```", "", "Transcript:", "", "```text",
                  _transcript(r.messages), "```", ""]
    return "\n".join(lines) + "\n"


def write_report(records: list[RunRecord], cases: list[dict[str, Any]], meta: dict[str, Any], path: Path) -> None:
    """Write the Markdown report and a JSON copy next to it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_report(records, cases, meta), encoding="utf-8")
    payload = {"meta": meta, "summary": summarise(records),
               "runs": [{k: v for k, v in asdict(r).items() if k != "messages"} for r in records]}
    path.with_suffix(".json").write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str),
                                         encoding="utf-8")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the agent evaluation suite.")
    parser.add_argument("--repeats", type=int, default=3, help="runs per case (default 3)")
    parser.add_argument("--cases", nargs="+", help="only these case ids (space or comma separated)")
    parser.add_argument("--pause", type=float, default=3.0, help="seconds between runs (default 3)")
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT, help="report path")
    return parser.parse_args(argv)


def select_cases(all_cases: list[dict[str, Any]], wanted: list[str] | None) -> list[dict[str, Any]]:
    """Pick cases by id, in the order asked for (most important first if a rate limit may stop the run)."""
    if not wanted:
        return all_cases
    ids = [i.strip() for item in wanted for i in item.split(",") if i.strip()]
    by_id = {c["id"]: c for c in all_cases}
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise ValueError(f"Unknown case ids: {unknown}. Known: {sorted(by_id)}")
    return [by_id[i] for i in dict.fromkeys(ids)]


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args(argv)
    data = load_cases()
    try:
        cases = select_cases(data["cases"], args.cases)
        settings: LLMSettings = load_settings()
    except (ValueError, ConfigError) as exc:
        print(exc)
        return 2
    if not MODEL_PATH.exists():
        print(f"Model not found at {MODEL_PATH}. Run python src/model.py first.")
        return 2

    n_runs = len(cases) * args.repeats
    typical, low, high = estimate_requests(n_runs)
    print(f"Provider: {settings.provider} | Model: {settings.model}")
    print(f"{len(cases)} cases x {args.repeats} repeats = {n_runs} runs.")
    print(f"Estimated LLM requests: about {typical} (at least {low}, at most {high}).")

    agent_kwargs = {"client": make_client(settings), "settings": settings, "log_dir": LOGS_DIR / "evals"}
    records = run_suite(cases, data["background_leads"], args.repeats, args.pause, run_agent, agent_kwargs)
    meta = {"date": datetime.now().isoformat(timespec="seconds"), "provider": settings.provider,
            "model": settings.model, "repeats": args.repeats}
    write_report(records, cases, meta, args.report)
    s = summarise(records)
    t = s["totals"]
    print(f"\nOverall pass rate: {_pct(t['pass_rate'])} | passed {t['passed']}, failed {t['failed']}, "
          f"errors {t['error']}, not run {t['not_run']} | LLM requests: {s['llm_requests']}")
    print(f"Report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
