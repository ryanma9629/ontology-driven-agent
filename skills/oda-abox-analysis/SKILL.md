---
name: oda-abox-analysis
description: Use when answering a data-backed lookup, comparison, ranking, trend, segmentation, or other analytical question through Oda A-Box query tools.
---

# Analyzing an Oda A-Box

First ground entities and properties with `oda-ontology-discovery` when their
meaning or relationship is not already known.

Use `query_abox` for a direct, well-scoped lookup. Use `plan_abox_query` for
multi-entity analysis, aggregation, comparison, or dependent stages; execute
its validated workflow rather than replacing it with guessed query structure.

Use `inspect_abox` only when evidence about a property is needed before
filtering or grouping: `sample` for shape, `stats` for coverage/range, and
`values` for actual categorical values. Do not infer values from labels.

For each analysis, maintain the chain from business definition to exact query
to result. Bind a later step to a prior result only through an explicit entity
identifier or filter set. Do not treat a truncated page, a top-N ranking, or
an overall population statistic as the complete target population.

If a tool fails, read its structured error and repair the request once. Then
simplify, choose a different valid approach, or state the missing capability;
never repeat the same failing call. Report observed data separately from
interpretation and recommendations.

Example: “does duration affect sales?” needs a grouped comparison or a
planned analysis, not a sample of tracks and an unsupported causal claim.
