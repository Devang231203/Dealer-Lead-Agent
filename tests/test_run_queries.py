"""Tests for src/queries.sql and src/run_queries.py."""

from __future__ import annotations

from types import SimpleNamespace

from src.run_queries import QUERIES_PATH, parse_queries, run_query


def test_parse_queries_titles() -> None:
    sql = "-- 1. First\nSELECT 1;\n\n-- 2. Second\n-- more text\nSELECT 2;\n"
    assert parse_queries(sql) == [("1. First", "-- 1. First\nSELECT 1"),
                                  ("2. Second", "-- 2. Second\n-- more text\nSELECT 2")]


def test_five_queries_run_and_return_rows(small_project: SimpleNamespace) -> None:
    queries = parse_queries(QUERIES_PATH.read_text(encoding="utf-8"))
    assert len(queries) == 5
    for title, query in queries:
        assert not run_query(small_project.db_path, query).empty, title
