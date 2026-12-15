"""Key/value + token-bucket store with two interchangeable backends.

* ``RedisStore``  – shared across gateway replicas. The token bucket runs as a Lua script so that
  refill + consume is a single atomic step, and it uses Redis' own ``TIME`` so replicas with skewed
  clocks still agree.
* ``MemoryStore`` – zero-setup default for local development (single process).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, NamedTuple, Protocol

log = logging.getLogger("gateway.store")


class BucketResult(NamedTuple):
    allowed: bool
    remaining: float
    retry_after: float


class Store(Protocol):
    backend: str

    async def get(self, key: str) -> str | None: ...
    async def set(self, key: str, value: str, ttl: float | None = None) -> None: ...
    async def incrbyfloat(
        self, key: str, amount: float, ttl: float | None = None, only_if_exists: bool = False
    ) -> float | None: ...
    async def delete_prefix(self, prefix: str) -> int: ...
    async def take(self, key: str, capacity: float, rate: float, cost: float) -> BucketResult: ...
    async def refund(self, key: str, capacity: float, amount: float) -> None: ...
    async def ping(self) -> bool: ...
    async def close(self) -> None: ...


TOKEN_BUCKET_LUA = """
local capacity = tonumber(ARGV[1])
local rate     = tonumber(ARGV[2])
local cost     = tonumber(ARGV[3])
local t   = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local data   = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts     = tonumber(data[2])
if tokens == nil then
  tokens = capacity
  ts = now
end
local elapsed = math.max(0, now - ts) / 1000
tokens = math.min(capacity, tokens + elapsed * rate)
local allowed = 0
local retry = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry = (cost - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', KEYS[1], math.ceil((capacity / rate) * 1000) + 1000)
return {allowed, tostring(tokens), tostring(retry)}
"""

REFUND_LUA = """
local capacity = tonumber(ARGV[1])
local amount   = tonumber(ARGV[2])
local tokens = tonumber(redis.call('HGET', KEYS[1], 'tokens'))
if tokens == nil then return '0' end
tokens = math.min(capacity, tokens + amount)
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens))
return tostring(tokens)
"""


class MemoryStore:
    backend = "memory"

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_entries: int = 20_000):
        self._clock = clock
        self._kv: dict[str, tuple[str, float | None]] = {}
        self._buckets: dict[str, list[float]] = {}
        self._max = max_entries
        self._lock = asyncio.Lock()

    def _live(self, key: str) -> str | None:
        item = self._kv.get(key)
        if item is None:
            return None
        value, exp = item
        if exp is not None and exp <= self._clock():
            del self._kv[key]
            return None
        return value

    def _prune(self) -> None:
        if len(self._kv) <= self._max:
            return
        now = self._clock()
        for k in [k for k, (_, e) in self._kv.items() if e is not None and e <= now]:
            del self._kv[k]
        while len(self._kv) > self._max:  # drop oldest inserted
            self._kv.pop(next(iter(self._kv)))

    async def get(self, key: str) -> str | None:
        return self._live(key)

    async def set(self, key: str, value: str, ttl: float | None = None) -> None:
        self._kv[key] = (value, self._clock() + ttl if ttl else None)
        self._prune()

    async def incrbyfloat(self, key, amount, ttl=None, only_if_exists=False):
        cur = self._live(key)
        if cur is None and only_if_exists:
            return None
        new = (float(cur) if cur is not None else 0.0) + amount
        exp = self._kv[key][1] if cur is not None else (self._clock() + ttl if ttl else None)
        self._kv[key] = (repr(new), exp)
        return new

    async def delete_prefix(self, prefix: str) -> int:
        keys = [k for k in self._kv if k.startswith(prefix)]
        for k in keys:
            del self._kv[k]
        return len(keys)

    async def take(self, key: str, capacity: float, rate: float, cost: float) -> BucketResult:
        async with self._lock:
            now = self._clock()
            tokens, ts = self._buckets.get(key, [capacity, now])
            tokens = min(capacity, tokens + max(0.0, now - ts) * rate)
            if tokens >= cost:
                tokens -= cost
                self._buckets[key] = [tokens, now]
                return BucketResult(True, tokens, 0.0)
            self._buckets[key] = [tokens, now]
            return BucketResult(False, tokens, (cost - tokens) / rate)

    async def refund(self, key: str, capacity: float, amount: float) -> None:
        async with self._lock:
            if key in self._buckets:
                self._buckets[key][0] = min(capacity, self._buckets[key][0] + amount)

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        self._kv.clear()
        self._buckets.clear()


class RedisStore:
    backend = "redis"

    def __init__(self, client):
        self.r = client
        self._take = client.register_script(TOKEN_BUCKET_LUA)
        self._refund = client.register_script(REFUND_LUA)

    async def get(self, key: str) -> str | None:
        return await self.r.get(key)

    async def set(self, key: str, value: str, ttl: float | None = None) -> None:
        await self.r.set(key, value, px=int(ttl * 1000) if ttl else None)

    async def incrbyfloat(self, key, amount, ttl=None, only_if_exists=False):
        if only_if_exists and not await self.r.exists(key):
            return None
        value = await self.r.incrbyfloat(key, amount)
        if ttl:
            await self.r.expire(key, int(ttl), nx=True)
        return float(value)

    async def delete_prefix(self, prefix: str) -> int:
        n = 0
        async for k in self.r.scan_iter(match=prefix + "*", count=500):
            n += await self.r.delete(k)
        return n

    async def take(self, key: str, capacity: float, rate: float, cost: float) -> BucketResult:
        allowed, tokens, retry = await self._take(keys=[key], args=[capacity, rate, cost])
        return BucketResult(bool(int(allowed)), float(tokens), float(retry))

    async def refund(self, key: str, capacity: float, amount: float) -> None:
        await self._refund(keys=[key], args=[capacity, amount])

    async def ping(self) -> bool:
        try:
            return bool(await self.r.ping())
        except Exception:
            return False

    async def close(self) -> None:
        await self.r.aclose()


async def create_store(redis_url: str | None) -> Store:
    if not redis_url:
        log.info("No REDIS_URL set: using in-memory store (single-process mode)")
        return MemoryStore()
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        await client.ping()
        log.info("Connected to Redis at %s", redis_url)
        return RedisStore(client)
    except Exception as exc:
        log.warning("Redis unavailable (%s): falling back to in-memory store", exc)
        return MemoryStore()
