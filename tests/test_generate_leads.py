"""Tests for data/generate_leads.py."""

from __future__ import annotations

import numpy as np

from data.generate_leads import (
    alternative_phone_format,
    generate_leads,
    misspell_model,
    sigmoid,
    solve_intercept,
)
from src.clean import normalize_phone, standardize_car_model
from src.config import CAR_MODELS, REFERENCE_DATE


def test_generate_is_reproducible() -> None:
    a, _ = generate_leads(n_unique=200, n_duplicates=6)
    b, _ = generate_leads(n_unique=200, n_duplicates=6)
    assert a.equals(b)


def test_row_count_and_bought_rate() -> None:
    df, counts = generate_leads(n_unique=1500, n_duplicates=45)
    assert len(df) == 1545
    assert counts["duplicates"] == 45
    assert 0.07 <= (df["outcome"] == "bought").mean() <= 0.13


def test_planted_problems_present() -> None:
    df, counts = generate_leads(n_unique=1000, n_duplicates=30)
    assert df["budget_lakh"].isna().sum() == counts["missing_budget"]
    assert (df["budget_lakh"] < 0).sum() == counts["negative_budget"]
    assert (df["created_date"] > REFERENCE_DATE.isoformat()).sum() == counts["future_created_date"]
    assert (~df["car_model"].isin(list(CAR_MODELS))).sum() == counts["misspelled_car_model"] > 0


def test_solve_intercept_hits_target() -> None:
    z = np.random.default_rng(0).normal(size=5000)
    intercept = solve_intercept(z, 0.1)
    assert abs(sigmoid(intercept + z).mean() - 0.1) < 1e-6


def test_alternative_phone_format_is_same_number() -> None:
    rng = np.random.default_rng(1)
    for _ in range(20):
        assert normalize_phone(alternative_phone_format("9876543210", rng)) == "9876543210"


def test_misspelling_maps_back_to_model() -> None:
    rng = np.random.default_rng(2)
    for name in CAR_MODELS:
        variant = misspell_model(name, rng)
        assert variant != name
        assert standardize_car_model(variant) == name
