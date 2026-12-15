"""Exercises the real Lua token bucket against fakeredis (skipped if fakeredis[lua] isn't installed)."""
import asyncio

import pytest

fakeredis = pytest.importorskip("fakeredis")
pytest.importorskip("lupa")

from app.store import RedisStore  # noqa: E402


def test_lua_token_bucket_is_atomic_under_concurrency():
    async def run():
        store = RedisStore(fakeredis.FakeAsyncRedis(decode_responses=True))
        # 200 concurrent callers fight over a 30-token bucket (refill is negligible during the test).
        results = await asyncio.gather(*[store.take("rl:test", 30, 0.0001, 1) for _ in range(200)])
        assert sum(r.allowed for r in results) == 30
        denied = next(r for r in results if not r.allowed)
        assert denied.retry_after > 0
        await store.refund("rl:test", 30, 5)
        assert (await store.take("rl:test", 30, 0.0001, 5)).allowed
        await store.set("cache:1:x", "v", ttl=60)
        assert await store.get("cache:1:x") == "v"
        assert await store.delete_prefix("cache:") == 1
        assert await store.incrbyfloat("spend:1", 0.5, only_if_exists=True) is None
        assert await store.incrbyfloat("spend:1", 0.5, ttl=60) == 0.5

    asyncio.run(run())
