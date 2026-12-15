"""Dependency container: builds and owns every long-lived component."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select

from app.breaker import STATE_GAUGE, CircuitBreaker, State
from app.cache import ResponseCache
from app.config import Settings
from app.db import Database, RoutingPolicy
from app.latency import LatencyTracker
from app.metrics import CIRCUIT_STATE, CIRCUIT_TRANSITIONS
from app.providers.factory import build_providers
from app.ratelimit import RateLimiter
from app.registry import ProviderRegistry
from app.router import PolicyView, RoutingEngine, Target
from app.security import AuthService
from app.seed import seed_defaults, sync_registry
from app.service import GatewayService
from app.store import Store, create_store
from app.usage import HealthEventRecord, UsageRecorder

log = logging.getLogger("gateway.container")


@dataclass
class Container:
    settings: Settings
    db: Database
    store: Store
    registry: ProviderRegistry
    breakers: dict[str, CircuitBreaker]
    latency: LatencyTracker
    router: RoutingEngine
    limiter: RateLimiter
    cache: ResponseCache
    recorder: UsageRecorder
    auth: AuthService
    service: GatewayService

    async def reload_policies(self) -> None:
        async with self.db.session() as s:
            rows = (await s.execute(select(RoutingPolicy))).scalars().all()
        self.router.set_policies([
            PolicyView(r.name, r.strategy, [Target(t["provider"], t["model"]) for t in r.targets], r.options or {}, r.enabled)
            for r in rows
        ])

    async def close(self) -> None:
        await self.recorder.stop()
        await self.registry.aclose()
        await self.store.close()
        await self.db.close()


async def build_container(settings: Settings) -> Container:
    db = Database(settings.database_url)
    await db.create_all()
    await seed_defaults(db, settings)
    store = await create_store(settings.redis_url)
    registry = ProviderRegistry(await build_providers(settings))
    await sync_registry(db, registry)
    recorder = UsageRecorder(db, store, settings.usage_flush_interval_s)

    def make_cb(name: str):
        def on_transition(old: State, new: State, reason: str) -> None:
            CIRCUIT_STATE.labels(name).set(STATE_GAUGE[new])
            CIRCUIT_TRANSITIONS.labels(name, new.value).inc()
            log.warning("circuit %s: %s -> %s (%s)", name, old.value, new.value, reason)
            recorder.submit(HealthEventRecord(name, old.value, new.value, reason))
        return on_transition

    breakers = {
        n: CircuitBreaker(n, settings.breaker_failure_threshold, settings.breaker_recovery_timeout_s,
                          settings.breaker_half_open_max_calls, on_transition=make_cb(n))
        for n in registry.names()
    }
    for n in breakers:
        CIRCUIT_STATE.labels(n).set(0)
    latency = LatencyTracker()
    router = RoutingEngine(registry, latency, settings)
    limiter = RateLimiter(store)
    cache = ResponseCache(store, settings)
    service = GatewayService(settings, db, store, registry, router, breakers, latency, limiter, cache, recorder)
    container = Container(settings, db, store, registry, breakers, latency, router, limiter, cache, recorder,
                          AuthService(db), service)
    await container.reload_policies()
    recorder.start()
    log.info("Gateway ready: providers=%s store=%s", registry.names(), store.backend)
    return container
