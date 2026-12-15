"""Adapter for the Anthropic Messages API (translates from/to the OpenAI-style gateway schema)."""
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

_STOP = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls"}


class AnthropicProvider(Provider):
    def __init__(
        self,
        api_key: str,
        models: list[ModelSpec],
        *,
        base_url: str = "https://api.anthropic.com",
        default_model: str | None = None,
        timeout_s: float = 60.0,
        connect_timeout_s: float = 5.0,
    ):
        super().__init__("anthropic", "anthropic", models, default_model)
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
        )

    @staticmethod
    def _convert(messages: list[dict[str, str]]) -> tuple[str | None, list[dict[str, str]]]:
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system") or None
        merged: list[dict[str, str]] = []
        for m in messages:
            if m["role"] == "system":
                continue
            if merged and merged[-1]["role"] == m["role"]:  # API requires alternating roles
                merged[-1]["content"] += "\n\n" + m["content"]
            else:
                merged.append({"role": m["role"], "content": m["content"]})
        if not merged or merged[0]["role"] != "user":
            merged.insert(0, {"role": "user", "content": "(continue)"})
        return system, merged

    def _payload(self, req: ProviderRequest, model: str, stream: bool) -> dict:
        system, msgs = self._convert(req.messages)
        p: dict = {"model": model, "max_tokens": req.max_tokens or 1024, "messages": msgs, "stream": stream}
        if system:
            p["system"] = system
        if req.temperature is not None:
            p["temperature"] = min(1.0, req.temperature)
        elif req.top_p is not None:  # some Claude models reject temperature + top_p together
            p["top_p"] = req.top_p
        if req.stop:
            p["stop_sequences"] = req.stop
        return p

    def _wrap(self, exc: Exception) -> ProviderError:
        if isinstance(exc, httpx.TimeoutException):
            return ProviderError(self.name, f"timeout: {type(exc).__name__}", kind="timeout")
        return ProviderError(self.name, f"connection error: {type(exc).__name__}: {exc}"[:300], kind="connection")

    async def chat(self, req: ProviderRequest, model: str) -> Completion:
        try:
            resp = await self._client.post("/v1/messages", json=self._payload(req, model, False))
        except httpx.HTTPError as exc:
            raise self._wrap(exc) from exc
        if resp.status_code >= 400:
            raise error_from_status(self.name, resp.status_code, resp.text)
        try:
            data = resp.json()
            text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
            u = data.get("usage", {})
            return Completion(
                text=text,
                finish_reason=_STOP.get(data.get("stop_reason") or "end_turn", "stop"),
                usage=Usage(u.get("input_tokens", 0), u.get("output_tokens", 0)),
                model=data.get("model", model),
            )
        except (KeyError, ValueError) as exc:
            raise ProviderError(self.name, f"malformed provider response: {exc}", kind="bad_response") from exc

    async def stream(self, req: ProviderRequest, model: str) -> AsyncIterator[StreamEvent]:
        try:
            async with self._client.stream("POST", "/v1/messages", json=self._payload(req, model, True)) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode(errors="replace")
                    raise error_from_status(self.name, resp.status_code, body)
                usage = Usage()
                finish = "stop"
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        data = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    t = data.get("type")
                    if t == "message_start":
                        usage.prompt_tokens = data.get("message", {}).get("usage", {}).get("input_tokens", 0)
                    elif t == "content_block_delta":
                        d = data.get("delta", {})
                        if d.get("type") == "text_delta" and d.get("text"):
                            yield StreamEvent(delta=d["text"])
                    elif t == "message_delta":
                        finish = _STOP.get(data.get("delta", {}).get("stop_reason") or "end_turn", "stop")
                        usage.completion_tokens = data.get("usage", {}).get("output_tokens", usage.completion_tokens)
                    elif t == "error":
                        err = data.get("error", {})
                        raise ProviderError(self.name, f"stream error: {err.get('message', err)}"[:300], kind="server_error")
                    elif t == "message_stop":
                        break
                yield StreamEvent(finish_reason=finish, usage=usage)
        except httpx.HTTPError as exc:
            raise self._wrap(exc) from exc

    async def aclose(self) -> None:
        await self._client.aclose()
