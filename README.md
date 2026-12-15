# Intelligent LLM Gateway

An **OpenAI-compatible LLM gateway** built with **FastAPI**: one endpoint in front of OpenAI, Anthropic, Groq and Ollama, with **fallback routing**, **distributed rate limiting**, **caching**, **cost tracking** and **full observability**. It runs with **zero API keys and zero infrastructure** (built-in mock provider + in-memory store), and scales up to a Redis + Prometheus + Grafana + Jaeger stack with one command.

> Swagger UI: **http://localhost:8000/docs** · ReDoc: `/redoc` · OpenAPI JSON: [`docs/openapi.json`](docs/openapi.json)

## Run it (3 commands, no accounts, no cost)

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Open <http://localhost:8000/docs>, click **Authorize**, paste `sk-gw-demo-key`, and try *POST /v1/chat/completions*. Or:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer sk-gw-demo-key" -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello!"}],"temperature":0}'
```

**See every feature in 30 seconds** (second terminal): `python -m scripts.demo`
It walks through auto-routing, caching, streaming, a provider outage → circuit breaker → fallback → recovery, rate limiting, budgets and analytics.

### Full stack (Redis, Prometheus, Grafana, Jaeger)
```bash
docker compose up --build
```
| Service | URL |
|---|---|
| Gateway + Swagger | http://localhost:8000/docs |
| Grafana (dashboard pre-loaded, no login) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| Jaeger traces | http://localhost:16686 |

### Real models, still free
| Option | Setup |
|---|---|
| **Ollama** (local, free) | Install from ollama.com, `ollama pull llama3.2:3b`, start the gateway. It auto-detects Ollama. |
| **Groq** (free tier) | Get a key at console.groq.com → `GROQ_API_KEY=...` in `.env` |
| OpenAI / Anthropic | `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` in `.env` (paid; optional) |

Copy `.env.example` to `.env` to configure. Providers without keys are simply skipped, and routing chains fall through to whatever is enabled.

Use it from any OpenAI SDK:
```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8000/v1", api_key="sk-gw-demo-key")
print(client.chat.completions.create(model="auto", messages=[{"role": "user", "content": "Hi"}]).choices[0].message.content)
```

## Features

| Module | What it does |
|---|---|
| **OpenAI-compatible API** | `/v1/chat/completions` (JSON + SSE streaming), `/v1/models`, `/v1/usage`; OpenAI error envelope |
| **Authentication** | API keys (256-bit random, SHA-256 hashed at rest), admin vs user keys, model allow-lists, revocation |
| **Rate limiting** | Per-key **token bucket** for requests/min **and** tokens/min, configurable burst; atomic **Redis Lua** script; 429 + `Retry-After`; unused token reservations refunded |
| **Routing** | Policies as live aliases: `priority`, `cheapest`, `latency` (EWMA), `auto` (prompt-complexity classifier); `provider/model` pins a target. CRUD via admin API |
| **Reliability** | Per-provider retries with exponential backoff + jitter → **circuit breaker** (CLOSED/OPEN/HALF-OPEN) → **automatic fallback**; 4xx client errors never retried |
| **Streaming rule** | Failures before the first token fall back transparently; **after the first token the gateway never switches provider** (no spliced answers) – mid-stream failures surface as an `error` event |
| **Usage & cost** | Provider-reported tokens × price table, monthly **budget per key** (HTTP 402), batched async usage log, analytics endpoint |
| **Caching** | Exact-match, TTL, per-key scoped, deterministic requests only; works for JSON and streams; explicit invalidation |
| **Observability** | Prometheus metrics (+ 18-panel Grafana dashboard), OpenTelemetry traces (OTLP → Jaeger), JSON logs with `X-Request-ID` correlation |
| **Chaos testing** | `PUT /admin/providers/{name}/chaos` takes a mock provider down / slows it / fails streams mid-way |

## Try the resilience features yourself
```bash
ADMIN="Authorization: Bearer sk-gw-admin-change-me"
# 1. take the primary mock provider down
curl -X PUT localhost:8000/admin/providers/mock/chaos -H "$ADMIN" -H "Content-Type: application/json" -d '{"down": true}'
# 2. requests still succeed (served by mock-backup); after 5 failures the circuit opens
curl -s localhost:8000/admin/providers -H "$ADMIN" | python -m json.tool | grep -E '"name"|"state"'
# 3. heal it – after the 30 s recovery timeout the breaker probes (HALF-OPEN) and closes
curl -X PUT localhost:8000/admin/providers/mock/chaos -H "$ADMIN" -H "Content-Type: application/json" -d '{}'
```

## Architecture (short version)
```mermaid
flowchart LR
  C[Client / OpenAI SDK] --> A[Auth<br/>API key]
  A --> R[Routing engine<br/>alias → provider chain]
  R --> L[Redis token bucket<br/>RPM + TPM]
  L --> K{Cache}
  K -- hit --> OUT[Response + usage]
  K -- miss --> B[Budget check]
  B --> P[Provider call<br/>retry · backoff · circuit breaker]
  P -- failure --> F[Fallback to next provider]
  F --> P
  P --> OUT
  OUT --> U[(Usage log · SQL)]
  P -.-> M[Prometheus · OpenTelemetry]
```
Details, sequence/state/ER diagrams and design trade-offs: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Verify
```bash
pip install -r requirements-dev.txt
pytest -q                      # 36 tests: breaker, bucket, Lua script (fakeredis), auth, streaming, fallback, budgets…
python -m scripts.benchmark    # measures throughput, overhead, limiter correctness, cache ratio, failover → docs/BENCHMARKS.md
```
Measured results from a reference run are in [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md). Re-run the benchmark on your machine and quote your own numbers.

## Configuration
All via environment / `.env` (see [`.env.example`](.env.example)). Key settings:

| Variable | Default | Meaning |
|---|---|---|
| `REDIS_URL` | *(empty → in-memory)* | Shared store for limits, cache, spend counters |
| `DATABASE_URL` | SQLite file | Any SQLAlchemy async URL (e.g. `postgresql+asyncpg://…`) |
| `ADMIN_API_KEY` / `DEMO_API_KEY` | dev defaults | **Change for any shared deployment** |
| `MAX_RETRIES`, `BREAKER_FAILURE_THRESHOLD`, `BREAKER_RECOVERY_TIMEOUT_S` | 2 / 5 / 30 | Reliability tuning |
| `CACHE_TTL_S`, `CACHE_MAX_TEMPERATURE` | 300 / 0.0 | Cache policy |
| `PRICING_OVERRIDES` | – | JSON price table overrides (USD per 1M tokens) |

## Project layout
```
app/
  main.py            app factory, middleware, OpenAPI description
  service.py         orchestrator: limits → cache → retry/breaker/fallback → accounting
  router.py          routing strategies + complexity classifier
  breaker.py         circuit breaker state machine
  ratelimit.py       RPM/TPM limiter       store.py   Redis(Lua) + in-memory backends
  cache.py usage.py  response cache; batched usage recorder + spend counters
  providers/         openai_compat (OpenAI, Groq, Ollama) · anthropic · mock
  routes/            chat.py (data plane) · admin.py (control plane) · ops.py
  db.py security.py  SQLAlchemy models; API-key auth
tests/  scripts/  docs/  observability/  docker-compose.yml  Dockerfile
```

## Known limitations (deliberate scope)
* Circuit-breaker state and the latency EWMA are **per instance** (limits, cache and spend are shared via Redis). Sharing breaker state is a natural next step.
* Spend enforcement is eventually consistent (usage is written in batches; concurrent in-flight requests can overshoot a budget slightly).
* Exact-match cache only; semantic (embedding) caching is a roadmap item. Chat completions only (no tools/function-calling or embeddings yet).
* Prices are indicative list prices, not a billing source of truth. Token counts fall back to a 4-chars/token estimate when a provider reports none.
* The rate limiter fails **open** if Redis is unreachable (availability over strictness) – logged and observable.

## Roadmap
Function/tool calling passthrough · embeddings endpoint · semantic cache · shared circuit state in Redis · Postgres migrations (Alembic) · React admin UI · per-tenant dashboards.

MIT licensed.
