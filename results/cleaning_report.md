# Cleaning report

Input: `raw_leads.csv` → output: `leads.db` (tables `leads`, `salespeople`).
Snapshot date used for 'future' checks: 2026-12-17.
This file is written by `src/clean.py`; every number comes from that run.

| Step | Rows | How |
|---|---:|---|
| Rows read | 5000 | |
| Phone numbers reformatted | 4977 | Removed +91 / 0 prefixes, spaces and dashes; stored as 10 digits |
| Car model spellings standardised | 600 | Case- and space-insensitive match to the 6 model names |
| Invalid rows dropped: future created_date | 15 | Date after the snapshot date |
| Invalid rows dropped: negative budget | 19 | Budget below 0 |
| Invalid rows dropped: unreadable phone | 0 | Not a 10-digit Indian mobile number |
| Invalid rows dropped: unreadable date | 0 | Could not parse created_date |
| Invalid rows dropped: unknown car model | 0 | Not one of the 6 models |
| Invalid rows dropped: bad outcome or source | 0 | Not an allowed value |
| Duplicates removed | 149 | Same name + same normalised phone; earliest lead kept |
| Missing budgets imputed | 241 | Median budget of the same car model; `budget_imputed = 1` |
| Rows written to `leads` | 4817 | 5000 read − 34 invalid − 149 duplicates |

## Medians used for imputation (lakh)

| Car model | Median budget |
|---|---:|
| Kito Hatch | 6.9 |
| Ravena Sedan | 10.0 |
| Solace Sedan | 12.9 |
| Terra SUV | 16.0 |
| Vantor SUV | 21.7 |
| Zippa Hatch | 5.5 |
