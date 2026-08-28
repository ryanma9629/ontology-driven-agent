"""Unit tests for the MySQL-to-PostgreSQL ZYB A-Box importer."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _importer_module():
    path = Path("examples/zyb_marketing/import_mysql_abox.py")
    spec = importlib.util.spec_from_file_location("zyb_mysql_import", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_mysql_types_are_mapped_without_losing_date_decimal_or_integer_semantics() -> None:
    importer = _importer_module()

    assert importer.postgres_type("varchar(32)") == "text"
    assert importer.postgres_type("decimal(20,2)") == "numeric(20,2)"
    assert importer.postgres_type("bigint unsigned") == "numeric(20,0)"
    assert importer.postgres_type("int") == "integer"
    assert importer.postgres_type("date") == "date"


def test_staging_schema_name_is_distinct_and_valid_for_a_target_schema() -> None:
    importer = _importer_module()

    assert importer.staging_schema_name("zyb_marketing") == "zyb_marketing_import"
