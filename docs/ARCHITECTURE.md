# Architecture & design decisions

## 1. Planes
* **Data plane** – `/v1/*`: latency-sensitive path (auth → route → limit → cache → provider → account).
* **Control plane** – `/admin/*`: keys, routing policies, provider health, analytics, cache invalidation. Policy changes are written to the database and hot-reloaded into the in-memory routing engine – no restart.

## 2. Request lifecycle
```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant G as Gateway (FastAPI)
  participant S as Store (Redis / memory)
  participant P1 as Provider A
  participant P2 as Provider B (fallback)
  participant DB as SQL (usage_logs)
  C->>G: POST /v1/chat/completions
  G->>G: authenticate (SHA-256 key lookup, 10s cache)
  G->>G: resolve alias → ordered targets (strategy, complexity)
  G->>S: token bucket (RPM)  [Lua, atomic]
  G->>S: cache GET
  alt cache hit
    G-->>C: 200 (X-Cache: HIT, cost 0)
  else miss
    G->>S: month spend ≥ budget?  → 402
    G->>S: token bucket (TPM) reserve prompt+max_tokens
    G->>P1: call (breaker allows?)
    P1--xG: 503 / timeout
    G->>G: backoff + retry ×N, breaker counts failures
    G->>P2: fallback
    P2-->>G: completion + usage
    G->>S: refund unused TPM, cache SET
    G-->>C: 200 (X-Gateway-Fallback: true)
  end
  G--)DB: enqueue usage record (async batch)
```

## 3. Circuit breaker
```mermaid
stateDiagram-v2
  [*] --> CLOSED
  CLOSED --> OPEN: N consecutive failures
  OPEN --> HALF_OPEN: recovery timeout elapsed
  HALF_OPEN --> CLOSED: probe succeeds
  HALF_OPEN --> OPEN: probe fails
  note right of HALF_OPEN: limited probe calls only
```
Counted per provider. OPEN providers are **skipped without a network call**, which is what keeps tail latency flat during an outage (see benchmark §4). A client-side error (400/422) says nothing about provider health and releases the probe slot instead of counting as a failure.

## 4. Streaming semantics
1. The gateway connects and waits for the **first event**. Errors/timeouts here are retried and fall back exactly like non-streaming calls – the client has received nothing yet, and gets the right HTTP status if everything fails.
2. After the first token is sent the gateway is **committed**. If the provider dies mid-stream the client receives an SSE `error` event and `[DONE]`; the gateway does **not** silently continue with another model, because that would splice two different answers.
3. Accounting happens in a `finally` that only does non-blocking work (queue put), so client disconnects (task cancellation) are still logged with partial token counts.

## 5. Rate limiting
Token bucket per `(key, dimension)`: `capacity = limit × burst`, `refill = limit/60` per second.
* Implemented as one **Lua script** (read → refill → compare → consume → write), executed atomically by Redis, so any number of gateway replicas share one consistent limit (proved in `docs/BENCHMARKS.md` §5).
* Uses Redis `TIME` instead of the client clock → no skew between replicas.
* TPM is **reserved up-front** (`prompt estimate + max_tokens`) and the unused part is **refunded** after the response.
* Fail-open if the store is down (logged) – a deliberate availability trade-off.

## 6. Data model
```mermaid
erDiagram
  users ||--o{ api_keys : owns
  api_keys ||--o{ usage_logs : generates
  providers ||--o{ models : serves
  routing_policies }o--o{ providers : "targets (JSON)"
  provider_health { string provider string from_state string to_state }
  usage_logs {
    int api_key_id string provider string model
    int prompt_tokens int completion_tokens float cost_usd
    float latency_ms bool cache_hit bool fallback_used string status
  }
  api_keys { string key_hash int rpm_limit int tpm_limit float monthly_budget_usd json allowed_models }
```
Postgres vs Redis split: **durable / queryable** (keys, policies, usage, health events) in SQL; **hot / ephemeral** (bucket state, cache, month-to-date spend counters) in Redis with TTLs.

## 7. Observability
| Signal | Where |
|---|---|
| Metrics | `/metrics` – request/latency/overhead/TTFT histograms, provider calls & errors, retries, fallbacks, circuit state, tokens, cost, cache, limits |
| Traces | OpenTelemetry: FastAPI + httpx auto-instrumentation + a `provider.call` span per attempt (attributes: provider, model, attempt, policy) |
| Logs | JSON, one line per request, `request_id` bound via `contextvars`; `X-Request-ID` is accepted from clients and echoed back |

## 8. Trade-offs worth discussing in an interview
| Decision | Why | Cost / alternative |
|---|---|---|
| Pure-ASGI middleware | `BaseHTTPMiddleware` buffers and complicates SSE & cancellation | slightly more code |
| Batched usage writer | Takes DB writes off the request path | usage rows lag by ≤ ~250 ms; budget check is eventually consistent |
| Per-instance breaker | Simple, no cross-node chatter, fast | replicas learn about an outage independently (shared state in Redis is the next step) |
| Exact-match cache, temperature ≤ 0 only | Correctness: sampling is non-deterministic | lower hit rate than a semantic cache |
| Cache scoped per API key | Prevents cross-tenant data leakage | duplicates entries across tenants (`CACHE_SHARED_ACROSS_KEYS` opts out) |
| SHA-256 for API keys | Keys are 256-bit random, so a slow KDF adds no security and costs latency | – |
| In-memory store fallback | Zero-setup demos | single-process only; `/ready` reports which backend is active |
| Provider adapters normalise to one schema | Clients never see provider differences | features outside the common subset (tools, vision) need explicit support |
