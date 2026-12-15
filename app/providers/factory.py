"""Builds the set of enabled providers from configuration."""
from __future__ import annotations

import logging

from app.config import Settings
from app.pricing import parse_overrides, price_for
from app.providers.anthropic import AnthropicProvider
from app.providers.base import ModelSpec, Provider
from app.providers.mock import MockProvider
from app.providers.ollama import OllamaProvider
from app.providers.openai_compat import OpenAICompatProvider

log = logging.getLogger("gateway.providers")
KNOWN_PROVIDERS = ("openai", "anthropic", "groq", "ollama", "mock", "mock-backup")


async def build_providers(s: Settings) -> dict[str, Provider]:
    ov = parse_overrides(s.pricing_overrides)

    def spec(provider: str, model: str) -> ModelSpec:
        i, o = price_for(provider, model, ov)
        return ModelSpec(model, i, o)

    def specs(provider: str, *models: str) -> list[ModelSpec]:
        return [spec(provider, m) for m in dict.fromkeys(models)]

    http = {"timeout_s": s.request_timeout_s, "connect_timeout_s": s.connect_timeout_s}
    providers: dict[str, Provider] = {}

    if s.openai_api_key:
        providers["openai"] = OpenAICompatProvider(
            "openai", "openai", s.openai_base_url, s.openai_api_key,
            specs("openai", s.openai_model, s.openai_smart_model), default_model=s.openai_model, **http,
        )
    if s.anthropic_api_key:
        providers["anthropic"] = AnthropicProvider(
            s.anthropic_api_key, specs("anthropic", s.anthropic_model, s.anthropic_smart_model),
            base_url=s.anthropic_base_url, default_model=s.anthropic_model, **http,
        )
    if s.groq_api_key:
        providers["groq"] = OpenAICompatProvider(
            "groq", "groq", s.groq_base_url, s.groq_api_key,
            specs("groq", s.groq_model, s.groq_smart_model), default_model=s.groq_model, **http,
        )

    mode = s.ollama_enabled.lower()
    if mode in ("auto", "true"):
        installed = await OllamaProvider.probe(s.ollama_base_url)
        if installed is None:
            (log.warning if mode == "true" else log.info)("Ollama not reachable at %s - provider disabled", s.ollama_base_url)
        else:
            model = s.ollama_model
            if model not in installed and installed:
                log.warning("Ollama model %s not installed; using %s (run `ollama pull %s` to change)", model, installed[0], model)
                model = installed[0]
            elif not installed:
                log.warning("Ollama is running but has no models. Run: ollama pull %s", model)
            providers["ollama"] = OllamaProvider(
                s.ollama_base_url, [ModelSpec(m) for m in dict.fromkeys([model, *installed])], model, **http
            )

    if s.mock_enabled:
        providers["mock"] = MockProvider("mock", specs("mock", "mock-small", "mock-large"), s.mock_latency_ms)
        providers["mock-backup"] = MockProvider("mock-backup", specs("mock-backup", "mock-backup"), s.mock_latency_ms)
        providers["mock"].default_model = "mock-small"

    log.info("Enabled providers: %s", ", ".join(providers) or "(none)")
    return providers
