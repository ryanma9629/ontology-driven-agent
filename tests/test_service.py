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
from oda.abox.actions.operations import _action_key_params
from oda.application.service import OdaService, _query_fingerprint
from oda.tbox.loader import load_tbox, parse_tbox


def _rule_tbox():
    """A v3 fixture for semantic Rule discovery tests."""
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
    return parse_tbox(
        {
            "version": 3,
            "domains": {"sales": "Sales data."},
            "object_types": object_types,
            "rules": {
                "eligible_customer": {
                    "code": "R-ELIGIBLE",
                    "name": "Eligible customer",
                    "purpose": "Describe the approved eligibility concept.",
                    "definition": "A customer is eligible when their email is present.",
                    "domains": ["sales"],
                },
                "email_verified": {
                    "name": "Email verified",
                    "purpose": "Describe verified contact information.",
                    "definition": "A customer has a verified email when their contact address is confirmed.",
                    "domains": ["sales"],
                },
            },
        }
    )


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


def test_discovery_and_rule_inspection_share_query_schema_version(service):
    assert service.recall("customer")["schema_ver"] == service.snapshot_hash
    assert service.expand("high_value_invoice", kind="rule")["schema_ver"] == service.snapshot_hash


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
        {"version": 3, "object_types": {"Customer": {"description": "Customer.", "source": "customers", "key": {"parts": ["id"]}, "title": "id", "properties": {"id": {"type": "int", "description": "Identity."}}}}, "rules": {"customer_review": {"name": "Customer review", "definition": "Customer must be reviewed."}}}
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


def test_modeled_sql_recipe_returns_a_ranked_aggregate_template_for_a_public_model(service) -> None:
    """Recipes provide query structure without inventing properties or mappings."""
    recipe = service.modeled_sql_recipe("ranked_aggregate", "Invoice")

    assert recipe["recipe"] == "ranked_aggregate"
    assert recipe["root_model"] == "Invoice"
    assert recipe["query_context"]["from"] == "FROM Invoice AS invoice"
    assert recipe["template"] == (
        "WITH totals AS (\n"
        "  SELECT invoice.<group_property> AS group_value,\n"
        "         SUM(invoice.<measure_property>) AS metric\n"
        "  FROM Invoice AS invoice\n"
        "  GROUP BY invoice.<group_property>\n"
        ")\n"
        "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
        "FROM totals AS totals\n"
        "ORDER BY totals.metric DESC\n"
        "LIMIT 1"
    )
    assert "customer_id" not in str(recipe)
    assert "__oda_" not in str(recipe)

    assert recipe["evidence_requirements"] == [
        {
            "reason": "Confirm the aggregate measure's range, null coverage, and data shape.",
            "tool": "inspect_abox",
            "mode": "stats",
            "concept": "Invoice",
            "property": "<measure_property>",
            "required": True,
        },
        {
            "reason": "Confirm the grouping property's coverage and cardinality.",
            "tool": "inspect_abox",
            "mode": "stats",
            "concept": "Invoice",
            "property": "<group_property>",
            "required": True,
        },
        {
            "reason": "Confirm the public Link path and root grain before aggregating across a related Model.",
            "tool": "find_entity_paths",
            "when": "when_using_related_model",
            "required": True,
        },
    ]


def test_row_lookup_recipe_marks_value_exploration_as_conditional(service) -> None:
    recipe = service.modeled_sql_recipe("row_lookup", "Invoice")

    assert recipe["evidence_requirements"] == [
        {
            "reason": "Inspect sample rows or declared values only when the filter value is uncertain.",
            "tool": "inspect_abox",
            "mode_options": ["sample", "values"],
            "concept": "Invoice",
            "property": "<filter_property>",
            "when": "when_filter_values_are_uncertain",
            "required": False,
        }
    ]


def test_modeled_sql_recipe_composes_a_selected_public_link_path(service) -> None:
    """Analysis recipes combine a caller-selected semantic route without hidden join details."""
    recipe = service.modeled_sql_recipe(
        "ranked_aggregate",
        "Customer",
        link_path=["invoices", "lines", "track", "album", "artist"],
    )

    assert recipe["path_context"] == {
        "links": ["invoices", "lines", "track", "album", "artist"],
        "target_model": "Artist",
        "hops": [
            {"from": "Customer", "link": "invoices", "to": "Invoice", "targets_per_source": "zero_or_many"},
            {"from": "Invoice", "link": "lines", "to": "InvoiceLine", "targets_per_source": "zero_or_many"},
            {"from": "InvoiceLine", "link": "track", "to": "Track", "targets_per_source": "exactly_one"},
            {"from": "Track", "link": "album", "to": "Album", "targets_per_source": "zero_or_one"},
            {"from": "Album", "link": "artist", "to": "Artist", "targets_per_source": "exactly_one"},
        ],
        "from_and_joins": (
            "FROM Customer AS customer "
            "JOIN Invoice AS invoice ON customer.invoices = invoice "
            "JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line "
            "JOIN Track AS track ON invoice_line.track = track "
            "JOIN Album AS album ON track.album = album "
            "JOIN Artist AS artist ON album.artist = artist"
        ),
        "aliases": {
            "Customer": "customer",
            "Invoice": "invoice",
            "InvoiceLine": "invoice_line",
            "Track": "track",
            "Album": "album",
            "Artist": "artist",
        },
        "fanout": {
            "root_to_many_links": ["invoices", "lines"],
            "root_measure_preaggregation_required_when": (
                "when <measure_alias> is customer; pre-aggregate the root measure by a public root key before joining this path"
            ),
            "root_measure_preaggregation_template": (
                "WITH root_measures AS (\n"
                "  SELECT customer.<root_key_property> AS root_key,\n"
                "         customer.<root_measure_property> AS root_measure\n"
                "  FROM Customer AS customer\n"
                "),\n"
                "path_groups AS (\n"
                "  SELECT DISTINCT customer.<root_key_property> AS root_key,\n"
                "         <group_alias>.<group_property> AS group_value\n"
                "  FROM Customer AS customer JOIN Invoice AS invoice ON customer.invoices = invoice "
                "JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line "
                "JOIN Track AS track ON invoice_line.track = track JOIN Album AS album ON track.album = album "
                "JOIN Artist AS artist ON album.artist = artist\n"
                "),\n"
                "totals AS (\n"
                "  SELECT path_groups.group_value AS group_value, SUM(root_measures.root_measure) AS metric\n"
                "  FROM root_measures AS root_measures\n"
                "  JOIN path_groups AS path_groups ON root_measures.root_key = path_groups.root_key\n"
                "  GROUP BY path_groups.group_value\n"
                ")\n"
                "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
                "FROM totals AS totals\n"
                "ORDER BY totals.metric DESC\n"
                "LIMIT 20"
            ),
        },
    }
    assert recipe["template"] == (
        "WITH totals AS (\n"
        "  SELECT <group_alias>.<group_property> AS group_value,\n"
        "         SUM(<measure_alias>.<measure_property>) AS metric\n"
        "  FROM Customer AS customer JOIN Invoice AS invoice ON customer.invoices = invoice "
        "JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line "
        "JOIN Track AS track ON invoice_line.track = track JOIN Album AS album ON track.album = album "
        "JOIN Artist AS artist ON album.artist = artist\n"
        "  GROUP BY <group_alias>.<group_property>\n"
        ")\n"
        "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
        "FROM totals AS totals\n"
        "ORDER BY totals.metric DESC\n"
        "LIMIT 1"
    )
    assert "__oda_" not in str(recipe)
    assert "customer_id" not in str(recipe)


def test_root_measure_fanout_recipe_deduplicates_each_root_group_pair(service) -> None:
    """A root measure is counted once when multiple path rows land in one group."""
    recipe = service.modeled_sql_recipe(
        "ranked_aggregate",
        "Customer",
        link_path=["invoices", "lines", "track", "album", "artist"],
    )

    template = recipe["path_context"]["fanout"]["root_measure_preaggregation_template"]
    assert (
        "  SELECT DISTINCT customer.<root_key_property> AS root_key,\n"
        "         <group_alias>.<group_property> AS group_value\n"
    ) in template


def test_modeled_sql_recipe_composes_a_self_referential_link_path(service) -> None:
    """A selected self Link receives distinct public aliases for each path node."""
    path = service.relate("Employee", "Employee")["paths"][0]
    recipe = service.modeled_sql_recipe(
        "row_lookup",
        "Employee",
        link_path=[hop["link"] for hop in path["hops"]],
    )

    assert recipe["path_context"]["target_model"] == "Employee"
    assert path["query_context"]["path_aliases"] == [
        {"path_index": 0, "model": "Employee", "alias": "employee"},
        {"path_index": 1, "model": "Employee", "alias": "employee_2"},
    ]
    assert recipe["path_context"]["path_aliases"] == [
        {"path_index": 0, "model": "Employee", "alias": "employee"},
        {"path_index": 1, "model": "Employee", "alias": "employee_2"},
    ]
    assert recipe["path_context"]["from_and_joins"] == (
        "FROM Employee AS employee "
        "JOIN Employee AS employee_2 ON employee.reports_to = employee_2"
    )
    assert recipe["template"] == (
        "SELECT employee_2.<property> AS value\n"
        "FROM Employee AS employee JOIN Employee AS employee_2 ON employee.reports_to = employee_2\n"
        "WHERE employee_2.<filter_property> = :filter_value\n"
        "ORDER BY value\n"
        "LIMIT 20"
    )
    assert "__oda_" not in str(recipe)


@pytest.mark.parametrize(
    ("recipe_name", "expected_fragment"),
    [
        ("row_lookup", "WHERE invoice.<filter_property> = :filter_value"),
        ("grouped_aggregate", "GROUP BY invoice.<group_property>"),
        ("ranked_aggregate", "WITH totals AS"),
        ("exists", "WHERE EXISTS ("),
        ("not_exists", "WHERE NOT EXISTS ("),
    ],
)
def test_modeled_sql_recipes_keep_their_supported_query_shape(service, recipe_name, expected_fragment) -> None:
    assert expected_fragment in service.modeled_sql_recipe(recipe_name, "Invoice")["template"]


def test_modeled_sql_recipe_rejects_unknown_query_shape(service) -> None:
    with pytest.raises(OdaError, match="recipe must be one of"):
        service.modeled_sql_recipe("windowed_rank", "Invoice")


def test_expand_includes_tbox_derived_modeled_sql_query_context(service) -> None:
    """Query helpers expose public Link syntax without physical mappings."""
    context = service.expand("Invoice")["concept"]["query_context"]

    assert context["from"] == "FROM Invoice AS invoice"
    assert {
        "link": "customer",
        "target": "Customer",
        "join": "JOIN Customer AS customer ON invoice.customer = customer",
    } in context["outgoing_links"]
    assert {
        "from": "InvoiceLine",
        "link": "invoice",
        "join": "JOIN InvoiceLine AS invoice_line ON invoice_line.invoice = invoice",
    } in context["incoming_links"]
    serialized = str(context)
    assert "customer_id" not in serialized
    assert "invoice_id" not in serialized

    playlist_context = service.expand("Playlist")["concept"]["query_context"]
    assert {
        "link": "tracks",
        "target": "Track",
        "join": "JOIN Track AS track ON playlist.tracks = track",
    } in playlist_context["outgoing_links"]
    assert "__oda_" not in str(playlist_context)
    assert "playlist_track" not in str(playlist_context)


def test_expand_unknown_concept(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.expand("Nope")
    assert exc.value.code == "unknown_concept"


def test_rule_expand_exposes_a_business_definition() -> None:
    service = OdaService(_rule_tbox(), sa.create_engine("sqlite://"))

    definition = service.expand("eligible_customer", kind="rule")

    concept = definition["concept"]
    assert concept["kind"] == "rule"
    assert concept["name"] == "eligible_customer"
    assert concept["display_name"] == "Eligible customer"
    assert concept["purpose"] == "Describe the approved eligibility concept."
    assert concept["definition"] == "A customer is eligible when their email is present."
    assert concept["domains"] == ["sales"]
    assert concept["snapshot_hash"] == service.snapshot_hash


def test_list_ontology_entities_and_domains_include_rules(engine) -> None:
    service = OdaService(_rule_tbox(), engine)

    assert {concept["kind"] for concept in service.list_ontology_entities()["concepts"]} == {"object_type", "rule"}
    assert [concept["name"] for concept in service.list_ontology_entities(kind="rule")["concepts"]] == [
        "eligible_customer", "email_verified"
    ]
    assert service.list_ontology_entities(domain="sales", kind="object_type")["concepts"] == [
        {"name": "Customer", "kind": "object_type", "domain": "sales", "description": "A customer."}
    ]
    assert service.domains()["domains"] == [
        {"name": "sales", "description": "Sales data.", "object_type_count": 1, "rule_count": 2}
    ]


def test_query_executes(service) -> None:
    result = service.query("SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 3")
    assert len(result["items"]) == 3
    assert result["truncated"] is True
    assert "next_cursor" not in result


def test_query_executes_not_in_filter(service) -> None:
    total = service.query(
        "SELECT COUNT(i.invoice_id) AS invoices FROM Invoice AS i"
    )["items"][0]["invoices"]
    selected = service.query(
        "SELECT COUNT(i.invoice_id) AS invoices FROM Invoice AS i "
        "JOIN Customer AS c ON i.customer = c "
        "WHERE c.customer_id IN (1)"
    )["items"][0]["invoices"]
    excluded = service.query(
        "SELECT COUNT(i.invoice_id) AS invoices FROM Invoice AS i "
        "JOIN Customer AS c ON i.customer = c "
        "WHERE c.customer_id NOT IN (1)"
    )["items"][0]["invoices"]

    assert selected > 0
    assert excluded + selected == total


def test_query_unknown_select(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.query("SELECT n.id AS id FROM Nope AS n")
    assert exc.value.code == "validation_error"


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


def test_invoke_http_write_requests_approval(engine) -> None:
    """HTTP actions execute (not interface-only); writes are gated."""
    service = OdaService(
        parse_tbox(
            {
                "object_types": {
                    "Notification": {
                        "description": "A test-only external notification target.",
                        "source": "chinook.playlist",
                        "key": "playlist_id",
                        "actions": {
                            "notify": {
                                "description": "Send a test notification.",
                                "effect": "http",
                                "http": {"method": "POST", "url": "https://example.com/notify"},
                            }
                        },
                    }
                }
            }
        ),
        engine,
    )
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Notification", "notify", key=1)
    assert exc.value.code == "action_needs_approval"


def test_invoke_missing_required_input(service) -> None:
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1)
    assert exc.value.code == "validation_error"


def test_service_query_emits_sql_and_rows(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.query("SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 2")
    kinds = [k for k, _ in events]
    assert "query_abox" in kinds
    event = dict(events)["query_abox"]
    assert "SELECT" in event["modeled_sql"]
    assert "SELECT" in event["physical_sql"]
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
    assert shortest["query_context"] == {
        "from_and_joins": (
            "FROM Customer AS customer "
            "JOIN Invoice AS invoice ON customer.invoices = invoice "
            "JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line "
            "JOIN Track AS track ON invoice_line.track = track "
            "JOIN Genre AS genre ON track.genre = genre"
        ),
        "aliases": {
            "Customer": "customer",
            "Invoice": "invoice",
            "InvoiceLine": "invoice_line",
            "Track": "track",
            "Genre": "genre",
        },
    }
    assert "__oda_" not in str(shortest["query_context"])
    assert "customer_id" not in str(shortest["query_context"])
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
    # A v4 canonical Link exposes both navigation roles.  Incoming metadata
    # retains the directional role and its two-sided multiplicity rather than
    # fabricating a legacy 1:N/N:1 label.
    assert {
        "link": "tracks",
        "from": "Album",
        "direction": "inverse",
        "targets_per_source": "zero_or_many",
        "sources_per_target": "zero_or_one",
    } in incoming
    assert {
        "link": "tracks",
        "from": "Playlist",
        "direction": "forward",
        "targets_per_source": "zero_or_many",
        "sources_per_target": "zero_or_many",
    } in incoming
    assert {
        "link": "track",
        "from": "InvoiceLine",
        "direction": "forward",
        "targets_per_source": "exactly_one",
        "sources_per_target": "zero_or_many",
    } in incoming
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

    def readiness_check(_tbox, _engine):
        passed["called"] = True
        return expected

    monkeypatch.setattr("oda.application.service.readiness", readiness_check, raising=False)

    assert service.readiness() == expected
    assert passed == {"called": True}


def test_query_digest_shape_and_preview(service) -> None:
    result = service.query(
        "SELECT c.customer_id AS customer_id, c.country AS country, c.email AS email "
        "FROM Customer AS c LIMIT 5"
    )
    digest = result["digest"]
    assert digest["shape"]["rows"] == 5
    assert digest["shape"]["columns"] > 0
    assert len(digest["preview"]) == 3
    assert "distributions" in digest


def test_query_digest_distributions_low_cardinality(service) -> None:
    result = service.query(
        "SELECT c.customer_id AS customer_id, c.country AS country, c.email AS email "
        "FROM Customer AS c LIMIT 100"
    )
    dist = result["digest"]["distributions"]
    # 'country' has few distinct values among customers -> present
    assert "country" in dist
    assert all("value" in v and "count" in v for v in dist["country"])


def test_query_digest_disabled(service) -> None:
    result = service.query(
        "SELECT c.customer_id AS customer_id FROM Customer AS c LIMIT 5", digest=False
    )
    assert "digest" not in result


def test_query_digest_high_cardinality_column_excluded(service) -> None:
    result = service.query(
        "SELECT c.customer_id AS customer_id, c.country AS country, c.email AS email "
        "FROM Customer AS c LIMIT 100"
    )
    dist = result["digest"]["distributions"]
    # 'email' has ~59 distinct values -> not a "low-cardinality" distribution
    assert "email" not in dist


# -- answer-level attribution (include_refs) -------------------------------


def test_query_include_refs_row_level(service) -> None:
    """Row-level refs carry row_key, query fingerprint, and schema version."""
    result = service.query(
        "SELECT t.name AS name, t.unit_price AS unit_price FROM Track AS t LIMIT 2",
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
        "SELECT t.track_id AS track_id, t.name AS name FROM Track AS t LIMIT 2",
        include_refs=True,
    )
    assert result["items"][0]["track_id"] == result["items"][0]["ref"]["row_key"]


def test_query_include_refs_off_by_default(service) -> None:
    result = service.query("SELECT t.name AS name FROM Track AS t LIMIT 2")
    assert "ref" not in result
    assert "ref" not in result["items"][0]


def test_query_include_refs_aggregate_query_level(service) -> None:
    """Aggregation results degrade to a query-level ref (no row keys)."""
    result = service.query(
        "SELECT a.title AS album_title, SUM(line.quantity) AS sold "
        "FROM InvoiceLine AS line "
        "JOIN Track AS t ON line.track = t "
        "JOIN Album AS a ON t.album = a "
        "GROUP BY a.title LIMIT 2",
        include_refs=True,
    )
    assert "ref" in result
    assert result["ref"]["fingerprint"]
    assert result["ref"]["schema_ver"]
    assert "row_key" not in result["ref"]
    assert "ref" not in result["items"][0]


def test_query_include_refs_fingerprint_stable_and_distinct(service) -> None:
    sql = "SELECT t.name AS name FROM Track AS t LIMIT 2"
    a = service.query(sql, include_refs=True)
    b = service.query(str(sql), include_refs=True)
    assert (
        a["items"][0]["ref"]["fingerprint"]
        == b["items"][0]["ref"]["fingerprint"]
    )
    c = service.query("SELECT t.name AS name FROM Track AS t LIMIT 3", include_refs=True)
    assert (
        c["items"][0]["ref"]["fingerprint"]
        != a["items"][0]["ref"]["fingerprint"]
    )


def test_query_fingerprint_supports_all_typed_parameter_scalars() -> None:
    parameters = {
        "minimum": Decimal("0.99"),
        "released_on": date(2026, 8, 26),
        "observed_at": datetime(2026, 8, 26, 12, 30),
        "cutoff": time(12, 30),
        "external_id": UUID("00000000-0000-0000-0000-000000000001"),
    }

    assert _query_fingerprint(
        "SELECT t.track_id AS track_id FROM Track AS t WHERE t.unit_price >= :minimum",
        parameters,
        "snapshot",
    ) == _query_fingerprint(
        "SELECT t.track_id AS track_id FROM Track AS t WHERE t.unit_price >= :minimum",
        parameters,
        "snapshot",
    )


def test_query_include_refs_supports_decimal_rule_filters(service) -> None:
    result = service.query(
        "SELECT t.name AS name FROM Track AS t WHERE t.unit_price >= :minimum LIMIT 1",
        {"minimum": Decimal("0.99")},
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


def test_find_properties_does_not_infer_rule_dependencies(engine) -> None:
    result = OdaService(_rule_tbox(), engine).find_properties("email")

    assert "used_by_rules" not in result


def test_list_ontology_entities_all_and_by_domain(service) -> None:
    all_concepts = service.list_ontology_entities()
    assert len(all_concepts["concepts"]) == 11
    assert any(c["name"] == "high_value_invoice" and c["kind"] == "rule" for c in all_concepts["concepts"])
    sales = service.list_ontology_entities(domain="sales", kind="object_type")
    assert {c["name"] for c in sales["concepts"]} == {"Customer", "Invoice", "InvoiceLine"}
    assert all(c["domain"] == "sales" for c in sales["concepts"])
    assert all(c["description"] for c in sales["concepts"])
    sales_all = service.list_ontology_entities(domain="sales")
    assert "high_value_invoice" in {c["name"] for c in sales_all["concepts"]}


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
