# Model notes

Written by `src/model.py` from `results/metrics.json`. All numbers come from that run.

## Which model was chosen

The models were compared on a validation set: the newest 771 of the training leads (2026-10-14 to 2026-11-11), after fitting on the older 3083. **Logistic regression** had the higher validation AUC-ROC (0.732 against 0.710 for XGBoost), so it was chosen. The test set was not used for the choice.

## Test results

Both models were then refitted on all training leads and measured on the test set.

- Test set: the newest 963 leads (2026-11-11 to 2026-12-17); training set: the oldest 3854 leads. Buy rate in test: 9.8%.

| Method | AUC-ROC | Precision at top 100 | Brier score |
|---|---:|---:|---:|
| Baseline (newest first) | 0.540 | 0.16 | – |
| Logistic regression | 0.752 | 0.36 | 0.0792 |
| XGBoost | 0.722 | 0.29 | 0.0838 |

Test AUC-ROC of the chosen model (Logistic regression) minus the recency baseline: +0.211; minus XGBoost: +0.030. Among its top 100 leads, 36% bought, against 16% for the baseline and 10% if leads were picked at random.

Calibration (Logistic regression): average predicted probability 0.119 vs observed buy rate 0.098; the largest gap between predicted and observed rate in any of the 5 bins is 0.044.

## Leakage decisions

Every column was checked: is it known at the moment a salesperson decides whom to call?

Not used as features:

- `lead_id`: Identifier only; carries no information about buying.
- `customer_name`: Identifier; using names would be meaningless and unfair.
- `phone`: Identifier only.
- `created_date`: Used for the time split and the recency baseline. Not a feature: test leads are all newer than training leads, so lead age would only teach the model the split.
- `budget_imputed`: Cleaning flag, not customer behaviour.
- `outcome`: The target. Recorded after the decision, so it can never be a feature.

Used: `budget_lakh`, `test_drive_booked`, `num_followups`, `days_since_last_contact`, `finance_enquiry`, `trade_in`, `source`, `car_model`, `city`, `salesperson_id`.

## What the model cannot do

- **It was trained on synthetic data whose rules I wrote** (`data/generate_leads.py`). It learned those rules back; it says nothing about how real Indian car buyers behave. Real accuracy is unknown until it is trained and tested on real dealer data.
- It ranks leads; it does not explain causes. A high score does not mean a call will cause a sale.
- It only sees the columns in the leads table: no call notes, no prices offered, no competitor quotes, no customer income.
- Probabilities are calibrated only for this data. A new dealer, city mix or season would need re-checking.
- The saved model is the one trained on the oldest 80% (the one evaluated above), not refitted on all data.
