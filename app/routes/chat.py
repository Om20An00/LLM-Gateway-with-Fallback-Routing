from __future__ import annotations

import time

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.db import UsageLog
from app.deps import get_container
from app.errors import ErrorResponse
from app.schemas import (
    ChatCompletionRequest, ChatCompletionResponse, Choice, ChoiceMessage, GatewayMeta, KeyUsage, ModelCard,
    ModelList, UsageInfo,
)
from app.security import ApiKeyInfo, require_api_key
from app.service import RequestContext
from app.usage import get_month_spend, month_start

router = APIRouter(prefix="/v1")

RESPONSE_HEADERS = {
    "X-Request-ID": {"description": "Correlation id (also in logs and traces). Send your own to propagate it.", "schema": {"type": "string"}},
    "X-Cache": {"description": "`HIT`, `MISS` or `BYPASS`.", "schema": {"type": "string"}},
    "X-Gateway-Provider": {"description": "Provider that served the request.", "schema": {"type": "string"}},
    "X-Gateway-Model": {"description": "Model that served the request.", "schema": {"type": "string"}},
    "X-Gateway-Fallback": {"description": "`true` if a fallback provider was used.", "schema": {"type": "string"}},
    "X-Gateway-Attempts": {"description": "Upstream attempts (retries + fallbacks).", "schema": {"type": "string"}},
    "X-Gateway-Overhead-Ms": {"description": "Time spent inside the gateway, excluding provider time.", "schema": {"type": "string"}},
    "X-Gateway-Cost-USD": {"description": "Estimated request cost.", "schema": {"type": "string"}},
    "X-RateLimit-Remaining-Requests": {"description": "Requests left in the bucket.", "schema": {"type": "string"}},
    "X-RateLimit-Remaining-Tokens": {"description": "Tokens left in the bucket.", "schema": {"type": "string"}},
}
SSE_EXAMPLE = (
    'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","content":""},"finish_reason":null}]}\n\n'
    'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"Hello"},"finish_reason":null}]}\n\n'
    'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":9,"completion_tokens":1,"total_tokens":10},"gateway":{"provider":"mock","cache":"MISS"}}\n\n'
    "data: [DONE]\n\n"
)
ERR = lambda desc, headers=None: {"model": ErrorResponse, "description": desc, **({"headers": headers} if headers else {})}  # noqa: E731
RETRY_AFTER = {"Retry-After": {"description": "Seconds to wait before retrying.", "schema": {"type": "integer"}}}

CHAT_EXAMPLES = {
    "auto": {
        "summary": "Auto-routed (simple vs complex)",
        "description": "The gateway classifies the prompt and picks the fast or smart fallback chain.",
        "value": {"model": "auto", "temperature": 0, "max_tokens": 128,
                  "messages": [{"role": "user", "content": "Classify the sentiment of: 'I love this product!'"}]},
    },
    "smart": {
        "summary": "Reasoning task → smart chain",
        "value": {"model": "gateway-smart", "temperature": 0, "max_tokens": 400,
                  "messages": [{"role": "user", "content": "Analyze the trade-offs between a token bucket and a sliding-window rate limiter."}]},
    },
    "cheap": {
        "summary": "Cost-optimised routing",
        "value": {"model": "gateway-cheap", "temperature": 0,
                  "messages": [{"role": "user", "content": "Give me three names for a coffee shop."}]},
    },
    "stream": {
        "summary": "Streaming (SSE)",
        "value": {"model": "gateway-fast", "stream": True,
                  "messages": [{"role": "user", "content": "Write a haiku about distributed systems."}]},
    },
    "pinned": {
        "summary": "Pinned provider (no fallback)",
        "value": {"model": "mock/mock-small", "messages": [{"role": "user", "content": "Hello!"}]},
    },
}


@router.post(
    "/chat/completions",
    tags=["Inference"],
    summary="Create a chat completion",
    description=(
        "Drop-in replacement for OpenAI's `POST /v1/chat/completions`.\n\n"
        "**Request pipeline:** authenticate → resolve route → RPM check → cache lookup → budget check → TPM reservation "
        "→ provider call with *retry + exponential backoff + circuit breaker* → *fallback* to the next provider "
        "→ normalise response → account tokens & cost.\n\n"
        "**Streaming:** set `stream: true` to receive `text/event-stream`. Failures *before* the first token fall back "
        "transparently; once a token has been sent the gateway never switches provider, and a mid-stream failure is "
        "reported as an `error` event followed by `[DONE]`.\n\n"
        "**Caching:** requests with `temperature ≤ CACHE_MAX_TEMPERATURE` (default 0) are cached per API key. "
        "Send `Cache-Control: no-cache` to bypass."
    ),
    response_model=ChatCompletionResponse,
    responses={
        200: {"description": "Completion (JSON) or an SSE stream when `stream=true`.", "headers": RESPONSE_HEADERS,
              "content": {"text/event-stream": {"schema": {"type": "string"}, "example": SSE_EXAMPLE}}},
        401: ERR("Missing or invalid API key."),
        402: ERR("Monthly budget exhausted (`budget_exceeded`)."),
        403: ERR("Key not allowed to use this model (`model_not_allowed`)."),
        404: ERR("Unknown model/alias (`model_not_found`)."),
        413: ERR("Request exceeds the key's per-minute token capacity (`request_too_large`)."),
        422: ERR("Validation error."),
        429: ERR("RPM/TPM limit exceeded. Honour `Retry-After`.", RETRY_AFTER),
        502: ERR("Every provider in the fallback chain failed (`all_providers_failed`); `details` lists each failure."),
        503: ERR("All candidate circuits are open (`providers_unavailable`).", RETRY_AFTER),
    },
)
async def create_chat_completion(
    request: Request,
    response: Response,
    body: ChatCompletionRequest = Body(openapi_examples=CHAT_EXAMPLES),
    key: ApiKeyInfo = Depends(require_api_key),
):
    c = get_container(request)
    ctx = RequestContext(request_id=request.state.request_id, key=key)
    no_cache = "no-cache" in request.headers.get("cache-control", "").lower()

    if body.stream:
        session = await c.service.open_stream(ctx, body, no_cache)
        return StreamingResponse(
            c.service.iterate_stream(ctx, body, session), media_type="text/event-stream", headers=session.headers
        )

    o = await c.service.chat(ctx, body, no_cache)
    response.headers.update({
        "X-Request-ID": ctx.request_id, "X-Cache": o.cache, "X-Gateway-Provider": o.provider, "X-Gateway-Model": o.model,
        "X-Gateway-Policy": o.plan.policy, "X-Gateway-Fallback": str(o.fallback_used).lower(),
        "X-Gateway-Attempts": str(o.attempts), "X-Gateway-Overhead-Ms": f"{o.overhead_ms:.2f}",
        "X-Gateway-Cost-USD": f"{o.cost_usd:.8f}", **ctx.headers,
    })
    return ChatCompletionResponse(
        id=f"chatcmpl-{ctx.request_id[:12]}", created=int(time.time()), model=o.model,
        choices=[Choice(message=ChoiceMessage(content=o.text), finish_reason=o.finish_reason)],
        usage=UsageInfo(prompt_tokens=o.prompt_tokens, completion_tokens=o.completion_tokens,
                        total_tokens=o.prompt_tokens + o.completion_tokens, estimated=o.estimated),
        gateway=GatewayMeta(
            request_id=ctx.request_id, policy=o.plan.policy, strategy=o.plan.strategy, route_reason=o.plan.reason,
            provider=o.provider, model=o.model, cache=o.cache, fallback_used=o.fallback_used, attempts=o.attempts,
            failed_providers=o.failed_providers, latency_ms=round(o.latency_ms, 2), overhead_ms=round(o.overhead_ms, 2),
            cost_usd=round(o.cost_usd, 8)),
    )


@router.get(
    "/models",
    tags=["Inference"],
    summary="List routing aliases and models",
    description="Aliases are routing policies (with fallback). Concrete models can be addressed as `provider/model`.",
    response_model=ModelList,
    responses={401: ERR("Missing or invalid API key.")},
)
async def list_models(request: Request, key: ApiKeyInfo = Depends(require_api_key)):
    c = get_container(request)
    cards: list[ModelCard] = []
    for name, pol in sorted(c.router.policies.items()):
        if pol.enabled and key.allows_model(name):
            cards.append(ModelCard(id=name, owned_by="llm-gateway", kind="alias",
                                   description=f"{pol.strategy} routing policy"))
    for pname, p in c.registry.providers.items():
        for m in p.models.values():
            if key.allows_model(f"{pname}/{m.id}") or key.allows_model(m.id):
                cards.append(ModelCard(id=f"{pname}/{m.id}", owned_by=pname,
                                       pricing_per_1m_tokens={"input": m.input_per_1m, "output": m.output_per_1m}))
    return ModelList(data=cards)


@router.get(
    "/usage",
    tags=["Inference"],
    summary="My usage this month",
    description="Self-service month-to-date usage, spend and remaining budget for the calling API key.",
    response_model=KeyUsage,
    responses={401: ERR("Missing or invalid API key.")},
)
async def my_usage(request: Request, key: ApiKeyInfo = Depends(require_api_key)):
    c = get_container(request)
    spend = await get_month_spend(c.db, c.store, key.id)
    await c.recorder.flush()
    async with c.db.session() as s:
        n, tok = (await s.execute(
            select(func.count(), func.coalesce(func.sum(UsageLog.prompt_tokens + UsageLog.completion_tokens), 0))
            .where(UsageLog.api_key_id == key.id, UsageLog.created_at >= month_start(), UsageLog.http_status < 400)
        )).one()
    return KeyUsage(
        api_key_id=key.id, name=key.name, rpm_limit=key.rpm_limit, tpm_limit=key.tpm_limit,
        month=month_start().strftime("%Y-%m"), requests_this_month=n, tokens_this_month=int(tok),
        spend_this_month_usd=round(spend, 8), monthly_budget_usd=key.monthly_budget_usd,
        budget_remaining_usd=None if key.monthly_budget_usd is None else round(max(0.0, key.monthly_budget_usd - spend), 8),
    )
