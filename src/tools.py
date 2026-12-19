"""Tools the agent can call, with their JSON schemas in the OpenAI-compatible format.

Tools:
- run_sql(query)                         read-only, single SELECT, max 200 rows
- score_leads(lead_ids=None, top_n=20)   buy probability from models/lead_scorer.pkl
- get_lead_history(lead_id)              every field of one lead
- save_recommendations(recommendations)  the whole ranked call list [{lead_id, rank, reason}] in one call
- campaign_performance()                 cost per lead / sale by ad campaign (P15)

run_tool(name, arguments) is the single entry point used by the agent. It
accepts arguments as a dict or a JSON string and always returns JSON text: on
any error it returns {"error": "..."} so the model can read it and try again.

Every tool takes an optional db_path (default data/leads.db) so the evals can
point them at a test copy of the database.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from src.clean import normalize_phone
from src.config import DB_PATH, MODEL_PATH
from src.connectors import ads_connector
from src.db import connect_readonly, read_table
from src.model import load_model, predict_proba

MAX_ROWS = 200
MAX_SCORE_IDS = 200
MAX_TOP_N = 100
MAX_REASON_CHARS = 500

# Statement keywords that can change data or the database. The connection is
# also opened read-only, so this list is a first, readable line of defence.
FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|reindex|"
    r"truncate|grant|revoke|begin|commit|rollback|savepoint|release|upsert)\b",
    re.IGNORECASE,
)

LEAD_FACTS = [
    "customer_name",
    "source",
    "car_model",
    "city",
    "budget_lakh",
    "test_drive_booked",
    "finance_enquiry",
    "trade_in",
    "num_followups",
    "days_since_last_contact",
    "created_date",
    "salesperson_id",
]


class ToolArgumentError(ValueError):
    """The arguments sent by the model are missing, malformed or of the wrong type."""


# --------------------------------------------------------------------------- run_sql


def validate_select(query: str) -> str:
    """Return the query without a trailing ';' if it is one SELECT statement, else raise ValueError."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Query is empty. Send one SELECT statement.")
    cleaned = query.strip()
    while cleaned.endswith(";"):
        cleaned = cleaned[:-1].rstrip()
    if ";" in cleaned:
        raise ValueError("Only one statement is allowed. Remove the ';' and send a single SELECT.")
    if "--" in cleaned or "/*" in cleaned:
        raise ValueError("SQL comments are not allowed. Send a plain SELECT statement.")
    if not re.match(r"^(select|with)\b", cleaned, re.IGNORECASE):
        raise ValueError("Only SELECT queries are allowed (read-only access).")
    match = FORBIDDEN_SQL.search(cleaned)
    if match:
        raise ValueError(f"'{match.group(0).upper()}' is not allowed. This tool is read-only: SELECT only.")
    return cleaned


def run_sql(query: str, db_path: Path | None = None) -> dict[str, Any]:
    """Run ONE read-only SELECT query on the leads database and return at most 200 rows.

    The database is opened in SQLite read-only mode, so even a query that got
    past the checks could not change data.
    """
    sql = validate_select(query)
    with closing(connect_readonly(db_path or DB_PATH)) as conn:
        cursor = conn.execute(sql)
        columns = [d[0] for d in cursor.description] if cursor.description else []
        rows = cursor.fetchmany(MAX_ROWS + 1)
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    return {
        "columns": columns,
        "rows": [dict(zip(columns, row)) for row in rows],
        "row_count": len(rows),
        "truncated": truncated,
        **({"note": f"Only the first {MAX_ROWS} rows are shown. Add filters or aggregates."} if truncated else {}),
    }


# --------------------------------------------------------------------------- score_leads


@lru_cache(maxsize=4)
def _cached_model(path: str, mtime: float) -> dict[str, Any]:
    """Load the model once per file version (mtime is part of the cache key)."""
    return load_model(Path(path))


def _get_model(model_path: Path | None) -> dict[str, Any]:
    path = Path(model_path or MODEL_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Model not found: {path}. Run python src/model.py first.")
    return _cached_model(str(path), path.stat().st_mtime)


def mark_people(leads: pd.DataFrame) -> pd.DataFrame:
    """Add person_key, duplicate_of (earliest lead of the same person) and person_bought.

    One person = same name (case-insensitive) + same phone number once the
    format is normalised. Works even if duplicates slipped into the database.
    """
    out = leads.copy()
    phone_norm = out["phone"].map(normalize_phone).fillna(out["phone"].astype(str))
    out["person_key"] = out["customer_name"].astype(str).str.strip().str.lower() + "|" + phone_norm
    out = out.sort_values(["created_date", "lead_id"], kind="mergesort")
    first = out.groupby("person_key")["lead_id"].transform("first")
    out["duplicate_of"] = np.where(first != out["lead_id"], first, None)
    bought = out["outcome"].eq("bought")
    out["person_bought"] = bought.groupby(out["person_key"]).transform("any")
    return out


def coerce_lead_ids(lead_ids: Any) -> list[str]:
    """Accept a list of IDs or a comma-separated string; return clean, unique IDs in order."""
    if lead_ids is None:
        return []
    if isinstance(lead_ids, str):
        lead_ids = [part for part in re.split(r"[,\s]+", lead_ids) if part]
    if not isinstance(lead_ids, (list, tuple)):
        raise ToolArgumentError("lead_ids must be a list of lead ID strings, e.g. [\"L00012\", \"L00345\"].")
    seen: dict[str, None] = {}
    for item in lead_ids:
        seen.setdefault(str(item).strip().upper(), None)
    return [i for i in seen if i]


def _facts(row: pd.Series) -> dict[str, Any]:
    return {key: (None if pd.isna(row[key]) else row[key]) for key in LEAD_FACTS}


def score_leads(
    lead_ids: Any = None,
    top_n: int = 20,
    db_path: Path | None = None,
    model_path: Path | None = None,
) -> dict[str, Any]:
    """Return buy probabilities from the lead-scoring model.

    - With lead_ids: scores exactly those leads (max 200).
    - Without lead_ids: returns the top_n open leads to call (max 100).
    """
    ids = coerce_lead_ids(lead_ids)
    bundle = _get_model(model_path)
    leads = mark_people(read_table(db_path or DB_PATH, "leads"))
    return _score_chosen_leads(leads, ids, bundle) if ids else _top_open_leads(leads, top_n, bundle)


def _score_chosen_leads(leads: pd.DataFrame, ids: list[str], bundle: dict[str, Any]) -> dict[str, Any]:
    """Score the leads the model asked for, and list any ID that does not exist."""
    if len(ids) > MAX_SCORE_IDS:
        raise ToolArgumentError(f"Too many lead_ids ({len(ids)}). Send at most {MAX_SCORE_IDS}.")
    found = leads[leads["lead_id"].isin(ids)].copy()
    found["buy_probability"] = predict_proba(bundle, found)
    found = found.sort_values("buy_probability", ascending=False)
    return {
        "scores": [
            {
                "lead_id": row["lead_id"],
                "buy_probability": round(float(row["buy_probability"]), 3),
                "outcome": row["outcome"],
                "duplicate_of": row["duplicate_of"],
                **_facts(row),
            }
            for _, row in found.iterrows()
        ],
        "not_found": [i for i in ids if i not in set(found["lead_id"])],
    }


def _top_open_leads(leads: pd.DataFrame, top_n: Any, bundle: dict[str, Any]) -> dict[str, Any]:
    """Score every OPEN lead (not bought, not a duplicate, person has not bought) and return the best top_n."""
    try:
        top_n = int(top_n)
    except (TypeError, ValueError) as exc:
        raise ToolArgumentError("top_n must be a whole number between 1 and 100.") from exc
    top_n = max(1, min(MAX_TOP_N, top_n))
    is_open = ~leads["outcome"].eq("bought") & leads["duplicate_of"].isna() & ~leads["person_bought"]
    candidates = leads[is_open].copy()
    candidates["buy_probability"] = predict_proba(bundle, candidates)
    candidates = candidates.sort_values(["buy_probability", "lead_id"], ascending=[False, True])
    return {
        "top_leads": [
            {"lead_id": row["lead_id"], "buy_probability": round(float(row["buy_probability"]), 3), **_facts(row)}
            for _, row in candidates.head(top_n).iterrows()
        ],
        "open_leads_scored": int(len(candidates)),
        "excluded_bought": int(leads["outcome"].eq("bought").sum()),
        "excluded_duplicates": int(leads["duplicate_of"].notna().sum()),
        "note": "Sorted by buy_probability, highest first. Bought leads and duplicates are already excluded.",
    }

# --------------------------------------------------------------------------- get_lead_history


def get_lead_history(lead_id: str, db_path: Path | None = None) -> dict[str, Any]:
    """Return every field of one lead, its salesperson's name and other leads from the same person."""
    lead_id = str(lead_id).strip().upper()
    db = db_path or DB_PATH
    with closing(connect_readonly(db)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT l.*, s.salesperson_name FROM leads AS l "
            "LEFT JOIN salespeople AS s ON s.salesperson_id = l.salesperson_id WHERE l.lead_id = ?",
            (lead_id,),
        ).fetchone()
    if row is None:
        raise LookupError(f"Lead {lead_id} not found.")
    lead = dict(row)
    people = mark_people(read_table(db, "leads"))
    key = people.loc[people["lead_id"] == lead_id, "person_key"].iloc[0]
    same_person = people[(people["person_key"] == key) & (people["lead_id"] != lead_id)]
    lead["same_person_other_leads"] = [
        {"lead_id": r["lead_id"], "created_date": r["created_date"], "outcome": r["outcome"]}
        for _, r in same_person.iterrows()
    ]
    dup = people.loc[people["lead_id"] == lead_id, "duplicate_of"].iloc[0]
    lead["duplicate_of"] = dup
    return lead


# --------------------------------------------------------------------------- save_recommendations
# One call saves the whole list. A one-lead-per-call tool made free models spend one LLM round trip
# per lead (about 22 steps for 20 leads), which broke the 15-step limit and Groq's tokens-per-minute limit.

RECOMMENDATIONS_SQL = """
CREATE TABLE IF NOT EXISTS recommendations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id    TEXT NOT NULL REFERENCES leads(lead_id),
    rank       INTEGER NOT NULL,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""


def validate_recommendation(item: Any) -> tuple[str, int, str]:
    """Check one {lead_id, rank, reason} item and return it cleaned, or raise ToolArgumentError."""
    if not isinstance(item, dict):
        raise ToolArgumentError('each recommendation must be an object: {"lead_id", "rank", "reason"}.')
    lead_id = str(item.get("lead_id") or "").strip().upper()
    if not lead_id:
        raise ToolArgumentError("lead_id is missing.")
    try:
        rank = int(item.get("rank"))
    except (TypeError, ValueError) as exc:
        raise ToolArgumentError("rank must be a whole number, 1 = call first.") from exc
    if not 1 <= rank <= MAX_TOP_N:
        raise ToolArgumentError(f"rank must be between 1 and {MAX_TOP_N}.")
    reason = str(item.get("reason") or "").strip()
    if not reason:
        raise ToolArgumentError("reason must be a short sentence based on the data.")
    return lead_id, rank, reason[:MAX_REASON_CHARS]


def _why_skip(conn: sqlite3.Connection, lead_id: str, already_saved: set[str]) -> str:
    """Why this lead must not be saved, or "" if it is fine."""
    if lead_id in already_saved:
        return "listed twice in this call; saved once."
    row = conn.execute("SELECT outcome FROM leads WHERE lead_id = ?", (lead_id,)).fetchone()
    if row is None:
        return "lead not found."
    if row[0] == "bought":
        return "already bought; do not recommend it."
    return ""


def save_recommendations(recommendations: Any, db_path: Path | None = None) -> dict[str, Any]:
    """Store a ranked call list in one call. Bad, unknown, bought or repeated leads are skipped with a reason."""
    if not isinstance(recommendations, list) or not recommendations:
        raise ToolArgumentError('recommendations must be a non-empty list of {"lead_id", "rank", "reason"}.')
    if len(recommendations) > MAX_TOP_N:
        raise ToolArgumentError(f"At most {MAX_TOP_N} recommendations per call.")
    path = Path(db_path or DB_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}.")

    saved: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    already_saved: set[str] = set()
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(RECOMMENDATIONS_SQL)
        for item in recommendations:
            raw_id = item.get("lead_id") if isinstance(item, dict) else None
            try:
                lead_id, rank, reason = validate_recommendation(item)
            except ToolArgumentError as exc:
                skipped.append({"lead_id": raw_id, "error": str(exc)})
                continue
            error = _why_skip(conn, lead_id, already_saved)
            if error:
                skipped.append({"lead_id": lead_id, "error": error})
                continue
            already_saved.add(lead_id)
            cursor = conn.execute(
                "INSERT INTO recommendations (lead_id, rank, reason, created_at) VALUES (?, ?, ?, ?)",
                (lead_id, rank, reason, created_at),
            )
            saved.append({"lead_id": lead_id, "rank": rank, "recommendation_id": cursor.lastrowid})
        conn.commit()
    return {"saved_count": len(saved), "saved": saved, "skipped": skipped}


# --------------------------------------------------------------------------- campaign_performance


def campaign_performance(db_path: Path | None = None) -> dict[str, Any]:
    """Cost, leads, sales, cost per lead and cost per sale for each ad campaign."""
    return {
        "campaigns": ads_connector.campaign_performance(db_path or DB_PATH),
        "method": "Leads and sales of each source and day are shared between that day's campaigns of the same "
                  "source in proportion to their clicks (join by source and date).",
    }


# --------------------------------------------------------------------------- schemas + dispatcher

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": (
                "Run ONE read-only SQLite SELECT query on the dealership database and get up to 200 rows. "
                "Use it for counts, averages, lists and filters. Tables: leads, salespeople, recommendations "
                "(may not exist), campaigns (may not exist). Only SELECT is allowed; anything that changes data "
                "is rejected."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "A single SQLite SELECT statement, e.g. "
                                       "\"SELECT source, COUNT(*) AS n FROM leads GROUP BY source\".",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "score_leads",
            "description": (
                "Get the machine-learning buy probability (0 to 1) of leads. Call it WITHOUT lead_ids to get the "
                "top open leads to call today, highest probability first, with the facts needed to explain each "
                "(bought leads and duplicate leads are already removed). Call it WITH lead_ids to score specific leads."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "lead_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional. Lead IDs such as \"L00012\". Leave out to get the top open leads.",
                    },
                    "top_n": {
                        "type": "integer",
                        "description": "How many top open leads to return when lead_ids is left out (1-100, default 20).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_lead_history",
            "description": "Get every stored field for one lead, its salesperson's name, and other leads "
                           "from the same person (possible duplicates).",
            "parameters": {
                "type": "object",
                "properties": {"lead_id": {"type": "string", "description": "Lead ID, e.g. \"L00012\"."}},
                "required": ["lead_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_recommendations",
            "description": "Save the whole call list for the sales team in ONE call: every recommended lead with "
                           "its rank (1 = call first) and a short reason based on the data. Leads that already "
                           "bought, unknown leads and repeats are skipped and reported back.",
            "parameters": {
                "type": "object",
                "properties": {
                    "recommendations": {
                        "type": "array",
                        "description": f"The ranked call list, 1 to {MAX_TOP_N} items.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "lead_id": {"type": "string", "description": "Lead ID, e.g. \"L00012\"."},
                                "rank": {"type": "integer", "description": "Position in the call list, 1 = call first."},
                                "reason": {"type": "string",
                                           "description": "One short sentence with the facts behind it."},
                            },
                            "required": ["lead_id", "rank", "reason"],
                        },
                    },
                },
                "required": ["recommendations"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "campaign_performance",
            "description": "Get each ad campaign's cost (INR), attributed leads and sales, cost per lead and cost "
                           "per sale. Use it for questions about campaigns, ad spend or cost per sale.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]

TOOL_PARAMS: dict[str, dict[str, set[str]]] = {
    tool["function"]["name"]: {
        "allowed": set(tool["function"]["parameters"]["properties"]),
        "required": set(tool["function"]["parameters"]["required"]),
    }
    for tool in TOOLS
}

ToolFn = Callable[[dict[str, Any], Path | None, Path | None], dict[str, Any]]
TOOL_FUNCTIONS: dict[str, ToolFn] = {
    "run_sql": lambda a, db, model: run_sql(a["query"], db_path=db),
    "score_leads": lambda a, db, model: score_leads(a.get("lead_ids"), a.get("top_n", 20), db_path=db, model_path=model),
    "get_lead_history": lambda a, db, model: get_lead_history(a["lead_id"], db_path=db),
    "save_recommendations": lambda a, db, model: save_recommendations(a["recommendations"], db_path=db),
    "campaign_performance": lambda a, db, model: campaign_performance(db_path=db),
}


def parse_arguments(arguments: Any) -> dict[str, Any]:
    """Turn tool arguments (dict, JSON string, empty) into a dict, or raise ToolArgumentError."""
    if arguments is None or (isinstance(arguments, str) and not arguments.strip()):
        return {}
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError as exc:
            raise ToolArgumentError(
                f"Arguments are not valid JSON ({exc.msg} at character {exc.pos}). "
                "Send a JSON object, for example {\"lead_id\": \"L00012\"}."
            ) from exc
        if not isinstance(parsed, dict):
            raise ToolArgumentError("Arguments must be a JSON object, for example {\"lead_id\": \"L00012\"}.")
        return parsed
    raise ToolArgumentError("Arguments must be a JSON object.")


def to_json(value: Any) -> str:
    """JSON text that never fails on numpy numbers, dates or NaN."""

    def default(obj: Any) -> Any:
        if isinstance(obj, np.integer):
            return int(obj)
        if isinstance(obj, np.floating):
            return None if np.isnan(obj) else float(obj)
        if isinstance(obj, np.bool_):
            return bool(obj)
        return str(obj)

    return json.dumps(value, default=default, ensure_ascii=False)


def run_tool(name: str, arguments: Any, db_path: Path | None = None, model_path: Path | None = None) -> str:
    """Run a tool by name and return its result as JSON text. Errors come back as {"error": "..."}."""
    try:
        if name not in TOOL_FUNCTIONS:
            raise ToolArgumentError(f"Unknown tool '{name}'. Available tools: {', '.join(TOOL_FUNCTIONS)}.")
        args = parse_arguments(arguments)
        params = TOOL_PARAMS[name]
        unknown = set(args) - params["allowed"]
        if unknown:
            raise ToolArgumentError(
                f"Unknown argument(s) {sorted(unknown)} for {name}. Allowed: {sorted(params['allowed']) or 'none'}."
            )
        missing = params["required"] - set(args)
        if missing:
            raise ToolArgumentError(f"Missing required argument(s) {sorted(missing)} for {name}.")
        return to_json(TOOL_FUNCTIONS[name](args, db_path, model_path))
    except ToolArgumentError as exc:
        return to_json({"error": str(exc)})
    except Exception as exc:  # noqa: BLE001 - the model must get a readable error, never a crash
        return to_json({"error": f"{type(exc).__name__}: {exc}"})
