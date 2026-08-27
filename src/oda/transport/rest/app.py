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
from ...context.recall.index import OntologyKind
from ...errors import OdaError, repair_hint
from ...abox.query.dsl import Query
from ...runtime.tenants import TenantRegistry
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


class QueryRequest(ToolRequest):
    query: Query
    cursor: Optional[str] = None
    digest: bool = True
    include_refs: bool = False


class InvokeActionRequest(ToolRequest):
    concept: str
    action: str
    key: Any
    args: dict = Field(default_factory=dict)
    idempotency_key: Optional[str] = None
    dry_run: bool = False
    approval_id: Optional[int] = None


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


class PlanQueryRequest(ToolRequest):
    intent: str
    hints: dict = Field(default_factory=dict)


class EvaluateRuleRequest(ToolRequest):
    rule: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    subjects: list[dict[str, Any]] | None = None
    limit: int | None = None
    cursor: str | None = None
    include_evidence: bool = True
    explain: bool = False


def _api_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key", "")


def create_app(registry: TenantRegistry) -> FastAPI:
    app = FastAPI(title="Oda", version="0.1.0")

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

    @app.post("/tools/query_abox")
    @guard
    def query_abox(request: Request, req: QueryRequest) -> dict:
        return invoke_tool(
            request,
            "query_abox",
            lambda service: service.query(
                req.query.model_dump(by_alias=True, exclude_none=True),
                cursor=req.cursor,
                digest=req.digest,
                include_refs=req.include_refs,
            ),
        )

    @app.post("/tools/invoke_action")
    @guard
    def invoke_action(request: Request, req: InvokeActionRequest) -> dict:
        return invoke_tool(
            request,
            "invoke_action",
            lambda service: service.invoke_action(
                req.concept, req.action, req.key, req.args, req.idempotency_key,
                req.approval_id, dry_run=req.dry_run,
            ),
        )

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

    @app.post("/tools/plan_abox_query")
    @guard
    def plan_abox_query(request: Request, req: PlanQueryRequest) -> dict:
        return invoke_tool(request, "plan_abox_query", lambda service: service.plan_abox_query(req.intent, req.hints))

    @app.post("/tools/evaluate_rule")
    @guard
    def evaluate_rule(request: Request, req: EvaluateRuleRequest) -> dict:
        return invoke_tool(
            request,
            "evaluate_rule",
            lambda service: service.evaluate_rule(
                rule=req.rule,
                inputs=req.inputs,
                subjects=req.subjects,
                limit=req.limit,
                cursor=req.cursor,
                include_evidence=req.include_evidence,
                explain=req.explain,
            ),
        )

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
