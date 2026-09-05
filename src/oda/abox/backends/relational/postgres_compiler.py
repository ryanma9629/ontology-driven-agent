"""PostgreSQL-owned compiler for validated Modeled SQL.

The current implementation delegates to the established rewriter. Keeping this
entry point in the backend makes the physical compiler replaceable without
making its SQL representation part of the service contract.
"""

from __future__ import annotations

from ...modeled_sql.catalog import SemanticCatalog
from ...modeled_sql.rewrite import PhysicalQuery, rewrite_modeled_sql
from ...modeled_sql.validate import ValidatedModeledQuery


class PostgresModeledSqlCompiler:
    """Compile one validated semantic query for PostgreSQL execution."""

    dialect = "postgres"

    def compile(
        self,
        validated: ValidatedModeledQuery,
        catalog: SemanticCatalog,
    ) -> PhysicalQuery:
        return rewrite_modeled_sql(validated, catalog, dialect=self.dialect)
