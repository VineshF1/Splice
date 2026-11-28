"""Response cache behind an interface, so Redis can replace the in-memory store.

Key = hash of (model, messages, max_tokens). A hit costs nothing: the logged
``simulated_cost_usd`` for a cache hit is 0.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from .providers import Completion


def make_cache_key(
    model: str,
    messages: Sequence[dict[str, str]],
    max_tokens: int | None,
) -> str:
    """Stable sha256 over the request fields that define an answer."""
    payload = json.dumps(
        {"model": model, "messages": list(messages), "max_tokens": max_tokens},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ResponseCache(Protocol):
    """Minimal cache surface. Swap the implementation for Redis later."""

    async def get(self, key: str) -> Completion | None:
        """Return the cached completion, or None on miss or expiry."""
        ...

    async def set(self, key: str, completion: Completion, ttl_s: float) -> None:
        """Store a completion for ``ttl_s`` seconds."""
        ...

    async def clear(self) -> None:
        """Drop every entry."""
        ...


@dataclass
class _Entry:
    completion: Completion
    expires_at: float


class InMemoryCache:
    """Process-local cache with per-entry TTL."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, _Entry] = {}

    async def get(self, key: str) -> Completion | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if self._clock() >= entry.expires_at:
            del self._entries[key]
            return None
        return entry.completion

    async def set(self, key: str, completion: Completion, ttl_s: float) -> None:
        if ttl_s <= 0:
            return
        self._entries[key] = _Entry(completion=completion, expires_at=self._clock() + ttl_s)

    async def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
