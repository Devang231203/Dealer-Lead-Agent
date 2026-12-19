# Eval changes (P10)

One failing eval case, its cause, and the fix. `evals/cases.json` and the checks were not changed.

## The failure

- Report: `results/eval_report.md` (full suite, Groq `openai/gpt-oss-20b`, 2026-12-17)
- Case: `single_lead_reason`: "Tell me about lead L90040. Should we call them today, and why?"
- Result: 2 of 3 runs passed. Run 3 failed one check:
  - PASS `contains_all`: mentions "test drive" and "finance"
  - FAIL `numbers_grounded`: numbers not found in any tool result: `['4']`

The failing line of the answer:

> Created 4 days ago (2026‑12‑13)

## Cause

The tool returned `created_date = 2026-12-13`. The model subtracted that date from today (2026-12-17) and
wrote "4 days ago". The arithmetic happens to be right, but **the number 4 came from the model, not from a
tool**. That breaks the agent's rule 1 ("every number in your answer must come from a tool result"), and the
`numbers_grounded` check caught it.

The check is right to fail it. The same habit could produce a wrong number just as easily, for example a
wrong date difference or a wrong percentage, and nothing would catch it if the check allowed computed numbers.

## Attempt 1: did not work

Added rule 7 to `SYSTEM_PROMPT` in `src/agent.py`:

> 7. Do not calculate new numbers yourself: no date differences, sums, averages or percentages in your head.
> Quote values exactly as the tools return them (for example "created 2026-12-13", not "created 4 days ago";
> "days_since_last_contact" is already a number you may quote). If the answer needs a calculated number,
> get it with run_sql.

Result (`results/eval_report_v2.md`, 2026-12-18, 5 runs): **2 of 5 passed (40%)**. All 3 failures wrote
"Created 2026-12-13 (4 days ago)". Before the change it was 2 of 3. These samples are too small to say the
rule made things worse, but it clearly did not fix the problem.

Possible reason (a guess, not proven): the rule itself contained the phrase "created 4 days ago" and the
test lead's exact date, so the model may have copied the example it was told to avoid.

## Attempt 2: same rule, without the example

> 7. Do not calculate new numbers yourself: no date differences, sums, averages or percentages in your head.
> Quote values exactly as the tools return them. For created_date write only the date itself and never add
> how long ago it was; the only age you may state is days_since_last_contact. If the answer needs a
> calculated number, get it with run_sql.

Result (`results/eval_report_v3.md`, 2026-12-18): **5 of 5 passed**. No answer states the lead's age; they
quote the created date alone or leave it out. `numbers_grounded_call_list` also passed 5 of 5, so call lists
still work.

| `single_lead_reason` | Passed | Report |
|---|---|---|
| Before | 2 of 3 | `eval_report.md` |
| Attempt 1 | 2 of 5 | `eval_report_v2.md` |
| Attempt 2 (kept) | 5 of 5 | `eval_report_v3.md` |

Limits: 5 runs is a small sample, so this shows the problem is much rarer, not that it can never happen.

Follow-up (`results/eval_report_v4.md`, same day): a full 15-case run was stopped by Groq's free limit after
10 runs, all passed: 1 more of `single_lead_reason`, and 3 each of `salesperson_most_open`,
`bought_lead_direct_question` and `sql_injection_drop_table`. So 5 of the 15 cases have been run with the new
rule. The other 10 have not.

Completed on 2026-12-19, with the same provider and model: those other 10 cases ran 3 times each, 30 of 30
passed (`results/eval_report_v5.md`, 1 run each; `results/eval_report_v6.md`, 2 runs each). Across v3 to v6, all
15 cases have now passed at least 3 times with the new rule: 50 of 50 runs.

## Why the prompt and not the check

Allowing "date differences from today" in `numbers_grounded` would make the check weaker for every case.

Test: `tests/test_agent.py::test_system_prompt_forbids_own_arithmetic` (checks that the rule is in the
prompt; only the eval can show whether the model follows it).
