from __future__ import annotations

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from app.deps import get_container

router = APIRouter()


class Health(BaseModel):
    status: str = "ok"


class Readiness(BaseModel):
    status: str
    database: bool
    store: str
    store_ok: bool
    providers: list[str]


@router.get("/health", tags=["Operations"], response_model=Health, summary="Liveness probe",
            description="Returns 200 while the process is up. Does not touch dependencies.")
async def health():
    return Health()


@router.get("/ready", tags=["Operations"], response_model=Readiness, summary="Readiness probe",
            description="200 only if the database and shared store respond and at least one provider is enabled; otherwise 503.",
            responses={503: {"model": Readiness, "description": "Not ready."}})
async def ready(request: Request, response: Response):
    c = get_container(request)
    db_ok, store_ok = await c.db.ping(), await c.store.ping()
    providers = c.registry.names()
    ok = db_ok and store_ok and bool(providers)
    if not ok:
        response.status_code = 503
    return Readiness(status="ready" if ok else "not_ready", database=db_ok, store=c.store.backend, store_ok=store_ok, providers=providers)


@router.get("/metrics", tags=["Operations"], summary="Prometheus metrics", response_class=Response,
            responses={200: {"description": "Prometheus text exposition format.", "content": {"text/plain": {"schema": {"type": "string"}}}}})
async def metrics(request: Request):
    for b in get_container(request).breakers.values():
        _ = b.state  # refresh lazily-evaluated OPEN -> HALF_OPEN transitions before scraping
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
