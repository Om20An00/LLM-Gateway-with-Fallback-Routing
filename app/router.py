"""Routing engine: turns a requested model/alias into an ordered list of (provider, model) targets."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.config import Settings
from app.errors import GatewayError
from app.latency import LatencyTracker
from app.pricing import cost_usd
from app.registry import ProviderRegistry
from app.schemas import ChatCompletionRequest

COMPLEX_HINTS = (
    "analyze", "analyse", "reason", "step by step", "step-by-step", "prove", "derive", "architecture",
    "design a", "design an", "compare and contrast", "explain why", "refactor", "debug", "algorithm",
    "optimi", "trade-off", "tradeoff", "write a function", "implement", "pros and cons", "evaluate",
)


@dataclass(frozen=True)
class Target:
    provider: str
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


@dataclass
class PolicyView:
    name: str
    strategy: str
    targets: list[Target]
    options: dict = field(default_factory=dict)
    enabled: bool = True


@dataclass
class RoutePlan:
    requested_model: str
    policy: str
    strategy: str
    targets: list[Target]
    reason: str


def classify_complexity(req: ChatCompletionRequest, threshold_chars: int) -> tuple[str, str]:
    text = " ".join(m.content for m in req.messages).lower()
    signals = []
    if len(text) > threshold_chars:
        signals.append(f"long prompt ({len(text)} chars)")
    hits = [h for h in COMPLEX_HINTS if h in text]
    if hits:
        signals.append(f"reasoning keywords ({', '.join(hits[:3])})")
    if (req.max_tokens or 0) > 1024:
        signals.append(f"large max_tokens ({req.max_tokens})")
    if len(req.messages) > 12:
        signals.append(f"long conversation ({len(req.messages)} messages)")
    return ("complex", "; ".join(signals)) if signals else ("simple", "short prompt, no reasoning signals")


class RoutingEngine:
    def __init__(self, registry: ProviderRegistry, latency: LatencyTracker, settings: Settings):
        self.registry, self.latency, self.s = registry, latency, settings
        self.policies: dict[str, PolicyView] = {}

    def set_policies(self, views: list[PolicyView]) -> None:
        self.policies = {v.name: v for v in views}

    # ------------------------------------------------------------------ planning
    def plan(self, req: ChatCompletionRequest, est_prompt_tokens: int) -> RoutePlan:
        name = req.model
        if "/" in name:
            return self._pinned(name)
        pol = self.policies.get(name)
        if pol and pol.enabled:
            raw, strategy, reason, effective = self._expand(pol, req, depth=0)
            targets = self._finalize(raw, strategy, req, est_prompt_tokens)
            if not targets:
                raise GatewayError(
                    503, f"No configured provider can serve policy '{name}'. Enabled providers: "
                    f"{', '.join(self.registry.names()) or 'none'}.", type="api_error", code="no_providers_available",
                )
            return RoutePlan(name, effective, strategy, targets, reason)
        providers = self.registry.providers_for_model(name)
        if providers:
            primary = [Target(p, name) for p in providers]
            default = self.policies.get(self.s.default_policy)
            fallback: list[Target] = []
            if default:
                raw, strat, _, _ = self._expand(default, req, depth=0)
                fallback = self._finalize(raw, strat, req, est_prompt_tokens)
            seen, targets = set(), []
            for t in primary + fallback:
                if t not in seen:
                    seen.add(t)
                    targets.append(t)
            return RoutePlan(name, "model-registry", "priority", targets,
                             f"model '{name}' served by {', '.join(providers)}; default chain appended as fallback")
        raise GatewayError(
            404,
            f"The model '{name}' does not exist. See GET /v1/models for aliases and models.",
            code="model_not_found", param="model",
        )

    def _pinned(self, name: str) -> RoutePlan:
        provider, _, model = name.partition("/")
        if provider not in self.registry:
            raise GatewayError(404, f"Provider '{provider}' is not enabled on this gateway "
                               f"(enabled: {', '.join(self.registry.names())}).", code="model_not_found", param="model")
        if model in ("", "default", "*"):
            model = self.registry.get(provider).default_model
        return RoutePlan(name, "pinned", "pinned", [Target(provider, model)], "explicit provider/model - fallback disabled")

    def _expand(self, pol: PolicyView, req: ChatCompletionRequest, depth: int):
        if pol.strategy == "auto" and depth < 3:
            complexity, why = classify_complexity(req, self.s.auto_complexity_chars)
            sub_name = pol.options.get(complexity) or ("gateway-smart" if complexity == "complex" else "gateway-fast")
            sub = self.policies.get(sub_name)
            if sub and sub.enabled:
                raw, strategy, reason, _ = self._expand(sub, req, depth + 1)
                return raw, strategy, f"auto → {complexity} ({why}) → '{sub_name}': {reason}", sub_name
        reason = {
            "priority": f"priority order of '{pol.name}'",
            "cheapest": f"cheapest-first ordering of '{pol.name}'",
            "latency": f"lowest observed latency first ('{pol.name}')",
        }.get(pol.strategy, f"policy '{pol.name}'")
        return list(pol.targets), pol.strategy if pol.strategy != "auto" else "priority", reason, pol.name

    def _finalize(self, raw: list[Target], strategy: str, req: ChatCompletionRequest, est_prompt: int) -> list[Target]:
        seen: set[Target] = set()
        targets: list[Target] = []
        for t in raw:
            if t.provider not in self.registry:
                continue  # provider not enabled on this deployment
            model = self.registry.get(t.provider).default_model if t.model in ("default", "*") else t.model
            t = Target(t.provider, model)
            if t not in seen:
                seen.add(t)
                targets.append(t)
        est_out = req.max_tokens or self.s.completion_token_reserve
        if strategy == "cheapest":
            targets.sort(key=lambda t: cost_usd(*self.registry.price(t.provider, t.model), est_prompt, est_out))
        elif strategy == "latency":
            targets.sort(key=lambda t: self.latency.get(t.provider) or 500.0)
        return targets
