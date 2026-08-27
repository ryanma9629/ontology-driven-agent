"""Integration tests for the transport-agnostic OdaService."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from oda.errors import OdaError
from oda.abox.query.errors import QueryError
from oda.abox.actions.operations import _action_key_params
from oda.application.service import OdaService, _query_fingerprint
from oda.tbox.loader import load_tbox, parse_tbox


def _rule_tbox(*, collision: bool = False):
    """A deterministic v3 fixture for Rule discovery tests."""
    object_types = {
        "Customer": {
            "description": "A customer.",
            "source": "customers",
            "key": {"parts": ["customer_id"]},
            "title": "customer_id",
            "domain": "sales",
            "properties": {
                "customer_id": {"type": "uuid", "description": "Identity."},
                "email": {"type": "string", "description": "Email."},
            },
        }
    }
    if collision:
        object_types["EligibleCustomer"] = {
            "description": "A colliding object type.",
            "source": "eligible_customers",
            "key": {"parts": ["customer_id"]},
            "title": "customer_id",
            "properties": {"customer_id": {"type": "uuid", "description": "Identity."}},
        }
    return parse_tbox(
        {
            "version": 3,
            "domains": {"sales": "Sales data."},
            "object_types": object_types,
            "rules": {
                "EligibleCustomer": {
                    "code": "R-ELIGIBLE",
                    "display_name": "Eligible customer",
                    "description": "Identifies eligible customers.",
                    "domains": ["sales"],
                    "subject": "Customer",
                    "statement": "A customer is eligible when its email is present.",
                    "uses": {"object_types": ["Customer"], "rules": ["EmailVerified"]},
                    "constants": {
                        "minimum_score": {"type": "int", "value": 10, "description": "Threshold."}
                    },
                    "inputs": {
                        "as_of": {"type": "date", "description": "Assessment date."}
                    },
                    "outcome": {"name": "eligible_customer", "description": "Customer is eligible."},
                    "implementation": {
                        "query": {
                            "select": "Customer",
                            "where": {"email": {"$not_null": True}},
                        },
                        "result": {
                            "subject_key": {"customer_id": "customer_id"},
                            "scope_bindings": {},
                        },
                    },
                },
                "EmailVerified": {
                    "display_name": "Email verified",
                    "description": "Checks customer email verification.",
                    "domains": ["sales"],
                    "subject": "Customer",
                    "statement": "A customer has a verified email.",
                    "uses": {"object_types": ["Customer"]},
                    "outcome": {"name": "email_verified", "description": "Email is verified."},
                    "implementation": {
                        "query": {
                            "select": "Customer",
                            "where": {"email": {"$not_null": True}},
                            "project": ["customer_id"],
                        },
                        "result": {
                            "subject_key": {"customer_id": "customer_id"},
                            "scope_bindings": {},
                        },
                    },
                },
            },
        }
    )


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


def test_recall_lazy_indexes(service) -> None:
    result = service.recall("bill")
    assert result["cards"][0]["name"] == "Invoice"
    assert result["cards"][0]["score"] == 1.0


def test_recall_normalizes_numeric_strings_from_raw_tool_calls(service) -> None:
    result = service.recall("bill", top_k="2", threshold="0.0", token_budget="200")
    assert 1 <= len(result["cards"]) <= 2


def test_recall_rejects_invalid_numeric_strings_as_validation_error(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.recall("bill", top_k="many")
    assert exc.value.code == "validation_error"


def test_recall_forwards_kind_filter(engine) -> None:
    tbox = parse_tbox(
        {"version": 3, "object_types": {"Customer": {"description": "Customer.", "source": "customers", "key": {"parts": ["id"]}, "title": "id", "properties": {"id": {"type": "int", "description": "Identity."}}}}, "rules": {"CustomerReview": {"display_name": "Customer review", "description": "Review customers.", "subject": "Customer", "statement": "Customer must be reviewed.", "outcome": {"name": "review", "description": "Review."}}}}
    )
    result = OdaService(tbox, engine).recall("customer", kinds=["rule"])
    assert result["cards"] and {card["kind"] for card in result["cards"]} == {"rule"}


def test_rest_recall_request_accepts_and_forwards_kinds() -> None:
    from oda.runtime.tenants import TenantRegistry
    from oda.transport.rest.app import create_app

    class StubService:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def recall(self, query, **kwargs):
            assert query == "review"
            assert kwargs["kinds"] == ["rule"]
            return {"cards": [], "exact_matches": 0}

    registry = TenantRegistry()
    registry.register_service("test-key", StubService())
    response = TestClient(create_app(registry)).post(
        "/tools/find_ontology_entities", json={"query": "review", "kinds": ["rule"]},
        headers={"Authorization": "Bearer test-key"},
    )
    assert response.json()["ok"] is True


def test_expand_full_definition(service) -> None:
    definition = service.expand("Invoice")
    assert definition["concept"]["name"] == "Invoice"
    assert "customer" in definition["concept"]["links"]
    assert definition["concept"]["properties"]["total"]["type"] == "decimal"


def test_expand_unknown_concept(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.expand("Nope")
    assert exc.value.code == "unknown_concept"


def test_rule_expand_exposes_semantics_and_evaluability() -> None:
    service = OdaService(_rule_tbox(), sa.create_engine("sqlite://"))

    definition = service.expand("EligibleCustomer", kind="rule")

    concept = definition["concept"]
    assert concept["kind"] == "rule"
    assert concept["semantics"] == {
        "subject": "Customer",
        "statement": "A customer is eligible when its email is present.",
        "outcome": {"name": "eligible_customer", "description": "Customer is eligible."},
    }
    assert concept["inputs"]["as_of"]["type"] == "date"
    assert concept["constants"]["minimum_score"]["value"] == 10
    assert concept["dependencies"] == {
        "subject": "Customer", "object_types": ["Customer"], "rules": ["EmailVerified"]
    }
    assert concept["implementation_present"] is True
    assert concept["evaluable"] is True
    assert concept["backend_available"] is True
    assert concept["implementation"] == {
        "kind": "query",
        "query": {
            "select": "Customer",
            "where": {"email": {"$not_null": True}},
        },
        "result": {
            "subject_key": {"customer_id": "customer_id"},
            "scope_bindings": {},
        },
    }
    assert concept["snapshot_hash"] == service.snapshot_hash


def test_rule_expand_distinguishes_declaration_from_backend_availability(
    monkeypatch,
) -> None:
    service = OdaService(_rule_tbox(), sa.create_engine("sqlite://"))
    monkeypatch.setattr(
        service._rule_evaluator,
        "backend_available",
        lambda rule: False,
    )

    concept = service.expand("EligibleCustomer", kind="rule")["concept"]

    assert concept["implementation_present"] is True
    assert concept["evaluable"] is True
    assert concept["backend_available"] is False


def test_discovery_requires_kind_for_colliding_rule_and_object_type(engine) -> None:
    service = OdaService(_rule_tbox(collision=True), engine)

    with pytest.raises(OdaError) as exc:
        service.expand("EligibleCustomer")

    assert exc.value.code == "ambiguous_concept"
    assert exc.value.details == {
        "candidates": [
            {"kind": "object_type", "name": "EligibleCustomer"},
            {"kind": "rule", "name": "EligibleCustomer"},
        ]
    }


def test_list_ontology_entities_and_domains_include_rules(engine) -> None:
    service = OdaService(_rule_tbox(), engine)

    assert {concept["kind"] for concept in service.list_ontology_entities()["concepts"]} == {"object_type", "rule"}
    assert [concept["name"] for concept in service.list_ontology_entities(kind="rule")["concepts"]] == [
        "EligibleCustomer", "EmailVerified"
    ]
    assert service.list_ontology_entities(domain="sales", kind="object_type")["concepts"] == [
        {"name": "Customer", "kind": "object_type", "domain": "sales", "description": "A customer."}
    ]
    assert service.domains()["domains"] == [
        {"name": "sales", "description": "Sales data.", "object_type_count": 1, "rule_count": 2}
    ]


def test_query_executes(service) -> None:
    result = service.query({"select": "Invoice", "limit": 3})
    assert len(result["items"]) == 3
    assert result["truncated"] is True
    assert result["next_cursor"] is not None


def test_query_executes_not_in_filter(service) -> None:
    total = service.query(
        {"select": "Invoice", "aggregate": [{"function": "count", "alias": "invoices"}]}
    )["items"][0]["invoices"]
    selected = service.query(
        {
            "select": "Invoice",
            "where": {"customer.customer_id": {"$in": [1]}},
            "aggregate": [{"function": "count", "alias": "invoices"}],
        }
    )["items"][0]["invoices"]
    excluded = service.query(
        {
            "select": "Invoice",
            "where": {"customer.customer_id": {"$not_in": [1]}},
            "aggregate": [{"function": "count", "alias": "invoices"}],
        }
    )["items"][0]["invoices"]

    assert selected > 0
    assert excluded + selected == total


def test_query_unknown_select(service) -> None:
    with pytest.raises(QueryError) as exc:
        service.query({"select": "Nope"})
    assert exc.value.code == "unknown_concept"


def test_from_config_applies_explicit_pool_settings(monkeypatch) -> None:
    from oda.runtime.config import OdaConfig

    calls = []

    class DummyEngine:
        pass

    def fake_create_engine(*args, **kwargs):
        calls.append((args, kwargs))
        return DummyEngine()

    monkeypatch.setattr(sa, "create_engine", fake_create_engine)
    monkeypatch.setattr("oda.application.service.load_tbox", lambda _path: object())
    monkeypatch.setattr(
        "oda.application.service.embedder_from_env", lambda **_kwargs: object(), raising=False
    )
    config = OdaConfig.model_validate(
        {
            "engine": {
                "pool_size": 7,
                "max_overflow": 3,
                "pool_timeout_seconds": 9,
                "pool_recycle_seconds": 60,
                "pool_pre_ping": False,
            }
        }
    )

    # Patch construction at the class boundary; the test only verifies engine arguments.
    monkeypatch.setattr(OdaService, "__init__", lambda self, *args, **kwargs: None)
    OdaService.from_config(
        "tbox.yaml", "postgresql+psycopg://db", config=config, embedder=object()
    )

    assert calls == [
        (
            ("postgresql+psycopg://db",),
            {
                "connect_args": {"options": "-c statement_timeout=5000"},
                "pool_size": 7,
                "max_overflow": 3,
                "pool_timeout": 9,
                "pool_recycle": 60,
                "pool_pre_ping": False,
            },
        )
    ]


def test_domains(service) -> None:
    result = service.domains()
    assert {d["name"] for d in result["domains"]} == {"catalog", "sales", "support"}


def test_invoke_read_action(service) -> None:
    result = service.invoke_action("Customer", "lookup_invoices", key=1)
    assert len(result["rows"]) > 0
    assert "invoice_id" in result["rows"][0]


def test_action_key_params_expose_each_v2_identity_part() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Order": {
                    "description": "tenant-scoped order",
                    "source": "orders",
                    "key": {"parts": ["tenant_id", "order_number"]},
                    "title": "order_number",
                    "properties": {
                        "tenant_id": {"type": "uuid", "description": "tenant"},
                        "order_number": {"type": "string", "description": "number"},
                    },
                }
            },
        }
    )

    params = _action_key_params(
        tbox.object_types["Order"], {"tenant_id": "t-1", "order_number": "A-42"}
    )

    assert params == {
        "id": {"tenant_id": "t-1", "order_number": "A-42"},
        "key_tenant_id": "t-1",
        "key_order_number": "A-42",
    }


def test_action_key_params_reject_incomplete_composite_key() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Order": {
                    "description": "tenant-scoped order",
                    "source": "orders",
                    "key": {"parts": ["tenant_id", "order_number"]},
                    "title": "order_number",
                    "properties": {
                        "tenant_id": {"type": "uuid", "description": "tenant"},
                        "order_number": {"type": "string", "description": "number"},
                    },
                }
            },
        }
    )

    with pytest.raises(OdaError, match="composite key"):
        _action_key_params(tbox.object_types["Order"], {"tenant_id": "t-1"})


def test_invoke_write_blocked_by_default(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Playlist", "rename", key=1, args={"name": "x"})
    assert exc.value.code == "action_needs_approval"


def test_invoke_write_allowed_when_enabled(engine) -> None:
    service = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), engine, allow_write_actions=True
    )
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE chinook.playlist SET name = 'Music' WHERE playlist_id = 1"))
    result = service.invoke_action("Playlist", "rename", key=1, args={"name": "Chill"})
    assert result["rowcount"] == 1
    with engine.connect() as conn:
        name = conn.execute(sa.text("SELECT name FROM chinook.playlist WHERE playlist_id = 1")).scalar_one()
    assert name == "Chill"


def test_invoke_unknown_action(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Playlist", "nope", key=1)
    assert exc.value.code == "unknown_concept"


def test_invoke_http_write_requests_approval(service) -> None:
    """HTTP actions execute (not interface-only); writes are gated."""
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Playlist", "notify", key=1)
    assert exc.value.code == "action_needs_approval"


def test_invoke_missing_required_input(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1)
    assert exc.value.code == "validation_error"


def test_service_query_emits_sql_and_rows(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.query({"select": "Invoice", "limit": 2})
    kinds = [k for k, _ in events]
    assert "query_abox" in kinds
    event = dict(events)["query_abox"]
    assert "SELECT" in event["sql"]
    assert event["rows"] == 2


def test_service_recall_emits_cards(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.recall("bill")
    event = dict(events)["find_ontology_entities"]
    assert event["cards"][0]["name"] == "Invoice"
    assert "score" in event["cards"][0]


def test_service_expand_and_action_emit(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.expand("Invoice")
    service.invoke_action("Customer", "lookup_invoices", key=1)
    kinds = [k for k, _ in events]
    assert "get_ontology_entity" in kinds
    assert "invoke_action" in kinds


def test_service_relate_customer_to_genre(service) -> None:
    result = service.relate("Customer", "Genre")
    assert result["paths"]
    shortest = result["paths"][0]
    assert shortest["concepts"] == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]
    # per-hop instance counts are present (Invoice has 412 rows in chinook)
    counts = [hop["count"] for hop in shortest["hops"]]
    assert counts[0] == 412  # hop Customer->Invoice targets Invoice
    assert all(c is not None for c in counts)


def test_service_relate_unknown(service) -> None:
    from oda.errors import OdaError

    with pytest.raises(OdaError) as exc:
        service.relate("Nope", "Customer")
    assert exc.value.code == "unknown_concept"


def test_profile_property_values_single_path(service) -> None:
    result = service.profile_property_values("Customer", "country")
    values = result["values"]
    assert values[0]["value"] == "USA" and values[0]["count"] == 13
    assert all("count" in v for v in values)


def test_profile_property_values_cross_link_path(service) -> None:
    result = service.profile_property_values("Track", "genre.name")
    values = result["values"]
    assert values[0]["value"] == "Rock"
    assert values[0]["count"] > 1000  # most tracks are Rock
    assert len(values) == 25


def test_profile_property_values_all_scalar_properties(service) -> None:
    result = service.profile_property_values("Genre")
    assert "name" in result["properties"]
    assert len(result["properties"]["name"]) == 25


def test_profile_property_values_capped(service) -> None:
    result = service.profile_property_values("Track", "name")
    assert len(result["values"]) <= 50


def test_profile_property_values_expression_rejected(service) -> None:
    from oda.errors import OdaError

    with pytest.raises(OdaError) as exc:
        service.profile_property_values("Track", "is_free")
    assert exc.value.code == "validation_error"


def test_profile_property_values_unknown(service) -> None:
    from oda.errors import OdaError

    with pytest.raises(OdaError):
        service.profile_property_values("Nope", "name")


def test_expand_includes_incoming_links_and_row_count(service) -> None:
    concept = service.expand("Track")["concept"]
    incoming = concept["incoming_links"]
    assert {"link": "tracks", "from": "Album", "cardinality": "1:N"} in incoming
    assert {"link": "track", "from": "InvoiceLine", "cardinality": "N:1"} in incoming
    assert concept["row_count"] == 3503


def test_sample_returns_few_instances(service) -> None:
    result = service.sample("Customer", 3)
    assert len(result["items"]) == 3
    assert "customer_id" in result["items"][0]
    assert "first_name" in result["items"][0]


def test_sample_normalizes_a_string_limit_from_an_llm(service) -> None:
    result = service.sample("Customer", "3")

    assert len(result["items"]) == 3


def test_sample_rejects_an_invalid_string_limit_as_validation_error(service) -> None:
    from oda.errors import OdaError

    with pytest.raises(OdaError) as exc:
        service.sample("Customer", "many")

    assert exc.value.code == "validation_error"


def test_sample_default_limit(service) -> None:
    result = service.sample("Customer")
    assert len(result["items"]) == 5


def test_sample_capped(service) -> None:
    result = service.sample("Customer", 1000)
    assert len(result["items"]) <= 20


def test_sample_unknown(service) -> None:
    from oda.errors import OdaError

    with pytest.raises(OdaError) as exc:
        service.sample("Nope")
    assert exc.value.code == "unknown_concept"


def test_service_delegates_sample_to_exploration_operations(service, monkeypatch) -> None:
    """The application façade must not own exploration behavior itself."""
    called = {}

    class Exploration:
        def sample(self, concept, limit=None):
            called.update(concept=concept, limit=limit)
            return {"items": [{"customer_id": 1}]}

    monkeypatch.setattr(service, "_exploration", Exploration(), raising=False)

    assert service.sample("Customer", "1") == {"items": [{"customer_id": 1}]}
    assert called == {"concept": "Customer", "limit": "1"}


def test_service_delegates_readiness_to_application_check(service, monkeypatch) -> None:
    expected = {"ok": False, "checks": {"fixture": "called"}}
    passed = {}

    def readiness_check(_tbox, _engine, evaluator):
        passed["evaluator"] = evaluator
        return expected

    monkeypatch.setattr("oda.application.service.readiness", readiness_check, raising=False)

    assert service.readiness() == expected
    assert passed["evaluator"] is service._rule_evaluator


def test_query_digest_shape_and_preview(service) -> None:
    result = service.query({"select": "Customer", "limit": 5})
    digest = result["digest"]
    assert digest["shape"]["rows"] == 5
    assert digest["shape"]["columns"] > 0
    assert len(digest["preview"]) == 3
    assert "distributions" in digest


def test_query_digest_distributions_low_cardinality(service) -> None:
    result = service.query({"select": "Customer", "limit": 100})
    dist = result["digest"]["distributions"]
    # 'country' has few distinct values among customers -> present
    assert "country" in dist
    assert all("value" in v and "count" in v for v in dist["country"])


def test_query_digest_disabled(service) -> None:
    result = service.query({"select": "Customer", "limit": 5}, digest=False)
    assert "digest" not in result


def test_query_digest_high_cardinality_column_excluded(service) -> None:
    result = service.query({"select": "Customer", "limit": 100})
    dist = result["digest"]["distributions"]
    # 'email' has ~59 distinct values -> not a "low-cardinality" distribution
    assert "email" not in dist


# -- answer-level attribution (include_refs) -------------------------------


def test_query_include_refs_row_level(service) -> None:
    """Row-level refs carry row_key, query fingerprint, and schema version."""
    result = service.query(
        {"select": "Track", "limit": 2, "project": ["name", "unit_price"]},
        include_refs=True,
    )
    assert "ref" not in result  # row-level refs live on the items
    assert len(result["items"]) == 2
    refs = [item["ref"] for item in result["items"]]
    for ref in refs:
        assert ref["row_key"] is not None
        assert ref["fingerprint"]
        assert ref["schema_ver"]
    # key is not projected, so row_key must come from an internal column,
    # which must not leak into the visible row
    assert all(isinstance(r["row_key"], int) for r in refs)
    assert refs[0]["row_key"] != refs[1]["row_key"]
    assert "track_id" not in result["items"][0]


def test_query_include_refs_reuses_projected_key(service) -> None:
    """When the key is projected, row_key reuses it (no internal column)."""
    result = service.query(
        {"select": "Track", "limit": 2, "project": ["track_id", "name"]},
        include_refs=True,
    )
    assert result["items"][0]["track_id"] == result["items"][0]["ref"]["row_key"]


def test_query_include_refs_off_by_default(service) -> None:
    result = service.query({"select": "Track", "limit": 2})
    assert "ref" not in result
    assert "ref" not in result["items"][0]


def test_query_include_refs_aggregate_query_level(service) -> None:
    """Aggregation results degrade to a query-level ref (no row keys)."""
    result = service.query(
        {
            "select": "InvoiceLine",
            "group_by": ["track.album.title"],
            "aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}],
            "limit": 2,
        },
        include_refs=True,
    )
    assert "ref" in result
    assert result["ref"]["fingerprint"]
    assert result["ref"]["schema_ver"]
    assert "row_key" not in result["ref"]
    assert "ref" not in result["items"][0]


def test_query_include_refs_fingerprint_stable_and_distinct(service) -> None:
    dsl = {"select": "Track", "limit": 2}
    a = service.query(dsl, include_refs=True)
    b = service.query(dict(dsl), include_refs=True)
    assert (
        a["items"][0]["ref"]["fingerprint"]
        == b["items"][0]["ref"]["fingerprint"]
    )
    c = service.query({"select": "Track", "limit": 3}, include_refs=True)
    assert (
        c["items"][0]["ref"]["fingerprint"]
        != a["items"][0]["ref"]["fingerprint"]
    )


def test_query_fingerprint_supports_all_typed_dsl_scalars() -> None:
    query = {
        "select": "Track",
        "where": {
            "unit_price": {"$gte": Decimal("0.99")},
            "released_on": date(2026, 8, 26),
            "observed_at": datetime(2026, 8, 26, 12, 30),
            "cutoff": time(12, 30),
            "external_id": UUID("00000000-0000-0000-0000-000000000001"),
        },
    }

    assert _query_fingerprint(query) == _query_fingerprint(query)


def test_query_include_refs_supports_decimal_rule_filters(service) -> None:
    result = service.query(
        {
            "select": "Track",
            "where": {"unit_price": {"$gte": Decimal("0.99")}},
            "limit": 1,
        },
        include_refs=True,
    )

    assert result["items"][0]["ref"]["fingerprint"]


# -- exploration helpers (find_properties / list_ontology_entities / profile_property_stats) ----


def test_find_properties_finds_concepts_by_property(service) -> None:
    result = service.find_properties("total")
    assert "concepts" in result
    names = [c["concept"] for c in result["concepts"]]
    assert "Invoice" in names
    entry = next(c for c in result["concepts"] if c["concept"] == "Invoice")
    assert entry["type"] == "decimal"
    assert entry["description"]


def test_find_properties_unknown_returns_empty(service) -> None:
    result = service.find_properties("no_such_field_xyz")
    assert result["concepts"] == []


def test_find_properties_includes_rules_structurally_using_property(engine) -> None:
    result = OdaService(_rule_tbox(), engine).find_properties("email")

    assert result["used_by_rules"] == ["EligibleCustomer", "EmailVerified"]


def test_list_ontology_entities_all_and_by_domain(service) -> None:
    all_concepts = service.list_ontology_entities()
    assert len(all_concepts["concepts"]) == 11
    assert any(c["name"] == "HighValueInvoice" and c["kind"] == "rule" for c in all_concepts["concepts"])
    sales = service.list_ontology_entities(domain="sales", kind="object_type")
    assert {c["name"] for c in sales["concepts"]} == {"Customer", "Invoice", "InvoiceLine"}
    assert all(c["domain"] == "sales" for c in sales["concepts"])
    assert all(c["description"] for c in sales["concepts"])
    sales_all = service.list_ontology_entities(domain="sales")
    assert "HighValueInvoice" in {c["name"] for c in sales_all["concepts"]}


def test_profile_property_stats_scalar_property(service) -> None:
    result = service.profile_property_stats("Genre", "name")
    assert result["rows"] == 25
    assert result["non_null"] == 25
    assert result["distinct"] == 25
    assert result["concept"] == "Genre"
    assert result["property"] == "name"


def test_profile_property_stats_numeric_min_max_avg(service) -> None:
    result = service.profile_property_stats("Track", "unit_price")
    assert result["rows"] > 0
    assert result["min"] is not None
    assert result["max"] is not None
    assert result["avg"] is not None
    assert float(result["min"]) <= float(result["max"])


def test_profile_property_stats_all_properties(service) -> None:
    result = service.profile_property_stats("Genre")
    assert len(result["columns"]) >= 2  # name + key
    stats = {c["property"]: c for c in result["columns"]}
    assert "name" in stats
    assert stats["name"]["rows"] == 25
