# First-class T-Box Rules design

## Goal

Make Rule the fifth first-class T-Box primitive in Oda. Rules must participate
in authoring, validation, recall, expansion, dependency analysis, deterministic
evaluation, evidence attribution, observability, generated tool contracts, and
the Demo ontology browser.

This design makes Oda an on-demand ontology service with rule support. It does
not turn Oda into an event-stream or forward-chaining rule engine.

## Product boundary

First-class support means that a Rule is represented across the complete Oda
product lifecycle. It does not mean that the first implementation can execute
every conceivable business rule.

Included:

- semantic-only Rules that agents can discover and understand;
- optional deterministic Rule Implementations;
- typed evaluation inputs and immutable business constants;
- implementations based on the existing backend-neutral Query DSL;
- dependent Rules and subject-set composition;
- positive matches and scoped three-state decisions;
- A-Box evidence references and evaluation fingerprints;
- execution budgets, readiness, metrics, traces, and generated contracts;
- relational execution now and an adapter-neutral plan for future backends.

Excluded:

- event listeners, schedules, or continuous evaluation;
- Rete/Drools-style forward chaining and conflict resolution;
- arbitrary SQL, Python, JavaScript, or string-interpolated expressions;
- automatic persistence of Rule Matches;
- lifecycle governance fields such as owner, approval, effective period, or
  publication status;
- LLM-generated execution logic at evaluation time.

## Domain model

### Rule

A declarative T-Box business criterion that states when a business outcome
applies to a subject Object Type. A Rule remains valid when it has no executable
implementation.

### Rule Implementation

An optional deterministic implementation of a Rule. It reuses Query DSL and a
small orchestration layer for typed value binding, Rule dependencies, and set
composition. It is not the authoritative business meaning of the Rule.

### Rule Evaluation

One execution of a Rule against a pinned T-Box snapshot, a current A-Box state,
and explicit evaluation inputs.

### Rule Match

A positive result of a Rule Evaluation, bound to the Key of one subject A-Box
instance and carrying evidence references. Rule Matches are ephemeral. A
tenant that needs persistence must model an explicit Object Type such as
`CustomerSignal` and write it through a separate approved process.

### Decision states

When evaluation is scoped to named subjects, the result is one of:

- `matched`: the subject satisfies the Rule;
- `not_matched`: the subject was assessable and did not satisfy the Rule;
- `indeterminate`: the available evidence cannot establish either conclusion.

Absence from a match query never implies `not_matched` unless the implementation
also declares an assessed-subject set.

## Alternatives considered

### Rule as a saved Query

This is small but reduces a business definition to one current technical
implementation. It cannot represent semantic-only Rules and makes later DSL
gaps look like missing business semantics. Rejected.

### Semantic Rule with optional deterministic implementation

This separates stable business meaning from currently executable capability,
while keeping evaluation deterministic when an implementation exists.
Selected.

### General-purpose rule engine

This would add event processing, working memory, agenda management, conflict
resolution, and materialized facts. It is a different product and is rejected
for Oda.

## T-Box versioning

Rules require T-Box `version: 3` because they add a fifth ontology primitive.
Versions 1 and 2 remain readable. Version 2 cannot declare top-level `rules`.
Strict validation accepts production-ready v2 and v3 files; it does not require
all v3 Rules to have an implementation.

## Rule schema

```yaml
version: 3

domains:
  customer: "Customer profile and segmentation."
  asset: "Customer assets and balances."

object_types:
  # Existing object types.

rules:
  CustomerAumSignificantDecline:
    code: R001
    display_name: "客户AUM显著下降识别"
    description: >
      Identifies customers whose assets under management have declined
      significantly and provides an entry point for fund-flow analysis.
    aliases: [AUM流失客户, 资产显著下降, customer asset loss]
    domains: [asset]
    subject: Customer

    statement: >
      A customer matches when AUM decreases by at least CNY 50,000 and by at
      least 30 percent between the supplied baseline and observation dates.

    uses:
      object_types: [CustomerBalanceSnapshot]
      rules: []

    constants:
      maximum_aum_delta:
        type: decimal
        value: -50000
        description: "Largest allowed AUM delta before the Rule matches."
      maximum_aum_delta_rate:
        type: decimal
        value: -0.30
        description: "Largest allowed AUM rate change before the Rule matches."

    inputs:
      baseline_date:
        type: date
        required: true
        description: "Baseline snapshot date."
      observation_date:
        type: date
        required: true
        description: "Observation snapshot date."

    outcome:
      name: aum_significant_decline
      description: "The customer has a significant AUM decline."

    implementation:
      query:
        select: CustomerBalanceSnapshot
        compare:
          entity: customer_id
          time: snapshot_date
          metric: aum_balance
          mode: between
          from: {"$input": baseline_date}
          to: {"$input": observation_date}
          start_alias: aum_start
          end_alias: aum_end
          delta_alias: aum_delta
          delta_rate_alias: aum_delta_rate
        where_compare:
          aum_delta:
            $lte: {"$constant": maximum_aum_delta}
          aum_delta_rate:
            $lte: {"$constant": maximum_aum_delta_rate}
        order_by:
          - {property: aum_delta, direction: asc}

      result:
        subject_key:
          customer_id: customer_id
        scope_bindings:
          customer_id: customer_id
```

The canonical Rule name is the PascalCase mapping key. `code` is an optional,
unique external business identifier. `display_name` is a human-facing name and
does not reuse Object Type `title`, which has instance-label semantics.

`subject` identifies the Object Type being classified or judged. `uses`
contains semantic dependencies used by recall, expansion, validation, and
dependency analysis. All referenced Object Types and Rules must exist.

`statement` is the authoritative human-readable business criterion. `outcome`
is the stable meaning of a positive match. The presence of `implementation`
determines whether a Rule declares executable behavior; there is no authored
`executable` or lifecycle `status` field.

### Constants and inputs

Constants are part of Rule identity and cannot be overridden by callers.
Inputs instantiate evaluation context, such as baseline and observation dates,
without changing the business threshold.

Template references are typed scalar nodes:

```yaml
from: {"$input": baseline_date}
$lte: {"$constant": maximum_aum_delta}
```

The Rule template binder resolves these nodes before Query validation. It does
not support string interpolation, arithmetic, SQL, or code execution.

### Semantic-only Rule

Omitting `implementation` is valid. Such a Rule is indexed, recalled,
expanded, related, and shown in the ontology browser. `evaluate_rule` returns
`rule_not_executable`; it never asks an LLM to synthesize an implementation at
runtime.

## Rule workflows and composition

A stable Rule Workflow is distinct from `PlanHints.workflow`. Planning hints
are agent-supplied query-authoring input, while a Rule Workflow is a validated
T-Box execution contract.

Workflow steps form an acyclic graph and are discriminated as exactly one of:

- `query`: a Query DSL template;
- `rule`: a dependency on another Rule with bound inputs;
- `combine`: a subject-set operation.

Supported set operators are:

- `all_of`: intersection;
- `any_of`: union;
- `exclude`: first set minus all later sets.

```yaml
implementation:
  workflow:
    steps:
      - id: frequent_transfers
        rule: FrequentLargeExternalTransfer
        inputs:
          observation_date: {"$input": observation_date}

      - id: aum_decline
        query:
          select: CustomerBalanceSnapshot
          compare:
            entity: customer_id
            time: snapshot_date
            metric: aum_balance
            mode: previous_period
            delta_alias: aum_delta
          where_compare:
            aum_delta: {$lt: 0}

      - id: assessable_customers
        query:
          select: Customer
          where:
            balance_snapshots: {$exists: true}
          project: [customer_id]

      - id: matched
        combine:
          operator: all_of
          inputs: [frequent_transfers, aum_decline]

    result_step: matched
    assessed_step: assessable_customers

  result:
    subject_key:
      customer_id: customer_id
    scope_bindings:
      - step: aum_decline
        subject_key: customer_id
        to_filter: customer_id
```

`result_step` produces positive matches. Optional `assessed_step` establishes
which subjects had sufficient evidence, enabling `not_matched`; without it,
absence from `result_step` is `indeterminate`.

For a single-Query implementation, `scope_bindings` is a subject-key to query
path mapping. For a workflow, it is a list whose entries additionally identify
the target step. These are distinct, strictly validated implementation forms.

Rule dependencies and workflow dependencies must be acyclic. Dependency Rule
subjects must be compatible with the containing Rule subject before their
sets can be combined.

## Backend-neutral execution model

The Rule Compiler normalizes a single Query or workflow into a `RulePlan`:

```text
RulePlan
├── QueryNode
├── RuleNode
├── IntersectNode
├── UnionNode
├── DifferenceNode
└── ResultBinding
```

The plan contains ontology names, Query DSL, subject bindings, typed values,
and set semantics. It contains no SQL, Cypher, or document-store pipeline.

Execution has two levels:

1. a backend-neutral fallback executor runs bounded Query nodes and set
   operations through the existing query service;
2. an adapter may optimize a complete RulePlan into its native set-oriented
   execution plan.

The relational adapter can later compile workflows into SQL CTEs and
`INTERSECT`/`UNION`/`EXCEPT`. Graph and document adapters can provide their own
optimizers without changing Rule YAML.

The fallback executor must stop with `rule_evaluation_incomplete` when an
intermediate result is truncated. It must never compute a complete-looking
decision from a capped subset.

## Runtime flow

1. Resolve the Rule in the current T-Box snapshot.
2. Validate inputs and bind immutable constants.
3. Expand Rule dependencies and reject cycles or excessive depth.
4. Compile the implementation into a backend-neutral RulePlan.
5. Inject requested subject scope only through declared scope bindings.
6. Execute plan nodes under one cumulative query budget.
7. Resolve matches and, when declared, assessed subjects.
8. Produce matches or scoped three-state decisions.
9. Merge evidence references from all contributing query nodes.
10. Return the snapshot hash and evaluation fingerprint.

Compiled plans may be cached by T-Box snapshot and Rule identity. Evaluation
results are not cached initially because A-Box freshness is adapter-specific.

## Agent-facing tools

### Existing discovery tools

No `list_rules` or `expand_rule` tool is added.

`recall_ontology` returns heterogeneous cards with mandatory `kind`. Rule cards
include name, code, display name, domains, subject, description, outcome,
runtime evaluability, and score. An optional `kinds` filter accepts
`object_type` and `rule`.

`expand(concept, kind=None)` resolves Object Types and Rules. Omitting `kind`
works when the name is unique; collisions return `ambiguous_concept` with
candidates. Rule expansion includes semantics, dependencies, constants,
inputs, implementation, snapshot hash, and backend availability.

`list_concepts(domain=None, kind=None)` lists both kinds. `ontology_domains`
adds counts by kind. `relate` exposes `subject`, `uses_object`, and `uses_rule`
edges when a Rule participates. `property_lookup` may add `used_by_rules`
without changing its Object Type lookup semantics.

### New `evaluate_rule` tool

Input:

```json
{
  "rule": "CustomerAumSignificantDecline",
  "inputs": {
    "baseline_date": "2025-07-31",
    "observation_date": "2026-06-30"
  },
  "subjects": [{"customer_id": "1000001029"}],
  "limit": 100,
  "cursor": null,
  "include_evidence": true,
  "explain": false
}
```

`subjects` is optional and always uses key objects so composite Object Keys
remain unambiguous. Callers cannot override constants. `explain` adds bounded
step summaries, not credentials or arbitrary generated SQL.

For scoped evaluation, the response contains `decisions` with `matched`,
`not_matched`, or `indeterminate`. Unscoped evaluation returns positive
`matches` only, with pagination.

Every response identifies the Rule, T-Box snapshot, evaluation fingerprint,
bound inputs, outcome, subject key, result values, and optional evidence refs.

`query_ontology`, `plan_query`, and `invoke_action` retain their boundaries.
`plan_query` does not execute Rules. Rule Evaluation is read-only and is not an
Action.

## Recall index

Recall storage uses `(snapshot_hash, kind, entry_id)` identity. Rule and Object
cards share ranking and token budget. Rule indexing includes canonical name,
code, display name, aliases, description, statement, outcome, subject, and
referenced T-Box concepts. Exact matching uses name, code, display name, and
aliases. Domain filtering matches any Rule domain.

T-Box snapshots already hash the complete source document, so Rule changes
produce new snapshots and index versions.

## Validation

Hard validation errors include:

- invalid or duplicate Rule names and codes;
- unknown domains, subjects, Object Type references, or Rule references;
- Rule dependency cycles;
- duplicate or type-invalid inputs and constants;
- unknown or type-incompatible template references;
- simultaneous `query` and `workflow` implementations;
- invalid Query DSL templates after binding;
- duplicate, missing, or cyclic workflow steps;
- incompatible subjects in set operations;
- missing result or assessed steps;
- subject-key bindings that do not cover the subject Key;
- invalid scope steps, key parts, or query paths.

Strict validation additionally requires complete descriptions for Rules,
outcomes, inputs, and constants, and requires every declared implementation to
compile into a RulePlan. Strict validation does not require every Rule to be
executable.

Lint remains non-blocking. It reports deterministic authoring concerns such as
missing aliases, declared dependencies unused by an implementation,
implementation references missing from `uses`, and isolated Rules. Lint does
not use keyword heuristics or ask an LLM to judge business correctness.

## Errors

New public error codes:

- `unknown_rule`;
- `rule_not_executable`;
- `rule_input_missing`;
- `rule_input_invalid`;
- `rule_dependency_cycle`;
- `rule_backend_unsupported`;
- `rule_scope_invalid`;
- `rule_evaluation_incomplete`.

`indeterminate` is a valid scoped Decision state, not an error.

Existing query, drift, budget, and database errors propagate with the Rule and
step identity added to structured details.

## Budgets and safety

Rule configuration adds:

```yaml
rules:
  max_steps: 12
  max_dependency_depth: 5
  max_subjects_per_call: 1000
  max_intermediate_rows: 10000
  max_matches_per_page: 500
  timeout_seconds: 30
```

One Rule Evaluation is admitted and rate-limited as one tool call, while all
query nodes consume one cumulative query budget. Subject scope enters queries
only through validated bindings. Arbitrary code and untyped interpolation are
not accepted.

## Observability and readiness

Metrics use low-cardinality labels:

- `oda_rule_evaluations_total{status}`;
- `oda_rule_evaluation_duration_seconds{status}`;
- `oda_rule_matches_total`;
- `oda_rule_evaluation_steps_total{step_type}`;
- `oda_rule_evaluation_incomplete_total{reason}`.

Rule names belong in structured logs and traces, not Prometheus labels.

Trace events are `rule_evaluation_started`, `rule_plan_compiled`,
`rule_step_started`, `rule_step_finished`, and `rule_evaluation_finished`.

Readiness reports total, semantic-only, declared executable,
backend-available, and backend-unavailable Rule counts. A declared
implementation unsupported by the active adapter makes Rule capability
degraded and is exposed in readiness and expansion; semantic-only Rules do not
degrade readiness.

## Code organization

```text
src/oda/
  tbox/
    model.py
    rules.py
    loader.py
    lint.py

  rules/
    registry.py
    templates.py
    plan.py
    compiler.py
    evaluator.py
    results.py

  application/
    service.py
    workflows.py

  abox/backends/
    base.py
    relational/
      rule_compiler.py
    graph/
    document/

  context/
    recall/index.py
    relate.py

  transport/
    mcp.py
    rest/contracts.py
```

The existing Demo-only workflow executor moves out of `agent/tool_runner.py`
into a transport-independent application component. `OdaService` remains a
thin façade that composes Rule operations rather than implementing them
inline.

## Demo and documentation

The ontology modal gains a Rules section showing semantic-only versus
evaluable capability, subject, statement, outcome, dependencies, constants,
inputs, and a collapsed implementation.

The Demo Agent learns that recall can return Object Types or Rules. It expands
a relevant Rule, calls `evaluate_rule` only when the Rule is available, and
uses a semantic-only Rule as business context without claiming deterministic
evaluation.

Generated tool contracts and user documentation update through the existing
contract sync. Authoring, configuration, operations, metrics, SLO, MCP smoke
test, and ontology-browser documentation all include Rule capability.

## Verification

Schema tests cover v2 compatibility, v3 semantic-only and executable Rules,
cross-references, dependency cycles, typed references, and composite subject
Keys.

Compiler tests cover input/constant binding, Query validation, workflow DAGs,
set operators, dependency expansion, subject compatibility, scope injection,
and result binding.

Evaluation tests cover positive matches, negative assessable decisions,
indeterminate decisions, semantic-only Rules, evidence propagation,
fingerprints, cumulative budgets, and mandatory failure on truncated
intermediate results.

Integration tests cover mixed recall ranking, Rule expansion, REST/MCP
evaluation, Demo Agent use, traces, readiness, generated contract sync, and a
relational end-to-end evaluation. Tests use synthetic ontology fixtures rather
than ignored customer examples.

## Delivery sequence

1. T-Box v3 Rule schema, validation, lint, mixed recall, expansion, relation
   discovery, and ontology-browser display.
2. Typed template binding, RulePlan, single-Query evaluation, Rule Match and
   Decision results, evidence, and the `evaluate_rule` contracts.
3. Transport-independent workflow execution, Rule dependencies, set
   composition, scope bindings, truncation protection, and relational
   optimization.
4. Budgets, readiness, metrics, traces, Demo prompt, generated docs, MCP smoke
   checks, and full integration verification.

All phases implement one approved public contract. A partial phase must not
advertise evaluation capabilities it cannot yet execute deterministically.
