"""Cheap token estimation (≈4 chars/token). Providers report exact usage; this is the fallback."""
from __future__ import annotations

from typing import Iterable, Protocol


class _HasContent(Protocol):
    content: str


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4 if text else 0


def estimate_messages_tokens(messages: Iterable[_HasContent]) -> int:
    return sum(estimate_tokens(m.content) + 4 for m in messages) + 2
