"""Exponentially-weighted moving average of provider latency, feeding latency-aware routing."""
from __future__ import annotations


class LatencyTracker:
    def __init__(self, alpha: float = 0.2):
        self.alpha = alpha
        self._ewma: dict[str, float] = {}

    def observe(self, provider: str, ms: float) -> None:
        prev = self._ewma.get(provider)
        self._ewma[provider] = ms if prev is None else self.alpha * ms + (1 - self.alpha) * prev

    def get(self, provider: str) -> float | None:
        return self._ewma.get(provider)

    def snapshot(self) -> dict[str, float]:
        return {k: round(v, 1) for k, v in self._ewma.items()}
