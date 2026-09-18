import pytest

from oda.abox.modeled_sql.authoring import ModeledSqlAuthoring
from oda.abox.modeled_sql.catalog import SemanticCatalog, compile_semantic_catalog
from oda.errors import OdaError
from oda.tbox.loader import load_tbox


def _authoring() -> tuple[ModeledSqlAuthoring, SemanticCatalog]:
    catalog = compile_semantic_catalog(
        load_tbox("examples/chinook/tbox.yaml"),
        "authoring-test",
    )
    return ModeledSqlAuthoring(catalog), catalog


def test_model_context_renders_public_link_joins_without_physical_mappings() -> None:
    authoring, catalog = _authoring()
    context = authoring.model_context(catalog.model("Invoice"))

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
    assert "customer_id" not in str(context)
    assert "__oda_" not in str(context)


def test_model_context_hides_through_link_mappings() -> None:
    authoring, catalog = _authoring()
    context = authoring.model_context(catalog.model("Playlist"))

    assert {
        "link": "tracks",
        "target": "Track",
        "join": "JOIN Track AS track ON playlist.tracks = track",
    } in context["outgoing_links"]
    assert "playlist_track" not in str(context)
    assert "__oda_" not in str(context)


def test_path_context_preserves_distinct_aliases_for_repeated_models() -> None:
    authoring, _ = _authoring()
    context = authoring.path_context(
        [
            {"from": "Employee", "link": "reports_to", "to": "Employee"},
        ]
    )

    assert context == {
        "from_and_joins": (
            "FROM Employee AS employee "
            "JOIN Employee AS employee_2 ON employee.reports_to = employee_2"
        ),
        "aliases": {},
        "path_aliases": [
            {"path_index": 0, "model": "Employee", "alias": "employee"},
            {"path_index": 1, "model": "Employee", "alias": "employee_2"},
        ],
    }


def test_recipe_renders_a_public_ranked_aggregate_without_physical_mappings() -> None:
    authoring, _ = _authoring()

    recipe = authoring.recipe("ranked_aggregate", "Invoice")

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
    assert recipe["evidence_requirements"][-1] == {
        "reason": "Confirm the public Link path and root grain before aggregating across a related Model.",
        "tool": "find_entity_paths",
        "when": "when_using_related_model",
        "required": True,
    }
    assert "invoice_id" not in str(recipe)
    assert "__oda_" not in str(recipe)


def test_recipe_composes_public_link_paths_with_fanout_safeguards() -> None:
    authoring, _ = _authoring()

    recipe = authoring.recipe(
        "ranked_aggregate",
        "Customer",
        link_path=["invoices", "lines", "track", "album", "artist"],
    )

    context = recipe["path_context"]
    assert context["links"] == ["invoices", "lines", "track", "album", "artist"]
    assert context["target_model"] == "Artist"
    assert context["fanout"]["root_to_many_links"] == ["invoices", "lines"]
    assert context["from_and_joins"] == (
        "FROM Customer AS customer "
        "JOIN Invoice AS invoice ON customer.invoices = invoice "
        "JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line "
        "JOIN Track AS track ON invoice_line.track = track "
        "JOIN Album AS album ON track.album = album "
        "JOIN Artist AS artist ON album.artist = artist"
    )
    assert (
        "  SELECT customer.<root_key_property> AS root_key,\n"
        "         <group_alias>.<group_property> AS group_value,\n"
        "         MAX(customer.<root_measure_property>) AS root_measure\n"
    ) in context["fanout"]["root_measure_preaggregation_template"]
    assert "__oda_" not in str(recipe)
    assert "customer_id" not in str(recipe)


def test_multi_model_aggregate_requires_a_public_link_path() -> None:
    authoring, _ = _authoring()

    with pytest.raises(OdaError, match="multi_model_aggregate requires"):
        authoring.recipe("multi_model_aggregate", "Customer")

    recipe = authoring.recipe(
        "multi_model_aggregate",
        "Customer",
        link_path=["invoices", "lines", "track", "genre"],
    )

    assert recipe["template"] == (
        "SELECT <group_alias>.<group_property> AS group_value,\n"
        "       SUM(<measure_alias>.<measure_property>) AS metric\n"
        "FROM Customer AS customer JOIN Invoice AS invoice ON customer.invoices = invoice "
        "JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line "
        "JOIN Track AS track ON invoice_line.track = track JOIN Genre AS genre ON track.genre = genre\n"
        "GROUP BY <group_alias>.<group_property>\n"
        "ORDER BY metric DESC\n"
        "LIMIT 20"
    )
    assert recipe["path_context"]["fanout"]["root_to_many_links"] == ["invoices", "lines"]
    assert recipe["evidence_requirements"][0]["concept"] == "<measure_model>"
    assert recipe["evidence_requirements"][1]["concept"] == "<group_model>"


def test_segmented_aggregate_returns_a_bounded_two_stage_plan() -> None:
    authoring, _ = _authoring()

    recipe = authoring.recipe(
        "segmented_aggregate",
        "Customer",
        link_path=["invoices", "lines", "track", "genre"],
    )

    identify_segments, drill_down_segments = recipe["stages"]
    assert recipe["template"] == identify_segments["template"]
    assert identify_segments["name"] == "identify_segments"
    assert identify_segments["max_result_rows"] == 10
    assert "WITH segment_totals AS" in identify_segments["template"]
    assert drill_down_segments["name"] == "drill_down_segments"
    assert drill_down_segments["max_segments"] == 3
    assert drill_down_segments["max_result_rows"] == 20
    assert ":segment_value" in drill_down_segments["template"]
    assert recipe["evidence_requirements"][0]["concept"] == "<measure_model>"
    assert recipe["evidence_requirements"][1]["concept"] == "<group_model>"
    assert "customer_id" not in str(recipe)
    assert "__oda_" not in str(recipe)


def test_recipe_uses_distinct_aliases_for_self_referential_link_paths() -> None:
    authoring, _ = _authoring()

    recipe = authoring.recipe("row_lookup", "Employee", link_path=["reports_to"])

    context = recipe["path_context"]
    assert context["target_model"] == "Employee"
    assert context["path_aliases"] == [
        {"path_index": 0, "model": "Employee", "alias": "employee"},
        {"path_index": 1, "model": "Employee", "alias": "employee_2"},
    ]
    assert context["from_and_joins"] == (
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
def test_recipes_keep_their_supported_query_shape(
    recipe_name: str, expected_fragment: str
) -> None:
    authoring, _ = _authoring()

    assert expected_fragment in authoring.recipe(recipe_name, "Invoice")["template"]


def test_recipe_rejects_unknown_query_shape() -> None:
    authoring, _ = _authoring()

    with pytest.raises(OdaError, match="recipe must be one of"):
        authoring.recipe("windowed_rank", "Invoice")
