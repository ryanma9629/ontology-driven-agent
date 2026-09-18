"""Multi-tenancy (SPEC §12): API keys resolve to per-tenant services.

Each tenant owns its T-Box and PostgreSQL connection (per-tenant
``OdaService``, built lazily from ``TenantConfig`` and cached). The
REST transport authenticates every tool call with a Bearer key and routes
it to the tenant's service; MCP servers are launched per tenant (stdio
trusts the local process).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Callable, Optional
from threading import RLock

import yaml

from ..application.service import OdaService
from ..abox.actions.contracts import ActionActor
from ..abox.actions.policy import ActionPolicy, action_validity_periods
from .action_auth import EnterpriseActionAuth

_ACTION_MODES = frozenset({"preview", "execute", "status"})


@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    tbox_path: str
    dsn: str
    api_key: str
    allow_write_actions: bool = False
    http_secrets: dict = field(default_factory=dict)
    action_principal_id: str | None = None
    action_grants: dict[str, tuple[str, ...]] = field(default_factory=dict)
    preauthorized_actions: tuple[str, ...] = ()
    action_reconcilers: tuple[str, ...] = ()
    action_review_api_key: str | None = None
    action_review_principal_id: str | None = None
    require_employee_for_writes: bool = True
    action_client_grants: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    action_review_separation_of_duties: tuple[str, ...] = ()
    action_validity_periods: dict[str, dict[str, int]] = field(default_factory=dict)


def action_actor(config: TenantConfig) -> ActionActor:
    """Return the service identity established by this tenant's API key.

    An API key authenticates a deployment/service principal, not a human who
    happens to use an Agent.  Interactive human identities enter later via
    the administrative review surface.
    """
    return ActionActor(
        tenant_id=config.tenant_id,
        principal_id=config.action_principal_id or f"service:{config.tenant_id}",
    )


def action_policy(config: TenantConfig) -> ActionPolicy:
    """Build the policy for this API-key-authenticated service principal."""
    actor = action_actor(config)
    return ActionPolicy(
        {actor.principal_id: config.action_grants},
        preauthorized={actor.principal_id: config.preauthorized_actions},
        reconcilers=config.action_reconcilers,
        reviewers={config.action_review_principal_id or f"reviewer:{config.tenant_id}"}
        if config.action_review_api_key else set(),
        client_grants=config.action_client_grants,
        employee_preauthorized=config.preauthorized_actions if config.require_employee_for_writes else (),
        review_separation_of_duties=config.action_review_separation_of_duties,
        validity_periods=config.action_validity_periods,
    )


def _action_grants(raw: object) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("action_grants must map Action IDs to mode lists")
    grants: dict[str, tuple[str, ...]] = {}
    for action_id, modes in raw.items():
        if not isinstance(action_id, str) or not action_id:
            raise ValueError("action_grants keys must be non-empty Action IDs")
        if not isinstance(modes, list) or not all(isinstance(mode, str) for mode in modes):
            raise ValueError(f"action_grants.{action_id} must be a list of modes")
        unknown = sorted(set(modes) - _ACTION_MODES)
        if unknown:
            raise ValueError(f"action_grants.{action_id} has unsupported modes: {unknown!r}")
        grants[action_id] = tuple(modes)
    return grants


def _action_ids(raw: object, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(action_id, str) and action_id for action_id in raw):
        raise ValueError(f"{field_name} must be a list of non-empty Action IDs")
    return tuple(raw)


def _client_grants(raw: object) -> dict[str, dict[str, tuple[str, ...]]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("action_client_grants must map client IDs to Action grants")
    if any(not isinstance(client, str) or not client.strip() for client in raw):
        raise ValueError("action_client_grants requires non-empty client IDs")
    return {client: _action_grants(grants) for client, grants in raw.items()}


def _action_reconcilers(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(principal, str) and principal for principal in raw):
        raise ValueError("action_reconcilers must be a list of non-empty principal IDs")
    return tuple(raw)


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
        if cfg.get("require_employee_for_writes") is False:
            raise ValueError("Tenant configuration cannot disable employee protection for write Actions")
        tenants[tenant_id] = TenantConfig(
            tenant_id=tenant_id,
            tbox_path=cfg["tbox"],
            dsn=cfg.get("abox") or cfg.get("dsn"),
            api_key=cfg["api_key"],
            allow_write_actions=bool(cfg.get("allow_write_actions", False)),
            http_secrets=dict(cfg.get("http_secrets") or {}),
            action_principal_id=cfg.get("action_principal_id"),
            action_grants=_action_grants(cfg.get("action_grants")),
            preauthorized_actions=_action_ids(cfg.get("preauthorized_actions"), "preauthorized_actions"),
            action_reconcilers=_action_reconcilers(cfg.get("action_reconcilers")),
            action_review_api_key=cfg.get("action_review_api_key"),
            action_review_principal_id=cfg.get("action_review_principal_id"),
            require_employee_for_writes=True,
            action_client_grants=_client_grants(cfg.get("action_client_grants")),
            action_review_separation_of_duties=_action_ids(
                cfg.get("action_review_separation_of_duties"), "action_review_separation_of_duties"
            ),
            action_validity_periods=cfg.get("action_validity_periods", {}),
        )
        config = tenants[tenant_id]
        action_validity_periods(config.action_validity_periods)
        if config.action_review_api_key is not None:
            if not config.action_review_api_key.strip() or config.action_review_api_key == config.api_key:
                raise ValueError("action_review_api_key must be non-empty and distinct from the worker API key")
            reviewer = config.action_review_principal_id or f"reviewer:{tenant_id}"
            if not reviewer.strip() or reviewer == action_actor(config).principal_id:
                raise ValueError("Action reviewer and worker must have distinct non-empty principal IDs")
    return tenants


class TenantRegistry:
    """API key -> per-tenant ``OdaService``, built lazily and cached."""

    def __init__(self, *, employee_auth: EnterpriseActionAuth | None = None) -> None:
        self._services: dict[str, OdaService] = {}
        self._factories: dict[str, Callable[[], OdaService]] = {}
        self._actors: dict[str, ActionActor] = {}
        self._tenant_keys: dict[str, str] = {}
        self.employee_auth = employee_auth
        self._lock = RLock()

    def _register_identity(self, api_key: str, actor: ActionActor | None) -> None:
        if not api_key or api_key in self._services or api_key in self._factories:
            raise ValueError("API keys must be non-empty and unique")
        if actor is not None:
            self._require_service_principal(actor)
            self._actors[api_key] = actor

    @staticmethod
    def _require_service_principal(actor: ActionActor) -> None:
        if (actor.calling_principal_id is not None or actor.authorized_action is not None
                or actor.authorized_mode is not None or actor.authorized_review_action is not None):
            raise ValueError("Service API keys cannot establish employee identity or authorization")

    def register_service(self, api_key: str, service: OdaService, *, actor: ActionActor | None = None) -> None:
        self._require_service_principal(service.action_identity)
        if actor is not None and actor.tenant_id != service.action_identity.tenant_id:
            raise ValueError("Action identity must belong to the service tenant")
        self._register_identity(api_key, actor)
        self._services[api_key] = service
        if actor is None and isinstance(service, OdaService):
            self._tenant_keys[service.action_identity.tenant_id] = api_key

    def register_factory(self, api_key: str, factory: Callable[[], OdaService], *, actor: ActionActor | None = None,
                         tenant_id: str | None = None) -> None:
        self._register_identity(api_key, actor)
        self._factories[api_key] = factory
        if tenant_id is not None and actor is None:
            self._tenant_keys[tenant_id] = api_key

    def resolve_tenant(self, tenant_id: str) -> OdaService | None:
        key = self._tenant_keys.get(tenant_id)
        return self.resolve(key) if key is not None else None

    @classmethod
    def from_tenants_file(cls, path: str, *, config=None,
                          employee_auth: EnterpriseActionAuth | None = None) -> "TenantRegistry":
        tenants = load_tenants(path)
        if any(cfg.action_client_grants for cfg in tenants.values()) and employee_auth is None:
            names = ("ISSUER", "AUDIENCE", "INTROSPECTION_URL", "PERMISSION_URL",
                     "CLIENT_ID", "CLIENT_SECRET", "PERMISSION_TOKEN")
            settings = {name: os.environ.get(f"ODA_ACTION_AUTH_{name}") for name in names}
            if any(not value for value in settings.values()):
                raise ValueError("Protected Actions require ODA_ACTION_AUTH_* enterprise authentication settings")
            employee_auth = EnterpriseActionAuth(
                issuer=settings["ISSUER"], audience=settings["AUDIENCE"],
                introspection_url=settings["INTROSPECTION_URL"], permission_url=settings["PERMISSION_URL"],
                client_id=settings["CLIENT_ID"], client_secret=settings["CLIENT_SECRET"],
                permission_token=settings["PERMISSION_TOKEN"],
            )
        registry = cls(employee_auth=employee_auth)
        for cfg in tenants.values():
            registry.register_factory(
                cfg.api_key,
                lambda c=cfg: OdaService.from_config(
                    c.tbox_path,
                    c.dsn,
                    allow_write_actions=c.allow_write_actions,
                    tenant=c.tenant_id,
                    http_secrets=c.http_secrets,
                    action_actor=action_actor(c),
                    action_policy=action_policy(c),
                    require_employee_for_writes=c.require_employee_for_writes,
                    config=config,
                ),
                tenant_id=cfg.tenant_id,
            )
            if cfg.action_review_api_key:
                registry.register_factory(
                    cfg.action_review_api_key,
                    lambda key=cfg.api_key: registry.resolve(key),
                    actor=ActionActor(cfg.tenant_id, cfg.action_review_principal_id or f"reviewer:{cfg.tenant_id}"),
                )
        return registry

    @classmethod
    def single(
        cls,
        tbox_path: str,
        dsn: str,
        api_key: str = "dev",
        allow_write_actions: bool = False,
        *, config=None,
    ) -> "TenantRegistry":
        registry = cls()
        registry.register_factory(
            api_key,
            lambda: OdaService.from_config(
                tbox_path,
                dsn,
                allow_write_actions=allow_write_actions,
                tenant="default",
                config=config,
            ),
            tenant_id="default",
        )
        return registry

    def resolve(self, api_key: str) -> Optional[OdaService]:
        """The tenant's service for an API key, or None when unknown."""
        with self._lock:
            if api_key in self._services:
                service = self._services[api_key]
                self._require_service_principal(service.action_identity)
                return service
            factory = self._factories.get(api_key)
            if factory is None:
                return None
            service = factory()
            self._require_service_principal(service.action_identity)
            actor = self._actors.get(api_key)
            if actor is not None and actor.tenant_id != service.action_identity.tenant_id:
                raise ValueError("Action identity must belong to the service tenant")
            self._services[api_key] = service
            return service

    def resolve_identity(self, api_key: str) -> tuple[OdaService, ActionActor] | None:
        """Resolve a trusted credential, never an actor from tool arguments."""
        service = self.resolve(api_key)
        if service is None:
            return None
        return service, self._actors.get(api_key) or service.action_identity

    def readiness(self) -> dict:
        """Aggregate readiness across every configured tenant without secrets."""
        keys = list(dict.fromkeys([*self._services, *self._factories]))
        checks_by_tenant: list[dict] = []
        tenant_ok: list[bool] = []
        for key in keys:
            try:
                service = self.resolve(key)
                result = service.readiness() if service is not None else {"ok": False, "checks": {}}
            except Exception:
                result = {"ok": False, "checks": {"tbox": "failed", "database": "failed", "pgvector": "failed"}}
            checks_by_tenant.append(result["checks"])
            tenant_ok.append(bool(result.get("ok")))
        return {
            "ok": bool(tenant_ok) and all(tenant_ok),
            "checks": {"tenants": checks_by_tenant},
        }
