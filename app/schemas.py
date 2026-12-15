"""Pydantic models: these drive request validation *and* the Swagger/OpenAPI documentation."""
from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ProviderName = Literal["openai", "anthropic", "groq", "ollama", "mock", "mock-backup"]
Strategy = Literal["priority", "cheapest", "latency", "auto"]


# ───────────────────────────── Inference ─────────────────────────────
class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"] = Field(description="Author of the message.")
    content: str = Field(description="Message text. A list of `{type: text, text: ...}` parts is also accepted.")

    @field_validator("role", mode="before")
    @classmethod
    def _developer_is_system(cls, v):
        return "system" if v == "developer" else v

    @field_validator("content", mode="before")
    @classmethod
    def _flatten_parts(cls, v):
        if isinstance(v, list):
            return "".join(p.get("text", "") for p in v if isinstance(p, dict) and p.get("type") == "text")
        return v


class ChatCompletionRequest(BaseModel):
    """OpenAI-compatible chat completion request."""

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "model": "auto",
                    "messages": [
                        {"role": "system", "content": "You are a concise assistant."},
                        {"role": "user", "content": "Explain what a circuit breaker does in one sentence."},
                    ],
                    "temperature": 0,
                    "max_tokens": 128,
                }
            ]
        },
    )

    model: str = Field(
        description=(
            "A **routing alias** (`auto`, `gateway-fast`, `gateway-smart`, `gateway-cheap`, `gateway-latency`, "
            "or any custom policy), a **bare model name** (`gpt-4o-mini`) or a **pinned target** "
            "(`provider/model`, e.g. `mock/mock-small`). Aliases and bare names get automatic fallback; "
            "pinned targets do not. See `GET /v1/models`."
        ),
        examples=["auto"],
    )
    messages: list[ChatMessage] = Field(min_length=1, description="Conversation so far.")
    temperature: float | None = Field(None, ge=0, le=2, description="Sampling temperature. Responses are cached only when ≤ `CACHE_MAX_TEMPERATURE` (default 0).")
    top_p: float | None = Field(None, gt=0, le=1)
    max_tokens: int | None = Field(None, ge=1, le=32768, description="Upper bound on generated tokens.")
    stop: str | list[str] | None = Field(None, description="Stop sequence(s).")
    stream: bool = Field(False, description="Return the answer as Server-Sent Events (`text/event-stream`).")
    n: int = Field(1, ge=1, le=1, description="Only `1` is supported.")
    user: str | None = Field(None, description="Opaque end-user identifier (accepted for compatibility).")


class ChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str


class Choice(BaseModel):
    index: int = 0
    message: ChoiceMessage
    finish_reason: str = Field(examples=["stop"])


class UsageInfo(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated: bool = Field(False, description="True when the provider did not report usage and the gateway estimated it.")


class GatewayMeta(BaseModel):
    """Gateway extension: how the request was routed, cached and billed."""

    request_id: str
    policy: str | None = Field(description="Routing policy that was applied.")
    strategy: str | None = Field(description="priority | cheapest | latency | auto | pinned")
    route_reason: str | None = Field(description="Why this route was chosen (useful for debugging `auto`).")
    provider: str
    model: str
    cache: Literal["HIT", "MISS", "BYPASS"]
    fallback_used: bool
    attempts: int = Field(description="Upstream attempts made (retries + fallbacks).")
    failed_providers: list[str] = Field(default_factory=list)
    latency_ms: float
    overhead_ms: float = Field(description="Time spent in the gateway itself, excluding provider time.")
    cost_usd: float = Field(description="Estimated cost of this request in USD.")


class ChatCompletionResponse(BaseModel):
    id: str = Field(examples=["chatcmpl-3f2a9c"])
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str = Field(description="Model that actually served the request.")
    choices: list[Choice]
    usage: UsageInfo
    gateway: GatewayMeta


class ModelCard(BaseModel):
    id: str
    object: Literal["model"] = "model"
    created: int = 0
    owned_by: str
    kind: Literal["alias", "model"] = Field("model", description="`alias` = routing policy, `model` = concrete provider model.")
    description: str | None = None
    pricing_per_1m_tokens: dict[str, float] | None = Field(None, description="USD per 1M input/output tokens.")


class ModelList(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelCard]


class KeyUsage(BaseModel):
    api_key_id: int
    name: str
    rpm_limit: int
    tpm_limit: int
    month: str
    requests_this_month: int
    tokens_this_month: int
    spend_this_month_usd: float
    monthly_budget_usd: float | None
    budget_remaining_usd: float | None


# ───────────────────────────── Admin: keys ─────────────────────────────
class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "mobile-app-prod",
                    "owner_email": "dev@example.com",
                    "rpm_limit": 60,
                    "tpm_limit": 20000,
                    "burst_multiplier": 2.0,
                    "monthly_budget_usd": 25.0,
                    "allowed_models": ["gateway-*", "auto"],
                }
            ]
        }
    )
    name: str = Field(min_length=1, max_length=120)
    owner_email: str | None = Field(None, description="Optional owner; creates a user record if new.")
    rpm_limit: int = Field(30, ge=1, le=100_000, description="Sustained requests per minute.")
    tpm_limit: int = Field(10_000, ge=1, le=100_000_000, description="Sustained tokens per minute (prompt + completion).")
    burst_multiplier: float = Field(1.0, ge=1.0, le=20.0, description="Bucket capacity = limit × multiplier.")
    monthly_budget_usd: float | None = Field(None, ge=0, description="Hard monthly spend cap. `null` = unlimited.")
    allowed_models: list[str] | None = Field(None, description="Glob patterns of permitted `model` values. `null` = all.")
    is_admin: bool = False


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    key_prefix: str
    rpm_limit: int
    tpm_limit: int
    burst_multiplier: float
    monthly_budget_usd: float | None
    allowed_models: list[str] | None
    is_admin: bool
    is_active: bool
    created_at: dt.datetime
    last_used_at: dt.datetime | None


class ApiKeyCreated(ApiKeyOut):
    api_key: str = Field(description="The plaintext key. **Shown exactly once** — only its hash is stored.")


# ───────────────────────────── Admin: usage ─────────────────────────────
class UsageTotals(BaseModel):
    requests: int
    successes: int
    errors: int
    cache_hits: int
    fallbacks: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    avg_latency_ms: float


class UsageBreakdown(UsageTotals):
    key: str


class UsageReport(BaseModel):
    since: dt.datetime
    until: dt.datetime
    totals: UsageTotals
    by_provider: list[UsageBreakdown]
    by_model: list[UsageBreakdown]
    by_api_key: list[UsageBreakdown]


# ───────────────────────────── Admin: providers ─────────────────────────────
class ProviderModel(BaseModel):
    id: str
    input_per_1m: float
    output_per_1m: float


class CircuitStatus(BaseModel):
    state: Literal["closed", "half_open", "open"]
    consecutive_failures: int
    failure_threshold: int
    retry_in_s: float = Field(description="Seconds until an OPEN circuit allows a probe.")


class ChaosConfig(BaseModel):
    """Failure injection for the built-in mock providers (demos & resilience tests)."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"down": True}, {"failure_rate": 0.5, "extra_latency_ms": 200}]}
    )
    down: bool = Field(False, description="Every call fails immediately.")
    failure_rate: float = Field(0.0, ge=0, le=1, description="Probability a call fails before the first token.")
    midstream_failure_rate: float = Field(0.0, ge=0, le=1, description="Probability a *stream* dies after a few tokens.")
    extra_latency_ms: int = Field(0, ge=0, le=60_000)
    error_status: int = Field(503, ge=400, le=599, description="HTTP status the simulated failure reports.")


class ProviderStatus(BaseModel):
    name: str
    kind: str
    default_model: str
    models: list[ProviderModel]
    circuit: CircuitStatus
    latency_ewma_ms: float | None
    chaos: ChaosConfig | None = None


# ───────────────────────────── Admin: routing ─────────────────────────────
class TargetSpec(BaseModel):
    provider: ProviderName
    model: str = Field(description="Model id, or `default` for the provider's default model.", examples=["gpt-4o-mini"])


class RoutingPolicyIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "support-bot",
                    "description": "Prefer free local inference, fall back to cheap cloud models.",
                    "strategy": "priority",
                    "targets": [
                        {"provider": "ollama", "model": "default"},
                        {"provider": "groq", "model": "llama-3.1-8b-instant"},
                        {"provider": "openai", "model": "gpt-4o-mini"},
                    ],
                }
            ]
        }
    )
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    description: str | None = None
    strategy: Strategy = Field(
        "priority",
        description=(
            "`priority` – try targets in order · `cheapest` – sort by estimated cost · "
            "`latency` – sort by observed EWMA latency · `auto` – classify the prompt and delegate to "
            "`options.simple` / `options.complex` policies."
        ),
    )
    targets: list[TargetSpec] = Field(default_factory=list, description="Ordered fallback chain (unused for `auto`).")
    options: dict[str, Any] = Field(default_factory=dict, description="Strategy options, e.g. `{simple: gateway-fast, complex: gateway-smart}`.")
    enabled: bool = True


class RoutingPolicyOut(RoutingPolicyIn):
    id: int
    updated_at: dt.datetime


class CacheInvalidate(BaseModel):
    api_key_id: int | None = Field(None, description="Only drop this key's entries. `null` = flush everything.")


class CacheInvalidated(BaseModel):
    deleted: int
