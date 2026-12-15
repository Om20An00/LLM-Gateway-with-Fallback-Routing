"""First-run bootstrap: admin key, optional demo key, default routing policies, provider/model registry sync."""
from __future__ import annotations

import logging

from sqlalchemy import select, update

from app.config import Settings
from app.db import ApiKey, Database, ModelRecord, ProviderRecord, RoutingPolicy, utcnow
from app.registry import ProviderRegistry
from app.security import create_api_key, hash_key

log = logging.getLogger("gateway.seed")


def default_policies(s: Settings) -> list[dict]:
    def t(provider: str, model: str) -> dict:
        return {"provider": provider, "model": model}

    fast = [t("groq", s.groq_model), t("ollama", "default"), t("mock", "mock-small"), t("mock-backup", "mock-backup")]
    smart = [
        t("anthropic", s.anthropic_smart_model), t("openai", s.openai_smart_model), t("groq", s.groq_smart_model),
        t("ollama", "default"), t("mock", "mock-large"), t("mock-backup", "mock-backup"),
    ]
    everything = [
        t("ollama", "default"), t("groq", s.groq_model), t("openai", s.openai_model), t("anthropic", s.anthropic_model),
        t("mock", "mock-small"), t("mock-backup", "mock-backup"),
    ]
    return [
        {"name": "gateway-fast", "strategy": "priority", "targets": fast,
         "description": "Low-latency / low-cost chain for simple tasks (classification, short answers)."},
        {"name": "gateway-smart", "strategy": "priority", "targets": smart,
         "description": "Highest-capability chain for reasoning, coding and long prompts."},
        {"name": "gateway-cheap", "strategy": "cheapest", "targets": everything,
         "description": "All providers sorted by estimated request cost (free local models first)."},
        {"name": "gateway-latency", "strategy": "latency", "targets": everything,
         "description": "All providers sorted by observed EWMA latency."},
        {"name": "auto", "strategy": "auto", "targets": [], "options": {"simple": "gateway-fast", "complex": "gateway-smart"},
         "description": "Classifies the prompt: simple -> gateway-fast, complex -> gateway-smart."},
    ]


async def seed_defaults(db: Database, s: Settings) -> None:
    async with db.session() as session:
        admin_hash = hash_key(s.admin_api_key)
        # Rotating ADMIN_API_KEY retires the previous bootstrap admin key.
        await session.execute(
            update(ApiKey).where(ApiKey.name == "bootstrap-admin", ApiKey.key_hash != admin_hash).values(is_active=False)
        )
        if not (await session.execute(select(ApiKey).where(ApiKey.key_hash == admin_hash))).scalar_one_or_none():
            await create_api_key(session, name="bootstrap-admin", rpm_limit=600, tpm_limit=1_000_000, is_admin=True,
                                 raw=s.admin_api_key)
            if s.admin_api_key == "sk-gw-admin-change-me" and s.environment != "development":
                log.warning("ADMIN_API_KEY is the insecure default - set a strong value in .env")
        if s.seed_demo_key:
            demo_hash = hash_key(s.demo_api_key)
            if not (await session.execute(select(ApiKey).where(ApiKey.key_hash == demo_hash))).scalar_one_or_none():
                await create_api_key(session, name="demo-key", rpm_limit=s.default_rpm, tpm_limit=s.default_tpm,
                                     burst_multiplier=s.default_burst_multiplier, monthly_budget_usd=5.0, raw=s.demo_api_key)
        existing = {n for (n,) in (await session.execute(select(RoutingPolicy.name))).all()}
        for p in default_policies(s):
            if p["name"] not in existing:  # never overwrite admin edits
                session.add(RoutingPolicy(name=p["name"], description=p["description"], strategy=p["strategy"],
                                          targets=p["targets"], options=p.get("options", {})))
        await session.commit()


async def sync_registry(db: Database, registry: ProviderRegistry) -> None:
    async with db.session() as session:
        await session.execute(update(ProviderRecord).values(enabled=False))
        for p in registry.providers.values():
            await session.merge(ProviderRecord(name=p.name, kind=p.kind, base_url=p.base_url, enabled=True, updated_at=utcnow()))
            for m in p.models.values():
                await session.merge(ModelRecord(provider=p.name, model=m.id, input_per_1m=m.input_per_1m,
                                                output_per_1m=m.output_per_1m, context_window=m.context_window))
        await session.commit()
