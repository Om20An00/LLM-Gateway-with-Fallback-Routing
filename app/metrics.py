"""Prometheus metrics. Names are stable because the Grafana dashboard depends on them."""
from prometheus_client import Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)
OVERHEAD_BUCKETS = (0.0002, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1)

HTTP_REQUESTS = Counter("gateway_http_requests_total", "HTTP requests", ["method", "path", "status"])
HTTP_LATENCY = Histogram(
    "gateway_http_request_duration_seconds", "HTTP request latency", ["method", "path"], buckets=LATENCY_BUCKETS
)

LLM_REQUESTS = Counter(
    "gateway_llm_requests_total",
    "LLM requests handled by the gateway",
    ["policy", "provider", "model", "outcome", "stream"],
)
LLM_LATENCY = Histogram(
    "gateway_llm_request_duration_seconds", "End-to-end LLM request latency", ["provider", "stream"],
    buckets=LATENCY_BUCKETS,
)
OVERHEAD = Histogram(
    "gateway_overhead_seconds",
    "Time spent inside the gateway itself (total latency minus provider time)",
    buckets=OVERHEAD_BUCKETS,
)
TTFT = Histogram(
    "gateway_time_to_first_token_seconds", "Streaming time-to-first-token", ["provider"], buckets=LATENCY_BUCKETS
)

PROVIDER_CALLS = Counter("gateway_provider_calls_total", "Upstream provider calls", ["provider", "outcome"])
PROVIDER_ERRORS = Counter("gateway_provider_errors_total", "Upstream provider errors", ["provider", "kind"])
RETRIES = Counter("gateway_retries_total", "Retry attempts against the same provider", ["provider"])
FALLBACKS = Counter("gateway_fallbacks_total", "Fallbacks between providers", ["from_provider", "to_provider"])

CIRCUIT_STATE = Gauge("gateway_circuit_state", "Circuit breaker state: 0=closed 1=half_open 2=open", ["provider"])
CIRCUIT_TRANSITIONS = Counter("gateway_circuit_transitions_total", "Circuit state transitions", ["provider", "to_state"])

TOKENS = Counter("gateway_tokens_total", "Tokens processed", ["provider", "model", "type"])
COST = Counter("gateway_cost_usd_total", "Estimated spend in USD", ["provider", "model"])

CACHE = Counter("gateway_cache_requests_total", "Cache lookups", ["result"])  # hit | miss | bypass
CACHE_SAVED = Counter("gateway_cache_saved_usd_total", "Estimated USD saved by cache hits")

RATE_LIMITED = Counter("gateway_rate_limited_total", "Requests rejected by rate limiting", ["limit"])
BUDGET_BLOCKED = Counter("gateway_budget_blocked_total", "Requests rejected because the monthly budget is exhausted")
INFLIGHT = Gauge("gateway_inflight_requests", "LLM requests currently in flight")
