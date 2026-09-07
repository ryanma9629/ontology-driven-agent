"""Runtime composition for service-oriented CLI commands."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any


class CliRuntime:
    """Resolve one command's service inputs and compose its runtime objects."""

    def __init__(self, args: argparse.Namespace) -> None:
        self._args = args
        self._config: Any | None = None

    @property
    def config(self):
        if self._config is None:
            from ...runtime.config import load_config

            self._config = load_config(getattr(self._args, "config", None))
        return self._config

    def require_abox(self, parser: argparse.ArgumentParser) -> None:
        if not self._abox_input():
            parser.error("--abox is required (or set ODA_ABOX / config abox)")

    def abox(self) -> str:
        dsn = self._abox_input()
        if not dsn:
            raise SystemExit("error: --abox is required (or set ODA_ABOX / config abox)")
        return dsn

    def tbox(self) -> str:
        return (
            getattr(self._args, "tbox", None)
            or self.config.tbox
            or os.environ.get("ODA_TBOX")
            or "oda.yaml"
        )

    def service(self):
        from ...application.service import OdaService
        from ...context.recall.factory import embedder_from_env

        embedder = embedder_from_env(
            model=getattr(self._args, "embedding_model", None),
            base_url=getattr(self._args, "embedding_base_url", None),
            api_key=getattr(self._args, "embedding_api_key", None),
            config=self.config,
        )
        return OdaService.from_config(
            self.tbox(),
            self.abox(),
            allow_write_actions=getattr(self._args, "allow_write_actions", False),
            embedder=embedder,
            statement_timeout_ms=self.config.engine.statement_timeout_ms,
            config=self.config,
        )

    def registry(self, api_key: str):
        from ...runtime.tenants import TenantRegistry

        tenants_path = os.environ.get("ODA_TENANTS")
        if tenants_path:
            return TenantRegistry.from_tenants_file(tenants_path, config=self.config), tenants_path
        return (
            TenantRegistry.single(
                self.tbox(),
                self.abox(),
                api_key=api_key,
                allow_write_actions=getattr(self._args, "allow_write_actions", False),
                config=self.config,
            ),
            None,
        )

    def mcp_client_config(self) -> dict:
        command_args = ["--directory", str(Path.cwd().resolve()), "run", "oda", "mcp"]
        if getattr(self._args, "config", None):
            command_args.extend(["--config", self._args.config])
        command_args.extend(["--tbox", self.tbox(), "--abox", self.abox()])
        if getattr(self._args, "allow_write_actions", False):
            command_args.append("--allow-write-actions")
        if getattr(self._args, "embedding_model", None):
            command_args.extend(["--embedding-model", self._args.embedding_model])
        if getattr(self._args, "embedding_base_url", None):
            command_args.extend(["--embedding-base-url", self._args.embedding_base_url])
        return {"mcpServers": {"oda": {"command": "uv", "args": command_args}}}

    def _abox_input(self) -> str | None:
        return (
            getattr(self._args, "abox", None)
            or getattr(self._args, "dsn", None)
            or self.config.effective_abox
            or os.environ.get("ODA_ABOX")
            or os.environ.get("ODA_DSN")
        )
