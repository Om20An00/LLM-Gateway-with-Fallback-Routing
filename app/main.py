"""Application factory: wires middleware, routers, OpenAPI documentation and lifecycle."""
from __future__ import annotations

import logging
import re
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from starlette.datastructures import MutableHeaders

from app import __version__
from app.config import Settings, get_settings
from app.container import build_container
from app.errors import install_exception_handlers
from app.logging_config import request_id_var, setup_logging
from app.metrics import HTTP_LATENCY, HTTP_REQUESTS
from app.routes import admin, chat, ops
from app.telemetry import setup_tracing

log = logging.getLogger("gateway")
_RID_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

DESCRIPTION = """
**A production-style LLM gateway**: one OpenAI-compatible endpoint in front of many model providers, with
fallback routing, distributed rate limiting, caching, cost tracking and full observability.

## Quick start
```bash
curl http://localhost:8000/v1/chat/completions \\
  -H "Authorization: Bearer sk-gw-demo-key" -H "Content-Type: application/json" \\
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello!"}],"temperature":0}'
```
Click **Authorize** (top right) and paste `sk-gw-demo-key` to use *Try it out* on every endpoint below.
Admin endpoints need the admin key (`sk-gw-admin-change-me` locally).

Works with the OpenAI SDKs unchanged — set `base_url="http://localhost:8000/v1"` and use a gateway key.

## How a request flows
`auth → route → RPM limit → cache → budget → TPM reservation → provider call (retry ▸ circuit breaker) → fallback → normalise → usage & cost`

| Concern | Behaviour |
|---|---|
| **Routing** | Aliases (`auto`, `gateway-fast`, `gateway-smart`, `gateway-cheap`, `gateway-latency`, custom) resolve to an ordered provider chain by *priority*, *cost*, *latency* or *prompt complexity*. `provider/model` pins a target (no fallback). |
| **Reliability** | Per-provider exponential backoff + jitter, then a CLOSED → OPEN → HALF-OPEN circuit breaker, then fallback to the next provider. Client errors (400/422) are never retried. |
| **Streaming** | SSE. Pre-first-token failures fall back transparently; after the first token the gateway never switches provider (no spliced answers). |
| **Rate limits** | Token bucket per API key for requests/min and tokens/min, atomic in Redis (Lua). Configurable burst. |
| **Caching** | Exact-match, TTL, per-key scoped, deterministic requests only (`temperature ≤ 0` by default). |
| **Cost** | Provider-reported (or estimated) tokens × price table; monthly budget per key enforced with HTTP 402. |
| **Observability** | Prometheus `/metrics`, OpenTelemetry traces, JSON logs with `X-Request-ID`. |

## Response headers
`X-Request-ID` · `X-Cache` · `X-Gateway-Provider` · `X-Gateway-Model` · `X-Gateway-Policy` · `X-Gateway-Fallback` ·
`X-Gateway-Attempts` · `X-Gateway-Overhead-Ms` · `X-Gateway-Cost-USD` · `X-RateLimit-{Limit,Remaining}-{Requests,Tokens}` · `Retry-After` (429/503)

## Errors
All errors use the OpenAI envelope `{"error": {"message", "type", "code", "param", "request_id", "details"}}`.

| HTTP | `code` | Meaning |
|---|---|---|
| 401 | `missing_api_key` / `invalid_api_key` | Authentication failed |
| 402 | `budget_exceeded` | Monthly budget used up |
| 403 | `model_not_allowed` / `admin_required` | Authorisation failed |
| 404 | `model_not_found` | Unknown alias / model |
| 413 | `request_too_large` | Prompt exceeds the key's token-bucket capacity |
| 422 | `validation_error` | Malformed request |
| 429 | `rate_limit_exceeded` | RPM/TPM exceeded — see `Retry-After` |
| 502 | `all_providers_failed` | Whole fallback chain failed |
| 503 | `providers_unavailable` | All circuits open — see `Retry-After` |
"""

TAGS = [
    {"name": "Inference", "description": "OpenAI-compatible data plane: chat completions (JSON & SSE), model catalogue, self-service usage."},
    {"name": "Admin · API keys", "description": "Create, list and revoke gateway keys with per-key RPM/TPM, burst, budget and model allow-list."},
    {"name": "Admin · Usage", "description": "Token, cost, cache and fallback analytics from `usage_logs`."},
    {"name": "Admin · Providers", "description": "Provider health, circuit-breaker control and chaos (fault) injection for resilience demos."},
    {"name": "Admin · Routing", "description": "CRUD for routing policies (priority / cheapest / latency / auto). Policies are live model aliases."},
    {"name": "Admin · Cache", "description": "Explicit cache invalidation."},
    {"name": "Operations", "description": "Liveness, readiness and Prometheus scrape endpoints."},
]


class RequestContextMiddleware:
    """Pure-ASGI middleware (BaseHTTPMiddleware would buffer/complicate SSE): request id, access log, HTTP metrics."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        incoming = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        rid = incoming if _RID_OK.match(incoming) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = rid
        token = request_id_var.set(rid)
        start, status = time.perf_counter(), {"code": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = rid
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - start
            route = scope.get("route")
            path = getattr(route, "path", None) or "unmatched"
            HTTP_REQUESTS.labels(scope["method"], path, str(status["code"])).inc()
            HTTP_LATENCY.labels(scope["method"], path).observe(elapsed)
            if path not in ("/health", "/ready", "/metrics"):
                log.info("request", extra={"fields": {"method": scope["method"], "path": scope["path"],
                                                      "status": status["code"], "ms": round(elapsed * 1000, 2)}})
            request_id_var.reset(token)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = await build_container(settings)
        yield
        await app.state.container.close()

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        summary="OpenAI-compatible LLM gateway with fallback routing, rate limiting, caching and observability.",
        description=DESCRIPTION,
        openapi_tags=TAGS,
        contact={"name": "LLM Gateway", "url": "https://github.com/your-username/llm-gateway"},
        license_info={"name": "MIT", "url": "https://opensource.org/licenses/MIT"},
        lifespan=lifespan,
        swagger_ui_parameters={
            "persistAuthorization": True, "displayRequestDuration": True, "filter": True,
            "tryItOutEnabled": True, "docExpansion": "list", "defaultModelsExpandDepth": 1,
        },
    )
    app.state.settings = settings
    install_exception_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(chat.router)
    app.include_router(admin.router)
    app.include_router(ops.router)

    @app.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/docs")

    setup_tracing(settings, app)
    return app


app = create_app()
