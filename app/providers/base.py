"""Provider abstraction. Every upstream (OpenAI, Anthropic, Groq, Ollama, mock) implements this."""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator


@dataclass(frozen=True)
class ModelSpec:
    id: str
    input_per_1m: float = 0.0
    output_per_1m: float = 0.0
    context_window: int | None = None


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated: bool = False


@dataclass
class ProviderRequest:
    messages: list[dict[str, str]]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: list[str] | None = None


@dataclass
class Completion:
    text: str
    finish_reason: str
    usage: Usage
    model: str


@dataclass
class StreamEvent:
    delta: str = ""
    finish_reason: str | None = None
    usage: Usage | None = None


class ProviderError(Exception):
    """``retryable``: retrying the same provider may help. ``fallback``: trying another provider may help.
    Client-side errors (HTTP 400/413/422) set ``fallback=False`` - every provider would reject them."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status_code: int | None = None,
        kind: str = "error",
        retryable: bool = True,
        fallback: bool = True,
    ):
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.status_code = status_code
        self.kind = kind
        self.retryable = retryable
        self.fallback = fallback


def error_from_status(provider: str, status: int, body: str) -> ProviderError:
    msg = body[:300]
    try:
        data = json.loads(body)
        err = data.get("error", data)
        msg = (err.get("message") if isinstance(err, dict) else str(err)) or msg
    except Exception:
        pass
    msg = f"HTTP {status}: {msg}"[:300]
    if status in (400, 413, 422):
        return ProviderError(provider, msg, status_code=status, kind="bad_request", retryable=False, fallback=False)
    if status in (401, 403):
        return ProviderError(provider, msg, status_code=status, kind="auth", retryable=False)
    if status == 404:
        return ProviderError(provider, msg, status_code=status, kind="not_found", retryable=False)
    if status == 429:
        return ProviderError(provider, msg, status_code=status, kind="rate_limited")
    if status == 408 or status >= 500:
        return ProviderError(provider, msg, status_code=status, kind="server_error")
    return ProviderError(provider, msg, status_code=status, kind=f"http_{status}", retryable=False)


class Provider(ABC):
    def __init__(self, name: str, kind: str, models: list[ModelSpec], default_model: str | None = None):
        self.name = name
        self.kind = kind
        self.models: dict[str, ModelSpec] = {m.id: m for m in models}
        self.default_model = default_model or models[0].id
        self.base_url: str | None = None

    def price(self, model: str) -> tuple[float, float]:
        spec = self.models.get(model)
        return (spec.input_per_1m, spec.output_per_1m) if spec else (0.0, 0.0)

    @abstractmethod
    async def chat(self, req: ProviderRequest, model: str) -> Completion: ...

    @abstractmethod
    def stream(self, req: ProviderRequest, model: str) -> AsyncIterator[StreamEvent]: ...

    async def healthcheck(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None
