"""Train and evaluate a model that predicts whether a lead will buy.

Steps:
1. Time-based split: train on the oldest 80% of leads (by created_date), test
   on the newest 20%. No random split, so the test looks like "the future".
2. Leakage review: every column is listed with whether it is known at the
   moment a salesperson decides whom to call. Only known columns are used.
3. Baseline: rank leads by recency only (newest first).
4. Model choice: logistic regression and XGBoost are fitted on the older part of
   the training leads and compared on the newest 20% of them (the validation
   set). The higher validation AUC-ROC wins. The test set plays no part in it.
5. Final check: both models are refitted on all training leads and measured once
   on the test set: AUC-ROC, precision at top 100 and a calibration check.
6. Saves results/metrics.json, models/lead_scorer.pkl (the chosen model) and
   results/model_notes.md.

Run: python src/model.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from xgboost import XGBClassifier

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import DB_PATH, MODEL_PATH, RESULTS_DIR, SEED  # noqa: E402
from src.db import read_table  # noqa: E402

NUMERIC_FEATURES: list[str] = [
    "budget_lakh",
    "test_drive_booked",
    "num_followups",
    "days_since_last_contact",
    "finance_enquiry",
    "trade_in",
]
CATEGORICAL_FEATURES: list[str] = ["source", "car_model", "city", "salesperson_id"]
FEATURES: list[str] = NUMERIC_FEATURES + CATEGORICAL_FEATURES
TOP_K = 100

# Leakage review: is each column known when a salesperson decides whom to call?
LEAKAGE_REVIEW: list[dict[str, Any]] = [
    {"column": "lead_id", "known_at_decision": True, "used": False,
     "reason": "Identifier only; carries no information about buying."},
    {"column": "customer_name", "known_at_decision": True, "used": False,
     "reason": "Identifier; using names would be meaningless and unfair."},
    {"column": "phone", "known_at_decision": True, "used": False,
     "reason": "Identifier only."},
    {"column": "created_date", "known_at_decision": True, "used": False,
     "reason": "Used for the time split and the recency baseline. Not a feature: test leads are all newer than "
               "training leads, so lead age would only teach the model the split."},
    {"column": "source", "known_at_decision": True, "used": True, "reason": "Known when the enquiry arrives."},
    {"column": "car_model", "known_at_decision": True, "used": True, "reason": "Known when the enquiry arrives."},
    {"column": "budget_lakh", "known_at_decision": True, "used": True,
     "reason": "Stated by the customer at enquiry; missing values were imputed by model median during cleaning."},
    {"column": "budget_imputed", "known_at_decision": True, "used": False,
     "reason": "Cleaning flag, not customer behaviour."},
    {"column": "city", "known_at_decision": True, "used": True, "reason": "Known when the enquiry arrives."},
    {"column": "test_drive_booked", "known_at_decision": True, "used": True,
     "reason": "Known before the decision (a booking already made)."},
    {"column": "num_followups", "known_at_decision": True, "used": True,
     "reason": "Follow-ups made so far. Risk in real CRM data: calls logged after a sale would leak the outcome; "
               "in this synthetic data it is generated before the outcome."},
    {"column": "days_since_last_contact", "known_at_decision": True, "used": True,
     "reason": "Known today. Same real-world risk as num_followups (contact may stop after a sale); "
               "generated before the outcome here."},
    {"column": "finance_enquiry", "known_at_decision": True, "used": True, "reason": "Known before the decision."},
    {"column": "trade_in", "known_at_decision": True, "used": True, "reason": "Known before the decision."},
    {"column": "salesperson_id", "known_at_decision": True, "used": True,
     "reason": "Assigned when the lead arrives."},
    {"column": "outcome", "known_at_decision": False, "used": False,
     "reason": "The target. Recorded after the decision, so it can never be a feature."},
]


@dataclass
class TrainingResult:
    """Everything produced by one training run."""

    metrics: dict[str, Any]
    best_name: str
    pipelines: dict[str, Pipeline]


def load_leads(db_path: Path = DB_PATH) -> pd.DataFrame:
    """Load the leads table with created_date parsed and a 0/1 'bought' column."""
    df = read_table(db_path, "leads")
    df["created_date"] = pd.to_datetime(df["created_date"])
    df["bought"] = (df["outcome"] == "bought").astype(int)
    return df


def time_split(df: pd.DataFrame, train_frac: float = 0.8) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Oldest train_frac of leads for training, newest rest for testing (ties broken by lead_id)."""
    ordered = df.sort_values(["created_date", "lead_id"], kind="mergesort").reset_index(drop=True)
    cut = int(round(len(ordered) * train_frac))
    return ordered.iloc[:cut].copy(), ordered.iloc[cut:].copy()


def prepare_features(df: pd.DataFrame) -> pd.DataFrame:
    """Select the model features with consistent types."""
    X = df[FEATURES].copy()
    X[NUMERIC_FEATURES] = X[NUMERIC_FEATURES].apply(pd.to_numeric, errors="coerce").astype(float)
    X[CATEGORICAL_FEATURES] = X[CATEGORICAL_FEATURES].astype(object)
    return X


def recency_scores(df: pd.DataFrame) -> np.ndarray:
    """Baseline score: newer leads get higher scores (days since 1970)."""
    dates = pd.to_datetime(df["created_date"])
    return ((dates - pd.Timestamp("1970-01-01")).dt.days).to_numpy(dtype=float)


def precision_at_k(y_true: np.ndarray, scores: np.ndarray, k: int = TOP_K) -> float:
    """Share of buyers among the k highest-scored leads (ties keep input order)."""
    y = np.asarray(y_true)
    k = min(k, len(y))
    order = np.argsort(-np.asarray(scores, dtype=float), kind="mergesort")[:k]
    return float(y[order].mean())


def calibration_check(y_true: np.ndarray, probs: np.ndarray, n_bins: int = 5) -> dict[str, Any]:
    """Compare predicted probabilities with observed buy rates in equal-size bins."""
    observed, predicted = calibration_curve(y_true, probs, n_bins=n_bins, strategy="quantile")
    bins = [
        {"mean_predicted": round(float(p), 4), "observed_rate": round(float(o), 4)}
        for p, o in zip(predicted, observed)
    ]
    return {
        "brier_score": round(float(brier_score_loss(y_true, probs)), 4),
        "mean_predicted": round(float(np.mean(probs)), 4),
        "observed_rate": round(float(np.mean(y_true)), 4),
        "max_abs_gap": round(float(np.max(np.abs(predicted - observed))), 4),
        "bins": bins,
    }


def build_preprocessor(scale_numeric: bool) -> ColumnTransformer:
    """Impute and (optionally) scale numeric columns; impute and one-hot categorical columns."""
    numeric_steps: list[tuple[str, Any]] = [("impute", SimpleImputer(strategy="median"))]
    if scale_numeric:
        numeric_steps.append(("scale", StandardScaler()))
    categorical = Pipeline(
        [
            ("impute", SimpleImputer(strategy="most_frequent")),
            ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
        ]
    )
    return ColumnTransformer(
        [("num", Pipeline(numeric_steps), NUMERIC_FEATURES), ("cat", categorical, CATEGORICAL_FEATURES)]
    )


def build_logistic() -> Pipeline:
    """Logistic regression pipeline."""
    return Pipeline(
        [("prep", build_preprocessor(scale_numeric=True)),
         ("model", LogisticRegression(max_iter=2000, random_state=SEED))]
    )


def build_xgboost() -> Pipeline:
    """XGBoost pipeline (small, regularised trees; single thread for reproducibility)."""
    model = XGBClassifier(
        n_estimators=300,
        max_depth=3,
        learning_rate=0.05,
        subsample=0.9,
        colsample_bytree=0.9,
        random_state=SEED,
        n_jobs=1,
        eval_metric="logloss",
    )
    return Pipeline([("prep", build_preprocessor(scale_numeric=False)), ("model", model)])


def score_metrics(y_true: np.ndarray, scores: np.ndarray) -> dict[str, float]:
    """AUC-ROC and precision at top K for any score."""
    return {
        "auc_roc": round(float(roc_auc_score(y_true, scores)), 4),
        f"precision_at_{TOP_K}": round(precision_at_k(y_true, scores, TOP_K), 4),
    }


def build_candidates() -> dict[str, Pipeline]:
    """Fresh, unfitted copies of the models to compare."""
    return {"logistic_regression": build_logistic(), "xgboost": build_xgboost()}


def select_model(train: pd.DataFrame) -> tuple[str, dict[str, Any]]:
    """Choose the model on a validation set: the newest 20% of the training leads.

    Takes only the training leads, so the test set cannot influence the choice.
    Returns the chosen name and the validation metrics.
    """
    fit, validation = time_split(train)
    y_validation = validation["bought"].to_numpy()
    scores: dict[str, Any] = {}
    for name, pipeline in build_candidates().items():
        pipeline.fit(prepare_features(fit), fit["bought"].to_numpy())
        probs = pipeline.predict_proba(prepare_features(validation))[:, 1]
        scores[name] = score_metrics(y_validation, probs)
    best_name = max(scores, key=lambda n: scores[n]["auc_roc"])
    details = {
        "n_fit": int(len(fit)),
        "n_validation": int(len(validation)),
        "validation_period": [str(validation["created_date"].min().date()),
                              str(validation["created_date"].max().date())],
        **scores,
    }
    return best_name, details


def train_and_evaluate(df: pd.DataFrame) -> TrainingResult:
    """Choose the model on validation data, refit on all training data, then measure on the test set."""
    train, test = time_split(df)
    best_name, validation = select_model(train)
    y_train, y_test = train["bought"].to_numpy(), test["bought"].to_numpy()
    X_train, X_test = prepare_features(train), prepare_features(test)

    metrics: dict[str, Any] = {
        "data": {
            "n_leads": int(len(df)),
            "n_train": int(len(train)),
            "n_test": int(len(test)),
            "train_period": [str(train["created_date"].min().date()), str(train["created_date"].max().date())],
            "test_period": [str(test["created_date"].min().date()), str(test["created_date"].max().date())],
            "train_bought_rate": round(float(y_train.mean()), 4),
            "test_bought_rate": round(float(y_test.mean()), 4),
            "split": "time-based: oldest 80% train, newest 20% test",
        },
        "features_used": FEATURES,
        "leakage_review": LEAKAGE_REVIEW,
        "validation": validation,
        "baseline_recency": score_metrics(y_test, recency_scores(test)),
    }

    pipelines = build_candidates()
    for name, pipeline in pipelines.items():
        pipeline.fit(X_train, y_train)
        probs = pipeline.predict_proba(X_test)[:, 1]
        metrics[name] = {**score_metrics(y_test, probs), "calibration": calibration_check(y_test, probs)}

    metrics["best_model"] = best_name
    metrics["selection_rule"] = "highest AUC-ROC on the validation set (newest 20% of the training leads)"
    metrics["seed"] = SEED
    metrics["k"] = TOP_K
    return TrainingResult(metrics=metrics, best_name=best_name, pipelines=pipelines)


def save_model(pipeline: Pipeline, name: str, path: Path = MODEL_PATH) -> None:
    """Save the model with the feature list it expects."""
    path.parent.mkdir(parents=True, exist_ok=True)
    bundle = {
        "pipeline": pipeline,
        "model_name": name,
        "features": FEATURES,
        "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seed": SEED,
    }
    joblib.dump(bundle, path)


def load_model(path: Path = MODEL_PATH) -> dict[str, Any]:
    """Load the saved model bundle."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Model not found: {path}. Run python src/model.py first.")
    return joblib.load(path)


def predict_proba(bundle: dict[str, Any], leads: pd.DataFrame) -> np.ndarray:
    """Buy probability (0-1) for each row of a leads DataFrame."""
    if leads.empty:
        return np.array([], dtype=float)
    return bundle["pipeline"].predict_proba(prepare_features(leads))[:, 1]


def format_model_notes(metrics: dict[str, Any]) -> str:
    """Plain-English notes built only from the metrics dictionary."""
    k = metrics["k"]
    p_key = f"precision_at_{k}"
    base = metrics["baseline_recency"]
    lr, xgb = metrics["logistic_regression"], metrics["xgboost"]
    best = metrics["best_model"]
    other = "xgboost" if best == "logistic_regression" else "logistic_regression"
    pretty = {"logistic_regression": "Logistic regression", "xgboost": "XGBoost"}
    data = metrics["data"]
    val = metrics["validation"]
    dropped = [row for row in metrics["leakage_review"] if not row["used"]]

    lines = [
        "# Model notes",
        "",
        "Written by `src/model.py` from `results/metrics.json`. All numbers come from that run.",
        "",
        "## Which model was chosen",
        "",
        f"The models were compared on a validation set: the newest {val['n_validation']} of the training leads "
        f"({val['validation_period'][0]} to {val['validation_period'][1]}), after fitting on the older {val['n_fit']}. "
        f"**{pretty[best]}** had the higher validation AUC-ROC ({val[best]['auc_roc']:.3f} against "
        f"{val[other]['auc_roc']:.3f} for {pretty[other]}), so it was chosen. The test set was not used for the choice.",
        "",
        "## Test results",
        "",
        "Both models were then refitted on all training leads and measured on the test set.",
        "",
        f"- Test set: the newest {data['n_test']} leads ({data['test_period'][0]} to {data['test_period'][1]}); "
        f"training set: the oldest {data['n_train']} leads. Buy rate in test: {data['test_bought_rate']:.1%}.",
        "",
        f"| Method | AUC-ROC | Precision at top {k} | Brier score |",
        "|---|---:|---:|---:|",
        f"| Baseline (newest first) | {base['auc_roc']:.3f} | {base[p_key]:.2f} | – |",
        f"| Logistic regression | {lr['auc_roc']:.3f} | {lr[p_key]:.2f} | {lr['calibration']['brier_score']:.4f} |",
        f"| XGBoost | {xgb['auc_roc']:.3f} | {xgb[p_key]:.2f} | {xgb['calibration']['brier_score']:.4f} |",
        "",
        f"Test AUC-ROC of the chosen model ({pretty[best]}) minus the recency baseline: "
        f"{metrics[best]['auc_roc'] - base['auc_roc']:+.3f}; minus {pretty[other]}: "
        f"{metrics[best]['auc_roc'] - metrics[other]['auc_roc']:+.3f}. Among its top {k} leads, "
        f"{metrics[best][p_key]:.0%} bought, against {base[p_key]:.0%} for the baseline and "
        f"{data['test_bought_rate']:.0%} if leads were picked at random.",
        "",
        f"Calibration ({pretty[best]}): average predicted probability {metrics[best]['calibration']['mean_predicted']:.3f} "
        f"vs observed buy rate {metrics[best]['calibration']['observed_rate']:.3f}; the largest gap between predicted "
        f"and observed rate in any of the 5 bins is {metrics[best]['calibration']['max_abs_gap']:.3f}.",
        "",
        "## Leakage decisions",
        "",
        "Every column was checked: is it known at the moment a salesperson decides whom to call?",
        "",
        "Not used as features:",
        "",
    ]
    lines += [f"- `{row['column']}`: {row['reason']}" for row in dropped]
    lines += [
        "",
        "Used: " + ", ".join(f"`{c}`" for c in metrics["features_used"]) + ".",
        "",
        "## What the model cannot do",
        "",
        "- **It was trained on synthetic data whose rules I wrote** (`data/generate_leads.py`). It learned those rules "
        "back; it says nothing about how real Indian car buyers behave. Real accuracy is unknown until it is trained "
        "and tested on real dealer data.",
        "- It ranks leads; it does not explain causes. A high score does not mean a call will cause a sale.",
        "- It only sees the columns in the leads table: no call notes, no prices offered, no competitor quotes, "
        "no customer income.",
        "- Probabilities are calibrated only for this data. A new dealer, city mix or season would need re-checking.",
        "- The saved model is the one trained on the oldest 80% (the one evaluated above), not refitted on all data.",
    ]
    return "\n".join(lines) + "\n"


def run_training(
    db_path: Path = DB_PATH,
    model_path: Path = MODEL_PATH,
    results_dir: Path = RESULTS_DIR,
) -> dict[str, Any]:
    """Train, evaluate, save the best model, metrics.json and model_notes.md."""
    df = load_leads(db_path)
    result = train_and_evaluate(df)
    save_model(result.pipelines[result.best_name], result.best_name, model_path)
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "metrics.json").write_text(json.dumps(result.metrics, indent=2), encoding="utf-8")
    (results_dir / "model_notes.md").write_text(format_model_notes(result.metrics), encoding="utf-8")
    return result.metrics


def main() -> None:
    """Command line entry point: train and print metrics.json."""
    run_training()
    print((RESULTS_DIR / "metrics.json").read_text(encoding="utf-8"))
    print(f"Best model saved to {MODEL_PATH}")


if __name__ == "__main__":
    main()
