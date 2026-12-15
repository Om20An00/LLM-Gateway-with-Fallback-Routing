from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import case, func, select, update

from app.db import ApiKey, RoutingPolicy, UsageLog, utcnow
from app.deps import get_container
from app.errors import ErrorResponse, GatewayError
from app.providers.factory import KNOWN_PROVIDERS
from app.providers.mock import MockProvider
from app.router import PolicyView, Target
from app.schemas import (
    ApiKeyCreate, ApiKeyCreated, ApiKeyOut, CacheInvalidate, CacheInvalidated, ChaosConfig, CircuitStatus,
    ProviderModel, ProviderStatus, RoutingPolicyIn, RoutingPolicyOut, UsageBreakdown, UsageReport, UsageTotals,
)
from app.security import create_api_key, require_admin

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
AUTH = {401: {"model": ErrorResponse, "description": "Missing/invalid key."},
        403: {"model": ErrorResponse, "description": "Admin key required."}}


# ───────────────────────── API keys ─────────────────────────
@router.post("/api-keys", tags=["Admin · API keys"], status_code=201, response_model=ApiKeyCreated,
             summary="Create an API key",
             description="Returns the plaintext key **once**; only a SHA-256 hash is stored. Limits are enforced by a Redis token bucket.",
             responses=AUTH)
async def create_key(body: ApiKeyCreate, request: Request):
    c = get_container(request)
    async with c.db.session() as s:
        row, raw = await create_api_key(
            s, name=body.name, rpm_limit=body.rpm_limit, tpm_limit=body.tpm_limit, burst_multiplier=body.burst_multiplier,
            monthly_budget_usd=body.monthly_budget_usd, allowed_models=body.allowed_models, is_admin=body.is_admin,
            owner_email=body.owner_email)
        await s.commit()
        return ApiKeyCreated(**ApiKeyOut.model_validate(row).model_dump(), api_key=raw)


@router.get("/api-keys", tags=["Admin · API keys"], response_model=list[ApiKeyOut], summary="List API keys", responses=AUTH)
async def list_keys(request: Request):
    async with get_container(request).db.session() as s:
        rows = (await s.execute(select(ApiKey).order_by(ApiKey.id))).scalars().all()
    return [ApiKeyOut.model_validate(r) for r in rows]


@router.delete("/api-keys/{key_id}", tags=["Admin · API keys"], status_code=204, summary="Revoke an API key",
               responses={**AUTH, 404: {"model": ErrorResponse, "description": "No such key."}})
async def revoke_key(key_id: int, request: Request):
    c = get_container(request)
    async with c.db.session() as s:
        res = await s.execute(update(ApiKey).where(ApiKey.id == key_id).values(is_active=False))
        await s.commit()
    if res.rowcount == 0:
        raise GatewayError(404, f"API key {key_id} not found.", code="key_not_found")
    c.auth.invalidate()
    return Response(status_code=204)


# ───────────────────────── Usage ─────────────────────────
def _agg():
    return (
        func.count().label("requests"),
        func.coalesce(func.sum(case((UsageLog.http_status < 400, 1), else_=0)), 0).label("successes"),
        func.coalesce(func.sum(case((UsageLog.http_status >= 400, 1), else_=0)), 0).label("errors"),
        func.coalesce(func.sum(case((UsageLog.cache_hit.is_(True), 1), else_=0)), 0).label("cache_hits"),
        func.coalesce(func.sum(case((UsageLog.fallback_used.is_(True), 1), else_=0)), 0).label("fallbacks"),
        func.coalesce(func.sum(UsageLog.prompt_tokens), 0).label("prompt_tokens"),
        func.coalesce(func.sum(UsageLog.completion_tokens), 0).label("completion_tokens"),
        func.coalesce(func.sum(UsageLog.cost_usd), 0.0).label("cost_usd"),
        func.coalesce(func.avg(UsageLog.latency_ms), 0.0).label("avg_latency_ms"),
    )


def _totals(r) -> dict:
    return {"requests": r.requests, "successes": int(r.successes), "errors": int(r.errors), "cache_hits": int(r.cache_hits),
            "fallbacks": int(r.fallbacks), "prompt_tokens": int(r.prompt_tokens), "completion_tokens": int(r.completion_tokens),
            "cost_usd": round(float(r.cost_usd), 8), "avg_latency_ms": round(float(r.avg_latency_ms), 2)}


@router.get("/usage", tags=["Admin · Usage"], response_model=UsageReport, summary="Token, cost and cache analytics",
            description="Aggregated from `usage_logs`. Filter by key and time window; grouped by provider, model and API key.",
            responses=AUTH)
async def usage_report(
    request: Request,
    api_key_id: int | None = Query(None, description="Restrict to one API key."),
    days: int = Query(30, ge=1, le=365, description="Look-back window in days."),
):
    c = get_container(request)
    await c.recorder.flush()
    until, since = utcnow(), utcnow() - dt.timedelta(days=days)
    cond = [UsageLog.created_at >= since]
    if api_key_id is not None:
        cond.append(UsageLog.api_key_id == api_key_id)
    async with c.db.session() as s:
        total = (await s.execute(select(*_agg()).where(*cond))).one()

        async def group(col):
            rows = (await s.execute(select(col.label("k"), *_agg()).where(*cond).group_by(col).order_by(func.sum(UsageLog.cost_usd).desc()))).all()
            return [UsageBreakdown(key=str(r.k), **_totals(r)) for r in rows]

        by_provider, by_model, by_key = await group(UsageLog.provider), await group(UsageLog.model), await group(UsageLog.api_key_id)
    return UsageReport(since=since, until=until, totals=UsageTotals(**_totals(total)), by_provider=by_provider,
                       by_model=by_model, by_api_key=by_key)


# ───────────────────────── Providers ─────────────────────────
def _status(c, name: str) -> ProviderStatus:
    p = c.registry.get(name)
    return ProviderStatus(
        name=name, kind=p.kind, default_model=p.default_model,
        models=[ProviderModel(id=m.id, input_per_1m=m.input_per_1m, output_per_1m=m.output_per_1m) for m in p.models.values()],
        circuit=CircuitStatus(**c.breakers[name].snapshot()), latency_ewma_ms=c.latency.snapshot().get(name),
        chaos=ChaosConfig(**p.chaos_state()) if isinstance(p, MockProvider) else None)


@router.get("/providers", tags=["Admin · Providers"], response_model=list[ProviderStatus], summary="Provider health",
            description="Enabled providers with circuit-breaker state, EWMA latency and (for mocks) injected faults.", responses=AUTH)
async def list_providers(request: Request):
    c = get_container(request)
    return [_status(c, n) for n in c.registry.names()]


@router.post("/providers/{name}/circuit/reset", tags=["Admin · Providers"], response_model=ProviderStatus,
             summary="Force a circuit breaker closed", responses={**AUTH, 404: {"model": ErrorResponse, "description": "Unknown provider."}})
async def reset_circuit(name: str, request: Request):
    c = get_container(request)
    if name not in c.registry:
        raise GatewayError(404, f"Provider '{name}' is not enabled.", code="provider_not_found")
    c.breakers[name].reset()
    return _status(c, name)


@router.put("/providers/{name}/chaos", tags=["Admin · Providers"], response_model=ProviderStatus,
            summary="Inject faults into a mock provider",
            description="Chaos engineering for demos and tests: take a mock provider down, add latency or random failures "
                        "and watch retries, circuit breakers and fallback react. Send `{}` to restore normal behaviour.",
            responses={**AUTH, 404: {"model": ErrorResponse, "description": "Unknown provider."},
                       409: {"model": ErrorResponse, "description": "Only mock providers support chaos."}})
async def set_chaos(name: str, body: ChaosConfig, request: Request):
    c = get_container(request)
    if name not in c.registry:
        raise GatewayError(404, f"Provider '{name}' is not enabled.", code="provider_not_found")
    p = c.registry.get(name)
    if not isinstance(p, MockProvider):
        raise GatewayError(409, "Chaos injection is only available on mock providers.", code="chaos_unsupported")
    p.set_chaos(**body.model_dump())
    return _status(c, name)


# ───────────────────────── Routing policies ─────────────────────────
def _policy_out(r: RoutingPolicy) -> RoutingPolicyOut:
    return RoutingPolicyOut(id=r.id, name=r.name, description=r.description, strategy=r.strategy, targets=r.targets,
                            options=r.options or {}, enabled=r.enabled, updated_at=r.updated_at)


def _validate_policy(body: RoutingPolicyIn) -> None:
    if body.strategy != "auto" and not body.targets:
        raise GatewayError(422, "Non-auto policies need at least one target.", code="validation_error", param="targets")
    for t in body.targets:
        if t.provider not in KNOWN_PROVIDERS:
            raise GatewayError(422, f"Unknown provider '{t.provider}'.", code="validation_error", param="targets")


@router.get("/routing-policies", tags=["Admin · Routing"], response_model=list[RoutingPolicyOut], summary="List routing policies", responses=AUTH)
async def list_policies(request: Request):
    async with get_container(request).db.session() as s:
        rows = (await s.execute(select(RoutingPolicy).order_by(RoutingPolicy.name))).scalars().all()
    return [_policy_out(r) for r in rows]


@router.post("/routing-policies", tags=["Admin · Routing"], status_code=201, response_model=RoutingPolicyOut,
             summary="Create a routing policy",
             description="A policy becomes a model alias immediately (use its `name` as `model`). Targets whose provider isn't enabled are skipped at request time.",
             responses={**AUTH, 409: {"model": ErrorResponse, "description": "Name already exists."}})
async def create_policy(body: RoutingPolicyIn, request: Request):
    c = get_container(request)
    _validate_policy(body)
    async with c.db.session() as s:
        if (await s.execute(select(RoutingPolicy).where(RoutingPolicy.name == body.name))).scalar_one_or_none():
            raise GatewayError(409, f"Policy '{body.name}' already exists. Use PUT to update.", code="policy_exists")
        row = RoutingPolicy(name=body.name, description=body.description, strategy=body.strategy,
                            targets=[t.model_dump() for t in body.targets], options=body.options, enabled=body.enabled)
        s.add(row)
        await s.commit()
        await s.refresh(row)
    await c.reload_policies()
    return _policy_out(row)


@router.put("/routing-policies/{name}", tags=["Admin · Routing"], response_model=RoutingPolicyOut, summary="Update a routing policy",
            responses={**AUTH, 404: {"model": ErrorResponse, "description": "No such policy."}})
async def update_policy(name: str, body: RoutingPolicyIn, request: Request):
    c = get_container(request)
    _validate_policy(body)
    async with c.db.session() as s:
        row = (await s.execute(select(RoutingPolicy).where(RoutingPolicy.name == name))).scalar_one_or_none()
        if not row:
            raise GatewayError(404, f"Policy '{name}' not found.", code="policy_not_found")
        row.description, row.strategy, row.enabled = body.description, body.strategy, body.enabled
        row.targets, row.options = [t.model_dump() for t in body.targets], body.options
        await s.commit()
        await s.refresh(row)
    await c.reload_policies()
    return _policy_out(row)


@router.delete("/routing-policies/{name}", tags=["Admin · Routing"], status_code=204, summary="Delete a routing policy",
               responses={**AUTH, 404: {"model": ErrorResponse, "description": "No such policy."}})
async def delete_policy(name: str, request: Request):
    c = get_container(request)
    async with c.db.session() as s:
        row = (await s.execute(select(RoutingPolicy).where(RoutingPolicy.name == name))).scalar_one_or_none()
        if not row:
            raise GatewayError(404, f"Policy '{name}' not found.", code="policy_not_found")
        await s.delete(row)
        await s.commit()
    await c.reload_policies()
    return Response(status_code=204)


# ───────────────────────── Cache ─────────────────────────
@router.post("/cache/invalidate", tags=["Admin · Cache"], response_model=CacheInvalidated, summary="Invalidate cached responses",
             description="Drop all cached completions, or only those of one API key.", responses=AUTH)
async def invalidate_cache(body: CacheInvalidate, request: Request):
    return CacheInvalidated(deleted=await get_container(request).cache.invalidate(body.api_key_id))
