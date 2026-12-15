"""Built-in simulated provider: lets the whole gateway run with zero API keys, and supports chaos injection."""
from __future__ import annotations

import asyncio
import random
from dataclasses import asdict, dataclass
from typing import AsyncIterator

from app.providers.base import (
    Completion,
    ModelSpec,
    Provider,
    ProviderError,
    ProviderRequest,
    StreamEvent,
    Usage,
)
from app.tokens import estimate_tokens


@dataclass
class Chaos:
    down: bool = False
    failure_rate: float = 0.0
    midstream_failure_rate: float = 0.0
    extra_latency_ms: int = 0
    error_status: int = 503


class MockProvider(Provider):
    def __init__(self, name: str, models: list[ModelSpec], latency_ms: int = 120, seed: int | None = None):
        super().__init__(name, "mock", models)
        self.latency_ms = latency_ms
        self.chaos = Chaos()
        self._rng = random.Random(seed)

    def set_chaos(self, **kwargs) -> Chaos:
        self.chaos = Chaos(**kwargs)
        return self.chaos

    def chaos_state(self) -> dict:
        return asdict(self.chaos)

    async def _preflight(self) -> None:
        await asyncio.sleep((self.latency_ms + self.chaos.extra_latency_ms) / 1000)
        c = self.chaos
        if c.down or (c.failure_rate and self._rng.random() < c.failure_rate):
            kind = "rate_limited" if c.error_status == 429 else "server_error"
            raise ProviderError(
                self.name, f"simulated provider failure (HTTP {c.error_status})", status_code=c.error_status, kind=kind
            )

    def _text(self, req: ProviderRequest, model: str) -> tuple[str, str]:
        last = next((m["content"] for m in reversed(req.messages) if m["role"] == "user"), "")
        snippet = " ".join(last.split())[:160]
        text = (
            f"[{self.name}/{model}] This is a simulated response from the built-in mock provider. "
            f'You asked: "{snippet}". Configure a real provider (Ollama, Groq, OpenAI or Anthropic) '
            f"in .env to get real model output."
        )
        finish = "stop"
        if req.max_tokens and estimate_tokens(text) > req.max_tokens:
            text, finish = text[: req.max_tokens * 4].rstrip(), "length"
        return text, finish

    async def chat(self, req: ProviderRequest, model: str) -> Completion:
        await self._preflight()
        text, finish = self._text(req, model)
        prompt = sum(estimate_tokens(m["content"]) + 4 for m in req.messages) + 2
        return Completion(text, finish, Usage(prompt, estimate_tokens(text), estimated=True), model)

    async def stream(self, req: ProviderRequest, model: str) -> AsyncIterator[StreamEvent]:
        await self._preflight()
        text, finish = self._text(req, model)
        prompt = sum(estimate_tokens(m["content"]) + 4 for m in req.messages) + 2
        words = text.split(" ")
        die_at = 3 if self.chaos.midstream_failure_rate and self._rng.random() < self.chaos.midstream_failure_rate else None
        for i, w in enumerate(words):
            if die_at is not None and i == die_at:
                raise ProviderError(self.name, "simulated connection reset mid-stream", kind="connection")
            await asyncio.sleep(0.012 if self.latency_ms else 0)
            yield StreamEvent(delta=w if i == 0 else " " + w)
        yield StreamEvent(finish_reason=finish, usage=Usage(prompt, estimate_tokens(text), estimated=True))
