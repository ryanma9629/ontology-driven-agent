"""PostgreSQL-only A-Box inspection and mapping-verification capability."""

from __future__ import annotations

import sqlalchemy as sa

from ...modeled_sql.catalog import SemanticCatalog
from ....runtime.config import QueryConfig
from ....tbox.drift import MappingIssue, check_executable_links, check_mapping
from ....tbox.model import TBox
from ...schema_profile import profile_database_schema
from .postgres import PostgresABoxBackend


class PostgresABoxIntrospection:
    """Expose physical schema operations supported by the PostgreSQL backend."""

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine
        self._query_backend = PostgresABoxBackend(engine)

    def profile_schema(self, **options: object) -> dict:
        return profile_database_schema(self._engine, **options)

    def check_mapping(self, tbox: TBox) -> list[MappingIssue]:
        return check_mapping(self._engine, tbox)

    def check_executable_links(
        self,
        catalog: SemanticCatalog,
        query_config: QueryConfig,
    ) -> list[MappingIssue]:
        return check_executable_links(self._query_backend, catalog, query_config)
