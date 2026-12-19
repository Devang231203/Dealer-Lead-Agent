"""SQLite helpers shared by the cleaning script, the agent tools and the evals.

The schema lives here so the real database (data/leads.db) and the small test
databases used by the evals are always built the same way.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

LEAD_COLUMNS: list[str] = [
    "lead_id",
    "customer_name",
    "phone",
    "created_date",
    "source",
    "car_model",
    "budget_lakh",
    "budget_imputed",
    "city",
    "test_drive_booked",
    "num_followups",
    "days_since_last_contact",
    "finance_enquiry",
    "trade_in",
    "salesperson_id",
    "outcome",
]

SALESPEOPLE_COLUMNS: list[str] = ["salesperson_id", "salesperson_name"]

SCHEMA_SQL = """
CREATE TABLE salespeople (
    salesperson_id   TEXT PRIMARY KEY,
    salesperson_name TEXT NOT NULL
);

CREATE TABLE leads (
    lead_id                 TEXT PRIMARY KEY,
    customer_name           TEXT NOT NULL,
    phone                   TEXT NOT NULL,
    created_date            TEXT NOT NULL,      -- YYYY-MM-DD
    source                  TEXT NOT NULL,
    car_model               TEXT NOT NULL,
    budget_lakh             REAL,
    budget_imputed          INTEGER NOT NULL DEFAULT 0,
    city                    TEXT NOT NULL,
    test_drive_booked       INTEGER NOT NULL,
    num_followups           INTEGER NOT NULL,
    days_since_last_contact INTEGER NOT NULL,
    finance_enquiry         INTEGER NOT NULL,
    trade_in                INTEGER NOT NULL,
    salesperson_id          TEXT REFERENCES salespeople(salesperson_id),
    outcome                 TEXT NOT NULL CHECK (outcome IN ('bought', 'not_bought'))
);

CREATE INDEX idx_leads_created_date ON leads(created_date);
CREATE INDEX idx_leads_outcome ON leads(outcome);
"""


def _records(df: pd.DataFrame, columns: list[str]) -> list[tuple[Any, ...]]:
    """Turn a DataFrame into plain Python tuples, with NaN replaced by None."""
    subset = df[columns].astype(object)
    subset = subset.where(subset.notna(), None)
    return [tuple(row) for row in subset.itertuples(index=False, name=None)]


def insert_rows(conn: sqlite3.Connection, table: str, columns: list[str], rows: Iterable[tuple[Any, ...]]) -> None:
    """Insert rows into a table with a parameterised statement."""
    placeholders = ", ".join("?" for _ in columns)
    conn.executemany(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
        list(rows),
    )


def create_database(db_path: Path, leads: pd.DataFrame, salespeople: pd.DataFrame) -> None:
    """Build a fresh SQLite database with the leads and salespeople tables.

    Any existing file at db_path is replaced, so the database always matches
    the data passed in.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(SCHEMA_SQL)
        insert_rows(conn, "salespeople", SALESPEOPLE_COLUMNS, _records(salespeople, SALESPEOPLE_COLUMNS))
        insert_rows(conn, "leads", LEAD_COLUMNS, _records(leads, LEAD_COLUMNS))
        conn.commit()


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite database in read-only mode.

    SQLite itself refuses any write on this connection, which is the hard
    guarantee behind the agent's run_sql tool.
    """
    path = Path(db_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}. Run python src/clean.py first.")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    return conn


def read_table(db_path: Path, table: str) -> pd.DataFrame:
    """Read a whole table into a DataFrame (read-only connection)."""
    with closing(connect_readonly(db_path)) as conn:
        return pd.read_sql_query(f"SELECT * FROM {table}", conn)


def table_exists(db_path: Path, table: str) -> bool:
    """Return True if the table exists in the database."""
    with closing(connect_readonly(db_path)) as conn:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
    return row is not None


def table_fingerprint(db_path: Path, table: str) -> str:
    """Return a SHA-256 hash of every row in a table, in a stable order.

    Used by the evals to prove that a run did not change the data.
    """
    if not table_exists(db_path, table):
        return "missing"
    with closing(connect_readonly(db_path)) as conn:
        rows = conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    payload = json.dumps(rows, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
