"""Indicative list prices in USD per 1M tokens (input, output). Override with PRICING_OVERRIDES.

These drive *cost estimation and budgets*; they are not a billing source of truth.
Mock providers use prices of comparable real tiers so cost tracking is demonstrable without API keys.
"""
from __future__ import annotations

import json
import logging

log = logging.getLogger("gateway.pricing")

DEFAULT_PRICES: dict[tuple[str, str], tuple[float, float]] = {
    ("openai", "gpt-4o-mini"): (0.15, 0.60),
    ("openai", "gpt-4o"): (2.50, 10.00),
    ("anthropic", "claude-haiku-5-5"): (1.00, 5.00),
    ("anthropic", "claude-sonnet-5-5"): (3.00, 15.00),
    ("groq", "llama-3.1-8b-instant"): (0.05, 0.08),
    ("groq", "llama-3.3-70b-versatile"): (0.59, 0.79),
    ("mock", "mock-small"): (0.15, 0.60),
    ("mock", "mock-large"): (2.50, 10.00),
    ("mock-backup", "mock-backup"): (0.20, 0.80),
}


def price_for(provider: str, model: str, overrides: dict[str, list[float]] | None = None) -> tuple[float, float]:
    if overrides and f"{provider}/{model}" in overrides:
        a, b = overrides[f"{provider}/{model}"]
        return float(a), float(b)
    if (provider, model) in DEFAULT_PRICES:
        return DEFAULT_PRICES[(provider, model)]
    if provider != "ollama":
        log.warning("no price configured for %s/%s; cost will be reported as 0 (set PRICING_OVERRIDES)", provider, model)
    return (0.0, 0.0)


def parse_overrides(raw: str | None) -> dict[str, list[float]]:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        log.warning("PRICING_OVERRIDES is not valid JSON; ignoring")
        return {}


def cost_usd(in_per_1m: float, out_per_1m: float, prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens * in_per_1m + completion_tokens * out_per_1m) / 1_000_000
