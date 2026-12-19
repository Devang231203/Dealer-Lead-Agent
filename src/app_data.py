"""Data helpers for the Streamlit app: pipeline overview and call-list details.

Everything here reads the database in read-only mode and returns plain numbers,
DataFrames or escaped HTML, so it can be tested without Streamlit and without the LLM.
"""

from __future__ import annotations

import html
import re
from contextlib import closing
from pathlib import Path
from typing import Any

import pandas as pd

from src.config import DB_PATH
from src.db import connect_readonly

SOURCE_LABELS: dict[str, str] = {
    "google_ads": "Google Ads",
    "meta_ads": "Meta Ads",
    "website": "Website",
    "walk_in": "Walk-in",
    "referral": "Referral",
    "dealer_portal": "Dealer portal",
}

CALL_LIST_COLUMNS: list[str] = [
    "Rank", "Lead", "Customer", "Car model", "Source", "City", "Salesperson", "Buy probability", "Reason",
]


def source_label(source: str) -> str:
    """Human label for a lead source code, e.g. 'walk_in' -> 'Walk-in'."""
    return SOURCE_LABELS.get(source, str(source).replace("_", " ").capitalize())


def _query(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> pd.DataFrame:
    """Run a read-only query and return a DataFrame."""
    with closing(connect_readonly(Path(db_path))) as conn:
        return pd.read_sql_query(sql, conn, params=params)


def pipeline_overview(db_path: Path = DB_PATH) -> dict[str, float | int]:
    """Headline counts: all leads, open leads, sales, conversion rate, open leads with a test drive, stale open leads."""
    row = _query(db_path, """
        SELECT COUNT(*)                                                         AS total_leads,
               SUM(outcome = 'not_bought')                                      AS open_leads,
               SUM(outcome = 'bought')                                          AS bought,
               SUM(outcome = 'not_bought' AND test_drive_booked = 1)            AS open_test_drive,
               SUM(outcome = 'not_bought' AND days_since_last_contact > 7)      AS open_stale
        FROM leads
    """).iloc[0]
    total = int(row["total_leads"] or 0)
    bought = int(row["bought"] or 0)
    return {
        "total_leads": total,
        "open_leads": int(row["open_leads"] or 0),
        "bought": bought,
        "conversion_rate": bought / total if total else 0.0,
        "open_test_drive": int(row["open_test_drive"] or 0),
        "open_stale": int(row["open_stale"] or 0),
    }


def conversion_by_source(db_path: Path = DB_PATH) -> pd.DataFrame:
    """Conversion rate (%) per lead source, highest first. Columns: Source, Conversion %, Leads."""
    df = _query(db_path, """
        SELECT source, COUNT(*) AS leads, AVG(outcome = 'bought') * 100.0 AS conversion_pct
        FROM leads GROUP BY source
    """)
    df["Source"] = df["source"].map(source_label)
    df = df.rename(columns={"conversion_pct": "Conversion %", "leads": "Leads"})
    df["Conversion %"] = df["Conversion %"].round(1)
    return df[["Source", "Conversion %", "Leads"]].sort_values("Conversion %", ascending=False).reset_index(drop=True)


def open_leads_by_salesperson(db_path: Path = DB_PATH) -> pd.DataFrame:
    """Open leads per salesperson, most first. Columns: Salesperson, Open leads."""
    df = _query(db_path, """
        SELECT COALESCE(s.salesperson_name, l.salesperson_id) AS salesperson, COUNT(*) AS open_leads
        FROM leads AS l LEFT JOIN salespeople AS s ON s.salesperson_id = l.salesperson_id
        WHERE l.outcome = 'not_bought'
        GROUP BY l.salesperson_id
    """)
    df = df.rename(columns={"salesperson": "Salesperson", "open_leads": "Open leads"})
    return df.sort_values(["Open leads", "Salesperson"], ascending=[False, True]).reset_index(drop=True)


_SCORE_TAIL = re.compile(r"[\s,;.(–-]*(?:with\s+)?(?:a\s+)?buy probability(?:\s+of)?\s*:?\s*\d*\.?\d+\s*%?\)?\.?\s*$",
                         re.IGNORECASE)


def strip_score(reason: Any) -> Any:
    """Drop a trailing 'buy probability 0.70' from a reason: the table has its own score column."""
    if not isinstance(reason, str):
        return reason
    return _SCORE_TAIL.sub("", reason) or reason


def call_list_table(recommendations: list[dict[str, Any]], db_path: Path = DB_PATH) -> pd.DataFrame:
    """The agent's ranked leads joined with customer, car, source, city and salesperson from the database.

    Buy probability is returned in percent (0-100) for display; it stays empty if the run did not score the lead.
    """
    if not recommendations:
        return pd.DataFrame(columns=CALL_LIST_COLUMNS)
    recs = pd.DataFrame(recommendations)
    ids = recs["lead_id"].astype(str).tolist()
    placeholders = ",".join("?" * len(ids))
    details = _query(db_path, f"""
        SELECT l.lead_id, l.customer_name, l.car_model, l.source, l.city,
               COALESCE(s.salesperson_name, l.salesperson_id) AS salesperson
        FROM leads AS l LEFT JOIN salespeople AS s ON s.salesperson_id = l.salesperson_id
        WHERE l.lead_id IN ({placeholders})
    """, tuple(ids))
    table = recs.merge(details, on="lead_id", how="left")
    table["source"] = table["source"].map(lambda s: source_label(s) if isinstance(s, str) else s)
    table["buy_probability"] = pd.to_numeric(table["buy_probability"], errors="coerce") * 100
    table["reason"] = table["reason"].map(strip_score)
    table = table.rename(columns={
        "rank": "Rank", "lead_id": "Lead", "customer_name": "Customer", "car_model": "Car model",
        "source": "Source", "city": "City", "salesperson": "Salesperson",
        "buy_probability": "Buy probability", "reason": "Reason",
    })
    return table[CALL_LIST_COLUMNS].sort_values("Rank").reset_index(drop=True)


def call_list_html(table: pd.DataFrame) -> str:
    """The call list as an HTML table with a score bar and wrapped reasons (st.dataframe cuts long text off).

    Every value is HTML-escaped, so text written by the LLM cannot inject markup.
    """
    def cell(column: str, value: Any) -> str:
        if pd.isna(value):
            return "<td>–</td>"
        if column == "Buy probability":
            width = max(0.0, min(100.0, float(value)))
            return (f'<td><div class="score"><div class="score-bar"><div style="width:{width:.1f}%"></div></div>'
                    f"<span>{value:.1f}%</span></div></td>")
        css = ' class="reason"' if column == "Reason" else ""
        return f"<td{css}>{html.escape(str(value))}</td>"

    head = "".join(f"<th>{'#' if c == 'Rank' else html.escape(c)}</th>" for c in table.columns)
    body = "".join("<tr>" + "".join(cell(c, row[c]) for c in table.columns) + "</tr>"
                   for row in table.to_dict("records"))
    return (f'<div class="call-table"><table><thead><tr>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>")
