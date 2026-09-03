"""Alembic environment for the isolated Action metadata ledger."""

from __future__ import annotations

from alembic import context
from sqlalchemy import engine_from_config, pool

config = context.config
version_table = config.get_main_option("version_table", "oda_action_alembic_version")


def run_migrations_offline() -> None:
    context.configure(
        version_table=version_table,
        url=config.get_main_option("sqlalchemy.url"),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is None:
        connectable = engine_from_config(
            config.get_section(config.config_ini_section, {}), prefix="sqlalchemy.", poolclass=pool.NullPool
        )
        with connectable.connect() as managed_connection:
            context.configure(connection=managed_connection, version_table=version_table)
            with context.begin_transaction():
                context.run_migrations()
        return
    context.configure(connection=connection, version_table=version_table)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
