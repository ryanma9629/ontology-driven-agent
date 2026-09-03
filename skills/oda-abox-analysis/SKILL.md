---
name: oda-abox-analysis
description: Use when answering a data-backed lookup, comparison, ranking, trend, segmentation, or other analytical question through Oda A-Box query tools.
---

# Analyzing an Oda A-Box

First ground entities and properties with `oda-ontology-discovery` when their
meaning or relationship is not already known.

Use `query_abox` with one read-only Modeled SQL statement. Write exact Model
and public Property names returned by ontology discovery, qualify each column,
give every output an explicit `AS` alias, and pass values in a separate
`parameters` object. Join Models with a declared public Link using
`source.link = target_alias`, for example `ON invoice.customer = customer`.
Get the Link name and target from `get_ontology_entity`; Oda expands direct
and through Links privately.

For uncertain query shapes, optionally call `query_abox(mode="validate")`
first. Static validation performs no database I/O and supplies no data evidence.
It cannot prove execution success, mapping freshness, or answer correctness.
Pass `get_ontology_entity`'s `data.schema_ver` as `expected_schema_ver`
when a call must use the T-Box version you inspected.

For multi-entity analysis, aggregation, comparison, or dependent stages, use
ordinary SQL joins, correlated `EXISTS`, subqueries, or non-recursive CTEs.
Protect root grain before aggregating a root measure after a to-many join.

Use `inspect_abox` only when evidence about a property is needed before
filtering or grouping: `sample` for shape, `stats` for coverage/range, and
`values` for actual categorical values. Do not infer values from labels.

For each analysis, maintain the chain from business definition to exact query
to result. Bind a later step to a prior result only through an explicit entity
identifier or filter set. Do not treat a truncated page, a top-N ranking, or
an overall population statistic as the complete target population.

If a tool fails, follow its `repair.next_step` and
`repair.max_equivalent_retries`. For `schema_mapping_required`, stop that
path immediately. Otherwise, after two equivalent failures of the same
`repair_class`, change semantic paths, re-read the ontology, or answer only
from successful evidence. The Agent owns retry history; Oda does not keep
conversation state. Report observed data separately from interpretation
and recommendations.

Example: “does duration affect sales?” needs a grouped Modeled SQL comparison,
not a sample of tracks and an unsupported causal claim.
