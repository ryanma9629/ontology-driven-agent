# Chinook objective remediation baseline — 2026-08-29

This records aggregate telemetry from the post-remediation objective trace. It
does not include prompts, credentials, physical SQL, source rows, or complete
agent answers.

## Run

- Generated: 2026-08-29 11:43 UTC
- Model: `deepseek-v4-flash`
- Questions: 30
- Tool calls: 194
- Failed tool calls: 27
- Repaired tool calls: 26
- Unrepaired question IDs: `customers_without_purchases`
- `wound_down` question IDs: `top_customer_spend`,
  `customers_without_purchases`, `best_selling_track`,
  `employees_also_customers`
- Failure mode: 27 `query_abox` `validation_error` calls

The pre-remediation trace had 237 tool calls, 40 failed calls, 36 repaired
calls, and six `wound_down` questions. The current run reduces failures by 13
and repairs all but one, but it does not yet meet the no-unrepaired-failure or
target-question terminal-quality goal.

## Target evidence checks

| Question | Evidence quality | Result |
| --- | --- | --- |
| `highest_sales_month` | Uses grouped `EXTRACT(YEAR/MONTH ...)` plus `SUM(Invoice.total)`, not a truncated invoice-row scan. | Pass: outcome `answer`, no failed calls. |
| `best_selling_track` | Computes the maximum quantity and tie distribution, but the displayed tied-track query has `LIMIT 10` rather than returning the full tie set. | Not met: outcome `wound_down`; two repaired validation failures. |
| `employees_also_customers` | Uses canonical Invoice/InvoiceLine/Track Link joins inside CTEs and a Derived Relation email comparison. | Evidence query succeeds and returns no matches, but the agent exhausts turns after four repaired validation failures. |

The report's terminal-quality risk IDs are `best_selling_track` and
`employees_also_customers`. The next iteration should concentrate on agent
authoring guidance for public relationship properties, scalar-subquery aliases,
and completing a response within the available turn budget; it should not
weaken canonical Link or internal-key protections.
