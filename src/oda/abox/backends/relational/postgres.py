"""PostgreSQL implementation of the relational A-Box query boundary."""

from __future__ import annotations

from typing import Mapping

import sqlalchemy as sa

from ...modeled_sql.catalog import SemanticCatalog
from ...modeled_sql.execute import ExecutedModeledQuery, ModeledSqlExecutor
from ...modeled_sql.rewrite import PhysicalQuery
from ...modeled_sql.validate import ValidatedModeledQuery
from ....runtime.config import QueryConfig
from ..base import CompiledABoxQuery
from .postgres_compiler import PostgresModeledSqlCompiler


class PostgresCompiledQuery(CompiledABoxQuery):
    """PostgreSQL-private compilation details behind the generic contract."""

    def __init__(self, physical: PhysicalQuery) -> None:
        super().__init__(effective_limit=physical.effective_limit)
        object.__setattr__(self, "_physical", physical)


class PostgresABoxBackend:
    """Compile the current relational mapping and execute it with SQLAlchemy.

    ``dialect`` intentionally remains ``postgres`` even in lightweight SQLite
    tests: the compiler's PostgreSQL-shaped output is the existing public
    behavior and preserves the production mapping contract.
    """

    name = "postgresql"
    dialect = "postgres"

    def __init__(self, engine: sa.Engine) -> None:
        self._executor = ModeledSqlExecutor(engine)
        self._compiler = PostgresModeledSqlCompiler()

    def compile(
        self,
        validated: ValidatedModeledQuery,
        catalog: SemanticCatalog,
    ) -> CompiledABoxQuery:
        return PostgresCompiledQuery(self._compiler.compile(validated, catalog))

    def execute(
        self,
        compiled: CompiledABoxQuery,
        parameters: Mapping[str, object],
        query_config: QueryConfig,
    ) -> ExecutedModeledQuery:
        if not isinstance(compiled, PostgresCompiledQuery):
            raise TypeError("PostgreSQL backend received another backend's compiled query")
        return self._executor.execute(compiled._physical, parameters, query_config)

    def diagnostic_sql(self, compiled: CompiledABoxQuery) -> str | None:
        if not isinstance(compiled, PostgresCompiledQuery):
            raise TypeError("PostgreSQL backend received another backend's compiled query")
        return compiled._physical.sql
