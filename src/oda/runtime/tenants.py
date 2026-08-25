"""Multi-tenancy (SPEC §12): API keys resolve to per-tenant services.

Each tenant owns its T-Box and PostgreSQL connection (per-tenant
``OdaService``, built lazily from ``TenantConfig`` and cached). The
REST transport authenticates every tool call with a Bearer key and routes
it to the tenant's service; MCP servers are launched per tenant (stdio
trusts the local process).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

import yaml

from ..application.service import OdaService


@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    tbox_path: str
    dsn: str
    api_key: str
    allow_write_actions: bool = False
    http_secrets: dict = field(default_factory=dict)


def load_tenants(path: str) -> dict[str, TenantConfig]:
    """Read a tenants YAML file::

        tenants:
          acme:
            tbox: examples/chinook/tbox.yaml
            dsn: postgresql+psycopg://...
            api_key: secret
            allow_write_actions: false
    """
    with open(path, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    tenants: dict[str, TenantConfig] = {}
    for tenant_id, cfg in raw.get("tenants", {}).items():
        tenants[tenant_id] = TenantConfig(
            tenant_id=tenant_id,
            tbox_path=cfg["tbox"],
            dsn=cfg.get("abox") or cfg.get("dsn"),
            api_key=cfg["api_key"],
            allow_write_actions=bool(cfg.get("allow_write_actions", False)),
            http_secrets=dict(cfg.get("http_secrets") or {}),
        )
    return tenants


class TenantRegistry:
    """API key -> per-tenant ``OdaService``, built lazily and cached."""

    def __init__(self) -> None:
        self._services: dict[str, OdaService] = {}
        self._factories: dict[str, Callable[[], OdaService]] = {}

    def register_service(self, api_key: str, service: OdaService) -> None:
        self._services[api_key] = service

    def register_factory(self, api_key: str, factory: Callable[[], OdaService]) -> None:
        self._factories[api_key] = factory

    @classmethod
    def from_tenants_file(cls, path: str) -> "TenantRegistry":
        registry = cls()
        for cfg in load_tenants(path).values():
            registry.register_factory(
                cfg.api_key,
                lambda c=cfg: OdaService.from_config(
                    c.tbox_path,
                    c.dsn,
                    allow_write_actions=c.allow_write_actions,
                    tenant=c.tenant_id,
                    http_secrets=c.http_secrets,
                ),
            )
        return registry

    @classmethod
    def single(
        cls,
        tbox_path: str,
        dsn: str,
        api_key: str = "dev",
        allow_write_actions: bool = False,
    ) -> "TenantRegistry":
        registry = cls()
        registry.register_factory(
            api_key,
            lambda: OdaService.from_config(
                tbox_path,
                dsn,
                allow_write_actions=allow_write_actions,
                tenant="default",
            ),
        )
        return registry

    def resolve(self, api_key: str) -> Optional[OdaService]:
        """The tenant's service for an API key, or None when unknown."""
        if api_key in self._services:
            return self._services[api_key]
        factory = self._factories.get(api_key)
        if factory is None:
            return None
        service = factory()
        self._services[api_key] = service
        return service

    def readiness(self) -> dict:
        """Aggregate readiness across every configured tenant without secrets."""
        keys = list(dict.fromkeys([*self._services, *self._factories]))
        checks_by_tenant: list[dict] = []
        tenant_ok: list[bool] = []
        rule_counts = {
            "total": 0,
            "semantic_only": 0,
            "declared_executable": 0,
            "backend_available": 0,
            "backend_unavailable": 0,
        }
        rules_degraded = False
        for key in keys:
            try:
                service = self.resolve(key)
                result = service.readiness() if service is not None else {"ok": False, "checks": {}}
            except Exception:
                result = {"ok": False, "checks": {"tbox": "failed", "database": "failed", "pgvector": "failed"}}
            checks_by_tenant.append(result["checks"])
            tenant_ok.append(bool(result.get("ok")))
            rules = result.get("rules") or {}
            for field in rule_counts:
                rule_counts[field] += int(rules.get(field, 0))
            rules_degraded = rules_degraded or rules.get("status") == "degraded"
        aggregate_rules = {
            **rule_counts,
            "status": "degraded" if rules_degraded or rule_counts["backend_unavailable"] else "ok",
        }
        return {
            "ok": bool(tenant_ok) and all(tenant_ok) and aggregate_rules["status"] == "ok",
            "checks": {"tenants": checks_by_tenant},
            "rules": aggregate_rules,
        }
