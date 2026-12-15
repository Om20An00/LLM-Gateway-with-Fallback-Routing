"""Per-key request (RPM) and token (TPM) limits using a token bucket on the shared store."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from app.metrics import RATE_LIMITED
from app.security import ApiKeyInfo
from app.store import Store

log = logging.getLogger("gateway.ratelimit")


@dataclass
class LimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: float
    kind: str  # "requests" | "tokens"
    too_large: bool = False

    def headers(self) -> dict[str, str]:
        k = self.kind.title()
        h = {f"X-RateLimit-Limit-{k}": str(self.limit), f"X-RateLimit-Remaining-{k}": str(self.remaining)}
        if not self.allowed and not self.too_large:
            h["Retry-After"] = str(max(1, math.ceil(self.retry_after)))
        return h


class RateLimiter:
    """Fail-open: if the store is unreachable we log and admit the request rather than take the API down."""

    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def _capacity(limit: int, burst: float) -> float:
        return max(1.0, limit * max(1.0, burst))

    async def check_requests(self, key: ApiKeyInfo) -> LimitDecision:
        cap = self._capacity(key.rpm_limit, key.burst_multiplier)
        try:
            res = await self.store.take(f"rl:rpm:{key.id}", cap, key.rpm_limit / 60.0, 1.0)
        except Exception as exc:
            log.error("rate limiter store error (failing open): %s", exc)
            return LimitDecision(True, key.rpm_limit, key.rpm_limit, 0.0, "requests")
        if not res.allowed:
            RATE_LIMITED.labels("rpm").inc()
        return LimitDecision(res.allowed, key.rpm_limit, int(res.remaining), res.retry_after, "requests")

    async def reserve_tokens(self, key: ApiKeyInfo, tokens: int) -> LimitDecision:
        cap = self._capacity(key.tpm_limit, key.burst_multiplier)
        if tokens > cap:
            return LimitDecision(False, key.tpm_limit, 0, 0.0, "tokens", too_large=True)
        try:
            res = await self.store.take(f"rl:tpm:{key.id}", cap, key.tpm_limit / 60.0, float(tokens))
        except Exception as exc:
            log.error("rate limiter store error (failing open): %s", exc)
            return LimitDecision(True, key.tpm_limit, key.tpm_limit, 0.0, "tokens")
        if not res.allowed:
            RATE_LIMITED.labels("tpm").inc()
        return LimitDecision(res.allowed, key.tpm_limit, int(res.remaining), res.retry_after, "tokens")

    async def refund_tokens(self, key: ApiKeyInfo, tokens: int) -> None:
        if tokens <= 0:
            return
        try:
            await self.store.refund(f"rl:tpm:{key.id}", self._capacity(key.tpm_limit, key.burst_multiplier), tokens)
        except Exception as exc:  # pragma: no cover
            log.error("token refund failed: %s", exc)
