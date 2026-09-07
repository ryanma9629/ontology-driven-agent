"""Direct tests for the CLI service-runtime seam."""

from __future__ import annotations

import argparse

from oda.transport.cli.runtime import CliRuntime


def test_runtime_renders_mcp_config_from_resolved_service_inputs(monkeypatch) -> None:
    monkeypatch.delenv("ODA_CONFIG", raising=False)
    runtime = CliRuntime(
        argparse.Namespace(
            config=None,
            tbox="examples/chinook/tbox.yaml",
            abox="postgresql://example/abox",
            dsn=None,
            allow_write_actions=False,
            embedding_model=None,
            embedding_base_url=None,
            embedding_api_key=None,
        )
    )

    assert runtime.mcp_client_config()["mcpServers"]["oda"]["args"][-4:] == [
        "--tbox",
        "examples/chinook/tbox.yaml",
        "--abox",
        "postgresql://example/abox",
    ]
