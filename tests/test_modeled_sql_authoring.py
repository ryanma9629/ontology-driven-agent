from oda.abox.modeled_sql.authoring import ModeledSqlAuthoring
from oda.abox.modeled_sql.catalog import SemanticCatalog, compile_semantic_catalog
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
