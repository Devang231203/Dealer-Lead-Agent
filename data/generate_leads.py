"""Generate a realistic synthetic dataset of car-dealership leads in India.

Output: data/raw_leads.csv with 5,000 rows. Seed 42, so every run gives the
same file.

All dates are relative to the snapshot date REFERENCE_DATE (2026-12-17, set in
src/config.py), so the data does not change with the day the script is run.

Generating rules
----------------
1. 4,850 unique leads are created, then 150 duplicates are added (5,000 rows).
2. created_date: uniform over the 180 days up to the snapshot date.
3. source, with these weights: google_ads 0.25, meta_ads 0.22, website 0.18,
   dealer_portal 0.12, walk_in 0.12, referral 0.11.
4. car_model: one of 6 invented models (Zippa Hatch, Kito Hatch, Ravena Sedan,
   Solace Sedan, Terra SUV, Vantor SUV). budget_lakh is drawn from a normal
   distribution around the model's price (for example Zippa Hatch ~5.5 lakh,
   Vantor SUV ~22 lakh), at least 3.0 lakh.
5. city: Mumbai, Delhi, Bengaluru, Pune, Ahmedabad or Hyderabad (uniform).
6. test_drive_booked: chance depends on source (walk_in 55%, referral 45%,
   website and dealer_portal 30%, google_ads 22%, meta_ads 18%).
7. finance_enquiry: 35% of leads. trade_in: 20% of leads.
8. days_since_last_contact: exponential with mean 15 days, never more than
   the lead's age.
9. num_followups: Poisson with mean 0.8 + age_in_days / 40, at most 12.
10. salesperson_id: S01 to S10, uniform. Each salesperson has a small fixed
    skill effect (S01 +0.35 down to S10 -0.35 on the log-odds scale).

Outcome (bought / not_bought)
-----------------------------
log-odds = intercept
           + 1.4 * test_drive_booked
           + 0.9 * finance_enquiry
           + source effect (referral +1.0, walk_in +0.8, website +0.2,
                            dealer_portal 0.0, google_ads -0.2, meta_ads -0.4)
           + 0.3 * trade_in
           + 0.08 * min(num_followups, 6)
           - 0.045 * days_since_last_contact
           + salesperson skill effect
           + random noise, normal with standard deviation 0.6
The intercept is solved so the average purchase probability is 10%. Each
lead then buys with its own probability, so the outcome is noisy and not
perfectly predictable.

Planted data problems (fixed later by src/clean.py)
---------------------------------------------------
1. Duplicates: 150 leads (3%) are copied as a second enquiry from the same
   person: same name and details, a new lead_id, the phone written in a
   different format (for example "09876543210" instead of "+91 98765 43210"),
   and a created_date 0-3 days after the original.
2. Missing budget: 5% of rows (250) have an empty budget_lakh.
3. Inconsistent car model spellings: 12% of rows (600) use a variant such as
   "terra suv", "TERRA SUV", "TerraSUV", "Terra  SUV" or " Terra SUV ".
4. Impossible values: 20 rows have a negative budget_lakh and 15 rows have a
   created_date 1-30 days after the snapshot date (in the future).
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from faker import Faker

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.config import (  # noqa: E402
    CAR_MODELS,
    CITIES,
    RAW_LEADS_CSV,
    REFERENCE_DATE,
    SALESPERSON_IDS,
    SEED,
)

SOURCE_WEIGHTS: dict[str, float] = {
    "google_ads": 0.25,
    "meta_ads": 0.22,
    "website": 0.18,
    "dealer_portal": 0.12,
    "walk_in": 0.12,
    "referral": 0.11,
}
SOURCE_EFFECT: dict[str, float] = {
    "referral": 1.0,
    "walk_in": 0.8,
    "website": 0.2,
    "dealer_portal": 0.0,
    "google_ads": -0.2,
    "meta_ads": -0.4,
}
TEST_DRIVE_RATE: dict[str, float] = {
    "walk_in": 0.55,
    "referral": 0.45,
    "website": 0.30,
    "dealer_portal": 0.30,
    "google_ads": 0.22,
    "meta_ads": 0.18,
}
SALESPERSON_SKILL: dict[str, float] = dict(
    zip(SALESPERSON_IDS, [0.35, 0.25, 0.15, 0.05, 0.0, 0.0, -0.05, -0.15, -0.25, -0.35])
)

TARGET_BOUGHT_RATE = 0.10
HISTORY_DAYS = 180
COLUMNS = [
    "lead_id",
    "customer_name",
    "phone",
    "created_date",
    "source",
    "car_model",
    "budget_lakh",
    "city",
    "test_drive_booked",
    "num_followups",
    "days_since_last_contact",
    "finance_enquiry",
    "trade_in",
    "salesperson_id",
    "outcome",
]


def sigmoid(x: np.ndarray) -> np.ndarray:
    """Logistic function: turns log-odds into probabilities."""
    return 1.0 / (1.0 + np.exp(-x))


def solve_intercept(log_odds: np.ndarray, target_rate: float) -> float:
    """Find the intercept that makes the mean probability equal target_rate (bisection)."""
    low, high = -20.0, 10.0
    for _ in range(100):
        mid = (low + high) / 2
        if sigmoid(mid + log_odds).mean() > target_rate:
            high = mid
        else:
            low = mid
    return (low + high) / 2


def make_phone_digits(rng: np.random.Generator) -> str:
    """Return a random 10-digit Indian mobile number (starts with 6-9)."""
    first = str(rng.integers(6, 10))
    rest = "".join(str(d) for d in rng.integers(0, 10, size=9))
    return first + rest


def format_phone(digits: str) -> str:
    """Standard display format used for original leads: +91 XXXXX XXXXX."""
    return f"+91 {digits[:5]} {digits[5:]}"


def alternative_phone_format(digits: str, rng: np.random.Generator) -> str:
    """Write the same number in a different format (used for planted duplicates)."""
    formats = [
        digits,
        "0" + digits,
        f"+91-{digits[:5]}-{digits[5:]}",
        "91" + digits,
        f"{digits[:5]} {digits[5:]}",
        "+91" + digits,
    ]
    return formats[int(rng.integers(len(formats)))]


def misspell_model(name: str, rng: np.random.Generator) -> str:
    """Return an inconsistent spelling of a car model name (never the canonical one)."""
    brand, segment = name.split(" ")
    variants = [
        name.lower(),
        name.upper(),
        name.replace(" ", ""),
        name.replace(" ", "  "),
        name.lower().replace(" ", ""),
        f" {name} ",
        f"{brand} {segment.lower()}",
    ]
    variants = [v for v in variants if v != name]
    return variants[int(rng.integers(len(variants)))]


def build_unique_leads(n: int, rng: np.random.Generator, fake: Faker, reference_date: date) -> pd.DataFrame:
    """Create n unique leads with all features except outcome."""
    sources = list(SOURCE_WEIGHTS)
    source = rng.choice(sources, size=n, p=list(SOURCE_WEIGHTS.values()))
    age_days = rng.integers(0, HISTORY_DAYS, size=n)
    models = list(CAR_MODELS)
    car_model = rng.choice(models, size=n)
    means = np.array([CAR_MODELS[m][1] for m in car_model])
    sds = np.array([CAR_MODELS[m][2] for m in car_model])
    budget = np.round(np.maximum(3.0, rng.normal(means, sds)), 1)
    test_drive_p = np.array([TEST_DRIVE_RATE[s] for s in source])
    days_since = np.minimum(age_days, np.round(rng.exponential(15.0, size=n)).astype(int))
    followups = np.minimum(12, rng.poisson(0.8 + age_days / 40.0))
    digits = [make_phone_digits(rng) for _ in range(n)]
    return pd.DataFrame(
        {
            "customer_name": [fake.name() for _ in range(n)],
            "phone": [format_phone(d) for d in digits],
            "phone_digits": digits,
            "created_date": [reference_date - timedelta(days=int(a)) for a in age_days],
            "source": source,
            "car_model": car_model,
            "budget_lakh": budget,
            "city": rng.choice(CITIES, size=n),
            "test_drive_booked": (rng.random(n) < test_drive_p).astype(int),
            "num_followups": followups.astype(int),
            "days_since_last_contact": days_since.astype(int),
            "finance_enquiry": (rng.random(n) < 0.35).astype(int),
            "trade_in": (rng.random(n) < 0.20).astype(int),
            "salesperson_id": rng.choice(SALESPERSON_IDS, size=n),
        }
    )


def add_outcome(df: pd.DataFrame, rng: np.random.Generator, target_rate: float = TARGET_BOUGHT_RATE) -> pd.DataFrame:
    """Draw bought / not_bought from the log-odds rules in the module docstring."""
    log_odds = (
        1.4 * df["test_drive_booked"]
        + 0.9 * df["finance_enquiry"]
        + df["source"].map(SOURCE_EFFECT)
        + 0.3 * df["trade_in"]
        + 0.08 * np.minimum(df["num_followups"], 6)
        - 0.045 * df["days_since_last_contact"]
        + df["salesperson_id"].map(SALESPERSON_SKILL)
        + rng.normal(0.0, 0.6, size=len(df))
    ).to_numpy(dtype=float)
    intercept = solve_intercept(log_odds, target_rate)
    probability = sigmoid(intercept + log_odds)
    bought = rng.random(len(df)) < probability
    out = df.copy()
    out["outcome"] = np.where(bought, "bought", "not_bought")
    return out


def add_duplicates(df: pd.DataFrame, n_duplicates: int, rng: np.random.Generator, reference_date: date) -> pd.DataFrame:
    """Append n_duplicates repeat enquiries from existing customers (different phone format)."""
    picks = rng.choice(len(df), size=n_duplicates, replace=False)
    dups = df.iloc[picks].copy()
    dups["phone"] = [alternative_phone_format(d, rng) for d in dups["phone_digits"]]
    shifts = rng.integers(0, 4, size=n_duplicates)
    new_dates = [min(reference_date, d + timedelta(days=int(s))) for d, s in zip(dups["created_date"], shifts)]
    dups["created_date"] = new_dates
    ages = np.array([(reference_date - d).days for d in new_dates])
    dups["days_since_last_contact"] = np.minimum(dups["days_since_last_contact"].to_numpy(copy=True), ages)
    return pd.concat([df, dups], ignore_index=True)


def assign_lead_ids(df: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    """Order leads by created_date (random order within a day) and number them L00001..."""
    shuffled = df.iloc[rng.permutation(len(df))]
    ordered = shuffled.sort_values("created_date", kind="mergesort").reset_index(drop=True)
    ordered.insert(0, "lead_id", [f"L{i:05d}" for i in range(1, len(ordered) + 1)])
    return ordered


def plant_problems(df: pd.DataFrame, rng: np.random.Generator, reference_date: date) -> tuple[pd.DataFrame, dict[str, int]]:
    """Add missing budgets, model misspellings, negative budgets and future dates."""
    out = df.copy()
    total = len(out)
    n_missing = round(0.05 * total)
    n_negative = max(1, round(0.004 * total))
    n_future = max(1, round(0.003 * total))
    n_spelling = round(0.12 * total)

    budget_rows = rng.permutation(total)
    missing_rows = budget_rows[:n_missing]
    negative_rows = budget_rows[n_missing : n_missing + n_negative]
    budget = out["budget_lakh"].astype(float).to_numpy(copy=True)
    budget[missing_rows] = np.nan
    budget[negative_rows] = -budget[negative_rows]
    out["budget_lakh"] = budget

    spelling_rows = rng.choice(total, size=n_spelling, replace=False)
    models = out["car_model"].to_numpy(dtype=object, copy=True)
    for row in spelling_rows:
        models[row] = misspell_model(models[row], rng)
    out["car_model"] = models

    future_rows = rng.choice(total, size=n_future, replace=False)
    dates = out["created_date"].to_numpy(dtype=object, copy=True)
    for row in future_rows:
        dates[row] = reference_date + timedelta(days=int(rng.integers(1, 31)))
    out["created_date"] = dates

    counts = {
        "missing_budget": int(n_missing),
        "negative_budget": int(n_negative),
        "future_created_date": int(n_future),
        "misspelled_car_model": int((~out["car_model"].isin(list(CAR_MODELS))).sum()),
    }
    return out, counts


def generate_leads(
    n_unique: int = 4850,
    n_duplicates: int = 150,
    seed: int = SEED,
    reference_date: date = REFERENCE_DATE,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Build the full raw dataset and return it with the count of each planted problem."""
    rng = np.random.default_rng(seed)
    fake = Faker("en_IN")
    fake.seed_instance(seed)
    leads = build_unique_leads(n_unique, rng, fake, reference_date)
    leads = add_outcome(leads, rng)
    leads = add_duplicates(leads, n_duplicates, rng, reference_date)
    leads = assign_lead_ids(leads, rng)
    leads, counts = plant_problems(leads, rng, reference_date)
    counts = {"duplicates": int(n_duplicates), **counts}
    leads["created_date"] = [d.isoformat() for d in leads["created_date"]]
    return leads[COLUMNS], counts


def summarize(df: pd.DataFrame, counts: dict[str, int]) -> str:
    """Short text summary: row count, bought rate and planted problem counts."""
    bought_rate = (df["outcome"] == "bought").mean()
    lines = [
        f"Rows: {len(df)}",
        f"Bought rate: {bought_rate:.1%}",
        "Planted problems:",
    ]
    lines += [f"  {name}: {value}" for name, value in counts.items()]
    return "\n".join(lines)


def main(output_path: Path = RAW_LEADS_CSV) -> None:
    """Generate the dataset, save it to CSV and print a summary."""
    df, counts = generate_leads()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False)
    print(f"Saved {output_path}")
    print(summarize(df, counts))


if __name__ == "__main__":
    main()
