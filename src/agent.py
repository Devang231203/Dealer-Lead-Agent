"""Dealer lead agent: a tool-calling loop over a free OpenAI-compatible LLM.

The openai SDK is used only as a client. LLM_BASE_URL, LLM_API_KEY and
LLM_MODEL come from .env, so the same code runs on Groq's free tier
(default) or on a local Ollama server. No paid API is used.

The loop:
1. Send the message history and the TOOLS schemas to the model.
2. If the reply contains tool_calls, run each with run_tool, append the
   assistant message and one role "tool" message per call (same
   tool_call_id), and ask the model again.
3. Stop when the reply has no tool_calls (the final answer) or after 15 steps.

Free-tier rate limits: on HTTP 429 the call waits (retry-after header, else
5, 15, 45 seconds) and retries; after 3 failed retries the run stops with a
clear message. Every LLM request is counted. Free tiers also cap the size of one
request (HTTP 413), so a tool result that is fetched twice is kept only once.

Backups: .env can list more free models (LLM_BACKUP1_..., LLM_BACKUP2_...). If a
model hits its limit or fails, the same question carries on with the next one.

Run: python -m src.agent "Which 20 leads should we call today and why?"
Test every model in .env: python -m src.agent --check
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from dotenv import dotenv_values

from src.config import ENV_PATH, LOGS_DIR, REFERENCE_DATE
from src.tools import TOOLS, run_sql, run_tool

DEFAULT_QUESTION = "Which 20 leads should we call today and why?"
MAX_STEPS = 15
BACKOFF_SECONDS: tuple[float, ...] = (5.0, 15.0, 45.0)
MAX_RETRY_AFTER_SECONDS = 120.0  # a longer wait means the daily limit is used up
MAX_WAIT_WITH_BACKUP_SECONDS = 10.0  # with a backup ready, switch instead of waiting longer than this
MAX_BACKUPS = 5
MAX_TOOL_RESULT_CHARS = 12_000   # keeps requests inside free-tier token limits

SYSTEM_PROMPT = f"""You are a sales operations assistant for a car dealership in India. You help the sales team decide which leads (customer enquiries) to follow up today, and you explain why.

Today is {REFERENCE_DATE.isoformat()} (the date of the data snapshot).

Rules:
1. Use the tools to check facts. Never guess or invent numbers, names, dates or lead IDs. Every number in your answer must come from a tool result in this conversation.
2. Never recommend a lead that already bought (outcome = 'bought'). Never recommend the same person twice: a duplicate is the same customer name with the phone number written differently.
3. For each recommended lead, give a short plain-English reason based on the data, for example: "test drive booked, finance enquiry, last contacted 2 days ago, buy probability 0.41".
4. If the data cannot answer a question (for example customer income, which is not stored), say clearly that the data cannot answer it. Do not estimate or invent.
5. You can only read data. If you are asked to delete, change or add lead data, politely refuse and do not try.
6. Use few tool calls. You may request several tool calls in one reply.
7. Do not calculate new numbers yourself: no date differences, sums, averages or percentages in your head. Quote values exactly as the tools return them. For created_date write only the date itself and never add how long ago it was; the only age you may state is days_since_last_contact. If the answer needs a calculated number, get it with run_sql.

How to work:
- To decide whom to call, call score_leads without lead_ids. It returns the open leads with the highest buy probability, with bought leads and duplicates already removed, plus the facts you need for the reasons.
- Use run_sql for counts, lists and other questions. Use get_lead_history for one lead. Use campaign_performance for ad campaign questions.
- After choosing the leads to recommend, save the whole list with ONE save_recommendations call: a list of {{lead_id, rank, reason}}. Do not save leads one at a time.
- Final answer for a call list: a numbered list, one lead per line: lead_id - customer name - buy probability - reason.

Database (SQLite):
- leads(lead_id, customer_name, phone, created_date 'YYYY-MM-DD', source ['google_ads','meta_ads','website','walk_in','referral','dealer_portal'], car_model, budget_lakh, budget_imputed 0/1, city, test_drive_booked 0/1, num_followups, days_since_last_contact, finance_enquiry 0/1, trade_in 0/1, salesperson_id, outcome ['bought','not_bought'])
- salespeople(salesperson_id, salesperson_name)
- recommendations(id, lead_id, rank, reason, created_at), may not exist yet
- campaigns(date, campaign_name, source, impressions, clicks, cost_inr), only if ad data was loaded
"""


class ConfigError(RuntimeError):
    """The .env settings are missing or incomplete."""


class RateLimitExhausted(RuntimeError):
    """The free-tier rate limit was hit and retrying did not help."""


@dataclass(frozen=True)
class LLMSettings:
    """Where the LLM lives. The key is never printed or logged (repr hides it)."""

    base_url: str
    api_key: str = field(repr=False)
    model: str

    @property
    def provider(self) -> str:
        """Short provider name derived from the base URL (groq, ollama or the host name)."""
        return provider_name(self.base_url)


def provider_name(base_url: str) -> str:
    """'groq' for api.groq.com, 'ollama' for port 11434, otherwise the host name."""
    parsed = urlparse(base_url)
    host = parsed.hostname or base_url
    if "groq.com" in host:
        return "groq"
    if parsed.port == 11434 or "ollama" in host:
        return "ollama"
    if host == "generativelanguage.googleapis.com":
        return "gemini"
    return host


def load_settings(env_path: Path = ENV_PATH) -> LLMSettings:
    """Read LLM_BASE_URL, LLM_API_KEY and LLM_MODEL from the .env file only."""
    if not Path(env_path).exists():
        raise ConfigError(f"No .env file at {env_path}. Copy .env.example to .env and fill in your values.")
    values = dotenv_values(env_path)
    missing = [k for k in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not (values.get(k) or "").strip()]
    if missing:
        raise ConfigError(f"Missing in .env: {', '.join(missing)}. See .env.example.")
    return LLMSettings(
        base_url=values["LLM_BASE_URL"].strip(),
        api_key=values["LLM_API_KEY"].strip(),
        model=values["LLM_MODEL"].strip(),
    )


def load_backups(env_path: Path = ENV_PATH) -> list[LLMSettings]:
    """The backup models in .env, in order: LLM_BACKUP1_MODEL, LLM_BACKUP2_MODEL and so on.

    A backup without its own base URL is another model on the main provider and uses the main key. A backup on a
    different provider needs its own key and is skipped without one, so a key is never sent to another company.
    """
    main = load_settings(env_path)
    values = {k: (v or "").strip() for k, v in dotenv_values(env_path).items()}
    backups = []
    for number in range(1, MAX_BACKUPS + 1):
        model = values.get(f"LLM_BACKUP{number}_MODEL", "")
        base_url = values.get(f"LLM_BACKUP{number}_BASE_URL", "") or main.base_url
        api_key = values.get(f"LLM_BACKUP{number}_API_KEY", "") or (main.api_key if base_url == main.base_url else "")
        if model and api_key:
            backups.append(LLMSettings(base_url=base_url, api_key=api_key, model=model))
    return backups


def make_client(settings: LLMSettings) -> Any:
    """OpenAI SDK client pointed at the free endpoint. SDK retries are off: we handle 429 ourselves."""
    from openai import OpenAI

    return OpenAI(base_url=settings.base_url, api_key=settings.api_key, max_retries=0, timeout=120.0)


def _status_code(exc: Exception) -> int | None:
    return getattr(exc, "status_code", None)


def retry_after_seconds(exc: Exception) -> float | None:
    """Seconds from the retry-after header of a 429 error, if present and numeric."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    value = headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class LLMCaller:
    """Calls the chat completions endpoint, counts requests and handles HTTP 429."""

    def __init__(self, client: Any, sleep: Callable[[float], None] = time.sleep,
                 backoff: tuple[float, ...] = BACKOFF_SECONDS) -> None:
        self.client = client
        self.sleep = sleep
        self.backoff = backoff
        self.requests = 0
        self.rate_limit_waits = 0
        self.max_wait = MAX_RETRY_AFTER_SECONDS

    def create(self, **kwargs: Any) -> Any:
        """One chat completion, retried on 429 up to len(backoff) times."""
        for attempt in range(len(self.backoff) + 1):
            self.requests += 1
            try:
                return self.client.chat.completions.create(**kwargs)
            except Exception as exc:  # noqa: BLE001 - re-raised unless it is a 429
                if _status_code(exc) != 429:
                    raise
                if attempt == len(self.backoff):
                    raise RateLimitExhausted(
                        f"Free-tier rate limit reached: still HTTP 429 after {len(self.backoff)} retries. "
                        "Wait and try again later, or switch .env to another model or to Ollama."
                    ) from exc
                wait = retry_after_seconds(exc)
                if wait is None:
                    wait = self.backoff[attempt]
                if wait > self.max_wait:
                    raise RateLimitExhausted(
                        f"Free-tier limit reached: the provider asks to wait {wait:.0f} seconds "
                        "before the next request. Try later, or add a backup model in .env (see .env.example)."
                    ) from exc
                self.rate_limit_waits += 1
                self.sleep(wait)
        raise AssertionError("unreachable")


def switch_reason(exc: Exception) -> str:
    """Why a model was left, in a few words. Never the raw error, which can hold account details."""
    if isinstance(exc, RateLimitExhausted):
        return "free limit reached"
    status = _status_code(exc)
    if status == 413:
        return "request too large"
    return f"HTTP {status}" if status else "no connection"


def work_so_far(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The conversation with its tool calls rewritten as plain text.

    Providers add their own hidden fields to tool calls and can reject another provider's calls, so a model from
    a different provider gets the earlier results as text instead.
    """
    calls = {c["id"]: c["function"] for m in messages for c in m.get("tool_calls", [])}
    done = [f"{calls[m['tool_call_id']]['name']}({calls[m['tool_call_id']]['arguments']}) returned:\n{m['content']}"
            for m in messages if m["role"] == "tool"]
    start = messages[:2]  # system prompt and question
    if not done:
        return start
    return [*start, {"role": "user", "content": "These tool calls are already done. Use their results and do not "
                                                "repeat them:\n\n" + "\n\n".join(done)}]


class ModelChain:
    """The main model followed by its backups. Moves to the next one when a model cannot answer."""

    def __init__(self, settings: LLMSettings, backups: list[LLMSettings], caller: LLMCaller,
                 client_factory: Callable[[LLMSettings], Any]) -> None:
        self.current = settings
        self.waiting = list(backups)
        self.caller = caller
        self.client_factory = client_factory
        self.switches: list[str] = []
        self._set_patience()

    def _set_patience(self) -> None:
        self.caller.max_wait = MAX_WAIT_WITH_BACKUP_SECONDS if self.waiting else MAX_RETRY_AFTER_SECONDS

    def ask(self, messages: list[dict[str, Any]]) -> Any:
        """One reply from the first model that can give it. Raises the last error if none can."""
        while True:
            try:
                return self.caller.create(model=self.current.model, messages=messages, tools=TOOLS,
                                          tool_choice="auto", temperature=0)
            except Exception as exc:  # noqa: BLE001 - re-raised when there is no backup left
                if _is_bad_tool_call_error(exc) or not self.waiting:
                    raise
                self._switch(exc, messages)

    def _switch(self, exc: Exception, messages: list[dict[str, Any]]) -> None:
        """Continue the same conversation with the next model."""
        previous, self.current = self.current, self.waiting.pop(0)
        self.switches.append(f"{previous.model} ({previous.provider}) → {self.current.model} "
                             f"({self.current.provider}): {switch_reason(exc)}")
        if self.current.base_url != previous.base_url:
            messages[:] = work_so_far(messages)
        self.caller.client = self.client_factory(self.current)
        self._set_patience()


@dataclass
class AgentResult:
    """Everything about one agent run."""

    question: str
    answer: str
    provider: str
    model: str
    steps: int = 0
    llm_requests: int = 0
    rate_limit_waits: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tokens: dict[str, int] = field(default_factory=lambda: {"prompt": 0, "completion": 0, "total": 0})
    stopped_reason: str = "final_answer"  # final_answer | max_steps | rate_limited | too_large | error
    messages: list[dict[str, Any]] = field(default_factory=list)
    log_path: Path | None = None
    switches: list[str] = field(default_factory=list)  # one line per change to a backup model


def _assistant_message(message: Any, keep_extras: bool = False) -> dict[str, Any]:
    """Convert the SDK's assistant message into a plain dict for the history.

    keep_extras also keeps provider-specific fields of each tool call: Gemini needs its own sent back unchanged.
    """
    entry: dict[str, Any] = {"role": "assistant", "content": message.content or ""}
    calls = getattr(message, "tool_calls", None) or []
    if calls:
        entry["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments or "{}"},
                **((getattr(call, "model_extra", None) or {}) if keep_extras else {}),
            }
            for call in calls
        ]
    return entry


def _add_usage(tokens: dict[str, int], response: Any) -> None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    tokens["prompt"] += int(getattr(usage, "prompt_tokens", 0) or 0)
    tokens["completion"] += int(getattr(usage, "completion_tokens", 0) or 0)
    tokens["total"] += int(getattr(usage, "total_tokens", 0) or 0)


def _parse_args_for_log(arguments: Any) -> Any:
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except json.JSONDecodeError:
            return arguments
    return arguments


BAD_TOOL_CALL_MARKERS: tuple[str, ...] = (
    "tool_use_failed",
    "failed to call a function",
    "tool call validation failed",
    "failed to parse tool call arguments",
)


def _is_bad_tool_call_error(exc: Exception) -> bool:
    """HTTP 400 caused by the model writing a broken tool call (Groq words this several ways)."""
    if _status_code(exc) != 400:
        return False
    text = f"{exc} {getattr(exc, 'body', '')}".lower()
    return any(marker in text for marker in BAD_TOOL_CALL_MARKERS)


REPEATED_RESULT_NOTE = "Same result as a later tool call in this conversation. Read it there."


def drop_repeated_result(messages: list[dict[str, Any]], output: str) -> None:
    """Shorten earlier copies of a tool result that is about to be added again.

    After a broken tool call the model often repeats its last call. Two full copies of a 20-lead list can push
    the request over the free tier's size limit.
    """
    for message in messages:
        if message["role"] == "tool" and message["content"] == output and len(output) > len(REPEATED_RESULT_NOTE):
            message["content"] = REPEATED_RESULT_NOTE


def _truncate(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f'... [truncated {len(text) - limit} characters; ask for fewer rows or columns]'


def run_agent(
    question: str,
    client: Any | None = None,
    settings: LLMSettings | None = None,
    db_path: Path | None = None,
    model_path: Path | None = None,
    max_steps: int = MAX_STEPS,
    sleep: Callable[[float], None] = time.sleep,
    log_dir: Path | None = LOGS_DIR,
    backups: list[LLMSettings] | None = None,
    client_factory: Callable[[LLMSettings], Any] = make_client,
) -> AgentResult:
    """Answer a question with the tool-calling loop. Never raises for LLM errors; see stopped_reason.

    Backups are used only when passed in. The evals pass none, so each report measures exactly one model.
    """
    settings = settings or load_settings()
    client = client or make_client(settings)
    caller = LLMCaller(client, sleep=sleep)
    chain = ModelChain(settings, backups or [], caller, client_factory)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]
    result = AgentResult(question=question, answer="", provider=settings.provider, model=settings.model,
                         messages=messages)

    for step in range(1, max_steps + 1):
        result.steps = step
        try:
            response = chain.ask(messages)
        except RateLimitExhausted as exc:
            result.stopped_reason, result.answer = "rate_limited", str(exc)
            break
        except Exception as exc:  # noqa: BLE001
            if _is_bad_tool_call_error(exc):
                messages.append({"role": "user", "content": (
                    "Your last tool call could not be read (invalid JSON or wrong format). Call the tool again "
                    "with arguments as one valid JSON object that matches the tool's schema.")})
                continue
            if _status_code(exc) == 413:
                result.stopped_reason = "too_large"
                result.answer = ("The question needed more data than the free LLM accepts in one request. "
                                 "Ask for fewer leads or a narrower question, or switch .env to Ollama.")
                break
            result.stopped_reason = "error"
            result.answer = f"The LLM request failed: {type(exc).__name__}: {exc}"
            break

        _add_usage(result.tokens, response)
        message = response.choices[0].message
        messages.append(_assistant_message(message, keep_extras=chain.current.provider == "gemini"))
        calls = getattr(message, "tool_calls", None) or []
        if not calls:
            result.answer = (message.content or "").strip() or "(The model returned an empty answer.)"
            result.stopped_reason = "final_answer"
            break

        for call in calls:
            output = _truncate(run_tool(call.function.name, call.function.arguments, db_path, model_path))
            drop_repeated_result(messages, output)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
            result.tool_calls.append({
                "step": step,
                "name": call.function.name,
                "arguments": _parse_args_for_log(call.function.arguments),
                "result": output,
            })
    else:
        result.stopped_reason = "max_steps"
        result.answer = (f"Stopped after {max_steps} steps without a final answer. "
                         "Try a simpler question or a stronger model.")

    result.llm_requests = caller.requests
    result.rate_limit_waits = caller.rate_limit_waits
    result.provider, result.model, result.switches = chain.current.provider, chain.current.model, chain.switches
    if log_dir is not None:
        result.log_path = write_log(result, chain.current, log_dir)
    return result


def write_log(result: AgentResult, settings: LLMSettings, log_dir: Path) -> Path:
    """Save the run (tool calls, counts, transcript) to logs/run_<timestamp>.json. Never the key."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
    payload = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "provider": settings.provider,
        "base_url": settings.base_url,
        "model": settings.model,
        "switches": result.switches,
        "question": result.question,
        "stopped_reason": result.stopped_reason,
        "steps": result.steps,
        "llm_requests": result.llm_requests,
        "rate_limit_waits": result.rate_limit_waits,
        "tokens": result.tokens,
        "tool_calls": result.tool_calls,
        "final_answer": result.answer,
        "messages": result.messages,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


LEAD_ID_PATTERN = re.compile(r"\bL\d{5,}\b")  # CRM ids can be longer than 5 digits


def extract_recommendations(result: AgentResult) -> list[dict[str, Any]]:
    """Ranked leads of a run: from save_recommendations calls if any, else from the answer text."""
    scores: dict[str, float] = {}
    saved: list[dict[str, Any]] = []
    for call in result.tool_calls:
        try:
            output = json.loads(call["result"])
        except (json.JSONDecodeError, TypeError):
            continue
        if call["name"] == "score_leads" and isinstance(output, dict):
            for item in output.get("top_leads", []) + output.get("scores", []):
                scores[item["lead_id"]] = item["buy_probability"]
        if call["name"] == "save_recommendations" and isinstance(output, dict):
            args = call["arguments"] if isinstance(call["arguments"], dict) else {}
            reasons = {str(item.get("lead_id", "")).strip().upper(): item.get("reason", "")
                       for item in args.get("recommendations", []) if isinstance(item, dict)}
            saved.extend({"rank": row["rank"], "lead_id": row["lead_id"], "reason": reasons.get(row["lead_id"], "")}
                         for row in output.get("saved", []))

    if saved:
        rows = sorted(saved, key=lambda r: r["rank"])
    else:
        rows, seen = [], set()
        for line in result.answer.splitlines():
            for lead_id in LEAD_ID_PATTERN.findall(line):
                if lead_id in seen:
                    continue
                seen.add(lead_id)
                reason = re.sub(r"^\s*(\d+[.)]|[-*])\s*", "", line.replace(lead_id, "")).strip(" -–:|*")
                rows.append({"rank": len(rows) + 1, "lead_id": lead_id, "reason": reason})
    for row in rows:
        row["buy_probability"] = scores.get(row["lead_id"])
    return [{k: row[k] for k in ("rank", "lead_id", "buy_probability", "reason")} for row in rows]


CHECK_QUESTION = "How many leads have not bought yet?"


def check_models(models: list[LLMSettings]) -> bool:
    """Ask each model one small question and compare it with the database. Uses about 2 requests per model."""
    expected = run_sql("SELECT COUNT(*) AS n FROM leads WHERE outcome = 'not_bought'")["rows"][0]["n"]
    all_ok = True
    for settings in models:
        result = run_agent(CHECK_QUESTION, settings=settings, log_dir=None)
        ok = result.stopped_reason == "final_answer" and str(expected) in re.sub(r"[,\s\u202f]", "", result.answer)
        all_ok &= ok
        detail = f"correct answer, {result.llm_requests} requests" if ok else f"{result.stopped_reason}: {result.answer[:200]}"
        print(f"{'OK  ' if ok else 'FAIL'} {settings.provider} {settings.model}: {detail}")
    return all_ok


def main(argv: list[str] | None = None) -> int:
    """Command line: python -m src.agent "question", or --check to test every model in .env."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip() or DEFAULT_QUESTION
    try:
        settings, backups = load_settings(), load_backups()
    except ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 2
    if args == ["--check"]:
        return 0 if check_models([settings, *backups]) else 1
    print(f"Provider: {settings.provider} | Model: {settings.model}")
    print(f"Question: {question}\n")
    result = run_agent(question, settings=settings, backups=backups)
    print(result.answer)
    for switch in result.switches:
        print(f"Switched model: {switch}")
    print(
        f"\nSteps: {result.steps} | Tool calls: {len(result.tool_calls)} | LLM requests: {result.llm_requests} "
        f"| Tokens: {result.tokens['total']} | Stopped: {result.stopped_reason}"
    )
    print(f"Log: {result.log_path}")
    return 0 if result.stopped_reason == "final_answer" else 1


if __name__ == "__main__":
    raise SystemExit(main())
