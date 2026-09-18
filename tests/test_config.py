"""Tests for the central configuration layer (oda.yaml + env overrides)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from oda.runtime.config import load_config


def test_defaults_without_file_or_env(monkeypatch) -> None:
    monkeypatch.delenv("ODA_CONFIG", raising=False)
    monkeypatch.delenv("ODA_RECALL_THRESHOLD", raising=False)
    monkeypatch.delenv("ODA_TBOX", raising=False)
    monkeypatch.delenv("ODA_DSN", raising=False)
    config = load_config(path="/nonexistent.yaml")
    assert config.recall.threshold == 0.4
    assert config.recall.token_budget == 2000
    assert config.query.max_rows == 100
    assert config.query.max_offset == 10000
    assert not hasattr(config.query, "max_depth")
    assert not hasattr(config.query, "max_traverse_links")
    assert config.engine.pool_size == 5
    assert config.rate_limit.requests_per_minute == 120
    assert config.agent.max_parallel_tools == 4
    assert config.agent.max_clarifications == 2
    assert not hasattr(config, "tui")
    assert config.tbox is None


def test_yaml_file_overrides_defaults(tmp_path) -> None:
    path = tmp_path / "oda.yaml"
    path.write_text(
        "tbox: examples/chinook/tbox.yaml\n"
        "recall:\n"
        "  threshold: 0.55\n"
        "  top_k: 12\n"
        "query:\n"
        "  max_rows: 60\n"
        "  max_response_bytes: 2048\n"
        "rate_limit:\n"
        "  max_concurrent_queries: 2\n"
        "agent:\n"
        "  max_parallel_tools: 8\n"
    )
    config = load_config(str(path))
    assert config.tbox == "examples/chinook/tbox.yaml"
    assert config.recall.threshold == 0.55
    assert config.recall.top_k == 12
    assert config.recall.token_budget == 2000  # untouched default
    assert config.query.max_rows == 60
    assert config.query.max_response_bytes == 2048
    assert config.rate_limit.max_concurrent_queries == 2
    assert config.agent.max_parallel_tools == 8


def test_action_validity_periods_are_deployment_configured(tmp_path) -> None:
    path = tmp_path / "oda.yaml"
    path.write_text(
        "actions:\n"
        "  validity_periods:\n"
        "    Track.set_unit_price: {approval_seconds: 120, execution_seconds: 30}\n"
    )
    config = load_config(str(path))
    assert config.actions.validity_periods == {
        "Track.set_unit_price": {"approval_seconds": 120, "execution_seconds": 30},
    }


def test_retired_query_dsl_budgets_are_rejected(tmp_path) -> None:
    path = tmp_path / "oda.yaml"
    path.write_text("query:\n  max_traverse_links: 1\n")

    with pytest.raises(ValidationError, match="max_traverse_links"):
        load_config(str(path))


def test_example_configuration_file_is_loadable(monkeypatch) -> None:
    """The user-copyable config example must stay valid for OdaConfig."""
    for name in (
        "ODA_EMBEDDING_MODEL",
        "ODA_EMBEDDING_BASE_URL",
        "ODA_EMBEDDING_API_KEY",
        "ODA_CHAT_MODEL",
        "ODA_CHAT_BASE_URL",
        "ODA_CHAT_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    config = load_config(str(Path("oda.config.yaml.example")))
    assert config.engine.pool_size == 5
    assert config.query.max_response_bytes == 1048576
    assert config.rate_limit.enabled is True
    assert config.embedding.model is None
    assert config.chat.model is None
    assert config.chat.api_key is None


def test_env_example_requires_independent_chat_api_key() -> None:
    env_example = Path(".env.example").read_text(encoding="utf-8")
    configuration = Path("docs/CONFIGURATION.md").read_text(encoding="utf-8")

    assert "ODA_CHAT_API_KEY=" in env_example
    assert "ODA_CHAT_API_KEY (defaults to ODA_EMBEDDING_API_KEY)" not in env_example
    assert "falls back to `ODA_EMBEDDING_API_KEY`" not in configuration


def test_env_overrides_yaml(monkeypatch, tmp_path) -> None:
    path = tmp_path / "oda.yaml"
    path.write_text("recall:\n  threshold: 0.55\n")
    monkeypatch.setenv("ODA_RECALL_THRESHOLD", "0.75")
    config = load_config(str(path))
    assert config.recall.threshold == 0.75  # env wins over yaml


def test_env_uses_active_section_key_names(monkeypatch) -> None:
    monkeypatch.setenv("ODA_QUERY_MAX_ROWS", "80")
    monkeypatch.setenv("ODA_SERVICE_SAMPLE_LIMIT", "9")
    monkeypatch.setenv("ODA_AGENT_CHAT_TIMEOUT", "60")
    monkeypatch.setenv("ODA_ENGINE_POOL_SIZE", "7")
    monkeypatch.setenv("ODA_QUERY_MAX_OFFSET", "123")
    monkeypatch.setenv("ODA_RATE_LIMIT_ENABLED", "false")
    config = load_config(path="/nonexistent.yaml")
    assert config.query.max_rows == 80
    assert config.service.sample_limit == 9
    assert config.agent.chat_timeout == 60.0
    assert config.engine.pool_size == 7
    assert config.query.max_offset == 123
    assert config.rate_limit.enabled is False


def test_legacy_tbox_dsn_env(monkeypatch) -> None:
    monkeypatch.delenv("ODA_ABOX", raising=False)
    monkeypatch.setenv("ODA_TBOX", "t.yaml")
    monkeypatch.setenv("ODA_DSN", "postgresql://u@h/d")
    config = load_config(path="/nonexistent.yaml")
    assert config.tbox == "t.yaml"
    assert config.abox == "postgresql://u@h/d"  # ODA_DSN -> abox (deprecated alias)


def test_abox_env_preferred_over_dsn(monkeypatch) -> None:
    monkeypatch.setenv("ODA_ABOX", "postgresql://abox/d")
    monkeypatch.setenv("ODA_DSN", "postgresql://dsn/d")
    config = load_config(path="/nonexistent.yaml")
    assert config.abox == "postgresql://abox/d"
    assert config.effective_abox == "postgresql://abox/d"


def test_yaml_dsn_falls_back_to_abox(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("ODA_ABOX", raising=False)
    monkeypatch.delenv("ODA_DSN", raising=False)
    path = tmp_path / "oda.config.yaml"
    path.write_text("dsn: postgresql://legacy/d\n")
    config = load_config(str(path))
    assert config.effective_abox == "postgresql://legacy/d"


def test_engine_defaults_flow_from_config(monkeypatch) -> None:
    """Bare engine calls pick up config defaults — no magic numbers in code."""
    from oda.runtime.config import DEFAULT_CONFIG
    from oda.context.digest import build_digest
    from oda.context.relate import relate_paths
    from oda.tbox.loader import load_tbox

    monkeypatch.setattr(DEFAULT_CONFIG.digest, "max_values", 3)
    items = [{"k": f"v{i % 4}"} for i in range(12)]  # 4 distinct values in 12 rows
    distribution = build_digest(items, truncated=False)["distributions"]["k"]
    assert len(distribution) == 3  # capped by the config default

    monkeypatch.setattr(DEFAULT_CONFIG.relate, "max_paths", 1)
    tbox = load_tbox("examples/chinook/tbox.yaml")
    from oda.abox.modeled_sql.catalog import compile_semantic_catalog

    assert len(relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Customer", "Genre")) == 1


def test_recall_defaults_flow_from_config(monkeypatch) -> None:
    from oda.runtime.config import DEFAULT_CONFIG
    from oda.context.recall.embed import HashEmbedder
    from oda.context.recall.index import RecallIndex

    monkeypatch.setattr(DEFAULT_CONFIG.recall, "hard_cap", 3)
    index = RecallIndex.__new__(RecallIndex)  # no engine needed for defaults
    index.__init__(engine=None, embedder=HashEmbedder())
    assert index._hard_cap == 3
    assert index._default_top_k == 8
