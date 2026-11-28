"""Phase 1 gateway tests. The provider is always mocked; nothing hits the network."""

from __future__ import annotations

import httpx
import pytest

from app import config
from app.config import Settings
from app.main import create_app
from app.providers import (
    SERVER_ERROR,
    Completion,
    MockProviderClient,
    ProviderError,
)
from tests.conftest import Harness

CHAT_BODY = {"messages": [{"role": "user", "content": "hello"}]}


def _ok(text: str = "hi", prompt: int | None = 10, completion: int | None = 5) -> Completion:
    return Completion(
        text=text, model="cheap-test", prompt_tokens=prompt, completion_tokens=completion
    )


async def _run(settings: Settings, script: list[Completion | Exception], body: dict):
    provider = MockProviderClient(script=script)
    app = create_app(settings=settings, provider=provider)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            response = await client.post("/v1/chat", json=body)
            return Harness(client=client, app=app, provider=provider), response


async def test_health() -> None:
    settings = Settings()
    app = create_app(settings=settings, provider=MockProviderClient())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_successful_call_is_logged(make_harness) -> None:
    async with make_harness([_ok()]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 200
        body = response.json()

        assert body["answer"] == "hi"
        assert body["model_used"] == "cheap-test"
        assert body["prompt_tokens"] == 10
        assert body["completion_tokens"] == 5
        assert body["cache_hit"] is False
        assert body["simulated_cost_usd"] == 0.0
        assert body["latency_ms"] >= 0

        rows = await harness.logs()
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "success"
        assert row.request_id == body["request_id"]
        assert row.model == "cheap-test"
        assert row.route_reason == "policy:always_cheap"
        assert row.policy_tag == "always_cheap"
        assert (row.prompt_tokens, row.completion_tokens) == (10, 5)
        assert row.token_source == "provider"
        assert row.error_type is None
        assert row.retries == 0
        assert row.fallback_used is False
        assert row.request_count == 1
        assert row.simulated_cost_usd == 0.0


async def test_cost_math_uses_the_price_table(make_harness, monkeypatch) -> None:
    monkeypatch.setitem(
        config.PRICE_TABLE,
        "cheap-test",
        config.ModelPrice(input_per_mtok=3.0, output_per_mtok=6.0),
    )
    async with make_harness([_ok(prompt=1_000, completion=500)]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        body = response.json()

        # 1000/1e6*3.0 + 500/1e6*6.0 = 0.003 + 0.003
        assert body["simulated_cost_usd"] == pytest.approx(0.006)
        rows = await harness.logs()
        assert rows[0].simulated_cost_usd == pytest.approx(0.006)


async def test_model_missing_from_price_table_costs_zero(make_harness) -> None:
    async with make_harness([_ok(prompt=1_000_000, completion=1_000_000)]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.json()["simulated_cost_usd"] == 0.0


async def test_provider_model_echo_does_not_change_pricing(make_harness, monkeypatch) -> None:
    """Providers sometimes answer with an internal alias; price the routed model."""
    monkeypatch.setitem(
        config.PRICE_TABLE,
        "cheap-test",
        config.ModelPrice(input_per_mtok=10.0, output_per_mtok=20.0),
    )
    echoed = Completion(
        text="hi", model="private/nvidia/some-alias", prompt_tokens=1_000, completion_tokens=500
    )
    async with make_harness([echoed]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        rows = await harness.logs()

    body = response.json()
    assert body["model_used"] == "cheap-test"
    assert body["simulated_cost_usd"] == pytest.approx(0.02)
    assert rows[0].model == "cheap-test"
    assert rows[0].simulated_cost_usd == pytest.approx(0.02)


async def test_usage_missing_falls_back_to_estimate(make_harness) -> None:
    async with make_harness([_ok(text="abcdefgh", prompt=None, completion=None)]) as harness:
        response = await harness.client.post(
            "/v1/chat", json={"messages": [{"role": "user", "content": "a" * 40}]}
        )
        body = response.json()
        # len("a"*40)/4 = 10, len("abcdefgh")/4 = 2
        assert body["prompt_tokens"] == 10
        assert body["completion_tokens"] == 2
        rows = await harness.logs()
        assert rows[0].token_source == "estimated"


async def test_error_call_is_logged(make_harness, settings) -> None:
    # One attempt, no fallback: the failure itself is what this test is about.
    single_attempt = settings.model_copy(update={"max_attempts": 1, "fallback_model": ""})
    error = ProviderError(SERVER_ERROR, "provider exploded", status_code=500, retryable=True)
    async with make_harness([error], single_attempt) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail["error_type"] == SERVER_ERROR

        rows = await harness.logs()
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "error"
        assert row.error_type == SERVER_ERROR
        assert row.request_id == detail["request_id"]
        assert (row.prompt_tokens, row.completion_tokens) == (0, 0)
        assert row.simulated_cost_usd == 0.0


async def test_unexpected_exception_is_logged(make_harness) -> None:
    async with make_harness([RuntimeError("bug in the client")]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        assert response.status_code == 500
        rows = await harness.logs()
        assert len(rows) == 1
        assert rows[0].status == "error"
        assert rows[0].error_type == "internal_error"


async def test_explicit_model_overrides_default(make_harness) -> None:
    completion = Completion(
        text="strong answer", model="strong-test", prompt_tokens=1, completion_tokens=1
    )
    async with make_harness([completion]) as harness:
        response = await harness.client.post("/v1/chat", json={**CHAT_BODY, "model": "strong-test"})
        assert response.json()["model_used"] == "strong-test"
        rows = await harness.logs()
        assert rows[0].route_reason == "client_override"
        assert harness.provider.calls[0]["model"] == "strong-test"


async def test_max_tokens_is_forwarded(make_harness) -> None:
    async with make_harness([_ok()]) as harness:
        await harness.client.post("/v1/chat", json={**CHAT_BODY, "max_tokens": 32})
        assert harness.provider.calls[0]["max_tokens"] == 32


async def test_no_model_configured_logs_and_returns_503(settings: Settings) -> None:
    unconfigured = settings.model_copy(update={"cheap_model": ""})
    harness, response = await _run(unconfigured, [], CHAT_BODY)

    assert response.status_code == 503
    assert response.json()["detail"]["error_type"] == "config_error"
    rows = await harness.logs()
    assert len(rows) == 1
    assert rows[0].status == "error"
    assert rows[0].error_type == "config_error"
    assert harness.provider.calls == []


async def test_stats_are_correct(make_harness, monkeypatch) -> None:
    monkeypatch.setitem(
        config.PRICE_TABLE,
        "cheap-test",
        config.ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0),
    )
    error = ProviderError(SERVER_ERROR, "boom", status_code=500, retryable=True)
    script = [_ok(prompt=100, completion=50), _ok(prompt=200, completion=100), error]

    async with make_harness(script) as harness:
        await harness.client.post("/v1/chat", json=CHAT_BODY)
        await harness.client.post("/v1/chat", json=CHAT_BODY)
        await harness.client.post("/v1/chat", json=CHAT_BODY)

        response = await harness.client.get("/v1/stats")
        assert response.status_code == 200
        stats = response.json()

    assert stats["requests"] == 3
    assert stats["errors"] == 1
    assert stats["prompt_tokens"] == 300
    assert stats["completion_tokens"] == 150
    assert stats["total_tokens"] == 450
    # (100/1e6*1 + 50/1e6*2) + (200/1e6*1 + 100/1e6*2)
    assert stats["simulated_cost_usd"] == pytest.approx(0.0002 + 0.0004)
    assert stats["avg_latency_ms"] >= 0
    assert stats["cache_hits"] == 0


async def test_stats_on_empty_database(make_harness) -> None:
    async with make_harness([]) as harness:
        response = await harness.client.get("/v1/stats")
    assert response.json() == {
        "requests": 0,
        "errors": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "simulated_cost_usd": 0.0,
        "avg_latency_ms": 0.0,
        "cache_hits": 0,
    }


async def test_each_request_writes_exactly_one_row(make_harness) -> None:
    async with make_harness([_ok(), _ok(), _ok()]) as harness:
        for _ in range(3):
            await harness.client.post("/v1/chat", json=CHAT_BODY)
        rows = await harness.logs()
    assert len(rows) == 3
    assert len({row.request_id for row in rows}) == 3
