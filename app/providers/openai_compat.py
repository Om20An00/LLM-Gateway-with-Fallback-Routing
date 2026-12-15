"""Adapter for any OpenAI-protocol endpoint: OpenAI, Groq, Ollama (/v1), vLLM, LM Studio, ..."""
from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from app.providers.base import (
    Completion,
    ModelSpec,
    Provider,
    ProviderError,
    ProviderRequest,
    StreamEvent,
    Usage,
    error_from_status,
)


class OpenAICompatProvider(Provider):
    def __init__(
        self,
        name: str,
        kind: str,
        base_url: str,
        api_key: str | None,
        models: list[ModelSpec],
        *,
        default_model: str | None = None,
        timeout_s: float = 60.0,
        connect_timeout_s: float = 5.0,
    ):
        super().__init__(name, kind, models, default_model)
        self.base_url = base_url.rstrip("/")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        )

    def _payload(self, req: ProviderRequest, model: str, stream: bool) -> dict:
        p: dict = {"model": model, "messages": req.messages, "stream": stream}
        if req.temperature is not None:
            p["temperature"] = req.temperature
        if req.top_p is not None:
            p["top_p"] = req.top_p
        if req.max_tokens is not None:
            p["max_tokens"] = req.max_tokens
        if req.stop:
            p["stop"] = req.stop
        if stream:
            p["stream_options"] = {"include_usage": True}
        return p

    def _wrap(self, exc: Exception) -> ProviderError:
        if isinstance(exc, httpx.TimeoutException):
            return ProviderError(self.name, f"timeout: {type(exc).__name__}", kind="timeout")
        return ProviderError(self.name, f"connection error: {type(exc).__name__}: {exc}"[:300], kind="connection")

    async def chat(self, req: ProviderRequest, model: str) -> Completion:
        try:
            resp = await self._client.post("/chat/completions", json=self._payload(req, model, False))
        except httpx.HTTPError as exc:
            raise self._wrap(exc) from exc
        if resp.status_code >= 400:
            raise error_from_status(self.name, resp.status_code, resp.text)
        try:
            data = resp.json()
            choice = data["choices"][0]
            u = data.get("usage") or {}
            return Completion(
                text=choice["message"].get("content") or "",
                finish_reason=choice.get("finish_reason") or "stop",
                usage=Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0)),
                model=data.get("model", model),
            )
        except (KeyError, IndexError, ValueError) as exc:
            raise ProviderError(self.name, f"malformed provider response: {exc}", kind="bad_response") from exc

    async def stream(self, req: ProviderRequest, model: str) -> AsyncIterator[StreamEvent]:
        try:
            async with self._client.stream("POST", "/chat/completions", json=self._payload(req, model, True)) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode(errors="replace")
                    raise error_from_status(self.name, resp.status_code, body)
                finish: str | None = None
                usage: Usage | None = None
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if chunk.get("usage"):
                        u = chunk["usage"]
                        usage = Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
                    for ch in chunk.get("choices") or []:
                        if ch.get("finish_reason"):
                            finish = ch["finish_reason"]
                        delta = (ch.get("delta") or {}).get("content")
                        if delta:
                            yield StreamEvent(delta=delta)
                yield StreamEvent(finish_reason=finish or "stop", usage=usage)
        except httpx.HTTPError as exc:
            raise self._wrap(exc) from exc

    async def healthcheck(self) -> bool:
        try:
            r = await self._client.get("/models", timeout=3)
            return r.status_code < 500
        except httpx.HTTPError:
            return False

    async def aclose(self) -> None:
        await self._client.aclose()
