"""Shared fixtures: a small generated dataset, database and model in a temp folder.

Tests never use data/leads.db, models/lead_scorer.pkl or the network.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from data.generate_leads import generate_leads
from src.clean import run_cleaning
from src.model import run_training


@pytest.fixture(scope="session")
def small_project(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    """Generate 600 leads, clean them into a DB and train a model, once per test session."""
    root = tmp_path_factory.mktemp("project")
    raw_csv = root / "raw_leads.csv"
    db_path = root / "leads.db"
    model_path = root / "lead_scorer.pkl"
    results_dir = root / "results"
    raw, counts = generate_leads(n_unique=600, n_duplicates=20)
    raw.to_csv(raw_csv, index=False)
    stats = run_cleaning(raw_csv, db_path, results_dir / "cleaning_report.md")
    metrics = run_training(db_path, model_path, results_dir)
    return SimpleNamespace(raw=raw, counts=counts, raw_csv=raw_csv, db_path=db_path, model_path=model_path,
                           results_dir=results_dir, stats=stats, metrics=metrics)


@pytest.fixture()
def db_copy(small_project: SimpleNamespace, tmp_path: Path) -> Path:
    """A private copy of the small database for tests that write to it."""
    target = tmp_path / "leads_copy.db"
    shutil.copy(small_project.db_path, target)
    return target
