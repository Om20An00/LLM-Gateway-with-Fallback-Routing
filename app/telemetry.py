"""OpenTelemetry tracing. Spans always exist; they are only exported if an exporter is configured."""
from __future__ import annotations

import logging

from opentelemetry import trace

from app import __version__
from app.config import Settings

log = logging.getLogger("gateway.telemetry")
tracer = trace.get_tracer("llm-gateway")
_configured = False


def setup_tracing(settings: Settings, app) -> None:
    global _configured
    if not settings.otel_enabled or _configured:
        return
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": "llm-gateway",
                "service.version": __version__,
                "deployment.environment": settings.environment,
            }
        )
    )
    if settings.otel_exporter_otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/traces"
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        log.info("OpenTelemetry exporting traces to %s", endpoint)
    if settings.otel_console_exporter:
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)

    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready,metrics,docs,openapi.json,redoc")
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception:  # pragma: no cover - optional instrumentation
        log.debug("httpx instrumentation unavailable")
    _configured = True
