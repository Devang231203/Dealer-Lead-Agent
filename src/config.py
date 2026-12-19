"""Project-wide paths and constants.

Every script imports its paths and its random seed from here, so the project
has one place that says where things live.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

ROOT_DIR: Path = Path(__file__).resolve().parents[1]

DATA_DIR: Path = ROOT_DIR / "data"
RAW_LEADS_CSV: Path = DATA_DIR / "raw_leads.csv"
DB_PATH: Path = DATA_DIR / "leads.db"
SAMPLE_ADS_CSV: Path = DATA_DIR / "sample_ads.csv"

MODELS_DIR: Path = ROOT_DIR / "models"
MODEL_PATH: Path = MODELS_DIR / "lead_scorer.pkl"

RESULTS_DIR: Path = ROOT_DIR / "results"
LOGS_DIR: Path = ROOT_DIR / "logs"
ENV_PATH: Path = ROOT_DIR / ".env"

# One seed everywhere, so every result can be reproduced.
SEED: int = 42

# The data is a snapshot taken on this date. "Today", "days since last contact"
# and "future dates" are all measured against it, so results do not change
# depending on the day the scripts are run.
REFERENCE_DATE: date = date(2026, 12, 17)

SOURCES: list[str] = ["google_ads", "meta_ads", "website", "walk_in", "referral", "dealer_portal"]
CITIES: list[str] = ["Mumbai", "Delhi", "Bengaluru", "Pune", "Ahmedabad", "Hyderabad"]
SALESPERSON_IDS: list[str] = [f"S{i:02d}" for i in range(1, 11)]

# Six invented car models: name -> (segment, mean budget in lakh, budget std dev).
CAR_MODELS: dict[str, tuple[str, float, float]] = {
    "Zippa Hatch": ("hatchback", 5.5, 0.9),
    "Kito Hatch": ("hatchback", 7.0, 1.1),
    "Ravena Sedan": ("sedan", 10.0, 1.5),
    "Solace Sedan": ("sedan", 13.0, 1.8),
    "Terra SUV": ("suv", 16.0, 2.4),
    "Vantor SUV": ("suv", 22.0, 3.0),
}
