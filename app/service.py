"""GatewayService: the orchestrator.  auth'd request -> route -> limit -> cache -> call (retry/breaker/fallback) -> account."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Generic, TypeVar

from app.breaker import CircuitBreaker
from app.cache import ResponseCache
from app.config import Settings
from app.db import Database
from app.errors import GatewayError
from app.latency import LatencyTracker
from app.metrics import (
    BUDGET_BLOCKED, CACHE, CACHE_SAVED, COST, FALLBACKS, INFLIGHT, LLM_LATENCY, LLM_REQUESTS, OVERHEAD,
    PROVIDER_CALLS, PROVIDER_ERRORS, RETRIES, TOKENS, TTFT,
)
from app.pricing import cost_usd
from app.providers.base import Provider, ProviderError, ProviderRequest, StreamEvent, Usage
from app.ratelimit import RateLimiter
from app.registry import ProviderRegistry
from app.router import RoutePlan, RoutingEngine, Target
from app.schemas import ChatCompletionRequest
from app.security import ApiKeyInfo
from app.store import Store
from app.telemetry import tracer
from app.tokens import estimate_messages_tokens, estimate_tokens
from app.usage import UsageRecord, UsageRecorder, get_month_spend

log = logging.getLogger("gateway.service")
T = TypeVar("T")


@dataclass
class RequestContext:
    request_id: str
    key: ApiKeyInfo
    started: float = field(default_factory=time.perf_counter)
    provider_time: float = 0.0
    headers: dict[str, str] = field(default_factory=dict)
    stream: bool = False
    ttft_ms: float | None = None


@dataclass
class Prepared:
    plan: RoutePlan
    est_prompt: int
    reserved: int
    cache_key: str | None
    cached: dict | None


@dataclass
class Attempted(Generic[T]):
    value: T
    target: Target
    attempts: int
    fallback_used: bool
    failures: list[dict]


@dataclass
class ChatOutcome:
    text: str
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    estimated: bool
    provider: str
    model: str
    plan: RoutePlan
    cache: str
    fallback_used: bool
    attempts: int
    failed_providers: list[str]
    latency_ms: float
    overhead_ms: float
    cost_usd: float


@dataclass
class StreamSession:
    plan: RoutePlan
    prep: Prepared
    target: Target | None
    agen: AsyncIterator[StreamEvent] | None
    first: StreamEvent | None
    attempts: int
    fallback_used: bool
    failures: list[dict]
    cached: dict | None
    headers: dict[str, str]


async def _next_event(agen: AsyncIterator[StreamEvent]) -> StreamEvent | None:
    try:
        return await agen.__anext__()
    except StopAsyncIteration:
        return None


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, separators=(',', ':'))}\n\n"


class GatewayService:
    def __init__(
        self, settings: Settings, db: Database, store: Store, registry: ProviderRegistry, router: RoutingEngine,
        breakers: dict[str, CircuitBreaker], latency: LatencyTracker, limiter: RateLimiter, cache: ResponseCache,
        recorder: UsageRecorder,
    ):
        self.s, self.db, self.store, self.registry = settings, db, store, registry
        self.router, self.breakers, self.latency = router, breakers, latency
        self.limiter, self.cache, self.recorder = limiter, cache, recorder

    # ════════════════════════════════════════════════════════════ public API
    async def chat(self, ctx: RequestContext, req: ChatCompletionRequest, no_cache: bool = False) -> ChatOutcome:
        INFLIGHT.inc()
        plan: RoutePlan | None = None
        try:
            prep = await self._prepare(ctx, req, no_cache)
            plan = prep.plan
            if prep.cached:
                return self._cached_outcome(ctx, req, prep)
            preq = self._provider_request(req)

            async def op(provider: Provider, target: Target):
                return await asyncio.wait_for(provider.chat(preq, target.model), self.s.request_timeout_s)

            att = await self._with_fallback(plan, ctx, op)
            comp = att.value
            pt, ct, estimated, cost = self._usage_and_cost(att.target, comp.usage, prep.est_prompt, comp.text)
            await self.limiter.refund_tokens(ctx.key, prep.reserved - (pt + ct))
            if prep.cache_key and comp.finish_reason != "error":
                await self.cache.set(prep.cache_key, {
                    "text": comp.text, "finish_reason": comp.finish_reason, "prompt_tokens": pt,
                    "completion_tokens": ct, "estimated": estimated, "provider": att.target.provider,
                    "model": att.target.model, "cost_usd": cost,
                })
            latency_ms, overhead_ms = self._record(
                ctx, req, plan, att.target.provider, att.target.model, "success", 200, pt, ct, cost,
                cache_hit=False, fallback_used=att.fallback_used, attempts=att.attempts,
            )
            return ChatOutcome(
                comp.text, comp.finish_reason, pt, ct, estimated, att.target.provider, att.target.model, plan,
                "MISS" if prep.cache_key else "BYPASS", att.fallback_used, att.attempts,
                [f["provider"] for f in att.failures], latency_ms, overhead_ms, cost,
            )
        except GatewayError as exc:
            self._record_error(ctx, req, plan, exc)
            raise
        finally:
            INFLIGHT.dec()

    async def open_stream(self, ctx: RequestContext, req: ChatCompletionRequest, no_cache: bool = False) -> StreamSession:
        """Connects to a provider and waits for the *first* event. Failures up to this point are retried and fall
        back transparently; the client has seen nothing yet. After this returns, we are committed to one provider."""
        ctx.stream = True
        INFLIGHT.inc()
        plan: RoutePlan | None = None
        try:
            prep = await self._prepare(ctx, req, no_cache)
            plan = prep.plan
            base_headers = {
                "X-Request-ID": ctx.request_id, "X-Gateway-Policy": plan.policy, **ctx.headers,
                "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
            }
            if prep.cached:
                c = prep.cached
                headers = {**base_headers, "X-Cache": "HIT", "X-Gateway-Provider": c["provider"],
                           "X-Gateway-Model": c["model"], "X-Gateway-Fallback": "false", "X-Gateway-Attempts": "0"}
                return StreamSession(plan, prep, None, None, None, 0, False, [], c, headers)
            preq = self._provider_request(req)

            async def op(provider: Provider, target: Target):
                agen = provider.stream(preq, target.model)
                try:
                    first = await asyncio.wait_for(_next_event(agen), self.s.request_timeout_s)
                except BaseException:
                    await agen.aclose()
                    raise
                return agen, first

            att = await self._with_fallback(plan, ctx, op)
            agen, first = att.value
            ctx.ttft_ms = (time.perf_counter() - ctx.started) * 1000
            TTFT.labels(att.target.provider).observe(ctx.ttft_ms / 1000)
            overhead_ms = max(0.0, ctx.ttft_ms - ctx.provider_time * 1000)
            headers = {
                **base_headers, "X-Cache": "MISS" if prep.cache_key else "BYPASS",
                "X-Gateway-Provider": att.target.provider, "X-Gateway-Model": att.target.model,
                "X-Gateway-Fallback": str(att.fallback_used).lower(), "X-Gateway-Attempts": str(att.attempts),
                "X-Gateway-Overhead-Ms": f"{overhead_ms:.2f}",
            }
            return StreamSession(plan, prep, att.target, agen, first, att.attempts, att.fallback_used, att.failures, None, headers)
        except GatewayError as exc:
            self._record_error(ctx, req, plan, exc)
            INFLIGHT.dec()
            raise
        except BaseException:
            INFLIGHT.dec()
            raise

    async def iterate_stream(self, ctx: RequestContext, req: ChatCompletionRequest, s: StreamSession) -> AsyncIterator[str]:
        """Yields OpenAI-style SSE frames. Never switches provider once the first token has been sent."""
        cid, created = f"chatcmpl-{ctx.request_id[:12]}", int(time.time())

        def frame(delta: dict, finish: str | None = None, **extra: Any) -> str:
            return _sse({"id": cid, "object": "chat.completion.chunk", "created": created,
                         "model": s.target.model if s.target else (s.cached or {}).get("model", req.model),
                         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra})

        try:
            if s.cached:  # replay a cached completion as a stream
                c = s.cached
                yield frame({"role": "assistant", "content": ""})
                words = c["text"].split(" ")
                for i, w in enumerate(words):
                    yield frame({"content": w if i == 0 else " " + w})
                latency_ms, overhead_ms = self._record(
                    ctx, req, s.plan, c["provider"], c["model"], "cache_hit", 200, c["prompt_tokens"],
                    c["completion_tokens"], 0.0, cache_hit=True, fallback_used=False, attempts=0)
                CACHE_SAVED.inc(c.get("cost_usd", 0.0))
                yield frame({}, c["finish_reason"], usage=self._usage_dict(c["prompt_tokens"], c["completion_tokens"], c.get("estimated", False)),
                            gateway=self._meta(ctx, s.plan, c["provider"], c["model"], "HIT", False, 0, [], latency_ms, overhead_ms, 0.0))
                yield "data: [DONE]\n\n"
                return

            assert s.target and s.agen
            breaker = self.breakers[s.target.provider]
            parts: list[str] = []
            usage: Usage | None = None
            finish = "stop"
            logged = False
            status, error_msg = "client_disconnected", None
            try:
                yield frame({"role": "assistant", "content": ""})
                ev = s.first
                while True:
                    if ev is not None:
                        if ev.delta:
                            parts.append(ev.delta)
                            yield frame({"content": ev.delta})
                        if ev.finish_reason:
                            finish = ev.finish_reason
                        if ev.usage:
                            usage = ev.usage
                    ev = await asyncio.wait_for(_next_event(s.agen), self.s.request_timeout_s)
                    if ev is None:
                        break
                # ---- completed normally
                text = "".join(parts)
                pt, ct, estimated, cost = self._usage_and_cost(s.target, usage, s.prep.est_prompt, text)
                await self.limiter.refund_tokens(ctx.key, s.prep.reserved - (pt + ct))
                if s.prep.cache_key:
                    await self.cache.set(s.prep.cache_key, {
                        "text": text, "finish_reason": finish, "prompt_tokens": pt, "completion_tokens": ct,
                        "estimated": estimated, "provider": s.target.provider, "model": s.target.model, "cost_usd": cost})
                breaker.record_success()
                latency_ms, overhead_ms = self._record(
                    ctx, req, s.plan, s.target.provider, s.target.model, "success", 200, pt, ct, cost,
                    cache_hit=False, fallback_used=s.fallback_used, attempts=s.attempts)
                logged = True
                yield frame({}, finish, usage=self._usage_dict(pt, ct, estimated),
                            gateway=self._meta(ctx, s.plan, s.target.provider, s.target.model,
                                               "MISS" if s.prep.cache_key else "BYPASS", s.fallback_used, s.attempts,
                                               [f["provider"] for f in s.failures], latency_ms, overhead_ms, cost))
                yield "data: [DONE]\n\n"
            except (ProviderError, asyncio.TimeoutError) as exc:
                err = exc if isinstance(exc, ProviderError) else ProviderError(s.target.provider, "stream stalled (idle timeout)", kind="timeout")
                status, error_msg = "stream_error", err.message
                PROVIDER_ERRORS.labels(s.target.provider, err.kind).inc()
                breaker.record_failure(err.message)
                log.warning("stream failed mid-flight after first token", extra={"fields": {"provider": s.target.provider, "kind": err.kind}})
                # Deliberately NOT switching providers: the client already holds tokens from this model.
                yield _sse({"error": {"message": f"Upstream provider '{s.target.provider}' failed mid-stream: {err.message}",
                                      "type": "api_error", "code": "stream_interrupted", "request_id": ctx.request_id}})
                yield "data: [DONE]\n\n"
            finally:
                try:
                    await s.agen.aclose()
                except Exception:  # pragma: no cover
                    pass
                if not logged:
                    text = "".join(parts)
                    pt, ct, _, cost = self._usage_and_cost(s.target, usage, s.prep.est_prompt, text)
                    self._record(ctx, req, s.plan, s.target.provider, s.target.model, status,
                                 200 if status == "client_disconnected" else 502, pt, ct, cost, cache_hit=False,
                                 fallback_used=s.fallback_used, attempts=s.attempts, error=error_msg)
        finally:
            INFLIGHT.dec()

    # ════════════════════════════════════════════════════════════ admission
    async def _prepare(self, ctx: RequestContext, req: ChatCompletionRequest, no_cache: bool) -> Prepared:
        key = ctx.key
        if not key.allows_model(req.model):
            raise GatewayError(403, f"This API key is not permitted to use model '{req.model}'.",
                               code="model_not_allowed", param="model")
        est_prompt = estimate_messages_tokens(req.messages)
        plan = self.router.plan(req, est_prompt)

        rpm = await self.limiter.check_requests(key)
        ctx.headers.update(rpm.headers())
        if not rpm.allowed:
            raise GatewayError(429, f"Rate limit exceeded: {key.rpm_limit} requests/minute. Retry in "
                               f"{rpm.headers()['Retry-After']}s.", code="rate_limit_exceeded", headers=rpm.headers())

        cache_key, cached = None, None
        if self.cache.cacheable(req, no_cache):
            cache_key = self.cache.key(key.id, req)
            cached = await self.cache.get(cache_key)
            CACHE.labels("hit" if cached else "miss").inc()
        else:
            CACHE.labels("bypass").inc()
        if cached:
            return Prepared(plan, est_prompt, 0, cache_key, cached)

        if key.monthly_budget_usd is not None:
            spent = await get_month_spend(self.db, self.store, key.id)
            ctx.headers["X-Budget-Remaining-USD"] = f"{max(0.0, key.monthly_budget_usd - spent):.6f}"
            if spent >= key.monthly_budget_usd:
                BUDGET_BLOCKED.inc()
                raise GatewayError(402, f"Monthly budget of ${key.monthly_budget_usd:.2f} is exhausted "
                                   f"(spent ${spent:.4f}).", code="budget_exceeded")

        reserved = est_prompt + (req.max_tokens or self.s.completion_token_reserve)
        tpm = await self.limiter.reserve_tokens(key, reserved)
        ctx.headers.update(tpm.headers())
        if tpm.too_large:
            raise GatewayError(413, f"Request needs ~{reserved} tokens, above this key's per-minute token "
                               f"capacity ({key.tpm_limit}). Shorten the prompt or lower max_tokens.",
                               code="request_too_large", headers=tpm.headers())
        if not tpm.allowed:
            raise GatewayError(429, f"Token rate limit exceeded: {key.tpm_limit} tokens/minute.",
                               code="rate_limit_exceeded", headers=tpm.headers())
        return Prepared(plan, est_prompt, reserved, cache_key, None)

    # ════════════════════════════════════════════════════════════ reliability core
    async def _with_fallback(self, plan: RoutePlan, ctx: RequestContext, op: Callable[[Provider, Target], Awaitable[T]]) -> Attempted[T]:
        attempts = 0
        failures: list[dict] = []
        last_failed: str | None = None
        for idx, target in enumerate(plan.targets):
            provider = self.registry.get(target.provider)
            breaker = self.breakers[target.provider]
            for retry in range(self.s.max_retries + 1):
                if not breaker.allow_request():
                    failures.append({"provider": target.provider, "model": target.model, "kind": "circuit_open",
                                     "message": "circuit breaker is open"})
                    break
                attempts += 1
                t0 = time.perf_counter()
                try:
                    with tracer.start_as_current_span("provider.call", attributes={
                        "llm.provider": target.provider, "llm.model": target.model, "llm.attempt": attempts,
                        "llm.policy": plan.policy}):
                        value = await op(provider, target)
                except ProviderError as exc:
                    err = exc
                except asyncio.TimeoutError:
                    err = ProviderError(target.provider, "request timed out", kind="timeout")
                except Exception as exc:  # defensive: a buggy adapter must not take the gateway down
                    log.exception("unexpected provider adapter error")
                    err = ProviderError(target.provider, f"unexpected error: {type(exc).__name__}", kind="internal", retryable=False)
                else:
                    elapsed = time.perf_counter() - t0
                    ctx.provider_time += elapsed
                    breaker.record_success()
                    self.latency.observe(target.provider, elapsed * 1000)
                    PROVIDER_CALLS.labels(target.provider, "success").inc()
                    if last_failed and last_failed != target.provider:
                        FALLBACKS.labels(last_failed, target.provider).inc()
                    return Attempted(value, target, attempts, idx > 0, failures)

                ctx.provider_time += time.perf_counter() - t0
                PROVIDER_CALLS.labels(target.provider, "error").inc()
                PROVIDER_ERRORS.labels(target.provider, err.kind).inc()
                failures.append({"provider": target.provider, "model": target.model, "kind": err.kind,
                                 "message": err.message[:200]})
                if not err.fallback:  # client-side error: another provider would reject it too
                    breaker.release()
                    raise GatewayError(err.status_code or 400, f"Provider rejected the request: {err.message}",
                                       code="provider_rejected_request", details=failures)
                breaker.record_failure(err.message)
                last_failed = target.provider
                if err.retryable and retry < self.s.max_retries:
                    RETRIES.labels(target.provider).inc()
                    delay = min(self.s.retry_backoff_max_s, self.s.retry_backoff_base_s * (2 ** retry))
                    delay *= 0.5 + random.random() / 2  # jitter
                    await asyncio.sleep(delay)
                    ctx.provider_time += delay
                    continue
                break

        if failures and all(f["kind"] == "circuit_open" for f in failures):
            retry_in = min((self.breakers[t.provider].snapshot()["retry_in_s"] for t in plan.targets), default=1)
            raise GatewayError(503, "All candidate providers are temporarily unavailable (circuit breakers open).",
                               type="api_error", code="providers_unavailable", details=failures,
                               headers={"Retry-After": str(max(1, int(retry_in) + 1))})
        raise GatewayError(502, "All providers in the fallback chain failed.", type="api_error",
                           code="all_providers_failed", details=failures)

    # ════════════════════════════════════════════════════════════ helpers
    @staticmethod
    def _provider_request(req: ChatCompletionRequest) -> ProviderRequest:
        stop = [req.stop] if isinstance(req.stop, str) else req.stop
        return ProviderRequest([{"role": m.role, "content": m.content} for m in req.messages],
                               req.temperature, req.top_p, req.max_tokens, stop)

    def _usage_and_cost(self, target: Target, usage: Usage | None, est_prompt: int, text: str):
        if usage is None or (usage.prompt_tokens == 0 and usage.completion_tokens == 0):
            pt, ct, estimated = est_prompt, estimate_tokens(text), True
        else:
            pt, ct, estimated = usage.prompt_tokens, usage.completion_tokens, usage.estimated
        return pt, ct, estimated, cost_usd(*self.registry.price(target.provider, target.model), pt, ct)

    @staticmethod
    def _usage_dict(pt: int, ct: int, estimated: bool) -> dict:
        return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct, "estimated": estimated}

    def _meta(self, ctx, plan, provider, model, cache, fallback, attempts, failed, latency_ms, overhead_ms, cost) -> dict:
        return {"request_id": ctx.request_id, "policy": plan.policy, "strategy": plan.strategy, "route_reason": plan.reason,
                "provider": provider, "model": model, "cache": cache, "fallback_used": fallback, "attempts": attempts,
                "failed_providers": failed, "latency_ms": round(latency_ms, 2), "overhead_ms": round(overhead_ms, 2),
                "cost_usd": round(cost, 8)}

    def _cached_outcome(self, ctx: RequestContext, req: ChatCompletionRequest, prep: Prepared) -> ChatOutcome:
        c = prep.cached
        assert c
        CACHE_SAVED.inc(c.get("cost_usd", 0.0))
        latency_ms, overhead_ms = self._record(
            ctx, req, prep.plan, c["provider"], c["model"], "cache_hit", 200, c["prompt_tokens"],
            c["completion_tokens"], 0.0, cache_hit=True, fallback_used=False, attempts=0)
        return ChatOutcome(c["text"], c["finish_reason"], c["prompt_tokens"], c["completion_tokens"], c.get("estimated", False),
                           c["provider"], c["model"], prep.plan, "HIT", False, 0, [], latency_ms, overhead_ms, 0.0)

    def _record(self, ctx: RequestContext, req: ChatCompletionRequest, plan: RoutePlan | None, provider: str | None,
                model: str | None, status: str, http_status: int, pt: int, ct: int, cost: float, *, cache_hit: bool,
                fallback_used: bool, attempts: int, error: str | None = None) -> tuple[float, float]:
        latency = time.perf_counter() - ctx.started
        overhead = max(0.0, latency - ctx.provider_time)
        stream = str(ctx.stream).lower()
        LLM_REQUESTS.labels(plan.policy if plan else "none", provider or "none", model or "none", status, stream).inc()
        LLM_LATENCY.labels(provider or "none", stream).observe(latency)
        OVERHEAD.observe(overhead)
        if not cache_hit and provider and model:
            TOKENS.labels(provider, model, "prompt").inc(pt)
            TOKENS.labels(provider, model, "completion").inc(ct)
            COST.labels(provider, model).inc(cost)
        self.recorder.submit(UsageRecord(
            request_id=ctx.request_id, api_key_id=ctx.key.id, requested_model=req.model, policy=plan.policy if plan else None,
            provider=provider, model=model, status=status, http_status=http_status, prompt_tokens=pt,
            completion_tokens=ct, cost_usd=cost, latency_ms=round(latency * 1000, 3), ttft_ms=ctx.ttft_ms,
            cache_hit=cache_hit, fallback_used=fallback_used, attempts=attempts, stream=ctx.stream, error=error))
        return latency * 1000, overhead * 1000

    def _record_error(self, ctx: RequestContext, req: ChatCompletionRequest, plan: RoutePlan | None, exc: GatewayError) -> None:
        status = {429: "rate_limited", 402: "budget_exceeded", 403: "forbidden", 404: "not_found", 413: "too_large"}.get(
            exc.status_code, "error")
        self._record(ctx, req, plan, None, None, status, exc.status_code, 0, 0, 0.0, cache_hit=False,
                     fallback_used=False, attempts=0, error=f"{exc.code}: {exc.message}"[:500])
