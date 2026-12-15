"""API-key authentication. Keys are random 256-bit tokens, stored only as SHA-256 hashes."""
from __future__ import annotations

import fnmatch
import hashlib
import secrets
import time
from dataclasses import dataclass

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.db import ApiKey, Database, User
from app.deps import get_container
from app.errors import GatewayError

bearer_scheme = HTTPBearer(
    scheme_name="BearerAuth",
    auto_error=False,
    description=(
        "Send your gateway key as `Authorization: Bearer <key>`. "
        "Local demo key: `sk-gw-demo-key`; local admin key: `sk-gw-admin-change-me` "
        "(change both in `.env` for anything non-local)."
    ),
)


@dataclass(frozen=True)
class ApiKeyInfo:
    id: int
    name: str
    rpm_limit: int
    tpm_limit: int
    burst_multiplier: float
    monthly_budget_usd: float | None
    allowed_models: tuple[str, ...] | None
    is_admin: bool

    def allows_model(self, model: str) -> bool:
        if self.allowed_models is None:
            return True
        return any(fnmatch.fnmatchcase(model, pat) for pat in self.allowed_models)

    @classmethod
    def from_row(cls, row: ApiKey) -> "ApiKeyInfo":
        return cls(
            id=row.id,
            name=row.name,
            rpm_limit=row.rpm_limit,
            tpm_limit=row.tpm_limit,
            burst_multiplier=row.burst_multiplier,
            monthly_budget_usd=row.monthly_budget_usd,
            allowed_models=tuple(row.allowed_models) if row.allowed_models is not None else None,
            is_admin=row.is_admin,
        )


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_key() -> str:
    return "sk-gw-" + secrets.token_urlsafe(32)


async def create_api_key(
    session,
    *,
    name: str,
    rpm_limit: int,
    tpm_limit: int,
    burst_multiplier: float = 1.0,
    monthly_budget_usd: float | None = None,
    allowed_models: list[str] | None = None,
    is_admin: bool = False,
    owner_email: str | None = None,
    raw: str | None = None,
) -> tuple[ApiKey, str]:
    raw = raw or generate_key()
    user_id = None
    if owner_email:
        user = (await session.execute(select(User).where(User.email == owner_email))).scalar_one_or_none()
        if user is None:
            user = User(email=owner_email, name=owner_email.split("@")[0])
            session.add(user)
            await session.flush()
        user_id = user.id
    row = ApiKey(
        user_id=user_id,
        name=name,
        key_prefix=raw[:12],
        key_hash=hash_key(raw),
        rpm_limit=rpm_limit,
        tpm_limit=tpm_limit,
        burst_multiplier=burst_multiplier,
        monthly_budget_usd=monthly_budget_usd,
        allowed_models=allowed_models,
        is_admin=is_admin,
    )
    session.add(row)
    await session.flush()
    return row, raw


class AuthService:
    """Authenticates a raw key; positive results are cached briefly to keep the hot path off the DB."""

    def __init__(self, db: Database, ttl_s: float = 10.0):
        self.db = db
        self.ttl = ttl_s
        self._cache: dict[str, tuple[ApiKeyInfo, float]] = {}

    async def authenticate(self, raw: str) -> ApiKeyInfo | None:
        h = hash_key(raw)
        hit = self._cache.get(h)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        async with self.db.session() as s:
            row = (
                await s.execute(select(ApiKey).where(ApiKey.key_hash == h, ApiKey.is_active.is_(True)))
            ).scalar_one_or_none()
        if row is None:
            self._cache.pop(h, None)
            return None
        info = ApiKeyInfo.from_row(row)
        self._cache[h] = (info, time.monotonic() + self.ttl)
        return info

    def invalidate(self) -> None:
        self._cache.clear()


async def require_api_key(
    request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)
) -> ApiKeyInfo:
    token = creds.credentials if creds else request.headers.get("x-api-key")
    if not token:
        raise GatewayError(
            401,
            "Missing API key. Provide it as 'Authorization: Bearer <key>'.",
            code="missing_api_key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    info = await get_container(request).auth.authenticate(token)
    if info is None:
        raise GatewayError(
            401, "Invalid or revoked API key.", code="invalid_api_key", headers={"WWW-Authenticate": "Bearer"}
        )
    request.state.api_key = info
    return info


async def require_admin(info: ApiKeyInfo = Depends(require_api_key)) -> ApiKeyInfo:
    if not info.is_admin:
        raise GatewayError(403, "This endpoint requires an admin API key.", code="admin_required")
    return info
