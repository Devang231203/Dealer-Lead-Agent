"""Clean data/raw_leads.csv and load it into data/leads.db (SQLite).

Fixes every problem planted by data/generate_leads.py:
1. Phone numbers in mixed formats   -> normalised to 10 digits.
2. Inconsistent car model spellings -> mapped to the 6 canonical names.
3. Impossible values                -> rows with a future created_date or a
                                       negative budget are dropped.
4. Duplicate leads                  -> same customer name + same normalised
                                       phone; the earliest lead is kept.
5. Missing budget                   -> filled with the median budget of the
                                       same car model; flagged in budget_imputed.

Writes two tables (leads, salespeople) and a report to results/cleaning_report.md.
Run: python src/clean.py
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd
from faker import Faker

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import (  # noqa: E402
    CAR_MODELS,
    DB_PATH,
    RAW_LEADS_CSV,
    REFERENCE_DATE,
    RESULTS_DIR,
    SALESPERSON_IDS,
    SEED,
    SOURCES,
)
from src.db import LEAD_COLUMNS, create_database  # noqa: E402

VALID_OUTCOMES = {"bought", "not_bought"}


def _model_key(text: str) -> str:
    """Lower-case a model name and drop everything that is not a letter or digit."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


MODEL_LOOKUP: dict[str, str] = {_model_key(name): name for name in CAR_MODELS}


@dataclass
class CleaningStats:
    """Counts of every fix, used to write the cleaning report."""

    rows_in: int = 0
    phones_reformatted: int = 0
    car_models_standardised: int = 0
    dropped_future_date: int = 0
    dropped_negative_budget: int = 0
    dropped_bad_phone: int = 0
    dropped_bad_date: int = 0
    dropped_unknown_model: int = 0
    dropped_bad_outcome_or_source: int = 0
    duplicates_removed: int = 0
    budget_imputed: int = 0
    impute_medians: dict[str, float] = field(default_factory=dict)
    rows_out: int = 0


def normalize_phone(value: object) -> str | None:
    """Return the 10-digit mobile number inside any common Indian phone format.

    Handles '+91 98765 43210', '09876543210', '+91-98765-43210', '919876543210'.
    Returns None if the value does not contain a valid 10-digit number.
    """
    if value is None or pd.isna(value):
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return digits
    return None


def standardize_car_model(value: object) -> str | None:
    """Map any spelling of a car model ('terra suv', 'TerraSUV') to its canonical name."""
    if value is None or pd.isna(value):
        return None
    return MODEL_LOOKUP.get(_model_key(str(value)))



def standardize_columns(df: pd.DataFrame, stats: CleaningStats) -> pd.DataFrame:
    """Normalise phones, car model names, text fields and dates. Bad values become NaN/None."""
    out = df.copy()
    raw_phone = out["phone"].astype(str)
    out["phone"] = out["phone"].map(normalize_phone)
    stats.phones_reformatted = int((out["phone"].notna() & (out["phone"] != raw_phone)).sum())

    raw_model = out["car_model"].astype(str)
    out["car_model"] = out["car_model"].map(standardize_car_model)
    stats.car_models_standardised = int((out["car_model"].notna() & (out["car_model"] != raw_model)).sum())

    for column in ["customer_name", "source", "city", "salesperson_id", "outcome"]:
        out[column] = out[column].astype(str).str.strip()
    out["source"] = out["source"].str.lower()
    out["outcome"] = out["outcome"].str.lower()
    out["created_date"] = pd.to_datetime(out["created_date"], errors="coerce").dt.date
    out["budget_lakh"] = pd.to_numeric(out["budget_lakh"], errors="coerce")
    return out


def drop_invalid_rows(df: pd.DataFrame, reference_date: date, stats: CleaningStats) -> pd.DataFrame:
    """Drop rows that cannot be trusted: future dates, negative budgets and unreadable values."""
    checks = [
        ("dropped_bad_date", df["created_date"].isna()),
        ("dropped_bad_phone", df["phone"].isna()),
        ("dropped_unknown_model", df["car_model"].isna()),
        (
            "dropped_bad_outcome_or_source",
            ~df["outcome"].isin(VALID_OUTCOMES) | ~df["source"].isin(SOURCES),
        ),
    ]
    keep = pd.Series(True, index=df.index)
    for name, bad in checks:
        bad = bad & keep
        setattr(stats, name, int(bad.sum()))
        keep &= ~bad

    future = keep & df["created_date"].map(lambda d: d is not None and d > reference_date)
    stats.dropped_future_date = int(future.sum())
    keep &= ~future

    negative = keep & (df["budget_lakh"] < 0)
    stats.dropped_negative_budget = int(negative.sum())
    keep &= ~negative
    return df[keep].copy()


def remove_duplicates(df: pd.DataFrame, stats: CleaningStats) -> pd.DataFrame:
    """Keep one lead per person (same name + same phone), the earliest one."""
    ordered = df.sort_values(["created_date", "lead_id"], kind="mergesort")
    keys = ordered["customer_name"].str.lower() + "|" + ordered["phone"]
    duplicated = keys.duplicated(keep="first")
    stats.duplicates_removed = int(duplicated.sum())
    return ordered[~duplicated].copy()


def impute_budget(df: pd.DataFrame, stats: CleaningStats) -> pd.DataFrame:
    """Fill missing budgets with the median budget of the same car model."""
    out = df.copy()
    medians = out.groupby("car_model")["budget_lakh"].median().round(1)
    missing = out["budget_lakh"].isna()
    out["budget_imputed"] = missing.astype(int)
    if missing.any():
        out.loc[missing, "budget_lakh"] = out.loc[missing, "car_model"].map(medians).astype(float)
    stats.budget_imputed = int(missing.sum())
    stats.impute_medians = {model: float(value) for model, value in medians.items()}
    return out


def clean_leads(raw: pd.DataFrame, reference_date: date = REFERENCE_DATE) -> tuple[pd.DataFrame, CleaningStats]:
    """Run every cleaning step and return the clean leads table and the stats."""
    stats = CleaningStats(rows_in=len(raw))
    df = standardize_columns(raw, stats)
    df = drop_invalid_rows(df, reference_date, stats)
    df = remove_duplicates(df, stats)
    df = impute_budget(df, stats)
    int_columns = ["test_drive_booked", "num_followups", "days_since_last_contact", "finance_enquiry", "trade_in"]
    df[int_columns] = df[int_columns].astype(int)
    df["created_date"] = df["created_date"].map(lambda d: d.isoformat())
    df = df.sort_values("lead_id").reset_index(drop=True)
    stats.rows_out = len(df)
    return df[LEAD_COLUMNS], stats


def build_salespeople(seed: int = SEED) -> pd.DataFrame:
    """The 10 salespeople (S01-S10) with fake names, the same every run."""
    fake = Faker("en_IN")
    fake.seed_instance(seed)
    return pd.DataFrame(
        {"salesperson_id": SALESPERSON_IDS, "salesperson_name": [fake.name() for _ in SALESPERSON_IDS]}
    )


def format_report(stats: CleaningStats, raw_csv: Path, db_path: Path, reference_date: date) -> str:
    """Write the cleaning log as Markdown."""
    dropped_total = (
        stats.dropped_future_date
        + stats.dropped_negative_budget
        + stats.dropped_bad_phone
        + stats.dropped_bad_date
        + stats.dropped_unknown_model
        + stats.dropped_bad_outcome_or_source
    )
    lines = [
        "# Cleaning report",
        "",
        f"Input: `{raw_csv.name}` → output: `{db_path.name}` (tables `leads`, `salespeople`).",
        f"Snapshot date used for 'future' checks: {reference_date.isoformat()}.",
        "This file is written by `src/clean.py`; every number comes from that run.",
        "",
        "| Step | Rows | How |",
        "|---|---:|---|",
        f"| Rows read | {stats.rows_in} | |",
        f"| Phone numbers reformatted | {stats.phones_reformatted} | Removed +91 / 0 prefixes, spaces and dashes; stored as 10 digits |",
        f"| Car model spellings standardised | {stats.car_models_standardised} | Case- and space-insensitive match to the 6 model names |",
        f"| Invalid rows dropped: future created_date | {stats.dropped_future_date} | Date after the snapshot date |",
        f"| Invalid rows dropped: negative budget | {stats.dropped_negative_budget} | Budget below 0 |",
        f"| Invalid rows dropped: unreadable phone | {stats.dropped_bad_phone} | Not a 10-digit Indian mobile number |",
        f"| Invalid rows dropped: unreadable date | {stats.dropped_bad_date} | Could not parse created_date |",
        f"| Invalid rows dropped: unknown car model | {stats.dropped_unknown_model} | Not one of the 6 models |",
        f"| Invalid rows dropped: bad outcome or source | {stats.dropped_bad_outcome_or_source} | Not an allowed value |",
        f"| Duplicates removed | {stats.duplicates_removed} | Same name + same normalised phone; earliest lead kept |",
        f"| Missing budgets imputed | {stats.budget_imputed} | Median budget of the same car model; `budget_imputed = 1` |",
        f"| Rows written to `leads` | {stats.rows_out} | {stats.rows_in} read − {dropped_total} invalid − {stats.duplicates_removed} duplicates |",
        "",
        "## Medians used for imputation (lakh)",
        "",
        "| Car model | Median budget |",
        "|---|---:|",
    ]
    lines += [f"| {model} | {value:.1f} |" for model, value in sorted(stats.impute_medians.items())]
    return "\n".join(lines) + "\n"


def run_cleaning(
    raw_csv: Path = RAW_LEADS_CSV,
    db_path: Path = DB_PATH,
    report_path: Path = RESULTS_DIR / "cleaning_report.md",
    reference_date: date = REFERENCE_DATE,
) -> CleaningStats:
    """Read the raw CSV, clean it, write the database and the report."""
    raw = pd.read_csv(raw_csv, dtype={"phone": str, "lead_id": str, "salesperson_id": str})
    leads, stats = clean_leads(raw, reference_date)
    create_database(db_path, leads, build_salespeople())
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(format_report(stats, Path(raw_csv), Path(db_path), reference_date), encoding="utf-8")
    return stats


def main() -> None:
    """Command line entry point."""
    if hasattr(sys.stdout, "reconfigure"):  # Windows cannot print the report's arrows when output is redirected
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    stats = run_cleaning()
    report = RESULTS_DIR / "cleaning_report.md"
    print(report.read_text(encoding="utf-8"))
    print(f"Database written: {DB_PATH} ({stats.rows_out} leads)")


if __name__ == "__main__":
    main()
