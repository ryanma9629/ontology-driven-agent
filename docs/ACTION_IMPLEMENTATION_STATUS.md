# Action implementation checkpoint

Date: 2026-09-03. Branch: `codex/action-m1`.

The PostgreSQL and HTTP lifecycles run through the public `invoke_action` tool
in REST, MCP, and the reference demo Agent. This is the M3 provider checkpoint,
not a complete Action v1 release: the M4 example/CI release gate remains
pending.
All changes are in the isolated Action worktree, not merged into main.

## Approval-binding batch

- A reservation persists normalized intent, public input/output validation
  contracts, schema and execution versions, an inspection snapshot and its
  fingerprint, inspection time, and an approval deadline. Write Actions may
  configure an approval period and a separate post-approval execution period.
  Without a separate execution period, the approval deadline also limits
  dispatch; the default period is 900 seconds.
- Execution versions include the configured Action definition and adapter
  version, so changing the SQL binding changes the version.
- Approval fingerprints bind the invocation ID, tenant, requester, action,
  target, arguments, idempotency key, request hash, versions, validation
  contract, inspection evidence, and deadline. These are service-owned runtime
  records derived from the existing T-Box, not another authored schema.
- A same-key retry does not refresh inspection or extend expiry. A reservation
  without inspection cannot acquire a new approval binding through a retry.
- `ApprovalService` accepts a trusted actor and a tenant-aware current Action
  resolver. Agent arguments cannot grant review permission. Approval and denial
  update the ledger and audit event in one transaction and never dispatch a
  business operation. Reviewer identity and decision time are persisted.
- PostgreSQL review locks the invocation row, validates its frozen binding,
  checks current versions and expiry, and conditionally changes pending state.
  Only one concurrent approve/deny decision wins. Repeated/reversed decisions
  are rejected. Expiry and version drift persist a pre-execution terminal state
  with `effect_state=not_applied`.
- Claiming a ready invocation consumes it once, validates any frozen approval
  binding, and refuses an expired invocation. This internal store primitive is
  not itself an authorization endpoint or an execution-time state validator.
- Migration `0002_approval_binding` adds nullable evidence fields. Existing rows
  are retained but never backfilled with fabricated approval authority.
  Action migrations use `oda_action_alembic_version`, independently of a
  business application's Alembic history. Recognized early ODA history in the
  default table is adopted without deleting or changing that historical table.

Fingerprints guard against accidental rebinding; they are not signatures
against a malicious database administrator. Only trusted service code may
write the ledger. The inspection describes observed state, not a guarantee
that business state has remained unchanged while awaiting review.

## PostgreSQL execution and recovery batch

- `PostgresSqlActionProvider` requires the exact PostgreSQL engine used by the ledger.
  It executes only a persisted SQL invocation with a matching attempt token.
  A serializable transaction locks the invocation, rechecks current grants,
  approval/preauthorization, schema/binding, immutable intent, and relevant
  inspection state before dispatching the configured business operation.
- Expiry is checked again after inspection and immediately before dispatch.
  Invocation expiry and the 60-second attempt lease are separate constraints.
  Statement timeout defaults to 5 seconds and lock timeout to 1 second.
- Business mutations, the validated bounded receipt, and the success event
  commit on the same connection. Invalid outputs, excess affected rows, or
  receipt/event failures roll back the business effect before a known failure
  is persisted separately. Native PostgreSQL date/time/UUID outputs are
  normalized at the provider boundary without weakening Agent input validation.
- The direct affected-row limit is the tighter of the Action limit and the
  deployment limit (100 by default); the receipt limit defaults to 1 MiB.
  Ordinary statements cannot contain nested data-modifying CTEs. Transactional
  procedure/function bindings must return `_oda_affected_rows` alongside any
  declared output fields. This is a reviewed full-scope reporting contract,
  not independent proof of arbitrary trigger/procedure behavior.
- SQLGlot checks reject multiple statements, transaction control, unsupported
  commands, and direct writes to ODA metadata. Inspection and read results are
  fetched through bounded streaming cursors. Parsing does not sandbox routine
  bodies: deployments must prohibit external/nontransactional business effects
  inside bindings certified for this provider.
- Read Actions use a separate database-enforced read-only business transaction
  while the ledger transaction retains the attempt lock. A successful read
  has `status=succeeded`, `effect_state=not_applied`, and declared outputs.
- After a connection/commit error, settlement locks and consults the durable
  record before deciding non-application. A committed success receipt wins.
  If the database cannot be consulted, return `action_outcome_unknown` with
  the invocation ID; do not claim rollback or dispatch again. The durable
  record is left for later inspection/recovery rather than inventing a result.
- `ActionReconciler.run_once` requires trusted reconciliation permission and
  scans only expired SQL attempts in that tenant. It uses `SKIP LOCKED`, leaves
  active transactions alone, and marks an abandoned uncommitted attempt as
  failed without retrying it. Late workers are fenced by status and attempt
  checks. HTTP and legacy records are never resolved through SQL assumptions.
- Migration `0003_sql_execution` adds provider identity, lease deadline,
  receipt/error fields, and the SQL recovery index. Earlier records are
  preserved without inventing provider identity or execution claims.
- Migration `0004_calling_principal` records the authenticated Agent application
  separately from the employee who owns an Invocation. Older records retain a
  null calling principal.
- Migration `0005_execution_deadline` records an optional post-approval
  execution deadline. Older rows retain their original approval deadline as
  their execution deadline.

## Public lifecycle and trusted review batch

- One required `mode=preview|execute|status` contract is shared by REST,
  MCP, the demo dispatcher and generated documentation. JSON Schema describes
  mutually exclusive new/by-ID forms. Explicit null legacy fields are rejected
  too; MCP preserves field presence instead of inserting SDK defaults.
- The service derives a stable deployment principal with no implicit grants.
  REST resolves the trusted identity from its credential. A separate reviewer
  credential can inspect Invocations and decide service-owned legacy ones
  within its tenant, but cannot decide employee-owned protected writes or
  execute Actions.
  Employee-owned writes require an independently introspected reviewer token
  and fresh enterprise `review` permission at the administrative REST entry;
  optional per-Action separation of duties rejects self-approval.
- Protected employee-initiated write Actions admit REST and Streamable HTTP MCP
  preview and explicit by-ID execution for configured preauthorized or
  independently approved Actions. The HTTP bearer token is introspected
  against the configured enterprise issuer;
  audience, expiry, employee, Agent application, and tenant are checked before
  a fresh enterprise permission decision and an ODA application grant. The
  Invocation belongs to the employee and records the application separately.
  Execution reauthorizes the employee, fixes the original intent, and checks
  current business state before an at-most-once effect. The owner may inspect
  the durable result by ID through any separately granted Calling principal
  representing the same employee. The ledger retains the preparing application
  and records the executing application on the execution claim. Stdio writes
  and service keys fail closed for protected tenants; permitted read Actions
  remain available to service principals. HTTP MCP advertises the enterprise
  issuer through OAuth Protected Resource Metadata and rejects missing or
  invalid credentials with HTTP 401.
- Administrative REST routes and `oda approvals` use invocation UUIDs and
  frozen binding checks. CLI review requires an explicit tenant/current T-Box.
  Neither approvals nor status execute a provider. Numeric approval IDs and
  the blanket `allow_write_actions` bypass are retired.
- Preview inspects once and stores immutable preparation. Execute can submit
  a fresh request or continue its ID. A pending review never becomes a success
  merely because the transport returns `ok=true`. Preauthorized SQL execution,
  approval-to-explicit-execution, denial, read receipts, and status are covered
  by real PostgreSQL acceptance tests.
- Deployment policy can set positive approval and post-approval execution
  periods per write Action. The default remains the original 900-second
  preparation deadline without a silent extension after approval. The ready
  phase exposes its execution deadline; expiry at either phase prevents a
  write. Long HTTP approval periods require a deployment adapter's read-only
  frozen-target revalidation immediately before dispatch. This check is not
  atomic with the external HTTP write, unlike SQL state reinspection.
- Same-key lookup precedes current Action resolution. Replay validates against
  frozen parameter/key definitions, so terminal receipts remain readable even
  after an Action is removed. New/pending execution checks current versions.
- Status projects expiry without mutating the ledger and bypasses the Action
  execution semaphore (general request/rate limits still apply). Every mode
  emits only lifecycle identifiers/status to public traces; the UI displays
  the business status rather than labeling a pending request as completed.
- Discovery includes descriptions, aliases, parameter constraints, derived
  schemas/mutability/modes, and inspection configuration. It excludes SQL,
  URLs and private state. Undeclared preview fields are rejected, and failed
  target/precondition checks cannot disclose a change preview.
- Configuration passes from CLI/tenant loading through to provider limits and
  principal policy. HTTP preparation reports unavailable preview when its
  deployment adapter has no read-only inspection implementation.
- Legacy tests that mutated shared Chinook data were replaced by isolated
  provider/lifecycle tests. Legacy Action tables remain unmanaged historical
  metadata; no helper or public path uses them to authorize or execute.

## HTTP provider and reconciliation batch

- An HTTP Action has a fixed T-Box method, URL, optional static headers,
  credential reference, JSON body template, and timeout. The endpoint and
  credential source never appear in public discovery, results, traces, or
  errors. Credentials are supplied only by the deployment-owned secret map.
- Deployment code registers a `HttpActionAdapter` by exact `Concept.action`.
  It can be supplied directly while embedding Oda or through the fixed
  `oda.action_http_adapters` package entry-point group. A T-Box cannot import
  code, select an adapter, or override an endpoint at runtime.
- A write Action dispatches one HTTP request only after its normal durable
  claim, frozen binding, authorization, approval/preauthorization, and
  idempotency checks. Its adapter must explicitly declare the idempotency
  header. There is no automatic mutation retry: timeout, transport failure,
  unrecognized response, or lost settlement produces `unknown`.
- Known adapter-declared rejections are terminal `failed/not_applied` without
  exposing a provider response body. Confirmed success is
  `succeeded/applied`. If its output is oversized or fails the declared output
  contract, the effect remains succeeded/applied while
  `result_available=false` and `output_validation_error` explain why no result
  is available.
- An asynchronous response is accepted only when the adapter extracts a
  non-empty operation handle from a declared field. It stays `running/unknown`;
  no HTTP request is repeated. `HttpReconciler` invokes only deployment-owned
  read-only adapter reconciliation for due accepted rows, fences concurrent
  workers, and settles only the returned outcome.
- `OdaService.reconcile_http_actions` is a trusted host hook. The local
  `oda actions reconcile --tenant <tenant> --tbox <current-tbox.yaml> --abox
  <postgres-dsn> --once` command uses the local operating-system identity as
  its reconciliation boundary; `--watch --interval <seconds>` repeats bounded
  passes. Neither is an Agent tool or accepts an actor identity from input.

## M4 example and release-gate batch

- Chinook's six mutating SQL Actions now have read-only inspection statements
  that bind relevant current state and a public change preview. The scalar
  update Actions return declared public outputs. The read invoice lookup is
  bounded to twenty rows and returns one declared JSON output object rather
  than an unbounded multi-row Action receipt.
- `examples/chinook/action_demo.py` previews all six Chinook write Actions but
  never executes them, then completes `Customer.lookup_invoices` as a safe
  read lifecycle. It requires no embedding/chat configuration, writes only the
  Oda ledger, and is documented with the example.
- CI now seeds Chinook, runs the Action demo, and then runs the required core
  PostgreSQL/pgvector suite. The demo is an executable regression gate for the
  authored inspection and receipt contracts, not a permission to enable its
  write grants in a deployment.
- SQL Action validation now permits a single `INSERT ... ON CONFLICT` binding
  while continuing to reject actual DDL and `SELECT INTO`. This fixes the
  canonical idempotent Playlist membership Action without broadening the
  supported mutation surface.

## Verification

The approval-binding checkpoint passed **205 tests**. The expanded regression
suite additionally covers actual PostgreSQL execution and recovery, including
concurrent non-idempotent increments, current authorization/version changes,
stale price and related membership, output validation/size limits, SQL timeout,
read-only enforcement against a mutating function, procedures, response loss
around commit, database unavailability during settlement, and stale workers.
The final selected run passed **243 tests**, with **38 skips** and one existing
Starlette/httpx deprecation warning. The skips are the PostgreSQL-only executor
and recovery cases under the SQLite fixture variant; all 38 PostgreSQL variants
ran and passed against disposable databases.

The selected suite includes SQLite and actual
PostgreSQL approval/migration tests. It covers reservation and decision rollback
when an audit event cannot be written, legacy migration preservation, tenant/owner isolation,
changed frozen evidence, expiry boundaries, concurrent review, and concurrent
claim. Independent read-only review exposed a SQLite outermost-savepoint issue
in reservation rollback and SQL output/deadline/nested-DML issues; each was
reproduced, fixed, and given a regression test.
The earlier 243-test checkpoint was not a full-repository test result.

The public-integration checkpoint ran the full repository suite in a fresh
database seeded by a read-only export of the Chinook schema. It exposed one
stale discovery expectation, subsequently updated for the new public metadata,
and eight missing-private-fixture failures in `test_zyb_marketing_tbox.py` and
`test_zyb_mysql_import.py`. Those private ZYB files are absent from this worktree;
their tests were not changed or claimed as passing.

The final M4 selected Action/Chinook/CI-contract suite passed **308 tests, 69
skipped, 2 warnings**. It includes eight PostgreSQL HTTP lifecycle cases
(success, known rejection, transport ambiguity/no redispatch, missing
idempotency contract, asynchronous reconciliation, invalid output, response
budget, and unresolved templates), the Chinook Action authoring checks, and
the CI release-gate contract. The scripted demo itself was executed against a
disposable Chinook schema-and-data copy: all six write previews were prepared,
the read Action succeeded with a declared result, and the temporary database
was dropped. The final available-suite rerun explicitly excluded only the two
missing-private-fixture ZYB files: **966 passed, 69 skipped, 2 warnings**.
All PostgreSQL Action variants ran; the skips are their SQLite counterparts
because the provider requires PostgreSQL. Warnings concern the installed
Starlette/httpx integration and FastMCP settings' unresolved lifespan
annotation. No LLM-backed evaluation or browser interaction is claimed.
Generated-contract, compilation and whitespace checks also passed. Every
temporary regression database was dropped after use; the original Chinook
database was not mutated.

```sh
ODA_ACTION_TEST_ADMIN_DSN='<PostgreSQL maintenance DSN>' .venv/bin/pytest -q \
  tests/actions tests/test_tbox.py tests/test_tbox_v4.py tests/test_tbox_lint.py \
  tests/test_config.py tests/test_cli.py tests/test_module_compatibility.py \
  tests/test_docs.py \
  tests/test_tenants.py::test_load_tenants_derives_a_non_human_action_identity_and_explicit_mode_grants
.venv/bin/oda docs check
git diff --check
```

The explicit Action test DSN must point to a maintenance database whose test
role may create databases. Each PostgreSQL test creates a randomly named
`oda_action_test_*` database and drops only that database in teardown. No
Chinook data is read or mutated by these Action fixtures. Without the explicit
DSN, PostgreSQL cases are skipped and SQLite cases still run. The local run
had one existing Starlette/httpx deprecation warning.

## Remaining work

The M1–M4 Action baseline is complete. Deployments still need to provide their
own grants, reviewer/reconciler identities, HTTP adapters and credentials, and
production operational monitoring. The Chinook write Actions remain disabled
by default; the example's CI gate validates authoring and lifecycle behavior,
not a production authorization policy.

Keep raw store methods out of Agent tools. This checkpoint is not merged,
deployed, or permission to enable production writes automatically.
