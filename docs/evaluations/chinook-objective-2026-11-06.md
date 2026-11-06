# Chinook objective trace — 2026-11-06

The [full trace report](../../examples/chinook/eval-report-objective-2026-11-06.json)
records one run of all 30 questions in the bundled `objective` region, using
`examples/chinook/tbox.yaml`, the local Chinook PostgreSQL fixture, and
`deepseek-v4-flash`. The trace runner records execution and answers; it does not
provide a gold-result oracle or an automated answer-accuracy score.

## Execution

| Measure | Result |
| --- | ---: |
| Questions | 30 |
| `answer` / `answer_after_turn_budget` | 7 / 17 |
| `incomplete_evidence` / `wound_down` | 5 / 1 |
| Questions with a successful A-Box execution | 27 |
| Questions with a successful final-evidence marker | 24 |
| Tool calls / failures / exact-request repairs | 350 / 31 / 1 |
| `submit_final_evidence` validation failures | 18 |
| `query_abox` validation failures | 13 |
| Provider-reported tokens | 2,792,429 |
| Run wall time | 550.4 seconds |

All 18 failed final-evidence submissions were followed by a successful marker
in the same question. Of the 13 `query_abox` failures, 12 were
`analytical_plan_required` and one was `projection_alias_required`. The
"exact-request repairs" count is narrow: a later successful query with changed
SQL is not counted as repairing the original failed call.

No final-evidence marker was submitted for these six questions:

| Question | Outcome | Observation |
| --- | --- | --- |
| `customers_without_purchases` | `incomplete_evidence` | A row query executed, then a rejected exploratory aggregate left recovery pending. |
| `best_selling_track` | `incomplete_evidence` | A ranked query executed, then a rejected tie-distribution aggregate left recovery pending. |
| `artists_without_purchased_tracks` | `incomplete_evidence` | Two cross-Model queries were rejected before execution. |
| `customers_per_employee` | `wound_down` | The cross-Model count query was rejected before execution. |
| `customer_top_genre` | `incomplete_evidence` | A ranking query executed, then a rejected follow-up query left recovery pending. |
| `employees_also_customers` | `incomplete_evidence` | Two cross-Model queries were rejected before execution. |

## Result checks

Read-only SQL against the physical Chinook tables independently confirmed these
reported values: sales by billing country (USA 523.06, Canada 303.96, France
195.10, Brazil 190.10, Germany 156.48); top customer Helena Holý at 49.62;
annual sales for 2021–2025 (449.46, 481.45, 469.58, 477.53, 450.58);
average invoice total 5.6519; top invoice 404 at 25.86; support-representative
revenue (Jane Peacock 833.04, Margaret Park 775.40, Steve Johnson 720.16);
top album revenue 35.82; top artist Iron Maiden at 138.60; top genre Rock at
835 units; longest track 2820 at 5,286,953 ms; 49 customers without company
information; and 15 countries with exactly one customer. The recorded answer
for `tracks_never_purchased` gives the correct count of 1,519.

Two record-list answers are explicitly partial: `highest_unit_price_tracks`
shows 20 examples from 213 tracks tied at 1.99, and
`tracks_never_purchased` shows 100 examples from 1,519 tracks. The trace runner
still records successful final-evidence markers for those bounded queries.
The best-selling track question has a 256-way tie at two units sold and did not
produce a final answer. The database has no customers without purchases, 39
artists with albums but no purchased tracks, and no exact employee/customer
first-and-last-name overlap; those questions also lacked final evidence.

These checks cover selected values and failure cases, not every cell in every
answer. The run therefore supports an execution-completion assessment, not a
30-question correctness percentage.
