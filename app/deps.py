from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Request

if TYPE_CHECKING:  # pragma: no cover
    from app.container import Container


def get_container(request: Request) -> "Container":
    return request.app.state.container
