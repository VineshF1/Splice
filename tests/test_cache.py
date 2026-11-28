"""Unit tests for the response cache and its key."""

from __future__ import annotations

from app.cache import InMemoryCache, make_cache_key
from app.providers import Completion

MESSAGES = [{"role": "user", "content": "hi"}]


def _completion(text: str = "ok") -> Completion:
    return Completion(text=text, model="cheap-test", prompt_tokens=1, completion_tokens=1)


def test_key_is_stable_and_depends_on_all_three_fields() -> None:
    base = make_cache_key("cheap-test", MESSAGES, None)
    assert base == make_cache_key("cheap-test", MESSAGES, None)
    assert base != make_cache_key("strong-test", MESSAGES, None)
    assert base != make_cache_key("cheap-test", MESSAGES, 64)
    assert base != make_cache_key("cheap-test", [{"role": "user", "content": "different"}], None)


def test_key_ignores_dict_ordering_of_message_fields() -> None:
    assert make_cache_key("m", [{"role": "user", "content": "hi"}], None) == make_cache_key(
        "m", [{"content": "hi", "role": "user"}], None
    )


async def test_get_returns_none_on_miss() -> None:
    assert await InMemoryCache().get("missing") is None


async def test_set_then_get_returns_the_completion() -> None:
    cache = InMemoryCache()
    await cache.set("k", _completion("cached"), ttl_s=60)
    cached = await cache.get("k")
    assert cached is not None
    assert cached.text == "cached"
    assert len(cache) == 1


async def test_entry_expires_after_ttl() -> None:
    now = 0.0

    def clock() -> float:
        return now

    cache = InMemoryCache(clock=clock)
    await cache.set("k", _completion(), ttl_s=10)

    now = 9.9
    assert await cache.get("k") is not None

    now = 10.0
    assert await cache.get("k") is None
    assert len(cache) == 0


async def test_zero_ttl_is_not_stored() -> None:
    cache = InMemoryCache()
    await cache.set("k", _completion(), ttl_s=0)
    assert await cache.get("k") is None


async def test_clear_drops_everything() -> None:
    cache = InMemoryCache()
    await cache.set("a", _completion(), ttl_s=60)
    await cache.set("b", _completion(), ttl_s=60)
    await cache.clear()
    assert len(cache) == 0
