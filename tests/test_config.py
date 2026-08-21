"""Tests for the central configuration layer (ontoda.yaml + env overrides)."""

from __future__ import annotations

from ontoda.config import load_config


def test_defaults_without_file_or_env(monkeypatch) -> None:
    monkeypatch.delenv("ONTODA_CONFIG", raising=False)
    monkeypatch.delenv("ONTODA_RECALL_THRESHOLD", raising=False)
    monkeypatch.delenv("ONTODA_TBOX", raising=False)
    monkeypatch.delenv("ONTODA_DSN", raising=False)
    config = load_config(path="/nonexistent.yaml")
    assert config.recall.threshold == 0.4
    assert config.recall.token_budget == 2000
    assert config.query.max_depth == 4
    assert config.query.max_rows == 100
    assert config.agent.max_parallel_tools == 4
    assert config.agent.max_clarifications == 2
    assert config.tui.trace_max_lines == 2000
    assert config.tbox is None


def test_yaml_file_overrides_defaults(tmp_path) -> None:
    path = tmp_path / "ontoda.yaml"
    path.write_text(
        "tbox: examples/chinook.yaml\n"
        "recall:\n"
        "  threshold: 0.55\n"
        "  top_k: 12\n"
        "query:\n"
        "  max_depth: 6\n"
        "agent:\n"
        "  max_parallel_tools: 8\n"
    )
    config = load_config(str(path))
    assert config.tbox == "examples/chinook.yaml"
    assert config.recall.threshold == 0.55
    assert config.recall.top_k == 12
    assert config.recall.token_budget == 2000  # untouched default
    assert config.query.max_depth == 6
    assert config.agent.max_parallel_tools == 8


def test_env_overrides_yaml(monkeypatch, tmp_path) -> None:
    path = tmp_path / "ontoda.yaml"
    path.write_text("recall:\n  threshold: 0.55\n")
    monkeypatch.setenv("ONTODA_RECALL_THRESHOLD", "0.75")
    config = load_config(str(path))
    assert config.recall.threshold == 0.75  # env wins over yaml


def test_env_uses_section_key_names(monkeypatch) -> None:
    monkeypatch.setenv("ONTODA_QUERY_MAX_DEPTH", "8")
    monkeypatch.setenv("ONTODA_SERVICE_SAMPLE_LIMIT", "9")
    monkeypatch.setenv("ONTODA_AGENT_CHAT_TIMEOUT", "60")
    config = load_config(path="/nonexistent.yaml")
    assert config.query.max_depth == 8
    assert config.service.sample_limit == 9
    assert config.agent.chat_timeout == 60.0


def test_legacy_tbox_dsn_env(monkeypatch) -> None:
    monkeypatch.setenv("ONTODA_TBOX", "t.yaml")
    monkeypatch.setenv("ONTODA_DSN", "postgresql://u@h/d")
    config = load_config(path="/nonexistent.yaml")
    assert config.tbox == "t.yaml"
    assert config.abox == "postgresql://u@h/d"  # ONTODA_DSN -> abox (deprecated alias)


def test_abox_env_preferred_over_dsn(monkeypatch) -> None:
    monkeypatch.setenv("ONTODA_ABOX", "postgresql://abox/d")
    monkeypatch.setenv("ONTODA_DSN", "postgresql://dsn/d")
    config = load_config(path="/nonexistent.yaml")
    assert config.abox == "postgresql://abox/d"
    assert config.effective_abox == "postgresql://abox/d"


def test_yaml_dsn_falls_back_to_abox(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("ONTODA_ABOX", raising=False)
    monkeypatch.delenv("ONTODA_DSN", raising=False)
    path = tmp_path / "ontoda.config.yaml"
    path.write_text("dsn: postgresql://legacy/d\n")
    config = load_config(str(path))
    assert config.effective_abox == "postgresql://legacy/d"


def test_engine_defaults_flow_from_config(monkeypatch) -> None:
    """Bare engine calls pick up config defaults — no magic numbers in code."""
    from ontoda.config import DEFAULT_CONFIG
    from ontoda.digest import build_digest
    from ontoda.relate import relate_paths
    from ontoda.tbox.loader import load_tbox

    monkeypatch.setattr(DEFAULT_CONFIG.digest, "max_values", 3)
    items = [{"k": f"v{i % 4}"} for i in range(12)]  # 4 distinct values in 12 rows
    distribution = build_digest(items, truncated=False)["distributions"]["k"]
    assert len(distribution) == 3  # capped by the config default

    monkeypatch.setattr(DEFAULT_CONFIG.relate, "max_paths", 1)
    tbox = load_tbox("examples/chinook.yaml")
    assert len(relate_paths(tbox, "Customer", "Genre")) == 1


def test_recall_defaults_flow_from_config(monkeypatch) -> None:
    from ontoda.config import DEFAULT_CONFIG
    from ontoda.recall.embed import HashEmbedder
    from ontoda.recall.index import RecallIndex

    monkeypatch.setattr(DEFAULT_CONFIG.recall, "hard_cap", 3)
    monkeypatch.setattr(DEFAULT_CONFIG.recall, "hash_dimension", 64)
    index = RecallIndex.__new__(RecallIndex)  # no engine needed for defaults
    index.__init__(engine=None, embedder=HashEmbedder())
    assert index._hard_cap == 3
    assert index._default_top_k == 8
