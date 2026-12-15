import asyncio

from app.breaker import CircuitBreaker, State
from app.router import classify_complexity
from app.schemas import ChatCompletionRequest
from app.store import MemoryStore


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_breaker_full_lifecycle():
    clock, events = Clock(), []
    cb = CircuitBreaker("p", failure_threshold=3, recovery_timeout_s=10, clock=clock,
                        on_transition=lambda o, n, r: events.append((o, n)))
    assert cb.allow_request() and cb.state is State.CLOSED
    for _ in range(3):
        cb.record_failure("boom")
    assert cb.state is State.OPEN and not cb.allow_request()
    clock.t = 9.9
    assert not cb.allow_request()
    clock.t = 10.1
    assert cb.state is State.HALF_OPEN
    assert cb.allow_request()          # single probe admitted
    assert not cb.allow_request()      # second concurrent probe rejected
    cb.record_failure("still down")    # failed probe -> OPEN again
    assert cb.state is State.OPEN
    clock.t = 25
    assert cb.allow_request()
    cb.record_success()
    assert cb.state is State.CLOSED
    assert (State.HALF_OPEN, State.CLOSED) in events and (State.CLOSED, State.OPEN) in events


def test_breaker_success_resets_failure_streak():
    cb = CircuitBreaker("p", failure_threshold=3)
    cb.record_failure(); cb.record_failure(); cb.record_success(); cb.record_failure(); cb.record_failure()
    assert cb.state is State.CLOSED


def test_token_bucket_burst_and_refill():
    async def run():
        clock = Clock()
        s = MemoryStore(clock=clock)
        # capacity 5, refill 1 token/s
        results = [(await s.take("k", 5, 1.0, 1)).allowed for _ in range(7)]
        assert results == [True] * 5 + [False] * 2
        denied = await s.take("k", 5, 1.0, 1)
        assert 0 < denied.retry_after <= 1.0
        clock.t = 2.0
        assert (await s.take("k", 5, 1.0, 1)).allowed          # refilled ~2 tokens
        assert (await s.take("k", 5, 1.0, 1)).allowed
        assert not (await s.take("k", 5, 1.0, 1)).allowed
        await s.refund("k", 5, 3)
        assert (await s.take("k", 5, 1.0, 3)).allowed

    asyncio.run(run())


def test_memory_store_ttl_and_prefix_delete():
    async def run():
        clock = Clock()
        s = MemoryStore(clock=clock)
        await s.set("cache:1:a", "x", ttl=5)
        await s.set("cache:2:b", "y")
        assert await s.get("cache:1:a") == "x"
        clock.t = 6
        assert await s.get("cache:1:a") is None
        assert await s.delete_prefix("cache:") == 1
        assert await s.incrbyfloat("spend", 1.5, only_if_exists=True) is None
        assert await s.incrbyfloat("spend", 1.5) == 1.5

    asyncio.run(run())


def test_complexity_classifier():
    simple = ChatCompletionRequest(model="auto", messages=[{"role": "user", "content": "Is this review positive? Great!"}])
    complex_ = ChatCompletionRequest(model="auto", messages=[{"role": "user", "content": "Analyze the trade-offs of sharding."}])
    assert classify_complexity(simple, 1200)[0] == "simple"
    assert classify_complexity(complex_, 1200)[0] == "complex"
    long = ChatCompletionRequest(model="auto", messages=[{"role": "user", "content": "x" * 2000}])
    assert classify_complexity(long, 1200)[0] == "complex"
