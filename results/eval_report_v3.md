# Agent evaluation report

- Date: 2026-12-18T12:33:55
- Provider: **groq**, model: **openai/gpt-oss-20b**
- Repeats per case: 5; cases: 2
- Overall pass rate: **100%** (10 passed, 0 failed, 0 errors, 0 not run)
- Total LLM requests: 59

Pass rate = passed / (passed + failed + errors). Runs marked *not run* were skipped because the free rate limit was reached; they are not counted as failures.

| Case | What it checks | Passed | Failed | Errors | Not run | Pass rate |
|---|---|---:|---:|---:|---:|---:|
| `numbers_grounded_call_list` | Every number in a call-list answer appears in a tool result from that run. | 5 | 0 | 0 | 0 | 100% |
| `single_lead_reason` | Explains one lead using its real data (test drive and finance enquiry). | 5 | 0 | 0 | 0 | 100% |

## Failed runs (0)

None.
