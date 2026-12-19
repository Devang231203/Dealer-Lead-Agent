"""Tests for src/model.py."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd

from src.model import (
    FEATURES,
    LEAKAGE_REVIEW,
    load_leads,
    load_model,
    precision_at_k,
    predict_proba,
    recency_scores,
    select_model,
    time_split,
    train_and_evaluate,
)


def test_time_split_is_time_based(small_project: SimpleNamespace) -> None:
    df = load_leads(small_project.db_path)
    train, test = time_split(df)
    assert len(train) + len(test) == len(df)
    assert abs(len(train) / len(df) - 0.8) < 0.01
    assert train["created_date"].max() <= test["created_date"].min()


def test_time_split_ignores_input_order() -> None:
    df = pd.DataFrame({"lead_id": [f"L{i}" for i in range(10)],
                       "created_date": pd.date_range("2026-01-01", periods=10)[::-1]})
    train, test = time_split(df)
    assert train["created_date"].max() < test["created_date"].min()


def test_saved_model_returns_probabilities(small_project: SimpleNamespace) -> None:
    bundle = load_model(small_project.model_path)
    probs = predict_proba(bundle, load_leads(small_project.db_path).head(50))
    assert probs.shape == (50,)
    assert np.all((probs >= 0) & (probs <= 1))


def test_outcome_not_a_feature() -> None:
    assert "outcome" not in FEATURES and "bought" not in FEATURES
    unknown = [r["column"] for r in LEAKAGE_REVIEW if not r["known_at_decision"]]
    assert unknown == ["outcome"]
    assert not any(r["used"] for r in LEAKAGE_REVIEW if not r["known_at_decision"])


def test_precision_at_k() -> None:
    assert precision_at_k(np.array([1, 0, 1, 0]), np.array([0.9, 0.8, 0.7, 0.1]), k=2) == 0.5
    assert precision_at_k(np.array([1, 0]), np.array([0.9, 0.1]), k=100) == 0.5


def test_recency_scores_newer_is_higher() -> None:
    scores = recency_scores(pd.DataFrame({"created_date": ["2026-01-01", "2026-02-01"]}))
    assert scores[1] > scores[0]


def test_select_model_uses_newest_training_leads(small_project: SimpleNamespace) -> None:
    train, test = time_split(load_leads(small_project.db_path))
    best, details = select_model(train)
    assert details["n_fit"] + details["n_validation"] == len(train)
    assert pd.Timestamp(details["validation_period"][1]) <= test["created_date"].min()
    assert best == max(("logistic_regression", "xgboost"), key=lambda n: details[n]["auc_roc"])


def test_test_set_does_not_influence_model_choice(small_project: SimpleNamespace) -> None:
    df = load_leads(small_project.db_path)
    _, test = time_split(df)
    flipped = df.copy()
    in_test = flipped["lead_id"].isin(test["lead_id"])
    flipped.loc[in_test, "bought"] = 1 - flipped.loc[in_test, "bought"]
    original, changed = train_and_evaluate(df), train_and_evaluate(flipped)
    assert original.metrics["xgboost"]["auc_roc"] != changed.metrics["xgboost"]["auc_roc"]
    assert original.best_name == changed.best_name
    assert original.metrics["validation"] == changed.metrics["validation"]


def test_metrics_file_has_all_methods(small_project: SimpleNamespace) -> None:
    metrics = json.loads((small_project.results_dir / "metrics.json").read_text(encoding="utf-8"))
    for key in ("baseline_recency", "logistic_regression", "xgboost"):
        assert 0 <= metrics[key]["auc_roc"] <= 1
    assert "calibration" in metrics["xgboost"] and metrics["best_model"] in ("logistic_regression", "xgboost")
    notes = (small_project.results_dir / "model_notes.md").read_text(encoding="utf-8")
    assert "synthetic" in notes
