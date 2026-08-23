# T-Box v2 identity and enums Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver a backward-compatible T-Box v2 with explicit property-based composite identity, titles, composite Link mappings, and semantically described enum values.

**Architecture:** Keep v1 as a parsing compatibility mode. Add typed T-Box models for v2 syntax, validate all cross-references in the loader/model, and centralize key-part resolution in the query rewrite layer so joins, deferred traversal, drift checks, and action binding share the same identity semantics.

**Tech Stack:** Python 3.12, Pydantic 2, SQLAlchemy Core, PostgreSQL, Pytest, YAML.

**Spec:** `docs/superpowers/specs/2026-08-23-tbox-v2-identity-and-enum-design.md`

## Global Constraints

- Preserve valid v1 T-Boxes and their query behavior.
- v2 excludes value types, structs, shared properties, interfaces, derived properties, requiredness, classification/security, lifecycle status, and Action-schema expansion.
- All new behavior is test-first with `uv run --locked pytest`.
- T-Box names stay PascalCase for Object Types and snake_case for Properties, Links, and Actions.

---

### Task 1: Validate the v2 document contract

**Files:**
- Modify: `src/oda/tbox/model.py`
- Modify: `src/oda/tbox/loader.py`
- Test: `tests/test_tbox.py`

**Interfaces:**
- Produces `KeyDef(parts: list[str])`, `EnumValueDef`, and v2-aware `TBox` validation.
- Consumed by query rewriting, drift detection, service expansion, and docs.

- [ ] **Step 1: Write failing schema tests**

```python
def test_v2_requires_described_properties_key_parts_and_title():
    raw = {
        "version": 2,
        "object_types": {
            "Order": {
                "description": "Order.", "source": "orders",
                "properties": {"order_id": {"type": "uuid", "description": "ID."}},
                "key": {"parts": ["order_id"]},
                "title": "order_id",
            }
        },
    }
    assert parse_tbox(raw).object_types["Order"].key.parts == ["order_id"]
```

Add independent failures for a missing Property description, an unknown key or
title Property, an empty key, and v2 enum values without descriptions.

- [ ] **Step 2: Run the focused tests and verify red**

Run: `uv run --locked pytest tests/test_tbox.py -q`

Expected: failures because v2, structured keys, and structured enum values do
not exist yet.

- [ ] **Step 3: Implement the minimal models and validation**

Add `KeyDef`, `EnumValueDef`, and `LinkPair`; use a Pydantic before-validator
to normalize v2 enum mappings into enum records. Validate v2 requirements at
the `TBox` level, where the document version is available. Keep scalar v1
keys and enum literal lists valid.

- [ ] **Step 4: Run the focused tests and verify green**

Run: `uv run --locked pytest tests/test_tbox.py -q`

Expected: PASS.

### Task 2: Compile composite keys and Links

**Files:**
- Modify: `src/oda/query/rewrite.py`
- Modify: `src/oda/query/executor.py`
- Test: `tests/test_rewrite.py`
- Test: `tests/test_executor.py`

**Interfaces:**
- Consumes v2 `KeyDef` and `LinkPair` from Task 1.
- Produces `key_columns(ot, table)` and tuple-aware deferred traversal plans.

- [ ] **Step 1: Write failing rewrite tests**

```python
def test_v2_composite_link_compiles_every_pair(v2_tbox):
    sql_text = sql(build_query(v2_tbox, Query(select="Order", where={"customer.name": "Acme"})))
    assert "orders.tenant_id = customers.tenant_id" in sql_text
    assert "orders.customer_number = customers.customer_number" in sql_text
```

Add an integration test that a deferred 1:N traversal groups rows using both
key parts, and an M:N test for ordered `left`/`right` column lists.

- [ ] **Step 2: Run focused rewrite/executor tests and verify red**

Run: `uv run --locked pytest tests/test_rewrite.py tests/test_executor.py -q`

Expected: v2 parsing or compilation fails before the behavior exists.

- [ ] **Step 3: Implement tuple-aware identity**

Replace scalar-only key use with an ordered collection of Property expressions.
For v1, keep the existing single-column behavior. Compile `pairs` as an AND of
all equality predicates. For M:N lists, zip each side with the corresponding
Object key part. Record all internal base-key columns and group deferred rows
by ordered tuples.

- [ ] **Step 4: Run focused tests and verify green**

Run: `uv run --locked pytest tests/test_rewrite.py tests/test_executor.py -q`

Expected: PASS.

### Task 3: Make service, action binding, and drift checks identity-aware

**Files:**
- Modify: `src/oda/drift.py`
- Modify: `src/oda/service.py`
- Test: `tests/test_drift.py`
- Test: `tests/test_service.py`

**Interfaces:**
- Consumes ordered key parts and tuple output from Task 2.
- Produces drift findings for every physical key/link column and SQL action
  bindings named `key_<property>` for a composite action key.

- [ ] **Step 1: Write failing behavior tests**

```python
def test_drift_reports_a_missing_composite_key_part(engine):
    issues = check_mapping(engine, parse_tbox(V2_WITH_MISSING_KEY_COLUMN))
    assert "object_types.Order.properties.tenant_id" in [issue.path for issue in issues]
```

Add a service test for a composite key mapping passed to a SQL action as
`{"tenant_id": "...", "order_number": "..."}` and assert that SQL receives
the two `key_` bindings.

- [ ] **Step 2: Run focused drift/service tests and verify red**

Run: `uv run --locked pytest tests/test_drift.py tests/test_service.py -q`

Expected: failures because the current code only knows one `id` key.

- [ ] **Step 3: Implement minimal service and drift support**

Resolve physical key columns from their Property sources. Validate direct and
join-table mapping columns. Normalize a composite action key mapping into
`key_<property>` SQL parameters while retaining legacy `id` behavior.

- [ ] **Step 4: Run focused tests and verify green**

Run: `uv run --locked pytest tests/test_drift.py tests/test_service.py -q`

Expected: PASS.

### Task 4: Migrate the reference T-Box and public contract

**Files:**
- Modify: `examples/chinook.yaml`
- Modify: `docs/SPEC.md`
- Modify: `docs/TOOLS.md`
- Modify: `CONTEXT.md`
- Create: `docs/adr/0007-property-based-identity.md`
- Test: `tests/test_tbox.py`

**Interfaces:**
- Chinook becomes a v2 fixture with explicit key Properties, title Properties,
  and structured enum values where used.
- Public documentation describes table/view-only Object sources and v1/v2
  migration.

- [ ] **Step 1: Write a failing Chinook v2 assertion**

```python
def test_chinook_is_a_v2_tbox_with_titles():
    tbox = load_tbox("examples/chinook.yaml")
    assert tbox.version == 2
    assert tbox.object_types["Invoice"].title == "invoice_id"
```

- [ ] **Step 2: Run the focused test and verify red**

Run: `uv run --locked pytest tests/test_tbox.py::test_chinook_is_a_v2_tbox_with_titles -q`

Expected: FAIL because Chinook is v1 and has no title.

- [ ] **Step 3: Migrate docs and example**

Declare all Chinook primary-key columns as Properties with descriptions; use
single-part `key.parts`; choose an existing meaningful Property as each title;
write structured enum value definitions. Update the specification and glossary
without documenting excluded features.

- [ ] **Step 4: Run the focused test and verify green**

Run: `uv run --locked pytest tests/test_tbox.py::test_chinook_is_a_v2_tbox_with_titles -q`

Expected: PASS.

### Task 5: Verify the integrated contract

**Files:**
- Modify only if a verification failure identifies an in-scope defect.

- [ ] **Step 1: Run schema, rewrite, executor, drift, service, API, and MCP tests**

Run: `uv run --locked pytest -q`

Expected: all tests pass; database-dependent tests may retain their existing
skip behavior.

- [ ] **Step 2: Run static contract checks**

Run: `git diff --check && uv run --locked python -m oda.cli validate examples/chinook.yaml`

Expected: no whitespace errors and a valid v2 Chinook T-Box.

- [ ] **Step 3: Commit the completed implementation**

```bash
git add CONTEXT.md docs examples src tests
git commit -m "feat: evolve T-Box identity and enum schema"
```
