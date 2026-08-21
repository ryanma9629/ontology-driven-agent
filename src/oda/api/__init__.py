"""Transport layer: REST (FastAPI) and MCP, sharing the SPEC §8 envelope."""

from .envelope import err, guard, ok

__all__ = ["err", "guard", "ok"]
