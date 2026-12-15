import json

from tests.conftest import ADMIN, BODY, DEMO, chaos, chat, make_settings, new_key, settle


def sse_events(resp):
    out = []
    for line in resp.iter_lines():
        if line.startswith("data: "):
            out.append(line[6:])
    return out


# ───────────── auth / basics ─────────────
def test_auth_required_and_admin_protected(client):
    assert client.post("/v1/chat/completions", json=BODY).status_code == 401
    bad = client.post("/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "invalid_api_key"
    assert client.get("/admin/providers", headers=DEMO).status_code == 403
    assert client.get("/admin/providers", headers=ADMIN).status_code == 200


def test_openai_compatible_response_shape(client):
    r = chat(client)
    assert r.status_code == 200
    d = r.json()
    assert d["object"] == "chat.completion" and d["choices"][0]["message"]["role"] == "assistant"
    assert d["usage"]["total_tokens"] == d["usage"]["prompt_tokens"] + d["usage"]["completion_tokens"]
    assert d["gateway"]["provider"] == "mock" and d["gateway"]["cost_usd"] > 0
    assert r.headers["X-Gateway-Provider"] == "mock" and r.headers["X-Request-ID"] == d["gateway"]["request_id"]
    assert "X-RateLimit-Remaining-Requests" in r.headers


def test_validation_and_unknown_model_use_error_envelope(client):
    r = client.post("/v1/chat/completions", json={"model": "auto", "messages": []}, headers=DEMO)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    r = chat(client, model="does-not-exist")
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"


def test_models_endpoint_lists_aliases_and_models(client):
    ids = {m["id"] for m in client.get("/v1/models", headers=DEMO).json()["data"]}
    assert {"auto", "gateway-fast", "gateway-smart", "mock/mock-small"} <= ids


# ───────────── streaming ─────────────
def test_streaming_matches_non_streaming(client):
    full = chat(client, model="gateway-fast").json()["choices"][0]["message"]["content"]
    with client.stream("POST", "/v1/chat/completions", json={**BODY, "model": "gateway-fast", "stream": True, "temperature": 1},
                       headers=DEMO) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        ev = sse_events(r)
    assert ev[-1] == "[DONE]"
    chunks = [json.loads(e) for e in ev[:-1]]
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    assert text == full
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop" and chunks[-1]["usage"]["completion_tokens"] > 0


def test_stream_fallback_before_first_token_is_transparent(client):
    chaos(client, "mock", down=True)
    with client.stream("POST", "/v1/chat/completions", json={**BODY, "model": "gateway-fast", "stream": True}, headers=DEMO) as r:
        assert r.status_code == 200
        assert r.headers["X-Gateway-Provider"] == "mock-backup" and r.headers["X-Gateway-Fallback"] == "true"
        ev = sse_events(r)
    assert ev[-1] == "[DONE]" and "error" not in ev[-2]


def test_stream_never_switches_provider_after_first_token(client):
    chaos(client, "mock", midstream_failure_rate=1.0)
    with client.stream("POST", "/v1/chat/completions", json={**BODY, "model": "gateway-fast", "stream": True}, headers=DEMO) as r:
        assert r.headers["X-Gateway-Provider"] == "mock"
        ev = sse_events(r)
    assert ev[-1] == "[DONE]"
    err = json.loads(ev[-2])["error"]
    assert err["code"] == "stream_interrupted"
    text = "".join(json.loads(e)["choices"][0]["delta"].get("content", "") for e in ev[:-2])
    assert "[mock/" in text and "mock-backup" not in text  # partial answer from ONE model only


# ───────────── reliability ─────────────
def test_fallback_to_backup_provider(client):
    chaos(client, "mock", down=True)
    d = chat(client, model="gateway-fast").json()
    assert d["gateway"]["provider"] == "mock-backup" and d["gateway"]["fallback_used"] is True
    assert "mock" in d["gateway"]["failed_providers"] and d["gateway"]["attempts"] >= 2


def test_circuit_opens_skips_provider_then_recovers(client):
    chaos(client, "mock", down=True)
    for i in range(3):  # threshold = 3 consecutive failures
        chat(client, model="gateway-fast", messages=[{"role": "user", "content": f"q{i}"}])
    prov = {p["name"]: p for p in client.get("/admin/providers", headers=ADMIN).json()}
    assert prov["mock"]["circuit"]["state"] == "open"
    d = chat(client, model="gateway-fast", messages=[{"role": "user", "content": "after open"}]).json()
    assert d["gateway"]["attempts"] == 1 and d["gateway"]["provider"] == "mock-backup"  # mock skipped without a call
    chaos(client, "mock")  # heal the provider
    import time; time.sleep(0.4)  # recovery timeout (0.3s) -> HALF_OPEN
    d = chat(client, model="gateway-fast", messages=[{"role": "user", "content": "probe"}]).json()
    assert d["gateway"]["provider"] == "mock" and d["gateway"]["fallback_used"] is False
    prov = {p["name"]: p for p in client.get("/admin/providers", headers=ADMIN).json()}
    assert prov["mock"]["circuit"]["state"] == "closed"


def test_all_providers_down_returns_502_then_503(client):
    for p in ("mock", "mock-backup"):
        chaos(client, p, down=True)
    r = chat(client, model="gateway-fast")
    assert r.status_code == 502 and r.json()["error"]["code"] == "all_providers_failed"
    assert {f["provider"] for f in r.json()["error"]["details"]} == {"mock", "mock-backup"}
    for i in range(2):
        chat(client, model="gateway-fast", messages=[{"role": "user", "content": f"x{i}"}])
    r = chat(client, model="gateway-fast", messages=[{"role": "user", "content": "now open"}])
    assert r.status_code == 503 and r.json()["error"]["code"] == "providers_unavailable" and "Retry-After" in r.headers


def test_pinned_model_has_no_fallback(client):
    chaos(client, "mock", down=True)
    r = chat(client, model="mock/mock-small")
    assert r.status_code == 502 and all(f["provider"] == "mock" for f in r.json()["error"]["details"])


def test_circuit_manual_reset(client):
    chaos(client, "mock", down=True)
    for i in range(3):
        chat(client, model="gateway-fast", messages=[{"role": "user", "content": f"q{i}"}])
    r = client.post("/admin/providers/mock/circuit/reset", headers=ADMIN)
    assert r.json()["circuit"]["state"] == "closed"


# ───────────── rate limiting / budget ─────────────
def test_rpm_limit_returns_429_with_retry_after(client):
    h = new_key(client, rpm_limit=3, tpm_limit=1_000_000)
    codes = [chat(client, headers=h, messages=[{"role": "user", "content": f"m{i}"}]).status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    r = chat(client, headers=h)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1 and r.json()["error"]["code"] == "rate_limit_exceeded"


def test_burst_multiplier_allows_larger_burst(client):
    h = new_key(client, rpm_limit=2, tpm_limit=1_000_000, burst_multiplier=3.0)
    codes = [chat(client, headers=h, messages=[{"role": "user", "content": f"m{i}"}]).status_code for i in range(8)]
    assert codes.count(200) == 6


def test_tpm_limit_and_oversized_request(client):
    h = new_key(client, rpm_limit=1000, tpm_limit=100)
    big = chat(client, headers=h, max_tokens=5000)
    assert big.status_code == 413 and big.json()["error"]["code"] == "request_too_large"
    # max_tokens=50 -> mock truncates at exactly 50 tokens, so the reservation is fully consumed (no refund)
    ok = chat(client, headers=h, max_tokens=50)
    assert ok.status_code == 200
    r = chat(client, headers=h, max_tokens=50, messages=[{"role": "user", "content": "another"}])
    assert r.status_code == 429 and "Retry-After" in r.headers and r.json()["error"]["code"] == "rate_limit_exceeded"


def test_unused_token_reservation_is_refunded(client):
    h = new_key(client, rpm_limit=1000, tpm_limit=600)
    # reserves ~300 tokens but the mock only emits ~60 -> the difference is returned to the bucket
    for i in range(4):
        assert chat(client, headers=h, max_tokens=300, messages=[{"role": "user", "content": f"q{i}"}]).status_code == 200


def test_monthly_budget_enforced_with_402(client):
    h = new_key(client, monthly_budget_usd=0.00001)
    assert chat(client, headers=h, model="mock/mock-large", max_tokens=200).status_code == 200
    settle()
    r = chat(client, headers=h, model="mock/mock-large", messages=[{"role": "user", "content": "again"}])
    assert r.status_code == 402 and r.json()["error"]["code"] == "budget_exceeded"


def test_model_allow_list(client):
    h = new_key(client, allowed_models=["gateway-*"])
    assert chat(client, headers=h, model="gateway-fast").status_code == 200
    r = chat(client, headers=h, model="mock/mock-large")
    assert r.status_code == 403 and r.json()["error"]["code"] == "model_not_allowed"


def test_revoked_key_stops_working(client):
    r = client.post("/admin/api-keys", json={"name": "tmp"}, headers=ADMIN).json()
    h = {"Authorization": f"Bearer {r['api_key']}"}
    assert chat(client, headers=h).status_code == 200
    assert client.delete(f"/admin/api-keys/{r['id']}", headers=ADMIN).status_code == 204
    assert chat(client, headers=h).status_code == 401


# ───────────── caching ─────────────
def test_cache_hit_miss_bypass_and_invalidation(client):
    first, second = chat(client), chat(client)
    assert first.headers["X-Cache"] == "MISS" and second.headers["X-Cache"] == "HIT"
    assert second.json()["gateway"]["cost_usd"] == 0 and second.json()["choices"] == first.json()["choices"]
    assert chat(client, temperature=1).headers["X-Cache"] == "BYPASS"
    nc = client.post("/v1/chat/completions", json=BODY, headers={**DEMO, "Cache-Control": "no-cache"})
    assert nc.headers["X-Cache"] == "BYPASS"
    assert client.post("/admin/cache/invalidate", json={}, headers=ADMIN).json()["deleted"] >= 1
    assert chat(client).headers["X-Cache"] == "MISS"


def test_cache_is_scoped_per_api_key(client):
    other = new_key(client)
    chat(client)
    assert chat(client, headers=other).headers["X-Cache"] == "MISS"


def test_cached_response_replays_as_stream(client):
    chat(client, model="gateway-fast")
    with client.stream("POST", "/v1/chat/completions", json={**BODY, "model": "gateway-fast", "stream": True}, headers=DEMO) as r:
        assert r.headers["X-Cache"] == "HIT"
        assert sse_events(r)[-1] == "[DONE]"


# ───────────── routing ─────────────
def test_auto_routing_classifies_prompts(client):
    simple = chat(client, model="auto", messages=[{"role": "user", "content": "Sentiment of 'great!'?"}]).json()["gateway"]
    cplx = chat(client, model="auto", messages=[{"role": "user", "content": "Analyze the trade-offs of Raft vs Paxos."}]).json()["gateway"]
    assert "simple" in simple["route_reason"] and simple["model"] == "mock-small"
    assert "complex" in cplx["route_reason"] and cplx["model"] == "mock-large"


def test_cheapest_strategy_orders_by_cost(client):
    g = chat(client, model="gateway-cheap").json()["gateway"]
    assert g["provider"] == "mock" and g["model"] == "mock-small"   # cheaper than mock-backup


def test_custom_routing_policy_becomes_alias(client):
    pol = {"name": "backup-first", "strategy": "priority",
           "targets": [{"provider": "mock-backup", "model": "mock-backup"}, {"provider": "mock", "model": "mock-small"}]}
    assert client.post("/admin/routing-policies", json=pol, headers=ADMIN).status_code == 201
    assert client.post("/admin/routing-policies", json=pol, headers=ADMIN).status_code == 409
    assert chat(client, model="backup-first").json()["gateway"]["provider"] == "mock-backup"
    pol["targets"].reverse()
    assert client.put("/admin/routing-policies/backup-first", json=pol, headers=ADMIN).status_code == 200
    assert chat(client, model="backup-first", messages=[{"role": "user", "content": "v2"}]).json()["gateway"]["provider"] == "mock"
    bad = {**pol, "name": "bad", "targets": [{"provider": "nope", "model": "x"}]}
    assert client.post("/admin/routing-policies", json=bad, headers=ADMIN).status_code == 422
    assert client.delete("/admin/routing-policies/backup-first", headers=ADMIN).status_code == 204
    assert chat(client, model="backup-first").status_code == 404


def test_bare_model_name_gets_default_chain_fallback(client):
    chaos(client, "mock", down=True)
    d = chat(client, model="mock-small").json()
    assert d["gateway"]["fallback_used"] is True and d["gateway"]["provider"] == "mock-backup"


# ───────────── usage / ops ─────────────
def test_usage_analytics_and_self_service_usage(client):
    h = new_key(client)
    chat(client, headers=h); chat(client, headers=h)  # miss + hit
    chaos(client, "mock", down=True)
    chat(client, headers=h, model="gateway-fast", messages=[{"role": "user", "content": "fb"}])
    settle()
    rep = client.get("/admin/usage", headers=ADMIN).json()
    assert rep["totals"]["requests"] >= 3 and rep["totals"]["cache_hits"] >= 1 and rep["totals"]["fallbacks"] >= 1
    assert {b["key"] for b in rep["by_provider"]} >= {"mock", "mock-backup"}
    me = client.get("/v1/usage", headers=h).json()
    assert me["requests_this_month"] == 3 and me["spend_this_month_usd"] > 0


def test_ops_endpoints(client):
    assert client.get("/health").json() == {"status": "ok"}
    ready = client.get("/ready").json()
    assert ready["status"] == "ready" and "mock" in ready["providers"]
    chat(client)
    m = client.get("/metrics").text
    for name in ("gateway_llm_requests_total", "gateway_overhead_seconds_bucket", "gateway_circuit_state",
                 "gateway_cache_requests_total", "gateway_tokens_total", "gateway_cost_usd_total"):
        assert name in m


def test_request_id_is_propagated(client):
    r = client.post("/v1/chat/completions", json=BODY, headers={**DEMO, "X-Request-ID": "trace-me-123"})
    assert r.headers["X-Request-ID"] == "trace-me-123" and r.json()["gateway"]["request_id"] == "trace-me-123"


def test_openapi_document_is_rich(client):
    spec = client.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"
    post = spec["paths"]["/v1/chat/completions"]["post"]
    assert set(post["responses"]) >= {"200", "401", "402", "429", "502", "503"}
    assert "text/event-stream" in post["responses"]["200"]["content"]
    assert len(post["requestBody"]["content"]["application/json"]["examples"]) >= 4
    assert {t["name"] for t in spec["tags"]} >= {"Inference", "Operations", "Admin · Routing"}
