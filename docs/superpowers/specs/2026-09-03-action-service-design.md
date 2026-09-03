# Action Service v1 Design

Status: proposed implementation baseline, incorporating the agreed single-tool interface.

## 1. Goal and scope

Make an ontology Action a discoverable, typed business operation whose authorization, approval, execution, and outcome remain reliable across Agent retries, disconnections, and service restarts.

The only public Action tool is `invoke_action`, with a required `mode` of `preview`, `execute`, or `status`. Keep the existing nine public tools. Do not introduce `prepare_action`, `get_action_invocation`, an Action DSL, a public IR, or an independently authored business schema.

An Action definition remains in `ObjectType.actions`. An invocation is a durable record of one concrete operation. Its immutable intent and mutable lifecycle are service-owned operational data, not Agent conversation state.

v1 covers an existing root object, typed scalar/JSON parameters, changes to properties or explicitly declared relationships, one PostgreSQL transaction or one configured HTTP operation, and trusted approval administration. A relationship-changing action may name other objects in its parameters; all affected objects must be within the action's authorized scope.

Object-type creation actions, arbitrary query-selected batches, cross-system transactions, workflow orchestration, compensation languages, automatic action generation, and a new identity provider are outside this release. Ordinary read analysis continues to use Modeled SQL; explicitly defined read Actions remain supported.

## 2. Current baseline and gaps

- `src/oda/tbox/model.py`: `ActionDef` declares inputs, outputs, effect, and semantic idempotency; `ParamDef` declares scalar types and enums.
- `src/oda/abox/actions/operations.py`: SQL/HTTP dispatch, required-input checks, transaction-based SQL execution, approval lookup, and rollback-based SQL preview.
- `src/oda/abox/actions/store.py`: legacy audit, approval, and completed-response idempotency tables.
- `src/oda/runtime/tenants.py`: a key resolves to a tenant service, without a separate authenticated Action principal.
- REST, MCP, and the reference Agent expose the same legacy `invoke_action` shape.

Concrete gaps include unvalidated types/extra inputs/outputs; argument overriding of target bindings; globally scoped, post-execution idempotency records; approvals without version/expiry/consumption guarantees; no durable ambiguous HTTP outcome; and preview that actually runs a write before rollback. Some current Action documentation describes stronger behavior than the implementation provides.

The existing query compiler and query repair controller do not need architectural changes for this work.

## 3. Public request contract

`mode` is required. Unknown fields and mixed invocation forms are rejected before provider access.

| Form | Required fields | Optional fields | Forbidden fields |
|---|---|---|---|
| New preview | `mode=preview`, `concept`, `action`, `key` | `args`, `idempotency_key`, `expected_schema_ver` | `invocation_id` |
| New execution | `mode=execute`, `concept`, `action`, `key` | `args`, `idempotency_key`, `expected_schema_ver` | `invocation_id` |
| Continue execution | `mode=execute`, `invocation_id` | none | object, argument, version, and idempotency fields |
| Inspect status | `mode=status`, `invocation_id` | none | object, argument, version, and idempotency fields |

`idempotency_key` is required for every new invocation of a mutating Action, including `preview`; it is optional for a declared read Action. A key must be a nonempty string of at most 128 characters. A fresh read invocation without a key gets its own operation ID and is not deduplicated across calls.

Examples:

```json
{
  "mode": "execute",
  "concept": "Track",
  "action": "set_unit_price",
  "key": {"track_id": 1},
  "args": {"unit_price": "1.29"},
  "idempotency_key": "price-change-request-001"
}
```

```json
{"mode": "status", "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce"}
```

### Preview semantics

Preview validates the request, authorizes visibility and preview access, performs declared read-only inspection, and persists an immutable prepared invocation and its inspection evidence. It does not execute business writes, send the mutating HTTP request, or request/approve an approval. It can therefore return an `invocation_id` for subsequent execution without accepting replacement parameters.

Metadata writes for preparation are explicit; "preview" does not mean zero database I/O. If the provider cannot predict the effect, the result sets `preview.available=false` and states the limitation. It must not fabricate an exact before/after diff.

Repeating preview with the same request key returns the original record and observation time. It never refreshes a prepared snapshot silently or resets an executed operation. A new preview observation requires a new key. Execution always rechecks relevant state.

### Execution semantics

A new execution performs the same preparation internally. With current authorization and tenant preauthorization, it proceeds in the same tool call. Otherwise it creates a pending approval and returns that normal lifecycle state.

Execution by ID uses only the frozen request. A previously successful invocation returns its receipt without dispatching again. A `running` or `unknown` invocation returns its current state without initiating another provider call. Approval by itself never starts execution.

### Status semantics

Status uses only the persisted record, current caller authorization, and the clock. It does not initialize tables, re-inspect business data, call the downstream system, renew leases, request approval, execute, retry, or reconcile. It remains usable when the old Action definition has been removed or changed, subject to current authorization for that recorded action identity.

Expiry can be projected from timestamps without updating storage. Execution, approval, or a maintenance worker can persist the matching expiry transition later.

## 4. Results and lifecycle

Once an invocation is successfully resolved, return the normal `ok=true` tool envelope containing a typed Action result. `ok=true` means the service handled the request; the business outcome is `data.status`. This applies to preview, execution, replay, and status, including stored failed outcomes. Malformed requests, denied access, unknown IDs, and conflicts that cannot resolve an invocation use `ok=false` and the standard error envelope.

Public fields:

- `mode`, `invocation_id`, `status`.
- `action` as the fully qualified `Concept.action` name; `target` using the existing T-Box Key semantics.
- `schema_ver`, `execution_ver`, and timestamps (`created_at`, `observed_at`, `updated_at`, `expires_at`).
- `approval`: requirement and decision status, without credentials or a reusable approval capability.
- `preview`: availability, declared property/link changes, and a limitation message when unavailable.
- `effect_state`: `not_started`, `not_applied`, `applied`, or `unknown`.
- `result`: validated declared outputs and semantic object references, when available.
- `result_available`, `error`, `warnings`, and deterministic `next_step` as applicable.

After retention compaction, the public target and detailed preview may be absent. Preserve the invocation/action identity, terminal outcome, versions, and timestamps, and explicitly report that historical detail is unavailable.

All server-authored messages, labels, schema descriptions, and CLI output are English. User data, ontology-authored business text, and model-authored answers retain their intended language.

| Stored state | Meaning | Allowed progression |
|---|---|---|
| `prepared` | Frozen request and preview; no approval requested | explicit execute to `pending_approval` or `ready`; expiry or known rejection |
| `pending_approval` | Exact invocation awaits a trusted decision | `ready`, `denied`, `expired` |
| `ready` | Preauthorized or approved; not dispatched | explicit execute to `running`; expiry or known rejection |
| `running` | One worker owns the execution attempt, or downstream processing continues | `succeeded`, `failed`, `unknown` |
| `succeeded` | Business application is confirmed | terminal; receipt replay only |
| `failed` | Operation rejected or a non-application/rollback is confirmed | terminal; a new operation requires a new key and applicable approval |
| `unknown` | Application cannot be determined safely | trusted reconciliation to `succeeded` or `failed`; no redispatch in v1 |
| `denied` | Approval was refused | terminal |
| `expired` | Undispatched invocation/approval expired | terminal |

The public response distinguishes an Action's semantic `idempotent` declaration from the runtime's per-invocation deduplication guarantee. Neither a generic error nor an Agent changing its request key proves that redispatch is safe.

A confirmed HTTP application followed by output validation failure stays `succeeded` with `effect_state=applied`, `result_available=false`, and `output_validation_error`. A database result validation failure occurs before commit, rolls back the transaction, and becomes `failed/not_applied`. HTTP 202 is `running`, never business success by itself. Where an HTTP write reaches another system before A-Box ingestion, the receipt reports downstream confirmation separately from A-Box visibility.

## 5. T-Box authoring and provider contracts

Retain one authored Action definition. Add aliases and bounded scalar constraints to existing parameter definitions as needed for the acceptance examples. Generate validation and JSON Schema from these definitions using Pydantic. Reject unknown parameters, ambiguous coercions (including booleans as integers), invalid enum literals, non-finite numbers, and oversized inputs. Represent decimal values canonically without binary floating-point loss.

Reuse the existing public object Key. Normalize scalar and single-part object forms to the same typed key. Keep key order deterministic for composite keys. Store object binding and business arguments in separate namespaces; reject collisions with reserved SQL binding names.

SQL inspection receives `_oda_tenant_id` and `_oda_principal_id` from trusted context in the reserved namespace. An Action grant covers the tenant's mapped objects unless its inspection/business implementation enforces a narrower scope; it never permits reading another tenant's invocation or bypassing that narrower scope.

Public discovery exposes semantic Action metadata, derived mutability, mode support, input/output schemas, and whether preview is configured. HTTP URLs, SQL, credentials, physical columns, and private inspection state are not exposed. Search documents include Action names, descriptions, and aliases while keeping the existing ontology discovery tools.

### PostgreSQL inspection and execution

Extend the private SQL binding with an `inspection_statement` for mutating Actions and a bounded `max_affected_rows`. Require exactly one of `statement` or `procedure`. The inspection uses ordinary administrator-authored PostgreSQL SQL with the same bound target/argument values as execution. It returns at most one row with this fixed provider result shape:

```text
allowed: boolean
reason_code: optional string
message: optional English string
state: JSON object containing private values relevant to eligibility and freshness
preview: optional ActionPreview object using public Property/Link names
```

Zero inspection rows means the authorized target was not found. More than one row, invalid output shape, or an unsupported preview reference is an authoring error. Missing write inspection disables that Action with an actionable configuration error; it does not invent a safe preview. The preview DTO is descriptive output only and is never interpreted as mutation instructions.

Inspection is executed in a database read-only transaction during preparation. During actual SQL execution it is repeated in the serializable business transaction; the provider rejects changed relevant state and failed conditions before writing. The write statement/procedure remains authoritative business logic. Check row effects and validate declared outputs before committing. DML row counts bound the directly affected rows; procedures or triggers changing additional objects require a reviewed implementation that enforces/reports their full scope. Do not claim that a returned row count proves the total effect of arbitrary procedure code. Read Actions execute under database-enforced read-only transactions and bounded results.

Action SQL is trusted deployment configuration, never generated or supplied by the calling Agent. Static SQL checks reject multiple statements and unsupported commands; database permissions and reviewed bindings remain the enforcement boundary. A procedure eligible for the atomic SQL provider must have only transactional database effects. Statements that trigger external calls or nontransactional business effects require a different provider contract and are not certified by rollback.

### HTTP binding

Keep endpoints deployment-configured and bind secrets by tenant plus configured credential reference. Never accept caller-supplied destinations or credentials. Honor per-binding timeouts and deployment request/response bounds; disable automatic redirects and mutating retries. New writes require an explicit permitted endpoint/credential configuration.

Retain `body_template` only as a constrained JSON template: parse the JSON first and substitute exact `$parameter` string leaves with typed normalized values. Do not use string interpolation to manufacture JSON or silently leave unresolved placeholders. Bind reserved target-key placeholders from the authoritative target, never from `args`. Arbitrary transforms belong in a registered deployment adapter, not a new expression language.

Map declared output fields from a JSON object response; discard undeclared provider fields. When no outputs are declared, return a receipt without a raw response body. A deployment adapter can supply domain-specific inspection, success classification, and status lookup using ordinary code. Register adapters explicitly at service construction/configuration with a version; do not dynamically import code named by Agent input.

HTTP status alone does not establish application semantics for an arbitrary endpoint. The configured adapter must define which response proves application, which proves rejection without application, and how to extract an accepted operation handle. Treat undocumented outcomes, including ambiguous 5xx responses or acceptance without a usable lookup mechanism, as unknown. This contract is required before enabling an HTTP write.

Adapters can inspect through explicitly safe read endpoints, but preview never calls the mutation endpoint. The default HTTP inspection can report parameter validation and known target identity only, with `preview.available=false`; backend business preconditions remain authoritative. Guarded writes must use the backend's conditional token/version facility when available, or declare that no cross-system atomic state guard can be promised.

## 6. Authorization and approvals

Introduce a trusted `ActionActor(tenant_id, principal_id)` supplied by the transport/deployment. REST keys resolve both the tenant service and a configured principal. MCP and demo use an explicitly configured principal. A legacy tenant key maps to a named service principal, not an asserted human identity. Actor fields are never accepted as public tool arguments.

Use a small deployment-owned allowlist of `(principal, action, mode)` grants plus per-action preauthorization and separate review/reconciliation permissions. Do not build a policy expression language. Default mutating grants are absent. Granting execution permits requesting an approval; preauthorization is a separate choice. Preview/status permission does not imply execution permission.

v1 invocation access is tenant- and owner-scoped; trusted reviewers have explicit review access. General delegation is outside v1. Object scope is enforced before disclosing previews and again before execution; SQL inspection or the business endpoint must validate all object references used by the operation.

Approval binds tenant, requester, invocation ID, normalized request hash, ontology version, execution binding version, inspection fingerprint, and expiry. The trusted approver is authenticated separately and recorded. Approval makes the invocation ready; it does not run the operation. Consume execution authorization atomically when claiming an attempt; a failed or denied operation cannot transfer its approval to another invocation.

An authenticated management REST endpoint and local operator CLI support review/approve/deny. They are not additional Agent tools and no `mode=approve` exists. The CLI is a privileged local administration boundary; record the OS/operator identity and require an explicit tenant. An Agent-supplied `approved=true`, approval ID, or user name is never authoritative.

## 7. Durable storage and deduplication

Use PostgreSQL for an invocation table and append-only lifecycle events. Add versioned migrations through Alembic for ODA-owned Action tables only; do not manage business schemas or retrofit every existing ODA table into this release.

`oda.action_invocations` includes UUID identity, tenant/principal, action identity, canonical target/args and request hash, frozen public validation contract, schema/execution versions, inspection state/fingerprint, approval metadata, lifecycle state, attempt owner, deadlines, downstream operation handle, safe receipt/error, and timestamps. `oda.action_events` records actor, event, request/attempt identity, and redacted details. Store only necessary business values, never bearer tokens or complete raw provider responses.

The uniqueness boundary is `(tenant_id, principal_id, idempotency_key)` when a key is supplied. A request hash covers the canonical action, target, and arguments; mode is excluded so preview and execute can refer to the same intent. The record separately binds the frozen schema and execution versions. On replay, validate against the frozen contract before comparing intent; do not reinterpret old arguments using a newly deployed Action definition.

Lookup an existing idempotency record before rejecting a terminal replay against today's T-Box. A changed explicit version precondition conflicting with the recorded invocation is a conflict. A pending invocation whose active schema/binding changed becomes a known pre-execution failure and requires a new request. Old completed receipts remain readable and replayable.

Create/reserve operations and acquire execution ownership with unique constraints and conditional updates, not check-then-insert application logic. Every state change uses a transaction and appends a lifecycle event. A lease expiry never grants permission to blindly repeat an external operation.

### SQL atomicity

Persist the claim before beginning business execution so status can report `running`. The subsequent serializable transaction locks the invocation row, verifies the owner/attempt, rechecks relevant business state, executes, validates the result, and commits the mutation, receipt, and success event together. Keep the metadata and mutated data in the same PostgreSQL database for this guarantee.

If a worker crashes before or during that transaction, a recovery worker obtains the invocation lock after the lease expires and determines whether a success receipt exists. A stale worker must fail its owner/state check before it can dispatch. Known rollback is recorded as failure in a separate transaction. A connection failure around COMMIT is reconciled before claiming non-application. Do not hold a transaction or object lock while waiting for a human decision.

### HTTP uncertainty

Commit the intent/attempt before the network request. Persist the observed receipt afterward. This cannot be atomic with the remote system. Send a stable per-invocation downstream idempotency key only according to the configured endpoint contract; a header alone is not proof of endpoint deduplication.

An ambiguous transport/server outcome becomes `unknown`. An explicit downstream acceptance with a usable operation handle becomes `running`. A reconciliation adapter queries that operation without submitting it again. No automatic mutating HTTP redispatch is included in v1, including after a lease expires.

Provide `oda actions reconcile --once` and `--watch` as deployment/operator functionality. A fixed, bounded polling loop checks only due records using configured read-only adapters. `mode=status` only observes locally stored progress. A late definitive response can settle the same attempt if no terminal contradictory outcome exists; all updates use attempt identity/state predicates and events.

## 8. Limits, expiry, and operations

Proposed defaults:

- Prepared invocation / approval expiry: 900 seconds, applying only before dispatch.
- Action SQL timeout: 5000 ms; lock timeout: 1000 ms.
- Input budget: 64 KiB; public receipt/output budget: 1 MiB.
- Deployment maximum affected SQL rows: 100, tightened by each Action; example scalar updates require exactly one target row, while adding an existing relationship can return a verified no-op.
- HTTP timeout: existing binding default 15 seconds; downstream adapter defines completion semantics.
- Reconciliation concurrency: 2; polling interval: 5 seconds; no automatic mutation retries.
- Full terminal receipt retention: 30 days through explicit maintenance; preserve deduplication tombstones and frozen validation contracts after compaction. Do not expire idempotency keys into newly executable requests automatically.

Enforce permissions and generic admission before reading operation details. Distinguish action mode in admission so status requests are not starved behind the mutation semaphore. Status still observes general tenant request limits.

Metrics use bounded labels such as mode, status, provider kind, and normalized error category. Tenant/principal/action names, arguments, object IDs, and invocation IDs stay out of metric labels. Logs/traces correlate the invocation ID without disclosing secrets. Record terminal failures, denied approvals, unknown effects, conflicts, and reconciliation outcomes distinctly.

Missing Action metadata migrations block Action execution/readiness with a clear configuration error; query-only deployments remain usable. Status never attempts an on-demand migration.

## 9. Migration and rollout

This is an explicit Action API revision, not an inferred compatibility shim. Publish the required `mode` schema consistently in REST, MCP, and the demo. Reject old `dry_run`, externally supplied `approval_id`, and mode-less calls before business execution with English migration guidance. Preserve the tool name and total public tool count.

Migrate example definitions, callers, and tests together. Replace blanket write bypasses with explicit grants/preauthorizations; old flags must not silently authorize all newly deployed Actions. Legacy approval and idempotency rows lack sufficient identity/version information and cannot authorize new executions. Retain them for historical inspection; require a fresh prepared invocation and approval. Do not drop legacy tables automatically.

Rollout: stop old Action dispatch, drain known active operations, migrate ODA-owned metadata, deploy definitions and per-principal policy, start the new runtime/reconciler, and run deterministic smoke tests. Returning to an old binary with writes enabled could bypass the new ledger, so emergency rollback disables writes first and preserves new records for forward recovery.

## 10. Acceptance and non-goals

Use disposable PostgreSQL databases for mutating/concurrency/migration tests; never mutate the user's current demo fixtures. Cover real business state plus stored receipts, not only source text or mocked method calls.

Required acceptance includes:

1. Single-call preauthorized SQL execution and an explicit preview-to-execute flow.
2. Pending approval, trusted approval, explicit continuation, denial, and expiry.
3. Scalar/composite keys, strict parameters, forbidden target overrides, output validation, and budgets.
4. Same-key replay, changed-request conflicts, concurrent execution, and restart/commit ambiguity.
5. Tenant/principal/object scope and mode-specific grants, including read-only status credentials.
6. Stale ontology/binding and changed relevant business state, without repeated side effects.
7. HTTP success, known rejection, ambiguous timeout, accepted async work, confirmed application with invalid output, and reconciliation without redispatch.
8. Status performs no business/provider/state mutations, including after expiry and Action removal.
9. REST/MCP/demo canonical requests, structured results, and traces agree; only `status=succeeded` supports a claim of completed business work.
10. English deterministic product copy, generated documentation consistency, and no regressions in the Modeled SQL path.

No live LLM call is required to establish these deterministic guarantees. A scripted Agent/transport acceptance flow is mandatory; optional live-model demonstrations follow only after these checks pass.

## 11. References

- [Existing action safety decision](../../adr/0006-action-safety.md).
- [Current service specification](../../SPEC.md).
- [Pydantic validation and JSON Schema](https://docs.pydantic.dev/latest/concepts/models/).
- [Alembic migration environments](https://alembic.sqlalchemy.org/en/latest/tutorial.html).
- [SQLAlchemy connection and transaction control](https://docs.sqlalchemy.org/en/20/core/connections.html).
- [PostgreSQL transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html).
- [PostgreSQL sequence behavior on rollback](https://www.postgresql.org/docs/current/functions-sequence.html).
- [Stripe request-key conflict and replay design](https://docs.stripe.com/api/idempotent_requests?lang=curl).
- [MCP tool annotations](https://modelcontextprotocol.io/specification/2025-11-25/schema#toolannotations): annotations are hints; the mixed-mode Action tool must be declared conservatively and authorization enforced server-side.
