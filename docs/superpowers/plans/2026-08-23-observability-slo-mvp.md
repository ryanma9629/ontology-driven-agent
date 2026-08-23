# Observability and SLO MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a Prometheus-compatible operational observability MVP for ODA: bounded metrics, request-correlated logs/traces, alert/dashboard assets, and documented SLOs.

**Architecture:** Retain the dependency-free in-process `Metrics` registry and `/metrics` exporter. Instrument transport, readiness, and query-protection boundaries with bounded labels; use request IDs only in logs/traces. External Prometheus and Grafana consume supplied static assets, but are never started or required by ODA.

**Tech Stack:** Python 3.12, FastAPI, OpenTelemetry API/SDK, SQLAlchemy, PyYAML, Prometheus exposition text, Grafana dashboard JSON.

**Spec:** `docs/superpowers/specs/2026-08-23-observability-slo-mvp-design.md`

## Global Constraints

- Do not add Prometheus, Grafana, Alertmanager, Loki, Jaeger, or OpenTelemetry Collector runtime dependencies.
- Prometheus labels must be bounded: tool, method, normalized route, status, error code, readiness check, admission reason, and documented query-budget reasons only.
- Never export tenant ID, API key, request ID, DSL, SQL, concept, object identity, or business values as Prometheus labels.
- Keep `/health` liveness and `/ready` dependency semantics unchanged.
- Keep REST/MCP error envelopes backward compatible.
- Do not create commits unless the user explicitly requests one.

---

## File structure

- Modify `src/oda/metrics.py`: add a narrow metric-name/label validation helper used by tests and preserve counter/summary rendering.
- Modify `src/oda/api/envelope.py`: attach `tool` to error metrics and record query-budget rejection metrics from typed error details.
- Modify `src/oda/api/app.py`: add request ID propagation, HTTP metric instrumentation, and structured log/span fields.
- Modify `src/oda/service.py`: emit readiness check and runtime query-truncation metrics plus bounded span attributes.
- Modify `src/oda/query/errors.py` and `src/oda/query/rewrite.py`: carry an explicit `budget` field on static `query_too_expensive` errors.
- Create `tests/test_observability_mvp.py`: transport-level metric, request-ID, trace, and privacy coverage without database dependence where possible.
- Modify `tests/test_metrics.py`, `tests/test_tracing.py`, `tests/test_rewrite.py`, and `tests/test_api.py`: extend existing focused regression coverage.
- Create `deploy/prometheus/oda-alerts.yml`: Prometheus alert rules that use only exported metrics.
- Create `deploy/grafana/oda-overview.json`: importable dashboard JSON using only exported metrics.
- Create `docs/operations/metrics.md` and `docs/operations/slo.md`: metric dictionary, SLO calculations, and response playbooks.
- Create `tests/test_observability_assets.py`: parse and validate the operational assets and their referenced metric names.

### Task 1: Make error metrics and query-budget rejections machine-classified

**Files:**
- Modify: `src/oda/query/errors.py`
- Modify: `src/oda/query/rewrite.py`
- Modify: `src/oda/api/envelope.py`
- Modify: `tests/test_rewrite.py`
- Modify: `tests/test_metrics.py`

**Interfaces:**
- Produces `QueryError(code: str, message: str, details: dict | None = None)`.
- Produces `QueryError.budget: str | None`, populated only for `query_too_expensive` limits.
- Produces `oda_errors_total{tool,code}` and `oda_query_budget_rejections_total{budget}`.

- [ ] **Step 1: Write failing rewrite and metrics tests**

```python
def test_offset_budget_error_identifies_the_budget(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", offset=11), max_offset=10)
    assert exc.value.details == {"budget": "max_offset"}

def test_query_budget_rejection_metric_has_only_budget_label(client) -> None:
    body = _post(client, "/tools/query_ontology", {"query": {"select": "Invoice", "offset": 10001}}).json()
    assert body["error"]["code"] == "query_too_expensive"
    rendered = client.get("/metrics").text
    assert 'oda_query_budget_rejections_total{budget="max_offset"} 1' in rendered
    assert 'oda_errors_total{code="query_too_expensive",tool="query_ontology"} 1' in rendered
```

- [ ] **Step 2: Run the targeted tests and confirm they fail**

Run: `uv run pytest -q tests/test_rewrite.py tests/test_metrics.py`

Expected: the new assertion fails because `QueryError` has no budget details and the rejection metric is absent.

- [ ] **Step 3: Add explicit budget metadata and the guard instrumentation**

```python
class QueryError(OdaError):
    def __init__(self, code: str, message: str, budget: str | None = None) -> None:
        super().__init__(code, message, details={"budget": budget} if budget else None)
        self.budget = budget

# In guard's OdaError handler:
metrics.inc("oda_errors_total", tool=tool, code=exc.code)
if exc.code == "query_too_expensive" and exc.details and exc.details.get("budget"):
    metrics.inc("oda_query_budget_rejections_total", budget=exc.details["budget"])
```

Pass `budget="max_offset"`, `"max_traverse_links"`,
`"max_projection_columns"`, and `"max_depth"` at the corresponding static
limit sites in `build_query` / `_Builder`. Preserve the human-readable error
messages and envelope behavior.

- [ ] **Step 4: Run the targeted tests and confirm they pass**

Run: `uv run pytest -q tests/test_rewrite.py tests/test_metrics.py`

Expected: PASS, with the original error-code tests still succeeding.

### Task 2: Instrument runtime query truncation and readiness checks

**Files:**
- Modify: `src/oda/service.py`
- Modify: `tests/test_api.py`
- Modify: `tests/test_metrics.py`
- Modify: `tests/test_executor.py`

**Interfaces:**
- Produces `oda_query_truncations_total{reason}` once per response reason.
- Produces `oda_readiness_checks_total{check,ok}` and
  `oda_readiness_check_latency_seconds_{sum,count}{check}`.
- Keeps `OdaService.readiness() -> {"ok": bool, "checks": dict[str, str]}` unchanged.

- [ ] **Step 1: Write failing transport tests**

```python
def test_ready_emits_one_metric_per_check(client) -> None:
    assert client.get("/ready").status_code == 200
    rendered = client.get("/metrics").text
    assert 'oda_readiness_checks_total{check="database",ok="true"} 1' in rendered
    assert 'oda_readiness_check_latency_seconds_count{check="pgvector"} 1' in rendered

def test_runtime_truncation_is_counted_by_reason(client) -> None:
    _post(client, "/tools/query_ontology", {
        "query": {"select": "Invoice", "project": ["billing_address"], "limit": 5}
    })
    # Create this client with query.max_response_bytes=150.
    assert 'oda_query_truncations_total{reason="response_bytes"} 1' in client.get("/metrics").text
```

- [ ] **Step 2: Run the targeted tests and confirm they fail**

Run: `ODA_REQUIRE_TEST_DB=1 uv run pytest -q tests/test_api.py tests/test_metrics.py tests/test_executor.py`

Expected: the readiness and truncation metric assertions fail because no specialised metrics are emitted.

- [ ] **Step 3: Implement per-check timing and one counter per runtime truncation reason**

Split `OdaService.readiness` into a small local `record_check(name, callback)` helper.
It records elapsed seconds with `get_metrics().observe`, increments
`oda_readiness_checks_total` with `ok="true"` or `"false"`, maps unexpected
exceptions to a failed check without leaking their text, and still returns the
same public checks mapping. Record T-Box validation as an already-loaded,
zero-I/O check.

After `self._executor.execute` in `OdaService.query`, increment
`oda_query_truncations_total` once for every string in
`result.truncation_reasons`. Add `oda.rows`, `oda.truncated`, and
`oda.truncation_reasons` to the existing `service:query` span; do not add query
content.

- [ ] **Step 4: Run the targeted tests and confirm they pass**

Run: `ODA_REQUIRE_TEST_DB=1 uv run pytest -q tests/test_api.py tests/test_metrics.py tests/test_executor.py`

Expected: PASS; `/ready` output and `query_ontology` response shape remain unchanged.

### Task 3: Add request-correlated HTTP metrics, logs, and spans

**Files:**
- Modify: `src/oda/api/app.py`
- Modify: `src/oda/api/envelope.py`
- Modify: `tests/test_metrics.py`
- Modify: `tests/test_tracing.py`
- Create: `tests/test_observability_mvp.py`

**Interfaces:**
- Produces `X-Request-ID` on every HTTP response.
- Produces `oda_http_requests_total{method,route,status}` and
  `oda_http_request_latency_seconds_{sum,count}{method,route}`.
- Produces `request_id` only in the `oda.http` JSON log and `oda.request_id`
  trace attribute, never in a Prometheus metric label.

- [ ] **Step 1: Write failing request-ID and metric tests**

```python
def test_http_metrics_use_normalized_route_and_no_request_id_label(client) -> None:
    response = _post(client, "/tools/expand", {"concept": "Track"})
    request_id = response.headers["X-Request-ID"]
    rendered = client.get("/metrics").text
    assert 'oda_http_requests_total{method="POST",route="/tools/expand",status="200"} 1' in rendered
    assert "request_id" not in rendered
    assert request_id not in rendered

def test_request_id_links_http_log_and_nested_tool_span(engine, caplog) -> None:
    exporter, client = client_with_in_memory_exporter(engine)
    response = _post(client, "/tools/expand", {"concept": "Track"})
    request_id = response.headers["X-Request-ID"]
    payload = json.loads(next(r.message for r in caplog.records if r.name == "oda.http"))
    assert payload["request_id"] == request_id
    exporter.force_flush()
    spans = exporter.get_finished_spans()
    assert any(s.name == "http_request" and s.attributes["oda.request_id"] == request_id for s in spans)
    assert any(s.name == "tool:expand" and s.attributes["oda.request_id"] == request_id for s in spans)
```

- [ ] **Step 2: Run the focused tests and confirm they fail**

Run: `uv run pytest -q tests/test_metrics.py tests/test_tracing.py tests/test_observability_mvp.py`

Expected: failure because the middleware currently emits no request ID and no HTTP metrics.

- [ ] **Step 3: Implement request correlation at the FastAPI middleware boundary**

Add `client_with_in_memory_exporter(engine)` to the test module; it creates an
isolated `TracerProvider`, in-memory exporter, registry, and `TestClient`.
Generate `uuid.uuid4().hex` before `call_next`, retain it in
`request.state.request_id`, add it to the response header after `call_next`,
and use it in the JSON log and HTTP span attribute. Resolve the route from
`request.scope["route"].path` after routing, with `request.url.path` only as a
safe fallback.

Record the HTTP metrics in a `finally` block so successful, error-envelope,
validation, readiness, and metrics requests are all counted. Use the concrete
numeric HTTP status string as the bounded `status` label. In `guard`, find the
optional FastAPI `Request` positional/keyword argument and set its request ID
on the tool span; MCP calls have no request ID and must continue to work.

- [ ] **Step 4: Run the focused tests and confirm they pass**

Run: `uv run pytest -q tests/test_metrics.py tests/test_tracing.py tests/test_observability_mvp.py`

Expected: PASS; logs/spans correlate by request ID and `/metrics` contains no
request ID, API key, tenant, DSL, or query text.

### Task 4: Publish Prometheus and Grafana operational assets

**Files:**
- Create: `deploy/prometheus/oda-alerts.yml`
- Create: `deploy/grafana/oda-overview.json`
- Create: `tests/test_observability_assets.py`

**Interfaces:**
- Produces a Prometheus `groups` document with alerts named
  `OdaReadinessFailed`, `OdaToolServerErrorRateHigh`, `OdaToolLatencyHigh`,
  `OdaSchemaDriftDetected`, and `OdaAdmissionRejectionsHigh`.
- Produces valid Grafana dashboard JSON titled `ODA Overview`.

- [ ] **Step 1: Write failing asset contract tests**

```python
def test_alert_rules_are_valid_yaml_and_only_reference_exported_metrics() -> None:
    rules = yaml.safe_load(Path("deploy/prometheus/oda-alerts.yml").read_text())
    alerts = {rule["alert"] for group in rules["groups"] for rule in group["rules"]}
    assert alerts == {
        "OdaReadinessFailed", "OdaToolServerErrorRateHigh", "OdaToolLatencyHigh",
        "OdaSchemaDriftDetected", "OdaAdmissionRejectionsHigh",
    }
    expressions = " ".join(rule["expr"] for group in rules["groups"] for rule in group["rules"])
    assert "oda_http_requests_total" in expressions
    assert "oda_errors_total" in expressions

def test_dashboard_is_valid_json_with_the_expected_operational_panels() -> None:
    dashboard = json.loads(Path("deploy/grafana/oda-overview.json").read_text())
    titles = {panel["title"] for panel in dashboard["panels"]}
    assert dashboard["title"] == "ODA Overview"
    assert {"Readiness", "Tool traffic and errors", "Query protection"} <= titles
```

- [ ] **Step 2: Run the asset tests and confirm they fail**

Run: `uv run pytest -q tests/test_observability_assets.py`

Expected: FAIL because neither deployment asset exists.

- [ ] **Step 3: Add conservative rules and a small importable dashboard**

Create one `oda.rules` group. Use the exact five alert names and documented
`for` durations: five minutes for readiness/schema drift and ten minutes for
error rate, mean query latency, and admission rejection rate. Exclude
`validation_error`, `permission_denied`, and `rate_limited` from the server
error rate. Calculate mean latency as `rate(..._sum[10m]) /
rate(..._count[10m])`, never describe it as p95.

Create dashboard JSON with static panels for readiness, tool traffic/errors,
mean latency, query protection, and admission rejections. Every PromQL target
must reference only a metric in the design spec.

- [ ] **Step 4: Run the asset tests and confirm they pass**

Run: `uv run pytest -q tests/test_observability_assets.py`

Expected: PASS, including YAML parsing, JSON parsing, alert names, and panel titles.

### Task 5: Publish metric and SLO contracts and run full regression

**Files:**
- Create: `docs/operations/metrics.md`
- Create: `docs/operations/slo.md`
- Modify: `README.md`
- Modify: `tests/test_observability_assets.py`

**Interfaces:**
- Produces the operator-facing metric dictionary, bounded-label policy, SLO
  formulas, exclusion policy, objectives, alert response playbooks, and links
  to importable assets.

- [ ] **Step 1: Write failing documentation contract tests**

```python
def test_operator_docs_describe_every_mvp_metric_and_slo_exclusions() -> None:
    metrics_doc = Path("docs/operations/metrics.md").read_text()
    slo_doc = Path("docs/operations/slo.md").read_text()
    for name in (
        "oda_http_requests_total", "oda_errors_total", "oda_readiness_checks_total",
        "oda_query_budget_rejections_total", "oda_query_truncations_total",
    ):
        assert name in metrics_doc
    assert "validation_error" in slo_doc
    assert "rate_limited" in slo_doc
    assert "99.9%" in slo_doc
```

- [ ] **Step 2: Run the documentation tests and confirm they fail**

Run: `uv run pytest -q tests/test_observability_assets.py`

Expected: FAIL because the operations documents do not exist.

- [ ] **Step 3: Write the operational contract and add the README entry point**

Document every signal from the design table, its unit, labels, source boundary,
and a statement that forbidden identifiers are not metric labels. Define 30-day
99.9% availability, its denominator exclusions, mean latency objectives, the
known no-percentile limitation, and the exact first investigation action for
each of the five alerts. Link the README runtime-guards section to the
operations documents and imported assets.

- [ ] **Step 4: Run documentation, full database, and syntax verification**

Run: `ODA_REQUIRE_TEST_DB=1 uv run pytest -q && uv run python -m compileall -q src && git diff --check`

Expected: full suite passes, all assets parse, compilation succeeds, and there
are no whitespace errors.
