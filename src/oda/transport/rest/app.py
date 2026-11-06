"""REST transport: ontology service tools over HTTP (SPEC §7, §8, §12).

Every ``/tools/*`` request is authenticated by ``Authorization: Bearer
<api_key>`` (or ``X-API-Key``) and routed to that tenant's service. All
tool responses return the SPEC §8 envelope with HTTP 200; the envelope
carries the success/failure state.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ...application.service import OdaService
from ...abox.actions.contracts import InvokeActionRequest, ActionToolResult
from ...context.recall.index import OntologyKind
from ...errors import OdaError, repair_hint
from ...runtime.tenants import TenantRegistry
from ..results import QueryToolResult
from .envelope import err, guard, ok


class ToolRequest(BaseModel):
    """Strict common envelope for all statically declared public tools."""

    model_config = ConfigDict(extra="forbid")


class RecallRequest(ToolRequest):
    query: str
    top_k: Optional[int] = None  # server default from config
    domain: Optional[str] = None
    threshold: Optional[float] = None
    token_budget: Optional[int] = None
    kinds: list[OntologyKind] | None = None


class ExpandRequest(ToolRequest):
    concept: str
    kind: OntologyKind | None = None


class EvidenceFilter(ToolRequest):
    property: str
    operator: Literal["=", "!=", "<>", "<", "<=", ">", ">="]
    parameter: str


class EvidencePlan(ToolRequest):
    root_grain: str
    final_projection_aliases: list[str] = Field(min_length=1)
    filters: list[EvidenceFilter] = Field(default_factory=list)
    result_shape: Literal["scalar", "bounded_rows"]


class ModeledSqlRecipeRequest(ToolRequest):
    recipe: Literal[
        "row_lookup", "grouped_aggregate", "ranked_aggregate", "multi_model_aggregate",
        "segmented_aggregate", "exists", "not_exists",
    ]
    root_model: str
    link_path: list[str] | None = None
    evidence_plan: EvidencePlan | None = None


class QueryRequest(ToolRequest):
    sql: str | None = Field(default=None, min_length=1)
    parameters: dict[str, Any] | None = None
    digest: bool = True
    include_refs: bool = False
    mode: Literal["execute", "validate"] = Field(
        default="execute", description="Use validate for static compilation only, with no database I/O."
    )
    expected_schema_ver: str | None = Field(
        default=None, description="Optional T-Box version precondition; not a database snapshot."
    )
    preflight_id: str | None = None


class FeedbackRequest(BaseModel):
    query: str
    concept: str
    liked: bool


class RelateRequest(ToolRequest):
    concept_a: str
    concept_b: str
    kind_a: OntologyKind | None = None
    kind_b: OntologyKind | None = None


class PropertyLookupRequest(ToolRequest):
    property: str


class ListConceptsRequest(ToolRequest):
    domain: Optional[str] = None
    kind: OntologyKind | None = None
    include_domains: bool = False


class InspectAboxRequest(ToolRequest):
    mode: Literal["sample", "stats", "values"]
    concept: str
    property: Optional[str] = None
    limit: Optional[int] = None


def _api_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key", "")


def create_app(registry: TenantRegistry) -> FastAPI:
    app = FastAPI(title="Oda", version="0.1.0")
    from .action_admin import action_admin_router
    app.include_router(action_admin_router(registry, _api_key))

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        import json
        import logging
        import time
        import uuid

        from ...runtime.metrics import get_metrics
        from ...runtime.tracing import get_tracer

        start = time.perf_counter()
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        response = None
        status = 500
        with get_tracer().start_as_current_span("http_request") as span:
            try:
                response = await call_next(request)
                status = response.status_code
            finally:
                route = getattr(request.scope.get("route"), "path", request.url.path)
                latency = time.perf_counter() - start
                span.set_attribute("method", request.method)
                span.set_attribute("path", route)
                span.set_attribute("status", status)
                span.set_attribute("oda.request_id", request_id)
                get_metrics().inc(
                    "oda_http_requests_total",
                    method=request.method,
                    route=route,
                    status=str(status),
                )
                get_metrics().observe(
                    "oda_http_request_latency_seconds",
                    latency,
                    method=request.method,
                    route=route,
                )
                logging.getLogger("oda.http").info(
                    json.dumps(
                        {
                            "method": request.method,
                            "path": route,
                            "status": status,
                            "latency_ms": round(latency * 1000, 2),
                            "request_id": request_id,
                        }
                    )
                )
        if response is not None:
            response.headers["X-Request-ID"] = request_id
        return response

    def service_for(request: Request) -> OdaService:
        service = registry.resolve(_api_key(request))
        if service is None:
            raise OdaError(
                "permission_denied",
                "invalid or missing API key",
                hint="send `Authorization: Bearer <api_key>`",
            )
        return service

    def invoke_tool(request: Request, tool: str, callback):
        service = service_for(request)
        with service.admit_tool(tool):
            return callback(service)

    @app.exception_handler(RequestValidationError)
    async def _request_validation(request: Any, exc: RequestValidationError) -> JSONResponse:
        tool = str(request.url.path).rsplit("/", 1)[-1]
        message = str(exc)
        return JSONResponse(
            status_code=200,
            content=err(
                "validation_error",
                message,
                repair_hint(tool, "validation_error", message),
            ),
        )

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/ready")
    def ready() -> JSONResponse:
        result = registry.readiness()
        return JSONResponse(status_code=200 if result["ok"] else 503, content=result)

    @app.get("/metrics")
    def metrics() -> JSONResponse:
        from fastapi import Response

        from ...runtime.metrics import get_metrics

        return Response(
            content=get_metrics().render(),
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/tools/find_ontology_entities")
    @guard
    def find_ontology_entities(request: Request, req: RecallRequest) -> dict:
        return invoke_tool(
            request,
            "find_ontology_entities",
            lambda service: service.recall(
                req.query, top_k=req.top_k, domain=req.domain,
                threshold=req.threshold, token_budget=req.token_budget, kinds=req.kinds,
            ),
        )

    @app.post("/tools/get_ontology_entity")
    @guard
    def get_ontology_entity(request: Request, req: ExpandRequest) -> dict:
        return invoke_tool(request, "get_ontology_entity", lambda service: service.expand(req.concept, req.kind))

    @app.post("/tools/get_modeled_sql_recipe")
    @guard
    def get_modeled_sql_recipe(request: Request, req: ModeledSqlRecipeRequest) -> dict:
        return invoke_tool(
            request,
            "get_modeled_sql_recipe",
            lambda service: service.modeled_sql_recipe(
                req.recipe, req.root_model, req.link_path,
                req.evidence_plan.model_dump() if req.evidence_plan else None,
            ),
        )

    @app.post("/tools/query_abox", response_model=QueryToolResult)
    @guard
    def query_abox(request: Request, req: QueryRequest) -> dict:
        resolved = registry.resolve_identity(_api_key(request))
        actor = resolved[1] if resolved is not None else None
        return invoke_tool(
            request,
            "query_abox",
            lambda service: service.query(
                req.sql,
                req.parameters,
                digest=req.digest,
                include_refs=req.include_refs,
                mode=req.mode,
                expected_schema_ver=req.expected_schema_ver,
                preflight_id=req.preflight_id,
                _actor=actor,
            ),
        )

    @app.post("/tools/invoke_action", response_model=ActionToolResult, response_model_exclude_none=True)
    @guard
    def invoke_action(request: Request, req: InvokeActionRequest) -> dict:
        resolved = registry.resolve_identity(_api_key(request))
        if resolved is None:
            auth_header = request.headers.get("authorization", "")
            if registry.employee_auth is None or not auth_header.lower().startswith("bearer "):
                raise OdaError("permission_denied", "Invalid or missing Action credential")
            employee = registry.employee_auth.verify(auth_header[7:].strip())
            service = registry.resolve_tenant(employee.tenant_id)
            if service is None:
                raise OdaError("permission_denied", "Action tenant is unavailable")
            actor = registry.employee_auth.authorize_action(employee, service, req)
        else:
            service, actor = resolved
        with service.admit_tool("invoke_action", mode=req.mode):
            return service.invoke_public_action(_actor=actor, **req.model_dump(exclude_unset=True))

    @app.post("/feedback/recall")
    @guard
    def recall_feedback(request: Request, req: FeedbackRequest) -> dict:
        return service_for(request).recall_feedback(req.query, req.concept, req.liked)

    @app.post("/tools/find_entity_paths")
    @guard
    def find_entity_paths(request: Request, req: RelateRequest) -> dict:
        return invoke_tool(
            request, "find_entity_paths", lambda service: service.relate(
                req.concept_a, req.concept_b, req.kind_a, req.kind_b
            )
        )

    @app.post("/tools/inspect_abox")
    @guard
    def inspect_abox(request: Request, req: InspectAboxRequest) -> dict:
        def run(service):
            if req.mode == "sample":
                return service.sample(req.concept, req.limit)
            if req.mode == "stats":
                return service.profile_property_stats(req.concept, req.property)
            return service.profile_property_values(req.concept, req.property, req.limit)

        return invoke_tool(request, "inspect_abox", run)

    @app.post("/tools/find_properties")
    @guard
    def find_properties(request: Request, req: PropertyLookupRequest) -> dict:
        return invoke_tool(request, "find_properties", lambda service: service.find_properties(req.property))

    @app.post("/tools/list_ontology_entities")
    @guard
    def list_ontology_entities(request: Request, req: ListConceptsRequest) -> dict:
        def run(service):
            result = service.list_ontology_entities(req.domain, req.kind)
            if req.include_domains:
                result = {**result, **service.domains()}
            return result

        return invoke_tool(request, "list_ontology_entities", run)

    return app
