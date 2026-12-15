# Resume & interview kit

## Project title
**Intelligent LLM Gateway – fallback routing, rate limiting & observability** · Python, FastAPI, Redis (Lua), SQLAlchemy, Prometheus, Grafana, OpenTelemetry, Docker

## Resume bullets (pick 4–5)
Numbers below come from a reference run in `docs/BENCHMARKS.md` (mock provider, one shared CPU core). **Run `python -m scripts.benchmark` yourself and replace them with your own results.**

* Designed and built an **OpenAI-compatible LLM gateway** (FastAPI, async SQLAlchemy) that routes requests across OpenAI, Anthropic, Groq and Ollama using priority, cost, latency and prompt-complexity policies, with **retries + exponential backoff, per-provider circuit breakers and automatic fallback** – 200/200 requests served during a simulated primary-provider outage.
* Implemented **distributed token-bucket rate limiting (RPM + TPM)** as an atomic **Redis Lua script**; verified correctness under concurrency (61 of 300 simultaneous requests admitted against a 60/min limit, across two gateway replicas).
* Built **SSE streaming** with safe-failure semantics: transparent fallback before the first token, no provider switching after it; added exact-match response caching (90% hit ratio on a deterministic workload) and **per-key monthly budgets** with token/cost accounting.
* Added production observability: **Prometheus metrics, an 18-panel Grafana dashboard, OpenTelemetry traces (Jaeger) and request-ID-correlated JSON logs**; measured ~0.1 ms P95 gateway-service overhead.
* Shipped with **36 automated tests**, a chaos-injection API for resilience demos, CI, Docker Compose deployment and rich **OpenAPI/Swagger documentation**.

## 30-second pitch
"Apps that call LLM APIs directly inherit every provider's outages and rate limits and have no cost control. I built a gateway that exposes one OpenAI-compatible endpoint, picks the right provider per request, retries and fails over automatically behind circuit breakers, enforces per-key rate limits and budgets with Redis, and exposes metrics and traces. I can demo an outage live: take the primary down and requests keep succeeding via the fallback."

## Likely interview questions
1. **Why a Lua script for the rate limiter?** Read-modify-write across replicas is racy; Redis runs the script atomically. I also use Redis `TIME` to avoid clock skew.
2. **Why not switch providers mid-stream?** The client already holds tokens from model A; continuing with model B would splice two answers. We fall back only before the first token and report mid-stream failures explicitly.
3. **Circuit breaker vs retry?** Retries absorb transient blips; the breaker stops hammering a dead provider and removes it from the path (no timeout cost), probing again via HALF-OPEN.
4. **What happens if Redis dies?** Limiter and cache fail open/miss (logged); the data plane stays up. Trade-off: limits aren't enforced during the outage.
5. **How do you stop budget overshoot?** Spend is a counter checked per request; it's eventually consistent because usage is batched, so concurrent in-flight requests can overshoot slightly. A strict version would reserve estimated cost atomically, like the TPM reservation.
6. **How would you scale it?** Stateless replicas behind a load balancer; shared Redis; Postgres instead of SQLite; share breaker state in Redis; async batch writer already isolates DB latency.
7. **Why cache only at temperature 0?** Sampling is non-deterministic; caching it would change semantics. Cache is also scoped per key to prevent cross-tenant leakage.
8. **How do you measure gateway overhead?** `total latency − time waiting on providers`, exposed as a header and a Prometheus histogram.

## Be ready to state the limitations honestly
Per-instance breaker state, exact-match (not semantic) cache, eventually-consistent budgets, indicative prices, no tool-calling yet – all listed in the README with the planned fix.
