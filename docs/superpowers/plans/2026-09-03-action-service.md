# Action Service v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Use subagents only when separately authorized. Steps use checkbox syntax for tracking.

**Goal:** Deliver one reliable public Action tool with explicit preview, execution, and status modes, backed by durable operation records, trusted authorization/approval, and PostgreSQL/HTTP providers.

**Architecture:** Preserve `ObjectType.actions` as the sole authored semantic contract and keep the existing nine tools. `invoke_action` accepts a new request or an existing invocation ID according to its required mode. A service-owned invocation ledger freezes intent and coordinates approval, deduplication, execution, and receipts; business mutations remain in reviewed SQL or configured business APIs.

**Tech Stack:** Python 3.12+, existing Pydantic/SQLAlchemy/SQLGlot/HTTPX/FastAPI/MCP/PostgreSQL stack; add Alembic for Action metadata migrations. No Agent framework, workflow engine, or policy-expression dependency is required.

**Spec:** [Action Service v1 Design](../specs/2026-09-03-action-service-design.md). Read the design before executing any task. This plan and design are proposals; no implementation is claimed by unchecked tasks.

## Global constraints

- The only public Action tool is `invoke_action`, with a required `mode` of `preview`, `execute`, or `status`.
- Keep the existing nine public tools. Do not introduce `prepare_action`, `get_action_invocation`, an Action DSL, a public IR, or an independently authored business schema.
- All server-authored messages, labels, schema descriptions, and CLI output are English.
- Preview may persist preparation metadata but never executes business writes or the mutating HTTP request. Status never changes operation/business state or calls a provider.
- Invocation state belongs to ODA; conversation history, intent planning, and user dialogue belong to the external Agent.
- Only trusted deployment identities and administrative endpoints can authorize/approve; no Agent-supplied actor or approval flag is accepted.
- Parameters cannot override object identity, and approval cannot be reused for a different invocation.
- Mutating invocations require a caller-supplied idempotency key from the first preview/execute request. Lookup/replay, claim, and completion must remain correct across processes.
- SQL mutation, successful receipt, and success event commit in the same PostgreSQL transaction. No such atomic guarantee is claimed for HTTP.
- HTTP uncertainty never triggers an automatic mutating retry in v1.
- Never reinterpret old completed operations against a new Action definition. Pending operations are rechecked against current policy, schema/binding, and relevant business state.
- Use disposable databases for mutation, concurrency, fault-injection, and migration tests. Live demo/business datasets are not test scratch space.
- Preserve current unrelated local changes when implementation begins. At planning time these include the English grounding-label fix, `tests/test_zyb_marketing_tbox.py`, `.playwright-cli/`, and `examples/chinook/eval-report-analysis.json`.
- Execute approved work in an isolated `codex/` branch/worktree. Commit independently verified tasks; merging and pushing require the applicable user authorization.

---

## Milestones and dependencies

| Milestone | Tasks | Reviewable outcome |
|---|---|---|
| M1: contract and durable foundation | 1–4 | Validated Action intent, principals/grants, versioned storage, and concurrent deduplication |
| M2: PostgreSQL lifecycle | 5–7, 9–10 (SQL path) | Preview, approval, execution, and status work through the actual public tool |
| M3: HTTP and operations | 8, 11, then HTTP checks in 9–10 | Explicit downstream outcomes, reconciliation, expiry, and operational controls |
| M4: release gate | 12 | Scripted end-to-end acceptance, examples, documentation, and core CI |

Recommended execution order: 1 → 2 → 3 → 4 → 5 → 6 → 7 → 9 → 10 → 8 → 11 → 12. Tasks 9–10 define provider-neutral dispatch; an unavailable HTTP execution binding returns an explicit configuration error until Task 8 is integrated. Re-run their HTTP acceptance cases after Task 8.

## File responsibilities

| File / area | Responsibility |
|---|---|
| `src/oda/tbox/model.py`, `loader.py`, `lint.py` | Single authored Action definition, strict authoring checks |
| `src/oda/abox/actions/contracts.py` (new) | Runtime intent, inspection, record, and result types; not another authoring schema |
| `src/oda/abox/actions/validation.py` (new) | Derived parameter/key/output validation and canonical fingerprints |
| `src/oda/abox/actions/policy.py` (new) | Trusted actor, mode grants, preauthorization, review access |
| `src/oda/abox/actions/store.py` | Durable records, state transitions, attempt claims, append-only events |
| `src/oda/abox/actions/migrations/` (new) | Packaged Alembic revisions scoped to Action metadata |
| `src/oda/abox/actions/inspection.py` (new) | Read-only SQL inspection and validated public previews |
| `src/oda/abox/actions/sql.py` (new) | Atomic PostgreSQL execution and result handling |
| `src/oda/abox/actions/http.py` (new) | Typed HTTP binding, adapter registry, dispatch classification |
| `src/oda/abox/actions/recovery.py` (new) | Fenced SQL recovery and read-only HTTP reconciliation |
| `src/oda/abox/actions/operations.py` | Three-mode orchestration; no provider-specific implementation details |
| `src/oda/runtime/config.py`, `tenants.py` | Action limits, principal resolution, deployment grants |
| `src/oda/transport/rest/action_admin.py` (new) | Authenticated approval review endpoints, outside the Agent tool list |
| `src/oda/transport/cli/actions.py` (new) | Migration, review, reconciliation, and maintenance commands |
| Existing REST/MCP/tool-contract/demo files | One canonical request/result contract and accurate Action traces |
| `tests/actions/` (new) | Isolated behavioral, database, concurrency, and fault-injection tests |

Keep existing unrelated query and recall implementation boundaries intact. Migrate existing Action tests/callers before removing legacy execution code.

Database-backed verification must set `ODA_TEST_DSN` to a seeded disposable integration database before running suites that still use the shared `engine` fixture. The new Action fixture creates its own disposable databases on that test server. Never rely on the repository's default live demo DSN for mutating tests.

## Shared interfaces

The following names are fixed for this plan. Define the types in Task 1 and the methods in the owning task; do not invent alternative names in downstream tasks.

- `ActionActor(tenant_id: str, principal_id: str)`: immutable trusted identity.
- `ResolvedAction`: Action identity, existing `ActionDef` and Object Type, frozen public input/output validation schemas, `schema_ver`, `execution_ver`.
- `ActionIntent`: actor, Action identity, normalized target key and args, optional idempotency key and expected version.
- `ActionPreview`: `available`, typed public Property/Link changes, optional limitation message. Preview changes are descriptive only.
- `ActionInspection`: `allowed`, optional reason/message, private JSON `state`, validated `preview`.
- `InvocationRecord`: typed persisted fields from design §7, including immutable intent/versions and lifecycle/attempt state.
- `ActionResult`: public fields and lifecycle semantics from design §4; excludes private inspection state, SQL, URLs, credentials, and raw provider responses.
- `InvokeActionRequest`: flat Pydantic request model with required mode and mutually exclusive new/by-ID forms. Derived JSON Schema describes the same conditional requirements.
- `ActionToolResult`: typed standard envelope for Action results or request-level errors.
- `resolve_action(tbox, schema_ver, concept, action, *, adapter_version="builtin-v1") -> ResolvedAction`.
- `validate_intent(actor, request, resolved) -> ActionIntent`; `request_fingerprint(intent) -> str`; `inspection_fingerprint(inspection) -> str`.
- `validate_outputs(resolved, value) -> dict`; decimal wire values are exact canonical strings.
- `ActionPolicy.require(actor, action_id, mode, *, owner_principal_id=None) -> None`; `is_preauthorized(actor, action_id) -> bool`; `require_review(actor, action_id) -> None`; `require_reconcile(actor, action_id) -> None`.
- `InvocationStore.reserve(intent, resolved, inspection, *, now) -> InvocationRecord`; `lookup_key(actor, key) -> InvocationRecord | None`; `get(actor, invocation_id) -> InvocationRecord`.
- `InvocationStore.claim(actor, invocation_id, *, now) -> InvocationRecord | None`: atomically moves a ready record to running with a unique attempt token.
- `InvocationStore.finish(conn, record, *, status, effect_state, receipt=None, error=None) -> InvocationRecord`: conditional completion plus event using the supplied transaction.
- `inspect_sql(engine, resolved, intent, *, connection=None) -> ActionInspection`.
- `ApprovalService.decide(actor, invocation_id, decision, *, now) -> InvocationRecord`, with decision `approve` or `deny`.
- `SqlActionExecutor.run(actor, claimed_record) -> InvocationRecord`.
- `HttpActionExecutor.run(actor, claimed_record) -> InvocationRecord`.
- `ActionReconciler.run_once(actor, *, now, limit) -> dict[str, int]`.
- `ActionOperations.invoke(request, actor) -> ActionResult`.
- `to_public_result(record, *, mode, now) -> ActionResult`: pure projection, including non-mutating expiry projection.

`InvocationStore.get` always enforces tenant ownership and record-owner scope; reviewer/admin reads use a separately named, authorized administrative method. Never add a public `bypass_tenant` flag.

## Task 1: Typed Action intent and the three-mode contract

**Files:** Create `src/oda/abox/actions/contracts.py`, `validation.py`, `tests/actions/test_contracts.py`, `tests/actions/test_validation.py`; modify `src/oda/tbox/model.py`, `loader.py`, `lint.py`, and `src/oda/transport/results.py` for the new models. Replace the existing REST request model only when all transports switch in Task 10.

**Interfaces:** Produces all shared DTOs, `InvokeActionRequest`, `ActionToolResult`, `resolve_action`, `validate_intent`, the two fingerprint functions, and `validate_outputs`. No execution or schema migration happens in this task.

- [ ] Add request-shape tests before implementation:

```python
def test_status_rejects_business_arguments():
    with pytest.raises(ValidationError):
        InvokeActionRequest.model_validate({
            "mode": "status",
            "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce",
            "args": {"unit_price": "1.29"},
        })


def test_mode_is_required_even_for_an_existing_invocation():
    with pytest.raises(ValidationError):
        InvokeActionRequest.model_validate({
            "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce"
        })
```

- [ ] Run `uv run --locked pytest -q tests/actions/test_contracts.py tests/actions/test_validation.py`; confirm the tests fail for the absent contract, then implement mode/form validation and expose matching conditional JSON Schema. Define the new `InvokeActionRequest` in `actions/contracts.py`; in Task 10 re-export it from the existing REST import location used by the registry.
- [ ] Extend `ActionDef` with aliases; derive public mutability from the existing binding. Extend `ParamDef` with numeric bounds and string length/pattern constraints using the existing types. Require exactly one SQL statement/procedure and an inspection for a production-enabled SQL write. Add `SqlEffect.inspection_statement` and `max_affected_rows`; do not add executable edit lists.
- [ ] Implement canonical key/argument validation using generated Pydantic validators. Required/missing/null/unknown values, enum literals, decimal precision, and reserved `id` / `key_*` binding collisions must fail deterministically. Store keys and arguments separately. Normalize `1` and `{"track_id": 1}` as the same single-part target, but never normalize `true` to integer `1`.
- [ ] Add tests for typed composite keys, missing parts, unknown args, invalid enums, false-as-int, exact decimal normalization, non-finite numbers, output filtering/validation, and stable request hashes. Hash semantic request values independently of mode; bind the schema/execution versions separately.
- [ ] Define fixed preview DTOs that validate referenced public properties/links against the resolved T-Box. The DTO is output-only; no executor consumes it as mutation instructions. Verify private binding fields do not appear in the derived public schema.
- [ ] Run `uv run --locked pytest -q tests/actions/test_contracts.py tests/actions/test_validation.py tests/test_tbox.py tests/test_tbox_v4.py tests/test_tbox_lint.py`. Keep missing-inspection enforcement at Action enablement/resolution, so existing query-only T-Box loading remains usable. Commit this deliverable as `feat: define typed action invocation contract`.

## Task 2: Versioned invocation storage and isolated test infrastructure

**Files:** Create `src/oda/abox/actions/migrations/env.py`, `script.py.mako`, `versions/0001_action_invocations.py`, `src/oda/transport/cli/actions.py`, `tests/actions/conftest.py`, `tests/actions/test_migrations.py`; modify `store.py`, `src/oda/transport/cli/main.py`, `pyproject.toml`, `uv.lock`.

**Interfaces:** Produces `migrate_actions(engine) -> None`, `action_storage_ready(engine) -> bool`, invocation/event tables, and an `action_env` fixture. Store reservation/claim behavior follows in Task 4.

- [ ] Add an `action_env` fixture that creates a validated UUID-named disposable PostgreSQL database using the test server connection and records its exact name for teardown. Seed `business.track`, `business.playlist`, and `business.playlist_track`, plus two tenants/principals and minimal T-Boxes. Provide fields `engine`, `tbox`, `actor`, `other_actor`, `reviewer`, and helpers `price(track_id)`, `set_price(track_id, value)`, `membership_count(playlist_id, track_id)`. These helpers use real SQL; they do not replace the runtime under test. Creation failure is a required-test failure in CI.
- [ ] Add the migration regression:

```python
def test_action_migration_is_repeatable_and_preserves_business_data(action_env):
    before = action_env.price(1)
    migrate_actions(action_env.engine)
    migrate_actions(action_env.engine)
    assert action_storage_ready(action_env.engine)
    assert action_env.price(1) == before
    tables = sa.inspect(action_env.engine).get_table_names(schema="oda")
    assert "action_invocations" in tables
    assert "action_events" in tables
```

- [ ] Run the migration test and confirm the missing migration behavior. Add Alembic through `uv add alembic` during implementation, inspect the resulting dependency diff, and package the migration resources so an installed wheel can run them.
- [ ] Create the invocation and append-only event tables with the design's fields, status constraints, foreign keys, and lookup indexes. Use a partial unique index on `(tenant_id, principal_id, idempotency_key)` for non-null keys. Lifecycle updates append events; event payloads exclude credentials and raw responses. Use a dedicated Action Alembic version table in `oda` to avoid adopting unrelated schemas.
- [ ] Implement `oda actions migrate` and `oda actions storage-status`. Migrations are explicit operations, never a side effect of status calls. Test existing legacy Action tables remain intact and cannot become new execution authorization.
- [ ] Verify repeat migration, fresh install, legacy coexistence, concurrent migration serialization, and packaged migration-resource availability. Run `uv run --locked pytest -q tests/actions/test_migrations.py`. Commit as `feat: add versioned action invocation storage`.

## Task 3: Trusted principals, mode grants, and per-action preauthorization

**Files:** Create `src/oda/abox/actions/policy.py`, `tests/actions/test_policy.py`; modify `src/oda/runtime/tenants.py`, `config.py`, `src/oda/application/service.py`, and `tests/test_tenants.py`.

**Interfaces:** Produces `ActionGrant(tenant_id, principal_id, action_id, modes, preauthorized=False, review=False, reconcile=False)`, `ActionPolicy`, and `TenantRegistry.resolve_identity(api_key) -> tuple[OdaService, ActionActor] | None`. Existing non-Action resolution remains available while transports migrate.

- [ ] Add explicit authorization tests:

```python
def test_status_grant_does_not_authorize_execute():
    actor = ActionActor(tenant_id="acme", principal_id="observer")
    policy = ActionPolicy(grants=[ActionGrant(
        tenant_id="acme", principal_id="observer",
        action_id="Track.set_unit_price", modes=("status",),
    )])
    policy.require(actor, "Track.set_unit_price", "status",
                   owner_principal_id="observer")
    with pytest.raises(OdaError) as exc:
        policy.require(actor, "Track.set_unit_price", "execute")
    assert exc.value.code == "permission_denied"
```

- [ ] Run `uv run --locked pytest -q tests/actions/test_policy.py`; confirm failure, then implement the fixed allowlist and independent preauthorization/review/reconciliation checks. No policy expression evaluator is added.
- [ ] Extend tenant configuration to associate each credential with a stable principal and action grants, while sharing the tenant's service instance. Resolve identity before dispatch and never copy actor fields from public JSON. A legacy key gets a documented service-principal identity; mutating grants require explicit configuration.
- [ ] Thread a deployment-bound default actor into local MCP/demo/service construction. An authenticated REST principal overrides only through trusted server context. Preserve general tenant isolation, and make absent/mismatched actor context fail closed for Actions.
- [ ] Define explicit grants/preauthorizations and the migration error for the blanket write bypass; activate rejection when the public runtime switches in Task 10. Never silently grant future Actions. Test two principals in one tenant and the same principal ID in two tenants.
- [ ] Run policy and tenant tests, with real transport identity tests completed in Task 10. Commit as `feat: authorize actions by principal and mode`.

## Task 4: Reservation, fingerprints, replay, and concurrent claims

**Files:** Modify `src/oda/abox/actions/store.py`; create `tests/actions/test_store.py`, `tests/actions/test_idempotency.py`; extend `tests/actions/conftest.py`.

**Interfaces:** Produces `InvocationStore` methods from the shared interface plus authorized state/event helpers used by approvals and providers. Adds fixture `prepared_intent`, `resolved_action`, and `inspection` using Task 1 validation and Task 2 data.

- [ ] Add the behavioral replay test:

```python
def test_same_key_resolves_to_one_frozen_intent(
    action_env, prepared_intent, resolved_action, inspection
):
    store = InvocationStore(action_env.engine)
    first = store.reserve(prepared_intent, resolved_action, inspection,
                          now=datetime.now(timezone.utc))
    second = store.reserve(prepared_intent, resolved_action, inspection,
                           now=datetime.now(timezone.utc))
    assert first.invocation_id == second.invocation_id
    assert first.request_hash == second.request_hash
    assert first.observed_at == second.observed_at
```

- [ ] Run `uv run --locked pytest -q tests/actions/test_store.py tests/actions/test_idempotency.py`; confirm the absent behaviors, then implement reserve with PostgreSQL uniqueness and conflict resolution. Do not use an unprotected SELECT followed by INSERT.
- [ ] On same-key replay, authorize the actor and compare the incoming intent against the frozen validation contract. Changed parameters/action/target conflict. Preview/execute mode changes alone do not conflict. Explicit version conflicts are rejected; terminal records do not depend on the current T-Box being loadable.
- [ ] Implement `get`, tenant/owner-scoped key lookup, transactional event append, and `claim` using conditional state updates plus a unique attempt token. Concurrent calls must yield one winning dispatch owner. Store only an idempotency-key digest in ordinary logs.
- [ ] Add a two-connection barrier test for simultaneous reservations and claims; assert one invocation and one owner. Add key reuse across tenants/principals, changed-request conflicts, composite-key ordering, forbidden cross-owner reads, and event atomicity tests. Do not use sleeps to manufacture timing.
- [ ] Run the two suites against the disposable database and commit as `feat: make action invocation replay concurrency safe`.

## Task 5: Read-only inspection, real preview, and object-state checks

**Files:** Create `src/oda/abox/actions/inspection.py`, `tests/actions/test_preview.py`; extend fixture definitions in `tests/actions/conftest.py`; modify T-Box validation only for checks specified in Task 1.

**Interfaces:** Produces `inspect_sql`, normalized inspection fingerprints, and the fixed SQL inspection response contract from design §5. New SQL fixture Actions include inspection SQL for price changes and playlist membership.

- [ ] Add a real preview test that verifies both business values and the absence of mutation statements:

```python
def test_price_inspection_does_not_apply_the_write(
    action_env, prepared_intent, resolved_action
):
    before = action_env.price(1)
    observed = inspect_sql(action_env.engine, resolved_action, prepared_intent)
    assert observed.allowed is True
    assert observed.preview.available is True
    assert action_env.price(1) == before
    assert observed.preview.changes[0].property == "unit_price"
```

- [ ] Run `uv run --locked pytest -q tests/actions/test_preview.py`; verify the missing inspection behavior, then execute the declared inspection under PostgreSQL read-only transaction enforcement. Use SQLAlchemy statement capture as an additional assertion, not as the sole evidence.
- [ ] For the price fixture, inspect the target and output `state={"unit_price": current}` and the public proposed change. For playlist membership, check the authorized playlist and referenced Track and include membership state. Return a verified no-op preview if the membership already exists. Bind `_oda_tenant_id` and `_oda_principal_id` from trusted context for scoped inspections; public arguments cannot replace them.
- [ ] Enforce zero/one-row semantics, required allowed/state types, bounded state/preview size, public Property/Link references, and English deterministic errors. An `allowed=false` result carries a stable precondition error without dispatch. Reject stale relevant state when inspection is repeated at execution.
- [ ] Include a write statement using a test sequence and a statement/event capture; assert preview never invokes the write or advances that sequence. Include denied preview access, missing targets, unknown related targets, and malformed inspection output. Preview inspection must not use the old execute-and-rollback path.
- [ ] Run the preview suite and commit as `feat: inspect actions without executing business writes`.

## Task 6: Bound approvals and trusted administration

**Files:** Add `ApprovalService` in `src/oda/abox/actions/policy.py`; create `src/oda/transport/rest/action_admin.py`, `tests/actions/test_approvals.py`; modify `store.py`, `src/oda/transport/cli/actions.py`, `main.py`, and `src/oda/transport/rest/app.py` to register the management router.

**Interfaces:** Produces `ApprovalService.decide` plus authorized management read/list methods. Public tool names and modes remain unchanged.

- [ ] Add approval binding and non-execution tests:

```python
def test_approval_makes_the_exact_invocation_ready_without_execution(
    action_env, pending_record, approvals, store
):
    before = action_env.price(1)
    approved = approvals.decide(
        action_env.reviewer, pending_record.invocation_id, "approve",
        now=datetime.now(timezone.utc),
    )
    assert approved.status == "ready"
    assert action_env.price(1) == before
    assert store.get(action_env.actor, approved.invocation_id).request_hash == pending_record.request_hash
```

- [ ] Define `pending_record` by reserving the real fixture intent and entering `pending_approval` through the authorized store transition. Instantiate `approvals` with the current policy and store. Run `uv run --locked pytest -q tests/actions/test_approvals.py` and confirm failure before adding decisions.
- [ ] Bind approval to immutable tenant/requester/intent/schema/execution/inspection fingerprints and expiry. Update decision plus lifecycle event atomically. Denial and expiry cannot be revived by repeated approval; duplicate identical decisions may return the existing result without granting another execution.
- [ ] Add authenticated management routes `GET /admin/actions/invocations`, `GET /admin/actions/invocations/{id}`, and `POST /admin/actions/invocations/{id}/decision`. The decision body contains only `decision`; actor and tenant come from authentication. Apply review grants and object visibility before returning details.
- [ ] Update local `oda approvals list|approve|deny` to use invocation UUIDs and an explicit tenant, recording the OS/operator identity. Legacy numeric approval IDs are historical data only. CLI errors explain how to create a new invocation.
- [ ] Cover cross-tenant decisions, guessed IDs, requester without review grants, actor spoofing, expiry, changed schema/binding, and racing approve/deny. Confirm no decision path calls a business provider. Commit as `feat: bind approvals to immutable action invocations`.

## Task 7: Atomic PostgreSQL execution and fenced recovery

**Files:** Create `src/oda/abox/actions/sql.py`, initial `recovery.py`, `tests/actions/test_sql_execution.py`, `test_sql_recovery.py`; modify `store.py` as needed for supplied-connection completion and owner locks.

**Interfaces:** Produces `SqlActionExecutor.run` and the SQL branch of `ActionReconciler.run_once`. A fixture `claimed_record` is made ready/preauthorized and claimed using Task 4; `executor` uses the actual engine, store, policy, and resolved Action.

- [ ] Add real exactly-one-invocation replay evidence:

```python
def test_sql_commit_records_the_effect_and_receipt_together(
    action_env, executor, claimed_record, store
):
    completed = executor.run(action_env.actor, claimed_record)
    assert completed.status == "succeeded"
    assert action_env.price(1) == Decimal("1.29")
    saved = store.get(action_env.actor, completed.invocation_id)
    assert saved.receipt["effect_state"] == "applied"
    assert saved.receipt["result"]["unit_price"] == "1.29"
```

- [ ] Run `uv run --locked pytest -q tests/actions/test_sql_execution.py tests/actions/test_sql_recovery.py`; confirm the missing executor, then implement a serializable business transaction. Lock and verify the claimed invocation/attempt before reinspection and mutation. Reauthorize against current policy, compare relevant inspection state and schema/binding, and enforce per-Action effect budgets.
- [ ] Validate SQL results and construct the bounded public receipt before committing the business mutation, receipt, and success event on the same connection. Use savepoints only where their rollback semantics are explicit; persist known failure after rolling back the business transaction. Read Actions use database-enforced read-only transactions.
- [ ] Inspect failures at before-dispatch, during-statement, before-commit, and after-commit-response boundaries. Known rollback becomes `failed/not_applied`; commit uncertainty is reconciled from the ledger before declaring non-application. Do not apply the query repair controller to a mutation.
- [ ] Implement SQL recovery by attempting the invocation row lock after the lease expires. Never change an active locked attempt. Fence a stale worker through state/attempt verification; if the business transaction never committed, record a known failure rather than automatically reapplying the mutation. An already committed receipt wins over an old worker's error report.
- [ ] Cover simultaneous price increments (non-idempotent business effect), connection loss after commit, process stop before the business transaction, denied/currently-revoked permissions, stale prices, changed related membership, budget overflow, output mismatch, and old completed receipt replay. Assert persisted business values and events in every case. Commit as `feat: execute sql actions with atomic receipts`.

## Task 8: HTTP outcomes and reconciliation adapters

**Files:** Create `src/oda/abox/actions/http.py`, `tests/actions/test_http_execution.py`, `test_http_reconciliation.py`; extend `recovery.py`, private `HttpEffect` binding validation, and tenant credential configuration.

**Interfaces:** Produces `HttpActionExecutor.run`; `HttpActionAdapter` with `version`, `inspect(intent) -> ActionInspection`, `classify(response) -> HttpObservation`, and `lookup(record) -> HttpObservation`; `HttpObservation` contains `effect_state`, optional validated output/operation handle, and whether processing continues. Register adapters by deployment-owned binding identity, never by public request strings.

- [ ] Build an `http_case` fixture with an actual persisted invocation and an HTTPX test transport. Its handler maintains a separate effect counter/operation state and can apply a change then raise a read timeout. This models external application independently from the local ledger.
- [ ] Add the ambiguous-outcome regression:

```python
def test_applied_http_timeout_is_not_redispatched(http_case):
    http_case.apply_then_timeout()
    first = http_case.executor.run(http_case.actor, http_case.claimed_record)
    assert first.status == "unknown"
    assert http_case.effect_count == 1
    http_case.reconciler.run_once(http_case.reviewer,
                                  now=http_case.now, limit=10)
    saved = http_case.store.get(http_case.actor, first.invocation_id)
    assert saved.status == "succeeded"
    assert http_case.effect_count == 1
```

- [ ] Run the HTTP suites to observe the missing behavior. Implement fixed endpoint/credential selection, exact typed JSON placeholder substitution, unresolved-placeholder rejection, disabled redirects and mutating retries, bounded streaming responses, and configured timeout enforcement even with an injected client.
- [ ] Persist dispatch ownership before sending. Map only explicitly documented adapter results to application or non-application. Handle accepted work with a lookup handle as running; treat ambiguous 5xx, read timeouts, or unclassifiable responses as unknown. Pass the stable downstream request key only when supported by the binding contract.
- [ ] Preserve confirmed application if output validation or output-size handling fails afterward: retain a small durable receipt with `result_available=false`. Discard raw provider body fields not declared as outputs; never echo request headers, secrets, or physical URLs into public receipts/errors.
- [ ] Implement read-only lookup with attempt identity and compare-and-set transitions. Unknown never redispatches. Late definitive responses and a concurrent reconciler cannot overwrite a terminal result; an adapter without lookup leaves the operation unknown with explicit operator guidance.
- [ ] Test JSON typing and reserved target binding, permitted endpoints, preview without mutation, known rejection, 202 processing, missing handles, timeout before/after application, dropped receipt persistence, oversized/malformed output, secret redaction, late replies, concurrent reconciliation, and two tenants with different credentials. Commit as `feat: track and reconcile external action outcomes`.

## Task 9: One service operation for preview, execute, and status

**Files:** Refactor `src/oda/abox/actions/operations.py`, `__init__.py`; modify `src/oda/application/service.py`; create `tests/actions/test_operations.py` and extend the disposable fixture with `sql_service`, `approval_service`, and later `http_service`.

**Interfaces:** Produces `ActionOperations.invoke(request, actor) -> ActionResult` and pure `to_public_result`. The public service method becomes keyword-oriented with `mode`, optional new-request fields or `invocation_id`, and an internal trusted actor parameter/bound default. No positional legacy mutation bypass remains.

- [ ] Add service-level behavior tests:

```python
def test_status_does_not_execute_an_approved_operation(approval_service, action_env):
    pending = approval_service.invoke_action(
        mode="execute", concept="Track", action="set_unit_price",
        key={"track_id": 1}, args={"unit_price": "1.29"},
        idempotency_key="approval-status-test",
    )
    approval_service.approve_approval(
        pending["invocation_id"], actor=action_env.reviewer,
    )
    before = action_env.price(1)
    status = approval_service.invoke_action(
        mode="status", invocation_id=pending["invocation_id"],
    )
    assert status["status"] == "ready"
    assert action_env.price(1) == before
```

- [ ] Run `uv run --locked pytest -q tests/actions/test_operations.py`, then implement dispatch in this exact order: validate public shape; resolve trusted actor and permission; handle status/by-ID or existing idempotency record; resolve a genuinely new Action; validate/inspect/reserve; choose preview return or execution authorization; claim once; call the configured provider; project the record.
- [ ] Status dispatch must end after the authorized ledger read and pure projection. It does not touch the current Action catalog/provider, call `_ensure_tables`, acquire an execution claim, or renew expiry. Add a database statement recorder proving zero DML/DDL and an endpoint counter proving zero provider requests.
- [ ] Implement single-call preauthorized execution, preview-to-execute by ID, preview-to-execute with the same request key, approval-required submission, and explicit continuation. Mixed existing-ID/new-intent arguments fail before lookup/dispatch. Denied/expired/failed/unknown operations do not get resubmitted implicitly.
- [ ] Resolve terminal replays using the frozen contract; keep status and receipt replay usable after schema/binding removal or change. Reject changed pending operations with stable errors. If current policy revokes status access, do not expose the old receipt merely because its ID is known.
- [ ] Add normal failed-result envelopes, unavailable preview, no-op results, stale state, and expired status projection without writes. Integrate the HTTP executor after Task 8 and run this suite again. Commit the SQL service deliverable as `feat: unify action lifecycle behind invoke_action`; commit HTTP integration after its provider passes.

## Task 10: REST, MCP, demo, discovery, and mode-aware admission

**Files:** Modify `src/oda/transport/rest/app.py`, `contracts.py`, `src/oda/transport/results.py`, `tool_arguments.py`, `mcp.py`, `src/oda/application/admission.py`, `service.py`, `src/oda/agent/prompts.py`, `tool_runner.py`, `conversation.py`, `trace.py`, `src/oda/context/recall/index.py`, `src/oda/abox/exploration.py`, `src/oda/transport/web/app.py`, `static/app.js`, and the matching transport/Agent/admission tests.

**Interfaces:** All transports use the canonical request/result models and `ActionOperations`. Extend `AdmissionController.admit(tool, *, mode=None)` and `OdaService.admit_tool(tool, *, mode=None)`; status uses only ordinary tenant admission, while preview/execute use bounded Action admission.

- [ ] Add a real REST input regression:

```python
def test_action_route_requires_explicit_mode(action_client):
    response = action_client.post("/tools/invoke_action", json={
        "concept": "Track", "action": "set_unit_price", "key": 1,
        "args": {"unit_price": "1.29"},
        "idempotency_key": "missing-mode",
    })
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "validation_error"
```

- [ ] Define `action_client` against the disposable service and trusted test credential; add the corresponding real MCP and demo tool-runner cases. Run the relevant failing tests, then route normalized arguments and trusted identity to the service without duplicate mode inference.
- [ ] Publish matching MCP input/structured output schemas and REST response models. Because the single tool can write, use conservative tool-level annotations; enforce actual permissions by mode on the server. Assert the registered public tool list is still the original nine.
- [ ] Switch to the new request model and reject `dry_run`, external `approval_id`, actor fields, legacy blanket write bypasses, and mode-less requests consistently with English migration guidance. Reject unknown raw fields even when their value is null; adapter omission normalization may remove only declared optional fields. Update every repository Action caller and test to the explicit contract, including tenant and composite-key tests found by `rg -n 'invoke_action|dry_run|approval_id' src tests examples`.
- [ ] Enrich existing discovery with Action descriptions/aliases and generated typed public metadata. Do not add a separately maintained Action card schema or an extra discovery tool. Use the same public projection for ontology inspection and the demo browser.
- [ ] Update Agent guidance and trace/evaluation handling: `ok=true` with pending/running/unknown/failed is not completed work. Store/display invocation IDs and actual Action state. A query repair circuit must not rewrite/retry a mutation; an Action execution result must not clear a query error circuit. Preserve user-language model answers and English deterministic labels.
- [ ] Prove a status request still completes while the Action execution semaphore is occupied, while general tenant limits still apply. Test expired/status calls do not mutate. Update Action traces separately from query row grounding, including success with unavailable business output.
- [ ] Run `uv run --locked pytest -q tests/actions/test_operations.py tests/test_api.py tests/test_mcp.py tests/test_tenants.py tests/test_tool_contracts.py tests/test_tool_arguments.py tests/test_admission.py tests/test_demo_agent.py tests/test_demo_trace_report.py tests/test_web.py`; use required test DB mode in the release gate. Commit as `feat: expose unified action modes across agent transports`.

## Task 11: Reconciliation worker, expiry, retention, and observability

**Files:** Complete `src/oda/abox/actions/recovery.py`, `src/oda/transport/cli/actions.py`; modify `src/oda/runtime/config.py`, `metrics.py`, `src/oda/application/readiness.py`, `service.py`; create `tests/actions/test_recovery_worker.py`, `test_maintenance.py`; update CLI/metrics/readiness tests.

**Interfaces:** Produces operational commands `oda actions reconcile --once|--watch`, `oda actions expire`, and `oda actions compact`. Administrative operations always require an explicit tenant and trusted operator/principal context. Exposes Action limits from design §8.

- [ ] Add the non-redispatch worker test:

```python
def test_due_reconciliation_only_reads_the_remote_operation(http_case):
    http_case.accept_async_operation()
    record = http_case.executor.run(http_case.actor, http_case.claimed_record)
    assert record.status == "running"
    http_case.mark_remote_complete()
    http_case.reconciler.run_once(http_case.reviewer,
                                  now=http_case.now, limit=10)
    assert http_case.effect_count == 1
    assert http_case.store.get(http_case.actor, record.invocation_id).status == "succeeded"
```

- [ ] Run the new worker/maintenance tests before implementation. Select bounded due records with row claims/leases and attempt fencing; use a fixed clock interface for test scheduling. The watch loop polls at the configured interval and respects bounded concurrency and shutdown. It does not plan workflows or submit HTTP mutations.
- [ ] Implement undispatched invocation/approval expiry. Compaction removes old full receipts/parameters only under retention rules while preserving intent/key digests, frozen validation contracts, versions, action/owner identity, terminal status, effect state, and deduplication tombstones. A compacted success returns known status with unavailable historical detail, never a new execution. Its optional public target/preview can be absent; replay still validates against the frozen contract and compares the retained digest.
- [ ] Add additive bounded metrics for action outcomes, pending approvals, conflicts, unknown effects, and reconciliation. Keep all high-cardinality/secret data out of labels. Separate service-request success from business-action success in traces and reports.
- [ ] Add Action storage readiness only when Actions are enabled/configured for the deployment. Missing migrations return a specific operational error; query-only service health must remain usable. Never run DDL from the readiness or status paths.
- [ ] Verify worker restart, competing workers, non-reconciliable unknown operations, shutdown, expiry boundaries, compacted receipt replay, metrics label policy, and status-only operation during downstream outages. Commit as `feat: operate and observe durable action lifecycles`.

## Task 12: Chinook scenarios, documentation, and release acceptance

**Files:** Update `examples/chinook/tbox.yaml`, `README.md`, add `examples/chinook/action_scenarios.yaml` and `tests/actions/test_acceptance.py`; update `docs/AUTHORING_TBOX.md`, `CONFIGURATION.md`, `OPERATIONS.md`, `SPEC.md`, `TOOLS.md`, `docs/generated/tool-contracts.json`, `docs/operations/metrics.md`, `docs/adr/0006-action-safety.md`, `CONTEXT.md`, `CAPABILITIES.md`, `.github/workflows/ci.yml`, and existing Action/CLI documentation tests.

**Interfaces:** A coherent deployed Action contract with the original nine tools; source-derived documentation; deterministic release scenarios using disposable data and controlled HTTP endpoints.

- [ ] Add scripted Action scenarios for `Track.set_unit_price`, non-idempotent `Track.bump_price`, and `Playlist.add_track`. Include one configured test-only HTTP operation for asynchronous/unknown outcomes; never publish a real notification/payment endpoint as a test target. Scenario IDs and deterministic output are English.
- [ ] Run an acceptance test through the actual REST and MCP entrypoints: discover the Action, preview, execute pending approval, approve through the trusted admin surface, explicitly continue, inspect status, replay, and verify the exact database change. A second scenario performs preauthorized execution in one call. A third loses an HTTP response and recovers without a second effect. The test uses Action IDs/keys from its disposable fixture rather than fixed live Chinook IDs.
- [ ] Migrate all legacy Action examples/tests, including declared read Actions. Update glossary definitions for Action and invocation, preserve the external Agent conversation boundary, and amend the existing Action ADR to record the revised public lifecycle and guarantees. Document optional preview, normal pending status, result availability, mode grants, migrations, legacy approval invalidation, and write-disabled rollback procedure.
- [ ] Generate docs with `uv run --locked oda docs sync` and check them with `uv run --locked oda docs check`. Add new metadata migration to CI's disposable database setup without exposing credentials. Verify the original nine registered tools remain unchanged and Modeled SQL remains read-only.
- [ ] Run the final gate on a dedicated integration database:

```bash
: "${ACTION_TEST_DSN:?Set ACTION_TEST_DSN to the seeded disposable integration database}"
ODA_TEST_DSN="$ACTION_TEST_DSN" ODA_REQUIRE_TEST_DB=1 uv run --locked pytest -q --ignore=tests/test_zyb_marketing_tbox.py --ignore=tests/test_zyb_mysql_import.py
uv run --locked oda docs check
git diff --check
```

The two existing exclusions require private/local example assets absent from the repository; do not widen exclusions to hide Action failures. Record pass/failure/skip counts, tested revision, and warnings. Require the new Action integration tests to execute, not silently skip.

- [ ] Review the staged diff for policy bypasses, mode ambiguity, secret exposure, weak transaction boundaries, and legacy write paths. Record acceptance results and any operational prerequisites in this plan. Commit as `feat: validate and document action service v1`. Do not announce the release complete until SQL, HTTP, approval, replay, recovery, and transport cases all pass.

## Release checklist and coverage map

| Requirement | Implemented by | Proof |
|---|---|---|
| One explicit-mode tool, nine public tools total | 1, 9, 10 | real MCP/REST registration and request tests |
| One authored Action schema | 1, 10, 12 | T-Box-derived validation/discovery/documentation |
| Preview does not execute business mutations | 5, 9 | price/membership/sequence assertions and statement capture |
| Status is read-only | 9, 10, 11 | no provider requests, no DML/DDL, no transitions |
| Principal/tenant/mode/object scope | 3, 5, 6, 10 | cross-principal/tenant and related-object tests |
| Approval binds the exact operation | 4, 6, 7 | parameter/version/state/expiry and racing decision tests |
| Concurrent deduplication and no target overrides | 1, 4, 7, 8 | barrier tests and real effect counts |
| SQL atomicity and ambiguous commit handling | 7, 11 | fault-injected persisted-value/receipt assertions |
| HTTP unknown/async outcomes and output failures | 8, 11 | independent remote counter and read-only reconciliation |
| Frozen version and historical receipt semantics | 4, 9, 11 | schema removal, stale pending records, compacted replay |
| English deterministic UI and honest traces | 10, 12 | scripted Agent results and focused UI assertions |
| Migration and operational rollback | 2, 3, 11, 12 | legacy coexistence, explicit grants, write-disabled rollback instructions |

## Verification record

- Planning only. No production implementation, database migration, live Action invocation, test pass claim, commit, or push is performed by writing this plan.
- Planning self-review completed for request forms, preview persistence, status purity, approval binding, transactional scope, HTTP ambiguity, legacy migration, and coverage of every acceptance row above. This is document review, not runtime verification; all implementation and release checks remain pending.
