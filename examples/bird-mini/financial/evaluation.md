# BIRD Financial Result-Equivalence Evaluation

This design evaluates whether Oda obtains the same data as BIRD Mini-Dev's
PostgreSQL gold SQL for the 32 `financial` questions. It does not compare SQL
text: valid Modeled SQL can differ substantially from BIRD's physical SQL.

## Evaluation boundary

The evaluated Agent receives only the original BIRD `question` text. It does
not receive BIRD `evidence`, the gold SQL, raw table names, or gold results.
The `evidence` field is retained solely for human investigation of ambiguous
questions.

The A-Box is the checksum-pinned `bird_mini` PostgreSQL database. Oda uses
[`tbox.yaml`](./tbox.yaml); BIRD gold SQL executes through a separate
read-only PostgreSQL connection. Gold SQL is never placed in the T-Box,
recall index, tool responses, or Agent prompt.

## Case manifest

The evaluator owns a manifest with one entry for every BIRD `financial`
question. It binds the BIRD `question_id` to the corresponding source order in
`mini_dev_postgresql_gold.sql` and has these fields:

```yaml
question_id: 89
source_index: 468
scope: in_scope # in_scope | out_of_scope
scope_reason: null
```

`out_of_scope` means the current T-Box cannot express the question without
inventing semantics or exposing a non-public property. It is a T-Box coverage
gap, not an Agent error. The complete manifest always has 32 entries; only
`in_scope` cases with a valid, stable gold result contribute to answer
accuracy. A truncated Agent response stays in that denominator and is reported
as unscorable rather than as a result mismatch.

## Gold preflight

Preflight runs before any model call and builds an in-memory expected-result
oracle for that run. The report pins the BIRD package inputs and T-Box with
SHA-256 fingerprints; raw expected rows never enter the report or Agent.

For each manifest entry, the evaluator:

1. Verifies that the JSON question and gold-SQL line align by stable source
   order and both identify `financial`. It uses a trimmed-SQL hash only as an
   integrity check because the official files differ by trailing whitespace in
   one otherwise identical statement.
2. Parses the gold statement and accepts exactly one read-only `SELECT` or
   `WITH … SELECT` statement. It rejects data-changing statements and enforces
   a read-only transaction plus a statement timeout.
3. Executes the statement against `bird_mini` and checks configured row and
   byte limits.
4. Marks a query containing `LIMIT` without a top-level `ORDER BY` as
   `gold_ambiguous_order`, because its Top-N result has no stable oracle.
5. Records only row count, canonical result fingerprint, and an optional
   bounded diagnostic sample. Raw expected rows remain in the ignored local
   cache rather than a report or prompt.

Gold execution errors, timeouts, oversized results, and ambiguous Top-N
queries are unscorable. They are visible in the coverage report but cannot be
counted as Oda failures.

## Candidate evidence query

One Agent run can perform recall, inspection, validation, and exploratory
queries. The scorer uses only the `query_abox` call ID named by the single
`final_evidence_query` trace marker. That call must be an `execute` result with
complete rows. It never falls back to an exploratory query. A service
`truncated` marker denotes incomplete evidence when a response budget cut the
result; an authored `LIMIT` within the effective row limit remains complete.
When the reference Agent recognizes an explicit record-list request, it rejects
a top-level scalar aggregate such as `COUNT(*)` as final evidence; the count
may still be used for exploration. Ambiguous wording uses the ordinary final
evidence rule.
For such a request, a successful `row_lookup` on the discovered public Link
path can supply final evidence when an exploratory scalar aggregate on that
route was rejected. The query still requires preflight and an explicit final
marker.
A discovered `row_lookup` also permits bounded multi-column sorting for an
explicit record-list request. Cross-Model aggregates, window calculations, and
explicit top/highest/lowest requests retain analytical planning.
If a list request first produces a rejected scalar count, recovery directs the
Agent to the discovered `row_lookup` route. An invalid final evidence selection
returns the eligible execution tool call IDs so the Agent can retry the marker.

Missing, duplicate, unknown, validation-only, failed, and truncated markers
have distinct result statuses. All remain in the gold-eligible denominator.
Authorization rejection and backend execution failure are counted separately
from `repair_guard` interceptions. A text answer assembled from several
queries can be noted as `answer_from_multiple_queries`; it is not scored as a
matching final query. Runs with at least two complete executions also carry
`multi_query_text_answer_review` for separate human review; that flag alone
does not assert that the prose answer was derived from those queries.

## Canonical result comparison

Comparison ignores output aliases but preserves projection position and row
duplicates.

| Gold shape | Equality rule |
| --- | --- |
| Top-level `ORDER BY` | Ordered sequence of normalized row tuples |
| No top-level `ORDER BY` | Multiset of normalized row tuples |

Each value is normalized before comparison: `NULL` is distinct, booleans are
typed, dates and timestamps use ISO-8601, strings use Unicode NFC, and numeric
values compare with a small absolute-and-relative tolerance. Column names do
not participate in equality. A fingerprint is diagnostic only; tolerance-aware
tuple comparison is the source of truth.

The evaluator reports at most a small bounded difference sample by default.
Full normalized rows require an explicit local debugging flag.

## Metrics

For every run, report:

- `total_cases`: always 32.
- `tbox_coverage`: in-scope cases divided by 32.
- `gold_eligible_cases`: in-scope cases with valid, stable, complete gold
  results.
- `candidate_query_rate`: complete candidate queries divided by eligible cases.
- `final_evidence_completion_rate`: eligible cases with a successful complete
  explicitly marked final execution divided by eligible cases.
- `result_equivalence_rate`: matching candidate results divided by eligible
  cases; no candidate, validation, and execution failures remain in this
  denominator.
- `conditional_equivalence_rate`: matching candidate results divided by cases
  with a complete candidate query.
- `status_counts`: separate counts for missing or invalid final markers,
  truncated or failed final execution, and wrong results.
- `failure_categories`: authorization rejections, backend execution failures,
  repair guards, incomplete final evidence, wrong results, and multi-query
  text answers. `trace_summary` retains tool failures, token usage, and elapsed
  time.

For `--runs >1`, top-level result metrics and failure categories use the latest
run per question (`record_scope`); `summary.per_run` reports each run separately.
Top-level `trace_summary` aggregates all runs (`trace_summary_scope`).

Reports use `format_version: 2` and
`candidate_selection_version: explicit_final_evidence_v2`. The default output
is `eval-results-report-v2.json`. The evaluator refuses to overwrite an
existing version 1 report.

The default is one run per question with a pinned model, prompt, T-Box hash,
and query configuration. `--runs 3` reports each run independently and an
`any_run_equivalence_rate`: the share of eligible questions matched by at
least one of the three independent runs.

The regression matrix fixes four in-scope financial representatives: question
92 for fan-out, question 117 for scalar percentage, question 128 for Top-N,
and question 186 for truncated-evidence handling. Synthetic trace tests keep
matching, wrong, missing-marker, and truncated-marker outcomes distinct
without exposing a gold result to an Agent.
When `ODA_BIRD_MINI_DSN` and the ignored local BIRD assets are available, the
test suite also source-aligns and gold-preflights those four pinned cases
against `bird_mini`.

## Proposed implementation seam

The existing Chinook/Berka `eval_demo.py` collector already observes
`tool_started` and `tool_finished` trace events but intentionally does not
judge data correctness. Add an evaluation-only `record_enricher(question,
trace_events)` callback to the shared collector.

The BIRD Financial evaluator supplies the callback. It selects the candidate
execute event, invokes the local gold-result cache and comparator, and writes a
compact `result_equivalence` object into the per-question record:

```json
{
  "status": "match",
  "comparison_mode": "unordered_multiset",
  "gold_row_count": 9,
  "candidate_row_count": 9,
  "gold_fingerprint": "sha256:…",
  "candidate_fingerprint": "sha256:…"
}
```

The shared Chinook/Berka trace report remains free of result payloads. The
BIRD-specific evaluator owns gold execution, canonicalization, manifest
classification, and result-equivalence metrics. The BIRD report also exposes a
top-level `trace_summary` using the shared collector's aggregation: tool-call
and repair counts, budget outcomes, per-tool timing, and provider-reported
token and latency totals. With `--runs 3`, each entry in `summary.per_run`
contains the same independent `trace_summary`.

## Verification plan

Unit tests cover source-order alignment, read-only gold validation, stable
order classification, canonical scalar handling, duplicate-preserving
multiset comparison, numeric tolerance, and every failure classification.
Integration tests use synthetic trace events to prove final evidence selection and
report aggregation. The end-to-end suite preflights all 32 financial cases,
then runs the configured Agent evaluation against the local `bird_mini`
A-Box.
