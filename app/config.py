"""Runtime configuration (12-factor: everything comes from env vars or a .env file)."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- General -----------------------------------------------------------------
    app_name: str = "Intelligent LLM Gateway"
    environment: str = "development"
    log_level: str = "INFO"
    log_json: bool = True

    # --- Storage -----------------------------------------------------------------
    database_url: str = "sqlite+aiosqlite:///./data/gateway.db"
    # Leave empty to use the built-in in-memory store (single process, zero setup).
    # Set to e.g. redis://localhost:6379/0 for distributed rate limiting + shared cache.
    redis_url: str | None = None

    # --- Auth bootstrap ----------------------------------------------------------
    admin_api_key: str = "sk-gw-admin-change-me"
    seed_demo_key: bool = True
    demo_api_key: str = "sk-gw-demo-key"

    # --- Rate limiting defaults (per API key, overridable at key creation) ---------
    default_rpm: int = 30
    default_tpm: int = 10_000
    default_burst_multiplier: float = 1.0
    completion_token_reserve: int = 256  # tokens reserved when max_tokens is not given

    # --- Reliability ---------------------------------------------------------------
    request_timeout_s: float = 60.0
    connect_timeout_s: float = 5.0
    max_retries: int = 2  # retries per provider (so up to 1 + max_retries attempts)
    retry_backoff_base_s: float = 0.25
    retry_backoff_max_s: float = 2.0
    breaker_failure_threshold: int = 5
    breaker_recovery_timeout_s: float = 30.0
    breaker_half_open_max_calls: int = 1

    # --- Response cache ------------------------------------------------------------
    cache_enabled: bool = True
    cache_ttl_s: int = 300
    # Only requests with temperature <= this value are cached (0.0 = deterministic only).
    cache_max_temperature: float = 0.0
    cache_shared_across_keys: bool = False

    # --- Providers (all optional; the mock provider needs nothing) ------------------
    mock_enabled: bool = True
    mock_latency_ms: int = 120

    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_smart_model: str = "gpt-4o"

    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_model: str = "claude-haiku-5-5"
    anthropic_smart_model: str = "claude-sonnet-5-5"

    # Groq has a free tier and speaks the OpenAI protocol.
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "llama-3.1-8b-instant"
    groq_smart_model: str = "llama-3.3-70b-versatile"

    # auto = enable only if an Ollama server answers at startup
    ollama_enabled: str = "auto"  # auto | true | false
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2:3b"

    # JSON, e.g. {"openai/gpt-4o-mini": [0.15, 0.60]}  (USD per 1M input/output tokens)
    pricing_overrides: str | None = None

    # --- Routing -------------------------------------------------------------------
    default_policy: str = "gateway-smart"  # fallback chain for bare model names
    auto_complexity_chars: int = 1200

    # --- Usage logging ---------------------------------------------------------------
    usage_flush_interval_s: float = 0.25

    # --- Observability ---------------------------------------------------------------
    otel_enabled: bool = True
    otel_exporter_otlp_endpoint: str | None = None  # e.g. http://localhost:4318
    otel_console_exporter: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
