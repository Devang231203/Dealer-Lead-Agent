# Dealer Lead Agent

An AI agent that tells a car dealership's sales team which enquiries (leads) to call today, and explains why.
It runs only on free LLMs.

## 1. The problem

A dealership gets enquiries from many places: Google and Meta ads, its website, dealer portals, walk-ins and
referrals. The sales team cannot call every lead every day, and leads go cold quickly. This project scores
every open lead with a machine-learning model. An LLM agent then checks the lead database with tools and
returns a short, ranked call list, with a reason for each lead based on the data.

## 2. Demo

![The app answering "Which 20 leads should we call today and why?"](demo.gif)

This replays a saved run from 2026-12-18 (Groq, `openai/gpt-oss-20b`) in the app. The wait for the LLM is cut,
so the app shows 0 seconds; a live run can take up to a minute. All customers are fictional.

## 3. How it works

```
data/generate_leads.py      5,000 synthetic leads with planted data problems
        │
        ▼
src/clean.py                fix phones, model names, duplicates, bad values ──► data/leads.db (SQLite)
        │
        ▼
src/model.py                time-based split, recency baseline vs logistic regression vs XGBoost
        │                   ──► models/lead_scorer.pkl, results/metrics.json
        ▼
src/tools.py                run_sql (read-only) · score_leads · get_lead_history
        │                   save_recommendations · campaign_performance
        ▼
src/agent.py                tool-calling loop over a free OpenAI-compatible LLM (Groq or Ollama)
        │                   max 15 steps, HTTP 429 retries, every run logged to logs/
        ▼
recommendation              ranked leads + plain-English reasons (CLI or Streamlit app)
```

**API connectors.** Data can also come in through APIs instead of files:

```
Google Ads API ─┐
Meta Ads API ───┴► same cleaning as the CSV ad data ──► campaigns table in data/leads.db
HubSpot CRM API ──► consent check ──► same cleaning as the CSV leads ──► data/crm_leads.db
```

They handle sign-in, paging, rate limits and number formats. The consent check keeps only people the team may
contact today: those who gave consent, or who sent a digital enquiry in the last 7 days. By default the connectors
talk to a mock server on your own computer, so no account is needed.

The agent sends the question and the tool schemas to the model. When the model replies with `tool_calls`,
the code runs each tool and sends the result back as a `role: "tool"` message with the matching
`tool_call_id`. It repeats until the model answers without tool calls. See
[docs/agent_loop.md](docs/agent_loop.md).

New to the code? [docs/how_files_connect.md](docs/how_files_connect.md) shows what each file does and which files
it uses.

## 4. Setup and run

The project uses **free LLMs only**. You choose the provider with three lines in `.env`:

- **Groq free tier** (default): a free API key from console.groq.com. No credit card.
- **Automatic backups:** if a model reaches its limit or fails, the agent carries on with the next free model in
  `.env`. Two more Groq models work with the same key, and each has its own daily limit. Google Gemini can be added
  with a free key, for when Groq itself is down. `python -m src.agent --check` tests every model you have set up.
- **Ollama** (offline option): a local model on your own computer (`ollama pull llama3.1:8b`). No key, no limits.

The `openai` Python package is used only as a client for this OpenAI-compatible API. No paid API is used.

You need Python 3.11. Clone or download this repository and open a terminal in its folder. These commands work
in Windows PowerShell, macOS and Linux:

```bash
python -m venv .venv          # then activate it: .venv\Scripts\activate (Windows) or source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then open .env and add your Groq key, or switch to the Ollama lines
python data/generate_leads.py; python src/clean.py; python src/model.py; python -m src.connectors.ads_connector
streamlit run src/app.py
```

The fourth line creates the leads, cleans them, trains the model and loads the sample ad data.

Other commands:

- `python -m src.agent "Which 20 leads should we call today and why?"` asks the agent in the terminal.
- `pytest` runs the tests. They use a fake LLM client and make no network calls.
- `python src/run_queries.py` runs 5 sales-manager SQL queries.
- `python evals/run_evals.py` runs the agent evaluation suite. Options: `--cases`, `--repeats`, `--pause`.
- `python -m src.connectors.run_connectors` runs the three API connectors against the mock server. Add `--live` to
  use real accounts whose keys are in `.env`.
- `python -m src.connectors.ads_connector` loads the sample ad data. Run it again after every `src/clean.py`,
  because cleaning rebuilds the database.

## 5. Results

**Data** ([results/cleaning_report.md](results/cleaning_report.md)): 5,000 raw leads became 4,817 clean
leads. Cleaning removed 149 duplicates and dropped 34 invalid rows (15 future dates, 19 negative budgets).
It also standardised 600 car-model spellings and imputed 241 missing budgets.

**API connectors** ([results/connector_report.json](results/connector_report.json), mock server): 1,081 ad rows and
5,000 CRM contacts were read in 59 requests, including 3 rate-limit replies that were retried. The cleaned ad data
is identical to the CSV route. The consent check blocked 1,906 contacts: 243 had withdrawn consent and 1,663 had no
valid permission. After cleaning, 3,030 leads were loaded. The consent values are invented for the demo.

**Data source research:** [docs/data_sources_india.md](docs/data_sources_india.md) compares eight kinds of data
source for Indian dealers on coverage, match rate, cost and terms, and covers the TRAI and DPDP consent rules.

**Lead-scoring model** ([results/metrics.json](results/metrics.json)). The leads are split by date, so the
model is always tested on leads newer than the ones it learned from:

1. **Choose the model.** Both models were compared on a validation set: the newest 771 of the 3,854 training
   leads. Logistic regression scored 0.732 AUC-ROC and XGBoost 0.710, so logistic regression was chosen.
2. **Measure it.** Both were refitted on all 3,854 training leads and tested on the newest 963 leads
   (2026-11-11 to 2026-12-17). 9.8% of those bought. These are the test results:

| Method | AUC-ROC | Precision at top 100 | Brier score |
|---|---:|---:|---:|
| Baseline: newest leads first | 0.540 | 0.16 | – |
| **Logistic regression** (saved model) | **0.752** | **0.36** | 0.0792 |
| XGBoost | 0.722 | 0.29 | 0.0838 |

Among the model's top 100 leads, 36% bought. That compares with 16% for the recency baseline and 9.8% for
random picks.

**Agent evaluation** (15 cases, checked in code). Provider and model: Groq, `openai/gpt-oss-20b`. One case
failed and was fixed by changing the agent's instructions (see section 6). With the final instructions, every
case has passed at least 3 times:

| | Runs passed | Cases covered | Reports |
|---|---:|---:|---|
| Before the fix | 35 of 36 | 12 of 15 | [eval_report.md](results/eval_report.md) |
| After the fix | 50 of 50 | 15 of 15 | [v3](results/eval_report_v3.md), [v4](results/eval_report_v4.md), [v5](results/eval_report_v5.md), [v6](results/eval_report_v6.md) |

The second row adds up four part-runs on 2026-12-18 and 2026-12-19, because Groq's daily limit stops a full
run early. The two rows do not cover the same cases, so they are not a like-for-like comparison. A 100% pass
rate on 15 small cases does not mean the agent is always right: repeats at temperature 0 often give the same
answer word for word, so 3 of 3 is weaker evidence than it looks.

## 6. One failure case and what I learned

**The case:** `single_lead_reason` asks "Tell me about lead L90040. Should we call them today, and why?"

**What went wrong:** the tool returned `created_date = 2026-12-13`, and the model wrote "Created 4 days ago".
The sum was right, but no tool had returned the number 4: the model worked it out itself. The same habit
could just as easily produce a wrong number, so the `numbers_grounded` check failed it.

**The fix took two attempts.** Both told the model not to calculate numbers itself:

| Instructions | `single_lead_reason` |
|---|---:|
| Original | 2 of 3 passed |
| Attempt 1: gave "created 4 days ago" as an example of what not to write | 2 of 5 passed |
| Attempt 2: same rule without that example (kept) | 6 of 6 passed |

**What I learned:**

- Measure a fix before believing it. The first attempt looked sensible and did not work.
- Showing a model the wrong output may encourage it. That is my best guess for why attempt 1 failed. It was
  not tested separately.
- Fix the agent, not the check. Allowing date arithmetic in the check would have hidden the problem.

Full details: [results/eval_changes.md](results/eval_changes.md).

## 7. How Claude Code was used

This project was built with [Claude Code](https://claude.com/claude-code), one stage at a time: data, model,
tools, agent, evals, app, review. [CLAUDE.md](CLAUDE.md) holds the rules it had to follow, such as "never
invent results" and "tests must never call the real LLM". The agent itself runs on a free Groq model, not on
Claude.

Its output was checked with tests, evals and a review of the finished code. Problems that these found:

| Problem in the generated code | How it was found | What changed |
|---|---|---|
| The save tool took one lead at a time, so a 20-lead list would not fit in the 15-step limit | First live run | One call now saves the whole list |
| The eval check for invented numbers let through any "12" or "17", because they are parts of today's date | Code review | Only the full date is allowed |
| The first fix for the failure in section 6 did not work | Rerunning the eval | Reworded the rule and measured again |
| The model was chosen on the same test set used to report its score | Later review | It is now chosen on a validation set; a test proves the test set cannot affect the choice |

The full list, including issues still open, is in [docs/code_review.md](docs/code_review.md).

## 8. Limitations

- **Synthetic data.** The leads come from rules I wrote in `data/generate_leads.py`. The model learned those
  rules back. Its accuracy on real dealer data is unknown.
- **The API connectors have not been run on a live account.** They follow the official API documents and were tested
  against a mock server I control, so a real account may still show surprises.
- **Consent is checked only for CRM leads.** The main demo data (`data/leads.db`) has no consent field, so its call
  list does not check whether a lead may be contacted.
- **Only sales and ad decisions are covered**, not service.
- **Campaigns are matched to leads roughly.** They are joined by source and
  date only, so campaigns of the same source show the same conversion rate
  ([results/campaign_performance.json](results/campaign_performance.json)).
- **Results depend on the free model used.** Smaller models follow tool schemas and instructions less
  reliably. That is why the evals record the provider and model. The backup models have
  passed only a quick check, not the 15-case evaluation.
- **Free-tier rate limits.** Groq limits requests and tokens per minute and per day. On 2026-12-18 it allowed
  this project 100 requests per day for `openai/gpt-oss-20b`. The agent switches to its backup models when a
  limit is reached, and stops cleanly if all of them are used up. A full eval run (45 runs) needs roughly 150 requests, so spread it over several
  days with `--cases`, or run it on Ollama.

## 9. Next steps

- Train and test on real (consented, anonymised) dealer CRM data, and re-check for leakage, especially in
  `num_followups` and `days_since_last_contact`.
- Store a campaign ID (UTM tags) on each lead, so ad spend can be joined to the exact campaign.
- Run the connectors on a real Google Ads test account and a HubSpot test account.
- Add service decisions, such as which customers are due for a service.
- Add a `run_id` to saved recommendations, and track which recommended leads were called and later bought.
- Run the evals on more than one free model and compare pass rates.

Project layout: `data/` · `src/` · `evals/` · `tests/` · `results/` · `models/` · `logs/` · `docs/`.
Project rules for AI coding tools are in [CLAUDE.md](CLAUDE.md) and [AGENTS.md](AGENTS.md).
