"""Exact-match response cache (prompt + params -> completion) with TTL and explicit invalidation."""
from __future__ import annotations

import hashlib
import json
import logging

from app.config import Settings
from app.schemas import ChatCompletionRequest
from app.store import Store

log = logging.getLogger("gateway.cache")


class ResponseCache:
    def __init__(self, store: Store, settings: Settings):
        self.store, self.s = store, settings

    def cacheable(self, req: ChatCompletionRequest, no_cache: bool) -> bool:
        if not self.s.cache_enabled or no_cache:
            return False
        temperature = req.temperature if req.temperature is not None else 1.0  # provider default is non-deterministic
        return temperature <= self.s.cache_max_temperature

    def key(self, api_key_id: int, req: ChatCompletionRequest) -> str:
        blob = json.dumps(
            {
                "model": req.model,
                "messages": [m.model_dump() for m in req.messages],
                "temperature": req.temperature,
                "top_p": req.top_p,
                "max_tokens": req.max_tokens,
                "stop": req.stop,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        scope = "shared" if self.s.cache_shared_across_keys else str(api_key_id)
        return f"cache:{scope}:{hashlib.sha256(blob.encode()).hexdigest()}"

    async def get(self, key: str) -> dict | None:
        try:
            raw = await self.store.get(key)
            return json.loads(raw) if raw else None
        except Exception as exc:
            log.error("cache read failed (treating as miss): %s", exc)
            return None

    async def set(self, key: str, payload: dict) -> None:
        try:
            await self.store.set(key, json.dumps(payload), ttl=self.s.cache_ttl_s)
        except Exception as exc:
            log.error("cache write failed: %s", exc)

    async def invalidate(self, api_key_id: int | None = None) -> int:
        if api_key_id is None or self.s.cache_shared_across_keys:
            prefix = "cache:"
        else:
            prefix = f"cache:{api_key_id}:"
        return await self.store.delete_prefix(prefix)
