"""Guided tour of every gateway feature against a running server.

    python -m scripts.demo                # default http://localhost:8000
    python -m scripts.demo --url http://localhost:8000
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

ADMIN_KEY, DEMO_KEY = "sk-gw-admin-change-me", "sk-gw-demo-key"
B, G, Y, R, C, X = "\033[1m", "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[0m"


def step(n: int, title: str) -> None:
    print(f"\n{B}{C}━━ {n}. {title}{X}")


def show(label: str, value) -> None:
    print(f"   {label:<22}{value}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--admin-key", default=ADMIN_KEY)
    ap.add_argument("--demo-key", default=DEMO_KEY)
    a = ap.parse_args()
    admin = {"Authorization": f"Bearer {a.admin_key}"}
    demo = {"Authorization": f"Bearer {a.demo_key}"}
    c = httpx.Client(base_url=a.url, timeout=60)

    try:
        c.get("/health").raise_for_status()
    except Exception:
        print(f"{R}Gateway not reachable at {a.url}. Start it with: uvicorn app.main:app{X}")
        return 1

    def chat(model="auto", content="Hello!", headers=demo, **kw):
        return c.post("/v1/chat/completions", headers=headers,
                      json={"model": model, "messages": [{"role": "user", "content": content}], **kw})

    def providers():
        return {p["name"]: p for p in c.get("/admin/providers", headers=admin).json()}

    # clean slate so the demo is repeatable
    for p in ("mock", "mock-backup"):
        c.put(f"/admin/providers/{p}/chaos", headers=admin, json={})
        c.post(f"/admin/providers/{p}/circuit/reset", headers=admin)
    c.post("/admin/cache/invalidate", headers=admin, json={})

    step(1, "OpenAI-compatible request, auto-routed")
    r = chat("auto", "Is the sentiment of 'I love it!' positive?", temperature=0)
    g = r.json()["gateway"]
    show("answer", r.json()["choices"][0]["message"]["content"][:70] + "…")
    show("routed to", f"{g['provider']}/{g['model']}")
    show("why", g["route_reason"][:90])
    show("cost / overhead", f"${g['cost_usd']:.6f} / {g['overhead_ms']} ms")

    step(2, "Complex prompt takes the 'smart' chain")
    g = chat("auto", "Analyze the trade-offs between token bucket and sliding window rate limiting.", temperature=0).json()["gateway"]
    show("routed to", f"{g['provider']}/{g['model']}")
    show("why", g["route_reason"][:90])

    step(3, "Exact-match cache (temperature=0)")
    q = f"cache demo {time.time()}"
    r1, r2 = chat("gateway-fast", q, temperature=0), chat("gateway-fast", q, temperature=0)
    show("1st request", f"X-Cache: {r1.headers['X-Cache']}  ({r1.json()['gateway']['latency_ms']} ms, ${r1.json()['gateway']['cost_usd']:.6f})")
    show("2nd request", f"X-Cache: {r2.headers['X-Cache']}  ({r2.json()['gateway']['latency_ms']} ms, ${r2.json()['gateway']['cost_usd']:.6f})")

    step(4, "Streaming (SSE)")
    print("   ", end="")
    t0, ttft = time.perf_counter(), None
    with c.stream("POST", "/v1/chat/completions", headers=demo,
                  json={"model": "gateway-fast", "stream": True, "messages": [{"role": "user", "content": f"stream {time.time()}"}]}) as r:
        for line in r.iter_lines():
            if line.startswith("data: ") and line != "data: [DONE]":
                d = json.loads(line[6:])
                tok = (d["choices"][0]["delta"] or {}).get("content", "")
                if tok and ttft is None:
                    ttft = time.perf_counter() - t0
                print(tok, end="", flush=True)
    print(f"\n   {Y}time to first token: {ttft*1000:.0f} ms{X}")

    step(5, "Provider outage -> retries -> circuit breaker -> fallback")
    c.put("/admin/providers/mock/chaos", headers=admin, json={"down": True})
    show("injected", "provider 'mock' is DOWN")
    for i in range(1, 5):
        r = chat("gateway-fast", f"outage request {i} {time.time()}")
        g = r.json()["gateway"]
        state = providers()["mock"]["circuit"]["state"]
        print(f"   req {i}: HTTP {r.status_code}  served_by={G}{g['provider']}{X}  fallback={g['fallback_used']}  "
              f"attempts={g['attempts']}  circuit[mock]={Y}{state}{X}")

    step(6, "Recovery: provider heals, breaker probes (HALF-OPEN) and closes")
    c.put("/admin/providers/mock/chaos", headers=admin, json={})
    wait = providers()["mock"]["circuit"]["retry_in_s"]
    show("circuit", f"OPEN, probe allowed in {wait:.0f}s (waiting…)")
    time.sleep(wait + 0.5)
    r = chat("gateway-fast", f"probe {time.time()}")
    show("probe served by", f"{r.json()['gateway']['provider']}  -> circuit[mock]={providers()['mock']['circuit']['state']}")

    step(7, "Rate limiting (token bucket): key with 5 req/min")
    k = c.post("/admin/api-keys", headers=admin, json={"name": f"demo-rl-{int(time.time())}", "rpm_limit": 5}).json()
    kh = {"Authorization": f"Bearer {k['api_key']}"}
    codes = [chat("gateway-fast", f"rl {i} {time.time()}", headers=kh, temperature=1).status_code for i in range(8)]
    show("status codes", " ".join(f"{G if s == 200 else R}{s}{X}" for s in codes))
    r = chat("gateway-fast", "again", headers=kh)
    show("Retry-After", f"{r.headers.get('Retry-After')}s   {r.json()['error']['message']}")

    step(8, "Monthly budget enforcement")
    k = c.post("/admin/api-keys", headers=admin, json={"name": f"demo-budget-{int(time.time())}", "monthly_budget_usd": 0.00005}).json()
    kh = {"Authorization": f"Bearer {k['api_key']}"}
    r1 = chat("mock/mock-large", "spend money " + str(time.time()), headers=kh, max_tokens=100)
    time.sleep(0.8)
    r2 = chat("mock/mock-large", "spend more " + str(time.time()), headers=kh)
    show("request 1", f"HTTP {r1.status_code} (cost ${r1.json()['gateway']['cost_usd']:.6f})")
    show("request 2", f"HTTP {r2.status_code} -> {r2.json()['error']['code']}")

    step(9, "Usage analytics")
    u = c.get("/admin/usage", headers=admin).json()["totals"]
    show("requests", u["requests"])
    show("cache hits", u["cache_hits"])
    show("fallbacks", u["fallbacks"])
    show("tokens", f"{u['prompt_tokens']} in / {u['completion_tokens']} out")
    show("estimated spend", f"${u['cost_usd']:.6f}")

    print(f"\n{B}{G}Done.{X} Explore: {a.url}/docs (Swagger) · {a.url}/redoc · {a.url}/metrics")
    return 0


if __name__ == "__main__":
    sys.exit(main())
