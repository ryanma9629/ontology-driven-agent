# Chinook objective trace rerun — 2026-11-06

The [rerun trace](../../examples/chinook/eval-report-objective-2026-11-06-rerun.json)
covers the 30 bundled objective questions with the local Chinook PostgreSQL
fixture and `deepseek-v4-flash`. It uses the same questions and T-Box as the
[earlier run](./chinook-objective-2026-11-06.md). The runner records complete
executions, final-evidence markers, answers, failures, time, and token usage;
it does not score answer correctness against a gold-result oracle.

| Measure | Earlier run | Rerun |
| --- | ---: | ---: |
| Questions with a successful A-Box execution | 27 | 24 |
| Questions with a successful final-evidence marker | 24 | 24 |
| `answer` / `answer_after_turn_budget` | 7 / 17 | 4 / 20 |
| `incomplete_evidence` / `wound_down` | 5 / 1 | 4 / 2 |
| Tool calls / failures | 350 / 31 | 338 / 30 |
| `query_abox` validation failures | 13 | 11 |
| `submit_final_evidence` validation failures | 18 | 19 |
| Provider-reported total tokens | 2,792,429 | 2,613,853 |
| Run wall time | 550.4 s | 602.2 s |

Three questions gained a final-evidence marker:

- `customers_without_purchases`: answered with an empty customer set. A
  rejected exploratory query remained in the trace, but did not block the
  selected complete result. Physical Chinook SQL independently returned zero
  customers without purchased invoice lines.
- `customers_per_employee`: answered for all eight employees, including five
  with zero customers. Physical SQL confirmed counts of 21, 20, and 18 for
  Jane Peacock, Margaret Park, and Steve Johnson, and zero for the others.
- `customer_top_genre`: answered with 61 top-genre rows across 59 customers,
  including two ties. Physical SQL confirmed the reported top-genre
  distribution: Rock 47, Latin 8, Metal 5, and Alternative & Punk 1.

Three questions lost a final-evidence marker: `best_selling_album`,
`tracks_never_purchased`, and `customer_most_recent_purchase`. All three had
successful final evidence in the earlier run but no successful A-Box execution
in this rerun. The physical database still gives “Battlestar Galactica
(Classic), Season 1” as the top-revenue album at 35.82.

The other three questions without final evidence in both runs are
`best_selling_track`, `artists_without_purchased_tracks`, and
`employees_also_customers`. Ten of the rerun's 11 `query_abox` failures were
`analytical_plan_required`; one was
`fanout_aggregate_requires_preaggregation`. Every failed
`submit_final_evidence` call was followed by a successful marker in the same
question. The per-question final-evidence completion count is unchanged, so
this single rerun does not establish an improvement across the 30-question
suite.

Read-only SQL checks cover the changed questions and selected headline values,
not every result cell. The 24 final-evidence markers are an execution measure,
not a 24/30 correctness score. The `highest_unit_price_tracks` answer again
reports 213 tracks tied at the highest price while showing only a bounded
sample of their names.
