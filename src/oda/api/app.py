"""REST transport: the five tools over HTTP (SPEC §7, §8, §12).

Every ``/tools/*`` request is authenticated by ``Authorization: Bearer
<api_key>`` (or ``X-API-Key``) and routed to that tenant's service. All
tool responses return the SPEC §8 envelope with HTTP 200; the envelope
carries the success/failure state.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..errors import OdaError
from ..service import OdaService
from ..tenants import TenantRegistry
from .envelope import err, guard, ok


class RecallRequest(BaseModel):
    query: str
    top_k: Optional[int] = None  # server default from config
    domain: Optional[str] = None
    threshold: Optional[float] = None
    token_budget: Optional[int] = None


class ExpandRequest(BaseModel):
    concept: str


class QueryRequest(BaseModel):
    query: dict
    cursor: Optional[str] = None
    digest: bool = True
    include_refs: bool = False


class InvokeActionRequest(BaseModel):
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


class RelateRequest(BaseModel):
    concept_a: str
    concept_b: str


class PropertyValuesRequest(BaseModel):
    concept: str
    property: Optional[str] = None
    limit: Optional[int] = None  # server default from config


class SampleRequest(BaseModel):
    concept: str
    limit: Optional[int] = None  # server default from config


class PropertyLookupRequest(BaseModel):
    property: str


class ListConceptsRequest(BaseModel):
    domain: Optional[str] = None


class ColumnStatsRequest(BaseModel):
    concept: str
    property: Optional[str] = None


class PlanQueryRequest(BaseModel):
    intent: str
    hints: dict = Field(default_factory=dict)


class VerifyRequest(BaseModel):
    query: dict
    claims: list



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

        from ..tracing import get_tracer

        start = time.perf_counter()
        with get_tracer().start_as_current_span("http_request") as span:
            response = await call_next(request)
            span.set_attribute("method", request.method)
            span.set_attribute("path", request.url.path)
            span.set_attribute("status", response.status_code)
        logging.getLogger("oda.http").info(
            json.dumps(
                {
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "latency_ms": round((time.perf_counter() - start) * 1000, 2),
                }
            )
        )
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

    @app.exception_handler(RequestValidationError)
    async def _request_validation(request: Any, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=200, content=err("validation_error", str(exc)))

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/metrics")
    def metrics() -> JSONResponse:
        from fastapi import Response

        from ..metrics import get_metrics

        return Response(
            content=get_metrics().render(),
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/tools/ontology_domains")
    @guard
    def ontology_domains(request: Request) -> dict:
        return service_for(request).domains()

    @app.post("/tools/recall_ontology")
    @guard
    def recall_ontology(request: Request, req: RecallRequest) -> dict:
        return service_for(request).recall(
            req.query,
            top_k=req.top_k,
            domain=req.domain,
            threshold=req.threshold,
            token_budget=req.token_budget,
        )

    @app.post("/tools/expand")
    @guard
    def expand(request: Request, req: ExpandRequest) -> dict:
        return service_for(request).expand(req.concept)

    @app.post("/tools/query_ontology")
    @guard
    def query_ontology(request: Request, req: QueryRequest) -> dict:
        return service_for(request).query(
            req.query, cursor=req.cursor, digest=req.digest, include_refs=req.include_refs
        )

    @app.post("/tools/invoke_action")
    @guard
    def invoke_action(request: Request, req: InvokeActionRequest) -> dict:
        return service_for(request).invoke_action(
            req.concept,
            req.action,
            req.key,
            req.args,
            req.idempotency_key,
            req.approval_id,
            dry_run=req.dry_run,
        )

    @app.post("/feedback/recall")
    @guard
    def recall_feedback(request: Request, req: FeedbackRequest) -> dict:
        return service_for(request).recall_feedback(req.query, req.concept, req.liked)

    @app.post("/tools/relate")
    @guard
    def relate(request: Request, req: RelateRequest) -> dict:
        return service_for(request).relate(req.concept_a, req.concept_b)

    @app.post("/tools/property_values")
    @guard
    def property_values(request: Request, req: PropertyValuesRequest) -> dict:
        return service_for(request).property_values(req.concept, req.property, req.limit)

    @app.post("/tools/sample")
    @guard
    def sample(request: Request, req: SampleRequest) -> dict:
        return service_for(request).sample(req.concept, req.limit)

    @app.post("/tools/plan_query")
    @guard
    def plan_query(request: Request, req: PlanQueryRequest) -> dict:
        return service_for(request).plan_query(req.intent, req.hints)

    @app.post("/tools/verify")
    @guard
    def verify(request: Request, req: VerifyRequest) -> dict:
        return service_for(request).verify(req.query, req.claims)

    @app.post("/tools/property_lookup")
    @guard
    def property_lookup(request: Request, req: PropertyLookupRequest) -> dict:
        return service_for(request).property_lookup(req.property)

    @app.post("/tools/list_concepts")
    @guard
    def list_concepts(request: Request, req: ListConceptsRequest) -> dict:
        return service_for(request).list_concepts(req.domain)

    @app.post("/tools/column_stats")
    @guard
    def column_stats(request: Request, req: ColumnStatsRequest) -> dict:
        return service_for(request).column_stats(req.concept, req.property)

    return app
