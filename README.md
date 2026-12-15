<div align="center">

# ⚡ Intelligent LLM Gateway

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:1E1B4B,50:6D28D9,100:06B6D4&height=220&section=header&text=LLM%20Gateway&fontSize=46&fontColor=ffffff&animation=fadeIn&fontAlignY=35&desc=FastAPI%20%7C%20OpenAI-Compatible%20%7C%20Fallback%20Routing%20%7C%20Redis%20%7C%20OpenTelemetry&descAlignY=55&descSize=18" />

<a href="https://github.com/Om20An00/LLM-Gateway-with-Fallback-Routing">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=22&pause=1000&color=7C3AED&center=true&vCenter=true&width=700&lines=One+OpenAI-Compatible+Endpoint%2C+Many+Providers;Fallback+Routing+%2B+Circuit+Breakers;Distributed+Rate+Limiting+%2B+Smart+Caching;Cost+Tracking+%26+Full+Observability;Runs+with+Zero+API+Keys+and+Zero+Infrastructure" alt="Typing SVG" />
</a>

<br/>

![Python](https://img.shields.io/badge/Python-3-312E81?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-OpenAI_Compatible-4338CA?style=for-the-badge&logo=fastapi&logoColor=white)
![OpenAPI](https://img.shields.io/badge/OpenAPI-3.1-4F46E5?style=for-the-badge&logo=openapiinitiative&logoColor=white)
![SSE](https://img.shields.io/badge/Streaming-SSE-6D28D9?style=for-the-badge&logo=fastapi&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-Lua_Token_Bucket-7C3AED?style=for-the-badge&logo=redis&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-Async_Usage_Log-0E7490?style=for-the-badge&logo=sqlalchemy&logoColor=white)
![Prometheus](https://img.shields.io/badge/Prometheus-Metrics-0891B2?style=for-the-badge&logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-18_Panels-06B6D4?style=for-the-badge&logo=grafana&logoColor=white)
![OpenTelemetry](https://img.shields.io/badge/OpenTelemetry-Traces-4F46E5?style=for-the-badge&logo=opentelemetry&logoColor=white)
![Jaeger](https://img.shields.io/badge/Jaeger-Tracing-6D28D9?style=for-the-badge&logo=jaeger&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-0891B2?style=for-the-badge&logo=docker&logoColor=white)
![pytest](https://img.shields.io/badge/pytest-36_tests-312E81?style=for-the-badge&logo=pytest&logoColor=white)

![GitHub repo size](https://img.shields.io/github/repo-size/Om20An00/LLM-Gateway-with-Fallback-Routing?style=flat-square&color=6D28D9)
![GitHub last commit](https://img.shields.io/github/last-commit/Om20An00/LLM-Gateway-with-Fallback-Routing?style=flat-square&color=6D28D9)
![GitHub stars](https://img.shields.io/github/stars/Om20An00/LLM-Gateway-with-Fallback-Routing?style=flat-square&color=06B6D4)
![License](https://img.shields.io/badge/license-MIT-312E81?style=flat-square)

### 🔗 [**Swagger UI — localhost:8000/docs**](http://localhost:8000/docs) &nbsp;·&nbsp; [**Grafana — localhost:3000**](http://localhost:3000) &nbsp;·&nbsp; [**Jaeger — localhost:16686**](http://localhost:16686) &nbsp;·&nbsp; run it with one command below ⬇️

</div>

---

## 📖 About This Project

**Intelligent LLM Gateway** is a production-style **OpenAI-compatible gateway** built with **FastAPI**. It puts a single endpoint in front of **OpenAI, Anthropic, Groq and Ollama** and takes care of everything an application would otherwise reimplement per provider: **fallback routing, distributed rate limiting, caching, cost tracking and full observability**.

Point any OpenAI SDK at it by changing one line (`base_url`) and your app gains automatic failover, per-key budgets, live metrics and distributed traces.

> 🧪 **Zero-friction by design:** a built-in **mock provider** and an **in-memory store** mean the whole gateway runs with **no API keys and no infrastructure**. When you want the real thing, one command brings up **Redis + Prometheus + Grafana + Jaeger**.

---

## 🏗️ Architecture

```mermaid
%%{init: {'theme':'base','themeVariables':{'lineColor':'#7C3AED','fontFamily':'Inter, Segoe UI, sans-serif','clusterBkg':'#F5F3FF','clusterBorder':'#7C3AED','titleColor':'#1E1B4B'}}}%%
flowchart TB
  subgraph CLIENTS["Clients"]
    direction LR
    SDK["OpenAI SDK / curl / any app"]
    ADM["Admin / Swagger UI"]
  end

  subgraph GATEWAY["Intelligent LLM Gateway - FastAPI"]
    direction TB
    AUTH["1 - Auth<br/>SHA-256 hashed API keys<br/>admin vs user - model allow-lists"]
    ROUTE["2 - Routing engine<br/>priority - cheapest - latency - auto<br/>alias to provider chain"]
    RPM["3 - RPM limiter<br/>token bucket"]
    CACHE{"4 - Cache<br/>exact-match, TTL<br/>per-key scoped"}
    BUDGET["5 - Budget check<br/>monthly cap, HTTP 402"]
    TPM["6 - TPM reservation<br/>refunded if unused"]
    CALL["7 - Provider call<br/>retry + backoff + jitter<br/>circuit breaker"]
    FB["Fallback<br/>next provider in chain"]
    NORM["8 - Normalise response<br/>tokens x price = cost"]
    CTRL["Control plane - /admin<br/>keys - routes - chaos - analytics"]
  end

  subgraph PROVIDERS["Provider Layer"]
    direction LR
    OAI["OpenAI"]
    ANT["Anthropic"]
    GRQ["Groq"]
    OLL["Ollama"]
    MCK["Mock / Mock-backup"]
  end

  subgraph STATE["Shared State"]
    direction LR
    REDIS[("Redis<br/>limits - cache - spend<br/>Lua atomic scripts")]
    DB[("SQL DB<br/>batched usage log")]
  end

  subgraph OBS["Observability"]
    direction LR
    PROM["Prometheus<br/>/metrics"]
    GRAF["Grafana<br/>18-panel dashboard"]
    JAEG["Jaeger<br/>OTLP traces"]
  end

  SDK -->|Bearer key| AUTH
  ADM --> CTRL
  AUTH --> ROUTE --> RPM --> CACHE
  CACHE -->|hit| NORM
  CACHE -->|miss| BUDGET --> TPM --> CALL
  CALL -->|failure| FB
  FB --> CALL
  CALL ==> OAI
  CALL ==> ANT
  CALL ==> GRQ
  CALL ==> OLL
  CALL ==> MCK
  CALL --> NORM
  NORM -->|response + X-Gateway headers| SDK

  RPM -.-> REDIS
  TPM -.-> REDIS
  CACHE -.-> REDIS
  BUDGET -.-> REDIS
  NORM -.->|async batch| DB
  CTRL -.-> ROUTE
  CTRL -.->|chaos| MCK
  CTRL -.-> DB

  CALL -.->|metrics| PROM
  PROM --> GRAF
  GATEWAY -.->|OTLP| JAEG

  classDef edge fill:#EEF2FF,stroke:#4F46E5,color:#1E1B4B,stroke-width:1.5px;
  classDef core fill:#F5F3FF,stroke:#6D28D9,color:#1E1B4B,stroke-width:1.5px;
  classDef prov fill:#ECFEFF,stroke:#0891B2,color:#164E63,stroke-width:1.5px;
  classDef store fill:#FAF5FF,stroke:#7C3AED,color:#3B0764,stroke-width:1.5px;
  classDef obs fill:#CFFAFE,stroke:#06B6D4,color:#164E63,stroke-width:1.5px;
  class SDK,ADM edge;
  class AUTH,ROUTE,RPM,CACHE,BUDGET,TPM,CALL,FB,NORM,CTRL core;
  class OAI,ANT,GRQ,OLL,MCK prov;
  class REDIS,DB store;
  class PROM,GRAF,JAEG obs;
```

> **Reading the diagram:** every request walks the numbered pipeline **auth → route → RPM limit → cache → budget → TPM reservation → provider call → fallback → normalise → usage & cost**. Cache hits short-circuit straight to the response. Dotted lines are side effects (shared state, metrics, traces); thick lines are provider calls.

### 🔁 Failover in action

```mermaid
%%{init: {'theme':'base','themeVariables':{'actorBkg':'#EEF2FF','actorBorder':'#4F46E5','actorTextColor':'#1E1B4B','signalColor':'#7C3AED','noteBkgColor':'#ECFEFF','noteBorderColor':'#0891B2','noteTextColor':'#164E63'}}}%%
sequenceDiagram
  autonumber
  participant C as Client
  participant G as Gateway
  participant P1 as Primary provider
  participant P2 as Fallback provider
  C->>G: POST /v1/chat/completions (model = auto)
  G->>G: auth, route, rate limit, cache miss, budget
  G->>P1: attempt 1
  P1--xG: 5xx / timeout
  G->>P1: retry (exponential backoff + jitter)
  P1--xG: fails again, breaker records failure
  G->>P2: automatic fallback
  P2-->>G: completion + token usage
  G-->>C: 200 OK + X-Gateway-Provider, X-Gateway-Fallback
  Note over G,P1: Once the failure threshold is hit the circuit OPENS and the primary is skipped until it recovers
```

### 🔌 Circuit breaker state machine

```mermaid
%%{init: {'theme':'base','themeVariables':{'primaryColor':'#EEF2FF','primaryBorderColor':'#6D28D9','primaryTextColor':'#1E1B4B','lineColor':'#7C3AED','noteBkgColor':'#ECFEFF'}}}%%
stateDiagram-v2
  direction LR
  [*] --> CLOSED
  CLOSED --> OPEN: failure threshold reached (default 5)
  OPEN --> HALF_OPEN: recovery timeout (default 30 s)
  HALF_OPEN --> CLOSED: probe succeeds
  HALF_OPEN --> OPEN: probe fails
```

---

## 📸 Demo

<div align="center">

| Swagger UI — API Overview & Request Flow | Response Headers & OpenAI-Style Errors |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(656).png" width="430"/><br/><sub>Auto-generated OpenAPI 3.1 docs with the full request pipeline and curl quick start</sub> | <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(657).png" width="430"/><br/><sub>Every <code>X-Gateway-*</code> response header plus the full error-code catalogue (401 → 503)</sub> |

| Endpoint Catalogue — Data & Control Plane | `POST /v1/chat/completions` — Try It Out |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(658).png" width="430"/><br/><sub>Inference, API-key admin and usage analytics endpoints, all behind a single Authorize button</sub> | <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(659).png" width="430"/><br/><sub>Pipeline, streaming and caching rules documented inline, with an auto-routed example request</sub> |

| Grafana — Live Platform Overview | Grafana — Reliability, Spend & Cache |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(666).png" width="430"/><br/><sub>Requests/s, cache hit ratio, spend, fallbacks and rate-limit rejections, with P50/P95/P99 latency and gateway overhead</sub> | <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(675).png" width="430"/><br/><sub>Circuit-breaker state, provider error rate, fallback frequency, token consumption, estimated spend and cache lookups</sub> |

| Jaeger — Distributed Trace Search | Jaeger — Single Request Waterfall |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(669).png" width="430"/><br/><sub>Recent <code>llm-gateway</code> traces for <code>POST /v1/chat/completions</code> with latency scatter plot</sub> | <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(671).png" width="430"/><br/><sub>One request broken into spans: HTTP receive, <code>provider.call</code> and HTTP send</sub> |

| Prometheus — Per-Provider Throughput | Prometheus — Circuit Breaker State |
|:---:|:---:|
| <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(673).png" width="430"/><br/><sub><code>rate(gateway_llm_requests_total[1m])</code> by provider, showing traffic shifting between <code>mock</code> and <code>mock-backup</code></sub> | <img src="https://raw.githubusercontent.com/Om20An00/LLM-Gateway-with-Fallback-Routing/2491c1071c68e888a1eee683a26372fcaae7b324/Demo%20Pics/Screenshot%20(672).png" width="430"/><br/><sub><code>gateway_circuit_state</code> per provider as breakers trip and recover</sub> |

</div>

---

## ✨ Features

| Module | What's Implemented |
|---|---|
| **OpenAI-compatible API** | `/v1/chat/completions` (JSON + SSE streaming), `/v1/models`, `/v1/usage`; errors use the OpenAI envelope `{"error": {message, type, code, param, request_id, details}}` |
| **Authentication** | API keys (256-bit random, **SHA-256 hashed at rest**), admin vs user keys, per-key model allow-lists, revocation |
| **Rate limiting** | Per-key **token bucket** for requests/min **and** tokens/min with configurable burst, run as an atomic **Redis Lua** script; `429` + `Retry-After`; unused token reservations are refunded |
| **Routing** | Policies as live aliases: `priority`, `cheapest`, `latency` (EWMA) and `auto` (prompt-complexity classifier); `provider/model` pins a specific target; full CRUD via the admin API |
| **Reliability** | Per-provider retries with exponential backoff + jitter → **circuit breaker** (CLOSED / OPEN / HALF-OPEN) → **automatic fallback**; 4xx client errors are never retried |
| **Streaming rule** | Failures **before the first token** fall back transparently; **after the first token the gateway never switches provider** (no spliced answers), and a mid-stream failure surfaces as an `error` event |
| **Usage & cost** | Provider-reported tokens × price table, **monthly budget per key** (HTTP `402`), batched async usage log, analytics endpoint |
| **Caching** | Exact-match, TTL, per-key scoped, deterministic requests only (`temperature ≤ 0` by default); works for JSON and streams; explicit invalidation; `Cache-Control: no-cache` bypasses it |
| **Observability** | Prometheus metrics + **18-panel Grafana dashboard**, OpenTelemetry traces (OTLP → Jaeger), JSON logs correlated by `X-Request-ID` |
| **Chaos testing** | `PUT /admin/providers/{name}/chaos` takes a mock provider down, slows it, or fails streams mid-way |

### 📨 Response headers

Every response carries the gateway's decisions so clients can see exactly what happened:

`X-Request-ID` · `X-Cache` · `X-Gateway-Provider` · `X-Gateway-Model` · `X-Gateway-Policy` · `X-Gateway-Fallback` · `X-Gateway-Attempts` · `X-Gateway-Overhead-Ms` · `X-Gateway-Cost-USD` · `X-RateLimit-{Limit,Remaining}-{Requests,Tokens}` · `Retry-After` (429 / 503)

### 🚦 Error catalogue

| HTTP | `code` | Meaning |
|:---:|---|---|
| 401 | `missing_api_key` / `invalid_api_key` | Authentication failed |
| 402 | `budget_exceeded` | Monthly budget used up |
| 403 | `model_not_allowed` / `admin_required` | Authorisation failed |
| 404 | `model_not_found` | Unknown alias / model |
| 413 | `request_too_large` | Prompt exceeds the key's token-bucket capacity |
| 422 | `validation_error` | Malformed request |
| 429 | `rate_limit_exceeded` | RPM/TPM exceeded, see `Retry-After` |
| 502 | `all_providers_failed` | Whole fallback chain failed |
| 503 | `providers_unavailable` | All circuits open, see `Retry-After` |

---

## 🛠️ Tech Stack

<div align="center">

![Python](https://skillicons.dev/icons?i=py)
![FastAPI](https://skillicons.dev/icons?i=fastapi)
![Redis](https://skillicons.dev/icons?i=redis)
![SQLite](https://skillicons.dev/icons?i=sqlite)
![Postgres](https://skillicons.dev/icons?i=postgres)
![Docker](https://skillicons.dev/icons?i=docker)
![Prometheus](https://skillicons.dev/icons?i=prometheus)
![Grafana](https://skillicons.dev/icons?i=grafana)

</div>

---

## 🚀 Run It (3 Commands, No Accounts, No Cost)

**Requirements:** Python 3 and `pip`. Nothing else: no API keys, no Redis, no Docker.

```bash
git clone https://github.com/Om20An00/LLM-Gateway-with-Fallback-Routing.git
cd LLM-Gateway-with-Fallback-Routing

python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Open <http://localhost:8000/docs>, click **Authorize**, paste `sk-gw-demo-key`, and try `POST /v1/chat/completions`. Or from the terminal:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer sk-gw-demo-key" -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello!"}],"temperature":0}'
```

Use it from **any OpenAI SDK**, just change the `base_url`:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="sk-gw-demo-key")
print(client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Hi"}],
).choices[0].message.content)
```

### 🐳 Full stack (Redis, Prometheus, Grafana, Jaeger)

```bash
docker compose up --build
```

| What | URL | Login |
|---|---|---|
| ⚡ Gateway + Swagger UI | http://localhost:8000/docs | `sk-gw-demo-key` (admin: `sk-gw-admin-change-me`) |
| 📖 ReDoc | http://localhost:8000/redoc | – |
| 📊 Grafana (dashboard pre-loaded) | http://localhost:3000 | no login |
| 📈 Prometheus | http://localhost:9090 | – |
| 🔍 Jaeger traces | http://localhost:16686 | – |

OpenAPI spec: [`docs/openapi.json`](docs/openapi.json)

### 🧠 Real models, still free

| Option | Setup |
|---|---|
| **Ollama** (local, free) | Install from [ollama.com](https://ollama.com), run `ollama pull llama3.2:3b`, start the gateway. It auto-detects Ollama. |
| **Groq** (free tier) | Get a key at [console.groq.com](https://console.groq.com) and set `GROQ_API_KEY=...` in `.env` |
| **OpenAI / Anthropic** | Set `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` in `.env` (paid, optional) |

Copy `.env.example` to `.env` to configure. Providers without keys are simply skipped, and routing chains fall through to whatever is enabled.

---

## 🎬 Demo Script (≈ 2 minutes)

The fastest way to see everything: with the gateway running, open a second terminal and run

```bash
python -m scripts.demo
```

It walks through **auto-routing → caching → streaming → a provider outage → circuit breaker → fallback → recovery → rate limiting → budgets → analytics**. Prefer to drive it by hand? Try the resilience features yourself:

```bash
ADMIN="Authorization: Bearer sk-gw-admin-change-me"

# 1. take the primary mock provider down
curl -X PUT localhost:8000/admin/providers/mock/chaos -H "$ADMIN" -H "Content-Type: application/json" -d '{"down": true}'

# 2. requests still succeed (served by mock-backup); after 5 failures the circuit opens
curl -s localhost:8000/admin/providers -H "$ADMIN" | python -m json.tool | grep -E '"name"|"state"'

# 3. heal it: after the 30 s recovery timeout the breaker probes (HALF-OPEN) and closes
curl -X PUT localhost:8000/admin/providers/mock/chaos -H "$ADMIN" -H "Content-Type: application/json" -d '{}'
```

1. **Auto-routing:** send a simple and a complex prompt with `model: "auto"`; the complexity classifier picks different provider chains.
2. **Caching:** repeat a `temperature: 0` request and check the `X-Cache` response header and the cache panels in Grafana.
3. **Outage → fallback:** take `mock` down with the chaos endpoint; requests keep returning `200` via `mock-backup`, and `X-Gateway-Fallback` tells you so.
4. **Circuit breaker:** after the failure threshold the circuit opens; heal the provider and watch it go HALF-OPEN → CLOSED.
5. **Rate limiting & budgets:** hammer the endpoint for `429` + `Retry-After`; exhaust a key's monthly budget for `402`.
6. **Observe it all:** open **Grafana** (throughput, latency, fallbacks, spend), **Prometheus** (`gateway_circuit_state`) and **Jaeger** (per-request span waterfall).

---

## 🧭 Feature → Code Map

| Topic | Implementation |
|---|---|
| App factory, middleware, OpenAPI description | `app/main.py` |
| Request orchestration (limits → cache → retry/breaker/fallback → accounting) | `app/service.py` |
| Routing policies + prompt-complexity classifier | `app/router.py` |
| Circuit breaker state machine | `app/breaker.py` |
| RPM / TPM token-bucket limiter | `app/ratelimit.py` |
| Redis (Lua) + in-memory backends | `app/store.py` |
| Response cache | `app/cache.py` |
| Batched usage recorder + spend counters | `app/usage.py` |
| Providers: OpenAI / Groq / Ollama, Anthropic, Mock | `app/providers/` (`openai_compat`, `anthropic`, `mock`) |
| Data plane / control plane / ops endpoints | `app/routes/chat.py` · `admin.py` · `ops.py` |
| DB models + API-key auth | `app/db.py` · `app/security.py` |
| Observability stack | `observability/` · `docker-compose.yml` |
| Tests, demo and benchmark scripts | `tests/` · `scripts/` |

<details>
<summary><b>📂 Project layout</b></summary>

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

</details>

---

## ⚙️ Configuration

Everything is set via environment variables or `.env` (see [`.env.example`](.env.example)).

| Variable | Default | Meaning |
|---|---|---|
| `REDIS_URL` | *(empty → in-memory)* | Shared store for limits, cache and spend counters |
| `DATABASE_URL` | SQLite file | Any SQLAlchemy async URL (e.g. `postgresql+asyncpg://…`) |
| `ADMIN_API_KEY` / `DEMO_API_KEY` | dev defaults | **Change for any shared deployment** |
| `MAX_RETRIES`, `BREAKER_FAILURE_THRESHOLD`, `BREAKER_RECOVERY_TIMEOUT_S` | `2` / `5` / `30` | Reliability tuning |
| `CACHE_TTL_S`, `CACHE_MAX_TEMPERATURE` | `300` / `0.0` | Cache policy |
| `PRICING_OVERRIDES` | – | JSON price-table overrides (USD per 1M tokens) |

---

## ✅ Verify

```bash
pip install -r requirements-dev.txt
pytest -q                      # 36 tests: breaker, bucket, Lua script (fakeredis), auth, streaming, fallback, budgets…
python -m scripts.benchmark    # throughput, overhead, limiter correctness, cache ratio, failover → docs/BENCHMARKS.md
```

Measured results from a reference run are in [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md). Re-run the benchmark on your own machine and quote your own numbers. Sequence, state and ER diagrams plus the full design write-up live in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## 🌱 Design Decisions & Trade-offs (Interview Material)

- **Why never switch provider after the first token?** Once part of an answer has been streamed, switching would splice two models' outputs into one response. Pre-first-token failures fall back invisibly; mid-stream failures are reported honestly as an `error` event.
- **Why a Redis Lua token bucket?** Check-and-decrement has to be atomic across gateway instances. A single Lua script gives that without distributed locks, and an in-memory backend keeps the zero-infrastructure mode working.
- **Why limit both RPM and TPM?** Requests/min alone doesn't protect a provider budget; one huge prompt costs far more than many tiny ones. Token reservations that go unused are refunded.
- **Why cache only deterministic requests?** Exact-match caching is only correct when the same input should give the same output, so it applies at `temperature ≤ 0` by default, scoped per API key so tenants never share answers.
- **Why a circuit breaker on top of retries?** Retries absorb blips; the breaker stops hammering a provider that is actually down and lets traffic flow straight to the fallback until a HALF-OPEN probe succeeds.
- **Why batch the usage log?** Writing a DB row per request would sit on the hot path. Batching keeps gateway overhead low, at the cost of eventually-consistent spend enforcement.
- **Why does the limiter fail open?** If Redis is unreachable the gateway chooses availability over strictness. It's logged and observable.
- **Why a built-in mock provider with chaos controls?** It makes failure behaviour demonstrable and testable (outages, slowness, mid-stream failures) with no accounts, keys or spend.

### Known limitations (deliberate scope)

* Circuit-breaker state and the latency EWMA are **per instance** (limits, cache and spend are shared via Redis). Sharing breaker state is a natural next step.
* Spend enforcement is **eventually consistent**: usage is written in batches, so concurrent in-flight requests can overshoot a budget slightly.
* **Exact-match cache only**; semantic (embedding) caching is on the roadmap. Chat completions only (no tools/function-calling or embeddings yet).
* Prices are indicative list prices, not a billing source of truth. Token counts fall back to a 4-chars/token estimate when a provider reports none.
* The rate limiter **fails open** if Redis is unreachable (availability over strictness).

---

## 🧪 Troubleshooting

- **`401 missing_api_key` / `invalid_api_key`:** send `Authorization: Bearer sk-gw-demo-key` (or click **Authorize** in Swagger). Admin endpoints need the admin key, otherwise you get `403 admin_required`.
- **A provider never gets used:** providers without keys are skipped by design. Add the key to `.env`, or start Ollama locally and the gateway will auto-detect it.
- **Port already in use:** run `uvicorn app.main:app --port 8001` (or change the left side of the `ports:` mappings in `docker-compose.yml`).
- **Want shared limits/cache across instances?** Set `REDIS_URL`; leave it empty for the in-memory store.
- **Venv won't activate on Windows:** use `.venv\Scripts\activate` instead of `source .venv/bin/activate`.
- **No data in Grafana/Jaeger:** these only exist in the Docker Compose stack. Send a few requests (or run `python -m scripts.demo`) and refresh.

---

## 🔮 Roadmap

- [ ] Function/tool-calling passthrough
- [ ] Embeddings endpoint
- [ ] Semantic (embedding-based) cache
- [ ] Shared circuit-breaker state in Redis
- [ ] Postgres migrations with Alembic
- [ ] React admin UI
- [ ] Per-tenant dashboards

---

## 👤 Author

**Om** — [@Om20An00](https://github.com/Om20An00)

If this project helped or inspired you, a ⭐ on the repo is much appreciated. Licensed under the **MIT License**.

<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:06B6D4,50:6D28D9,100:1E1B4B&height=120&section=footer" />

</div>
