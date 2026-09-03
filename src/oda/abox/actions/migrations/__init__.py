"""Alembic entrypoint for Action metadata only."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


def upgrade_action_metadata(engine: sa.Engine) -> None:
    """Apply packaged Action-ledger revisions using the caller's connection."""
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent))
    config.set_main_option("version_table", "oda_action_alembic_version")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        _adopt_early_action_history(connection, config)
        command.upgrade(config, "head")


def _adopt_early_action_history(connection: sa.Connection, config: Config) -> None:
    """Recognize early ODA revisions without changing another app's history.

    The initial environment ignored the configured version table. Copy only
    a known ODA revision with existing ODA tables into the isolated history.
    Leave the old table untouched for historical inspection.
    """
    inspector = sa.inspect(connection)
    schema = "oda" if connection.dialect.name == "postgresql" else None
    if (inspector.has_table("oda_action_alembic_version")
            or not inspector.has_table("alembic_version")
            or not inspector.has_table("action_invocations", schema=schema)
            or not inspector.has_table("action_invocation_events", schema=schema)):
        return
    previous = sa.Table("alembic_version", sa.MetaData(), autoload_with=connection)
    versions = list(connection.execute(sa.select(previous.c.version_num)).scalars())
    known = {revision.revision for revision in ScriptDirectory.from_config(config).walk_revisions()}
    if len(versions) == 1 and versions[0] in known:
        command.stamp(config, versions[0])
