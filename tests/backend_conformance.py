"""Reusable semantic conformance checks for future A-Box query backends.

Backend-specific tests own their physical fixture.  These checks deliberately
know only validated Modeled SQL, the public backend contract, and the expected
semantic result; they must not inspect a backend's physical query object.
"""

from __future__ import annotations

from oda.abox.backends import ABoxBackend, CompiledABoxQuery
from oda.abox.modeled_sql.catalog import SemanticCatalog
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
from oda.runtime.config import QueryConfig


def assert_bounded_parameterized_read_contract(
    backend: ABoxBackend,
    catalog: SemanticCatalog,
    query_config: QueryConfig,
) -> None:
    """Assert the minimum service-facing contract for a read-query backend."""
    validated = parse_and_validate_modeled_sql(
        """
        SELECT c.customer_id AS customer_id, c.country AS country
        FROM Customer AS c
        WHERE c.country = :country
        ORDER BY c.customer_id
        """,
        {"country": "US"},
        catalog,
        query_config,
    )

    compiled = backend.compile(validated, catalog)
    assert isinstance(compiled, CompiledABoxQuery)
    assert compiled.effective_limit == 2

    result = backend.execute(compiled, validated.bound_parameters, query_config)
    assert result.items == [
        {"customer_id": 1, "country": "US"},
        {"customer_id": 2, "country": "US"},
    ]
    assert all(set(item) == {"customer_id", "country"} for item in result.items)


def assert_response_budget_contract(
    backend: ABoxBackend,
    catalog: SemanticCatalog,
) -> None:
    """Assert that backend execution enforces the public response-byte budget."""
    query_config = QueryConfig(max_rows=2, max_offset=20, max_response_bytes=70)
    validated = parse_and_validate_modeled_sql(
        """
        SELECT c.customer_id AS customer_id, c.country AS country
        FROM Customer AS c
        WHERE c.country = :country
        ORDER BY c.customer_id
        """,
        {"country": "US"},
        catalog,
        query_config,
    )

    compiled = backend.compile(validated, catalog)
    result = backend.execute(compiled, validated.bound_parameters, query_config)

    assert result.truncated is True
    assert "response_bytes" in result.truncation_reasons
    assert 0 < len(result.items) < compiled.effective_limit
    assert result.items == [{"customer_id": 1, "country": "US"}]
