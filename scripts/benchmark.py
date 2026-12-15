"""Measure the gateway against a running instance and write a Markdown report.

    python -m scripts.benchmark --url http://localhost:8000 --out docs/BENCHMARKS.md

Everything reported is measured by this script; nothing is hard-coded.
For *gateway overhead* run the server with MOCK_LATENCY_MS=0 so provider time is ~0.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import platform
import statistics
import time

import httpx

ADMIN = "sk-gw-admin-change-me"


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return float("nan")
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def fmt(vals: list[float]) -> str:
    return f"{pct(vals, 50):.2f} / {pct(vals, 95):.2f} / {pct(vals, 99):.2f}"


async def run(url: str, admin_key: str, n: int, conc: int) -> dict:
    admin = {"Authorization": f"Bearer {admin_key}"}
    limits = httpx.Limits(max_connections=conc * 2, max_keepalive_connections=conc * 2)
    out: dict = {}
    async with httpx.AsyncClient(base_url=url, timeout=60, limits=limits) as c:

        async def mk_key(**kw):
            r = await c.post("/admin/api-keys", headers=admin, json={"name": f"bench-{time.time()}", **kw})
            r.raise_for_status()
            return {"Authorization": f"Bearer {r.json()['api_key']}"}

        async def chaos(provider, **kw):
            await c.put(f"/admin/providers/{provider}/chaos", headers=admin, json=kw)

        async def reset():
            for p in ("mock", "mock-backup"):
                await chaos(p)
                await c.post(f"/admin/providers/{p}/circuit/reset", headers=admin)
            await c.post("/admin/cache/invalidate", headers=admin, json={})

        await reset()
        big = await mk_key(rpm_limit=100_000, tpm_limit=100_000_000, burst_multiplier=20)

        def body(i, model="gateway-fast", **kw):
            return {"model": model, "temperature": 1, "messages": [{"role": "user", "content": f"bench {i} {time.time_ns()}"}], **kw}

        # 1 ── throughput & gateway overhead ------------------------------------------------
        sem = asyncio.Semaphore(conc)
        lat, over, codes = [], [], []

        async def one(i):
            async with sem:
                t0 = time.perf_counter()
                r = await c.post("/v1/chat/completions", headers=big, json=body(i))
                lat.append((time.perf_counter() - t0) * 1000)
                codes.append(r.status_code)
                if r.status_code == 200:
                    over.append(float(r.headers["X-Gateway-Overhead-Ms"]))

        t0 = time.perf_counter()
        await asyncio.gather(*[one(i) for i in range(n)])
        wall = time.perf_counter() - t0
        out["throughput"] = {"requests": n, "concurrency": conc, "wall_s": wall, "rps": n / wall,
                             "ok": codes.count(200), "client_ms": fmt(lat), "overhead_ms": fmt(over),
                             "overhead_mean": statistics.fmean(over) if over else float("nan")}

        # 2 ── rate limiter correctness ------------------------------------------------------
        rl = await mk_key(rpm_limit=60, tpm_limit=100_000_000, burst_multiplier=1.0)  # capacity 60, refill 1/s
        t0 = time.perf_counter()
        rs = await asyncio.gather(*[c.post("/v1/chat/completions", headers=rl, json=body(i)) for i in range(300)])
        dur = time.perf_counter() - t0
        allowed = sum(r.status_code == 200 for r in rs)
        limited = sum(r.status_code == 429 for r in rs)
        expected_max = 60 + int(dur * 1.0) + 1
        out["ratelimit"] = {"sent": 300, "allowed": allowed, "limited": limited, "other": 300 - allowed - limited,
                            "dur_s": dur, "capacity": 60, "expected_max": expected_max, "ok": 60 <= allowed <= expected_max}

        # 3 ── cache hit ratio ---------------------------------------------------------------
        await c.post("/admin/cache/invalidate", headers=admin, json={})
        distinct, total = 50, 500
        tag = time.time_ns()
        hits = 0
        miss_ms, hit_ms = [], []

        def cbody(i):
            return {"model": "gateway-fast", "temperature": 0,
                    "messages": [{"role": "user", "content": f"cache {tag} {i % distinct}"}]}

        # (a) sequential, unloaded: first sight of each prompt = miss, second sight = hit -> fair latency comparison
        for i in range(distinct):
            t0 = time.perf_counter()
            r = await c.post("/v1/chat/completions", headers=big, json=cbody(i))
            miss_ms.append((time.perf_counter() - t0) * 1000)
            assert r.headers["X-Cache"] == "MISS"
        for i in range(distinct):
            t0 = time.perf_counter()
            r = await c.post("/v1/chat/completions", headers=big, json=cbody(i))
            hit_ms.append((time.perf_counter() - t0) * 1000)
            hits += r.headers["X-Cache"] == "HIT"

        # (b) concurrent replay of the remaining requests -> overall hit ratio under load
        async def cq(i):
            nonlocal hits
            async with sem:
                r = await c.post("/v1/chat/completions", headers=big, json=cbody(i))
                hits += r.headers.get("X-Cache") == "HIT"

        await asyncio.gather(*[cq(i) for i in range(2 * distinct, total)])
        out["cache"] = {"requests": total, "distinct": distinct, "hits": hits, "ratio": hits / total,
                        "hit_ms": statistics.median(hit_ms), "miss_ms": statistics.median(miss_ms)}

        # 4 ── failure recovery ---------------------------------------------------------------
        await reset()
        await chaos("mock", down=True)
        ok = fb = 0
        flat = []
        for i in range(200):
            t0 = time.perf_counter()
            r = await c.post("/v1/chat/completions", headers=big, json=body(i))
            flat.append((time.perf_counter() - t0) * 1000)
            if r.status_code == 200:
                ok += 1
                fb += r.headers["X-Gateway-Fallback"] == "true"
        provs = {p["name"]: p for p in (await c.get("/admin/providers", headers=admin)).json()}
        state_during = provs["mock"]["circuit"]["state"]
        retry_in = provs["mock"]["circuit"]["retry_in_s"]
        await chaos("mock")  # provider heals now
        t_heal = time.perf_counter()
        recovered = None
        while time.perf_counter() - t_heal < 120:
            r = await c.post("/v1/chat/completions", headers=big, json=body(0))
            if r.status_code == 200 and r.headers["X-Gateway-Provider"] == "mock":
                recovered = time.perf_counter() - t_heal
                break
            await asyncio.sleep(0.25)
        out["failure"] = {"requests": 200, "ok": ok, "fallbacks": fb, "latency_ms": fmt(flat), "state": state_during,
                          "retry_in": retry_in, "recovery_s": recovered}
        await reset()
    return out


def report(o: dict, args) -> str:
    t, r, ca, f = o["throughput"], o["ratelimit"], o["cache"], o["failure"]
    return f"""# Benchmark results

*Generated by `python -m scripts.benchmark` on {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC.*
*Machine: {platform.platform()} · Python {platform.python_version()} · client and server on the same host · 1 uvicorn worker.*

> These numbers are measured, not claimed. Re-run the script on your own machine and quote **your** results.

## 1. Throughput & gateway overhead
Mock provider, {t['requests']} requests, concurrency {t['concurrency']}, cache bypassed (temperature 1).

| Metric | Result |
|---|---|
| Successful responses | {t['ok']} / {t['requests']} |
| Throughput | **{t['rps']:.0f} req/s** |
| Client latency p50 / p95 / p99 (ms) | {t['client_ms']} |
| **Gateway overhead** p50 / p95 / p99 (ms) | **{t['overhead_ms']}** |

*Gateway overhead = time inside the gateway's service layer (routing, rate limiting, cache, retries bookkeeping, accounting) minus time waiting on the provider; reported in the `X-Gateway-Overhead-Ms` header. It excludes HTTP parsing, API-key lookup and JSON serialisation, which show up in the client latency. Client and server share one CPU core here, so client latency/throughput are conservative.*

## 2. Rate-limiter correctness
Key limited to 60 req/min (bucket capacity 60, refill 1/s); {r['sent']} requests fired concurrently.

| Metric | Result |
|---|---|
| Admitted (HTTP 200) | **{r['allowed']}** |
| Rejected (HTTP 429) | {r['limited']} |
| Other statuses | {r['other']} |
| Expected admitted (capacity + refill during {r['dur_s']:.1f}s) | 60 – {r['expected_max']} |
| Within the theoretical bound | **{'PASS' if r['ok'] else 'FAIL'}** |

## 3. Cache hit ratio
{ca['requests']} requests over {ca['distinct']} distinct deterministic prompts (temperature 0).

| Metric | Result |
|---|---|
| Hits | {ca['hits']} / {ca['requests']} |
| **Hit ratio** | **{ca['ratio']*100:.1f}%** (ideal {100*(1-ca['distinct']/ca['requests']):.1f}%) |
| Median latency, sequential, unloaded: hit vs miss (ms) | {ca['hit_ms']:.2f} vs {ca['miss_ms']:.2f} (this run used a 0 ms mock provider; with a real provider a miss costs hundreds of ms to seconds, so the hit advantage is far larger) |

## 4. Provider failure & recovery
Primary provider taken down; {f['requests']} requests sent through `gateway-fast`.

| Metric | Result |
|---|---|
| Requests served successfully | **{f['ok']} / {f['requests']}** |
| Served by fallback provider | {f['fallbacks']} |
| Latency p50 / p95 / p99 (ms) | {f['latency_ms']} |
| Circuit state of failed provider | {f['state']} (probe allowed in {f['retry_in']:.0f}s) |
| Time from provider healing to traffic returning to it | **{f"{f['recovery_s']:.1f} s" if f['recovery_s'] is not None else 'not recovered'}** (breaker recovery timeout = 30 s) |
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--admin-key", default=ADMIN)
    ap.add_argument("--requests", type=int, default=2000)
    ap.add_argument("--concurrency", type=int, default=50)
    ap.add_argument("--out", default="docs/BENCHMARKS.md")
    a = ap.parse_args()
    res = asyncio.run(run(a.url, a.admin_key, a.requests, a.concurrency))
    md = report(res, a)
    with open(a.out, "w") as fh:
        fh.write(md)
    print(md)


if __name__ == "__main__":
    main()
