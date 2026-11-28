"""Phase 2 behaviour through the HTTP API: retries, fallback, and cache."""

from __future__ import annotations

from app import config
from app.providers import (
    CLIENT_ERROR,
    SERVER_ERROR,
    TIMEOUT,
    Completion,
    ProviderError,
)

CHAT_BODY = {"messages": [{"role": "user", "content": "hello"}]}


def _ok(text: str = "hi", model: str = "cheap-test") -> Completion:
    return Completion(text=text, model=model, prompt_tokens=10, completion_tokens=5)


def _err(error_type: str = SERVER_ERROR, *, retryable: bool = True) -> ProviderError:
    return ProviderError(error_type, error_type, status_code=500, retryable=retryable)


async def test_timeout_is_retried_then_succeeds(make_harness) -> None:
    async with make_harness([_err(TIMEOUT), _ok()]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 200
        rows = await harness.logs()
    assert rows[0].status == "success"
    assert rows[0].retries == 1
    assert rows[0].fallback_used is False
    assert len(harness.provider.calls) == 2


async def test_500_exhausts_primary_then_falls_back(make_harness) -> None:
    script = [
        _err(SERVER_ERROR),
        _err(SERVER_ERROR),
        _err(SERVER_ERROR),
        _ok(model="fallback-test"),
    ]
    async with make_harness(script) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 200
        assert response.json()["model_used"] == "fallback-test"
        rows = await harness.logs()

    assert rows[0].retries == 2
    assert rows[0].fallback_used is True
    assert [call["model"] for call in harness.provider.calls] == [
        "cheap-test",
        "cheap-test",
        "cheap-test",
        "fallback-test",
    ]


async def test_400_is_not_retried(make_harness) -> None:
    async with make_harness([_err(CLIENT_ERROR, retryable=False)]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 502
        assert response.json()["detail"]["error_type"] == CLIENT_ERROR
        rows = await harness.logs()

    assert len(harness.provider.calls) == 1
    assert rows[0].error_type == CLIENT_ERROR
    assert rows[0].retries == 0
    assert rows[0].fallback_used is False


async def test_total_failure_returns_502_and_logs_both_models(make_harness) -> None:
    async with make_harness([_err(SERVER_ERROR) for _ in range(6)]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail["error_type"] == SERVER_ERROR
        assert detail["retries"] == 4
        assert detail["fallback_used"] is True
        rows = await harness.logs()

    assert len(rows) == 1
    assert rows[0].status == "error"
    assert rows[0].retries == 4
    assert rows[0].fallback_used is True
    assert len(harness.provider.calls) == 6


async def test_cache_hit_costs_zero_and_skips_the_provider(make_harness, settings) -> None:
    cached_settings = settings.model_copy(update={"cache_enabled": True})
    async with make_harness([_ok()], cached_settings) as harness:
        first = await harness.client.post("/v1/chat", json=CHAT_BODY)
        second = await harness.client.post("/v1/chat", json=CHAT_BODY)
        rows = await harness.logs()

    assert first.json()["cache_hit"] is False
    assert second.json()["cache_hit"] is True
    assert second.json()["answer"] == "hi"
    assert second.json()["simulated_cost_usd"] == 0.0
    assert second.json()["request_id"] != first.json()["request_id"]
    assert len(harness.provider.calls) == 1
    assert [row.cache_hit for row in rows] == [False, True]
    assert rows[1].simulated_cost_usd == 0.0


async def test_cache_hit_reports_zero_cost_even_when_prices_are_set(
    make_harness, settings, monkeypatch
) -> None:
    monkeypatch.setitem(
        config.PRICE_TABLE,
        "cheap-test",
        config.ModelPrice(input_per_mtok=10.0, output_per_mtok=20.0),
    )
    cached_settings = settings.model_copy(update={"cache_enabled": True})
    async with make_harness([_ok()], cached_settings) as harness:
        first = await harness.client.post("/v1/chat", json=CHAT_BODY)
        second = await harness.client.post("/v1/chat", json=CHAT_BODY)

    assert first.json()["simulated_cost_usd"] > 0
    assert second.json()["simulated_cost_usd"] == 0.0


async def test_bypass_header_skips_read_and_write(make_harness, settings) -> None:
    cached_settings = settings.model_copy(update={"cache_enabled": True})
    async with make_harness([_ok("one"), _ok("two")], cached_settings) as harness:
        first = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Bypass-Cache": "1"}
        )
        second = await harness.client.post("/v1/chat", json=CHAT_BODY)
        rows = await harness.logs()

    assert first.json()["answer"] == "one"
    assert second.json()["answer"] == "two"
    assert second.json()["cache_hit"] is False
    assert len(harness.provider.calls) == 2
    assert [row.cache_hit for row in rows] == [False, False]


async def test_cache_disabled_never_hits(make_harness, settings) -> None:
    disabled = settings.model_copy(update={"cache_enabled": False})
    async with make_harness([_ok("one"), _ok("two")], disabled) as harness:
        await harness.client.post("/v1/chat", json=CHAT_BODY)
        second = await harness.client.post("/v1/chat", json=CHAT_BODY)

    assert second.json()["answer"] == "two"
    assert second.json()["cache_hit"] is False
    assert len(harness.provider.calls) == 2


async def test_different_max_tokens_is_a_cache_miss(make_harness, settings) -> None:
    cached_settings = settings.model_copy(update={"cache_enabled": True})
    async with make_harness([_ok("one"), _ok("two")], cached_settings) as harness:
        await harness.client.post("/v1/chat", json={**CHAT_BODY, "max_tokens": 16})
        second = await harness.client.post("/v1/chat", json={**CHAT_BODY, "max_tokens": 32})

    assert second.json()["answer"] == "two"
    assert second.json()["cache_hit"] is False


async def test_cache_ttl_expiry_is_configurable(make_harness, settings) -> None:
    expired = settings.model_copy(update={"cache_enabled": True, "cache_ttl_s": 0.0})
    async with make_harness([_ok("one"), _ok("two")], expired) as harness:
        await harness.client.post("/v1/chat", json=CHAT_BODY)
        second = await harness.client.post("/v1/chat", json=CHAT_BODY)

    assert second.json()["answer"] == "two"
    assert second.json()["cache_hit"] is False


async def test_cache_hit_does_not_mask_errors(make_harness, settings) -> None:
    cached_settings = settings.model_copy(update={"cache_enabled": True})
    async with make_harness([_err(SERVER_ERROR)], cached_settings) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        rows = await harness.logs()

    assert response.status_code == 502
    assert len(rows) == 1
    assert rows[0].cache_hit is False
