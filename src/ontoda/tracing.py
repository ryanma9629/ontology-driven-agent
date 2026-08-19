"""OpenTelemetry tracing (SPEC §13): trace the agent's tool steps.

Spans are created through the OpenTelemetry API; when no provider has
been initialized the API is a no-op, so the code is safe to run without
tracing configured. ``init_tracing`` (env-driven) installs either an OTLP
exporter or a console exporter.
"""

from __future__ import annotations

import os
from typing import Optional

from opentelemetry import trace

_OTLP_DEFAULT_ENDPOINT = "http://localhost:4318/v1/traces"


def get_tracer() -> trace.Tracer:
    return trace.get_tracer("ontoda")


def init_tracing(
    service_name: Optional[str] = None,
    endpoint: Optional[str] = None,
    use_console: bool = True,
) -> trace.Tracer:
    """Install a tracer provider and return the tracer.

    ``endpoint`` defaults to ``ONTODA_OTEL_ENDPOINT``; when set, spans are
    exported over OTLP/HTTP. Otherwise a console exporter is used (or a
    no-op provider when ``use_console`` is False).
    """
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

    provider = TracerProvider()
    endpoint = endpoint or os.environ.get("ONTODA_OTEL_ENDPOINT")
    if endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    elif use_console:
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    return get_tracer()
