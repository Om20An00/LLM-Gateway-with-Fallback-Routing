"""Usage accounting: batched async writer for usage logs + monthly spend counters."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections import defaultdict
from dataclasses import asdict, dataclass, field

from sqlalchemy import func, select, update

from app.db import ApiKey, Database, ProviderHealthEvent, UsageLog, utcnow
from app.store import Store

log = logging.getLogger("gateway.usage")
SPEND_TTL_S = 40 * 24 * 3600


def month_start(now: dt.datetime | None = None) -> dt.datetime:
    return (now or utcnow()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def spend_key(api_key_id: int, now: dt.datetime | None = None) -> str:
    return f"spend:{api_key_id}:{(now or utcnow()).strftime('%Y-%m')}"


@dataclass
class UsageRecord:
    request_id: str
    api_key_id: int | None
    requested_model: str
    policy: str | None
    provider: str | None
    model: str | None
    status: str
    http_status: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    cache_hit: bool = False
    fallback_used: bool = False
    attempts: int = 0
    stream: bool = False
    error: str | None = None
    created_at: dt.datetime = field(default_factory=utcnow)


@dataclass
class HealthEventRecord:
    provider: str
    from_state: str
    to_state: str
    reason: str | None
    created_at: dt.datetime = field(default_factory=utcnow)


class UsageRecorder:
    """Requests enqueue a record synchronously (never blocking, safe during cancellation);
    a background task writes them in batches and keeps the shared spend counters in sync."""

    def __init__(self, db: Database, store: Store, flush_interval_s: float = 0.25, max_batch: int = 200):
        self.db, self.store = db, store
        self.interval, self.max_batch = flush_interval_s, max_batch
        self._q: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="usage-recorder")

    def submit(self, record: UsageRecord | HealthEventRecord) -> None:
        self._q.put_nowait(record)

    async def flush(self) -> None:
        await self._q.join()

    async def stop(self) -> None:
        try:
            await asyncio.wait_for(self.flush(), timeout=5)
        except asyncio.TimeoutError:  # pragma: no cover
            log.warning("usage recorder did not drain before shutdown")
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        while True:
            first = await self._q.get()
            batch = [first]
            await asyncio.sleep(self.interval)  # let a burst accumulate -> fewer commits
            while len(batch) < self.max_batch and not self._q.empty():
                batch.append(self._q.get_nowait())
            try:
                await self._write(batch)
            except Exception:
                log.exception("failed to persist %d usage records", len(batch))
            finally:
                for _ in batch:
                    self._q.task_done()

    async def _write(self, batch: list) -> None:
        usage = [r for r in batch if isinstance(r, UsageRecord)]
        health = [r for r in batch if isinstance(r, HealthEventRecord)]
        async with self.db.session() as s:
            s.add_all([UsageLog(**asdict(r)) for r in usage])
            s.add_all([ProviderHealthEvent(**asdict(r)) for r in health])
            key_ids = {r.api_key_id for r in usage if r.api_key_id}
            if key_ids:
                await s.execute(update(ApiKey).where(ApiKey.id.in_(key_ids)).values(last_used_at=utcnow()))
            await s.commit()
        totals: dict[str, float] = defaultdict(float)
        for r in usage:
            if r.api_key_id and r.cost_usd:
                totals[spend_key(r.api_key_id, r.created_at)] += r.cost_usd
        for k, v in totals.items():
            try:
                await self.store.incrbyfloat(k, v, ttl=SPEND_TTL_S, only_if_exists=True)
            except Exception as exc:  # pragma: no cover
                log.error("spend counter update failed: %s", exc)


async def get_month_spend(db: Database, store: Store, api_key_id: int) -> float:
    """Month-to-date spend. Hot path reads a store counter; on a miss it is rebuilt from the DB."""
    k = spend_key(api_key_id)
    try:
        raw = await store.get(k)
        if raw is not None:
            return float(raw)
    except Exception:  # pragma: no cover
        pass
    async with db.session() as s:
        total = (
            await s.execute(
                select(func.coalesce(func.sum(UsageLog.cost_usd), 0.0)).where(
                    UsageLog.api_key_id == api_key_id, UsageLog.created_at >= month_start()
                )
            )
        ).scalar_one()
    try:
        await store.set(k, repr(float(total)), ttl=SPEND_TTL_S)
    except Exception:  # pragma: no cover
        pass
    return float(total)
