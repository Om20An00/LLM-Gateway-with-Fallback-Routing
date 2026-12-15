"""Ollama: free local inference. Uses Ollama's OpenAI-compatible /v1 endpoint."""
from __future__ import annotations

import httpx

from app.providers.base import ModelSpec
from app.providers.openai_compat import OpenAICompatProvider


class OllamaProvider(OpenAICompatProvider):
    def __init__(self, base_url: str, models: list[ModelSpec], default_model: str, **kw):
        super().__init__("ollama", "ollama", base_url.rstrip("/") + "/v1", None, models, default_model=default_model, **kw)
        self.root_url = base_url.rstrip("/")

    @staticmethod
    async def probe(base_url: str, timeout: float = 1.5) -> list[str] | None:
        """Returns installed model names, or None when no server answers."""
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.get(base_url.rstrip("/") + "/api/tags")
                r.raise_for_status()
                return [m["name"] for m in r.json().get("models", [])]
        except Exception:
            return None

    async def healthcheck(self) -> bool:
        return await self.probe(self.root_url) is not None
