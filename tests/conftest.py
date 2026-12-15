import os

os.environ["OTEL_ENABLED"] = "false"  # must be set before app.main is imported
os.environ["LOG_JSON"] = "false"
os.environ["LOG_LEVEL"] = "WARNING"

import time  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

ADMIN = {"Authorization": "Bearer sk-gw-admin-test"}
DEMO = {"Authorization": "Bearer sk-gw-demo-test"}
BODY = {"model": "mock/mock-small", "messages": [{"role": "user", "content": "hi there"}], "temperature": 0}


def make_settings(tmp_path, **over) -> Settings:
    base = dict(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/test.db", redis_url=None, admin_api_key="sk-gw-admin-test",
        demo_api_key="sk-gw-demo-test", mock_latency_ms=0, retry_backoff_base_s=0.0, retry_backoff_max_s=0.0,
        usage_flush_interval_s=0.01, otel_enabled=False, ollama_enabled="false", log_json=False, log_level="WARNING",
        breaker_failure_threshold=3, breaker_recovery_timeout_s=0.3, default_rpm=1000, default_tpm=1_000_000,
        _env_file=None,
    )
    base.update(over)
    return Settings(**base)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        yield c


def new_key(client, **kw) -> dict:
    r = client.post("/admin/api-keys", json={"name": "t", **kw}, headers=ADMIN)
    assert r.status_code == 201, r.text
    d = r.json()
    return {"Authorization": f"Bearer {d['api_key']}"}


def chat(client, headers=DEMO, **kw):
    return client.post("/v1/chat/completions", json={**BODY, **kw}, headers=headers)


def chaos(client, provider, **kw):
    r = client.put(f"/admin/providers/{provider}/chaos", json=kw, headers=ADMIN)
    assert r.status_code == 200, r.text


def settle():
    time.sleep(0.15)  # let the batched usage recorder flush
