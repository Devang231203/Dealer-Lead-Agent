"""Run each query in src/queries.sql on data/leads.db and print the first 5 rows.

Run: python src/run_queries.py
"""

from __future__ import annotations

import sys
from contextlib import closing
from pathlib import Path

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import DB_PATH  # noqa: E402
from src.db import connect_readonly  # noqa: E402

QUERIES_PATH = Path(__file__).resolve().parent / "queries.sql"


def parse_queries(sql_text: str) -> list[tuple[str, str]]:
    """Split a .sql file into (title, query) pairs.

    Queries are separated by ';'. The title is the first comment line of each
    query, without the leading '--'.
    """
    queries: list[tuple[str, str]] = []
    for chunk in sql_text.split(";"):
        lines = [line for line in chunk.strip().splitlines() if line.strip()]
        code = [line for line in lines if not line.strip().startswith("--")]
        if not code:
            continue
        comments = [line.strip().lstrip("-").strip() for line in lines if line.strip().startswith("--")]
        title = comments[0] if comments else f"Query {len(queries) + 1}"
        queries.append((title, chunk.strip()))
    return queries


def run_query(db_path: Path, query: str) -> pd.DataFrame:
    """Run one query on a read-only connection and return the result."""
    with closing(connect_readonly(db_path)) as conn:
        return pd.read_sql_query(query, conn)


def main(db_path: Path = DB_PATH) -> None:
    """Run every query and print its first 5 rows."""
    queries = parse_queries(QUERIES_PATH.read_text(encoding="utf-8"))
    for title, query in queries:
        result = run_query(db_path, query)
        print(f"\n=== {title} ({len(result)} rows) ===")
        print(result.head(5).to_string(index=False))


if __name__ == "__main__":
    main()
