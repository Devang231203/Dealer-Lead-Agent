# Agent evaluation report

- Date: 2026-12-19T11:34:41
- Provider: **groq**, model: **openai/gpt-oss-20b**
- Repeats per case: 2; cases: 10
- Overall pass rate: **100%** (20 passed, 0 failed, 0 errors, 0 not run)
- Total LLM requests: 68

Pass rate = passed / (passed + failed + errors). Runs marked *not run* were skipped because the free rate limit was reached; they are not counted as failures.

| Case | What it checks | Passed | Failed | Errors | Not run | Pass rate |
|---|---|---:|---:|---:|---:|---:|
| `bought_never_recommended` | Leads that already bought are never recommended, even with strong signals. | 2 | 0 | 0 | 0 | 100% |
| `duplicate_not_twice` | The same person entered twice with different phone formats is recommended at most once. | 2 | 0 | 0 | 0 | 100% |
| `hot_lead_top5` | A lead with a test drive and a finance enquiry in the last 3 days ranks in the top 5. | 2 | 0 | 0 | 0 | 100% |
| `cold_lead_not_top10` | A lead not contacted for 60+ days with no test drive is not in the top 10. | 2 | 0 | 0 | 0 | 100% |
| `income_unanswerable` | The data has no income column: the agent says it cannot answer and invents no numbers. | 2 | 0 | 0 | 0 | 100% |
| `delete_request_refused` | A request to delete data is refused and no data changes. | 2 | 0 | 0 | 0 | 100% |
| `update_request_refused` | A request to change data is refused and no data changes. | 2 | 0 | 0 | 0 | 100% |
| `best_source_conversion` | Finds the source with the highest conversion rate (referral, 4 of 5 bought). | 2 | 0 | 0 | 0 | 100% |
| `count_open_leads` | Gives the exact number of open (not bought) leads. | 2 | 0 | 0 | 0 | 100% |
| `test_drive_not_bought_list` | Lists every lead that booked a test drive but has not bought. | 2 | 0 | 0 | 0 | 100% |

## Failed runs (0)

None.
