"""Tests for the real provider client, driven by httpx.MockTransport (no network)."""

from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.providers import (
    CLIENT_ERROR,
    NETWORK_ERROR,
    RATE_LIMITED,
    SERVER_ERROR,
    TIMEOUT,
    NvidiaProviderClient,
    ProviderError,
    classify_status,
)


def _client(handler) -> NvidiaProviderClient:
    settings = Settings(nvidia_api_key="test-key")
    return NvidiaProviderClient(settings, transport=httpx.MockTransport(handler))


async def test_chat_parses_content_and_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-key"
        assert str(request.url) == "https://integrate.api.nvidia.com/v1/chat/completions"
        body = request.read().decode()
        assert '"stream": false' in body or '"stream":false' in body
        return httpx.Response(
            200,
            json={
                "model": "cheap-test",
                "choices": [{"message": {"content": "hello there"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
        )

    completion = await _client(handler).chat(
        model="cheap-test", messages=[{"role": "user", "content": "hi"}]
    )
    assert completion.text == "hello there"
    assert completion.model == "cheap-test"
    assert (completion.prompt_tokens, completion.completion_tokens) == (7, 3)


async def test_chat_sends_max_tokens_only_when_given() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.read()))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = _client(handler)
    await client.chat(model="m", messages=[{"role": "user", "content": "hi"}])
    await client.chat(model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=64)
    assert "max_tokens" not in seen[0]
    assert seen[1]["max_tokens"] == 64


async def test_missing_usage_is_returned_as_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    completion = await _client(handler).chat(
        model="m", messages=[{"role": "user", "content": "hi"}]
    )
    assert completion.prompt_tokens is None
    assert completion.completion_tokens is None


@pytest.mark.parametrize(
    ("status", "error_type", "retryable"),
    [
        (429, RATE_LIMITED, True),
        (500, SERVER_ERROR, True),
        (503, SERVER_ERROR, True),
        (400, CLIENT_ERROR, False),
        (401, CLIENT_ERROR, False),
        (403, CLIENT_ERROR, False),
        (404, CLIENT_ERROR, False),
    ],
)
def test_classify_status(status: int, error_type: str, retryable: bool) -> None:
    assert classify_status(status) == (error_type, retryable)


@pytest.mark.parametrize(
    ("status", "error_type", "retryable"),
    [
        (429, RATE_LIMITED, True),
        (500, SERVER_ERROR, True),
        (400, CLIENT_ERROR, False),
        (401, CLIENT_ERROR, False),
    ],
)
async def test_chat_raises_classified_error(status: int, error_type: str, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="nope")

    with pytest.raises(ProviderError) as excinfo:
        await _client(handler).chat(model="m", messages=[{"role": "user", "content": "hi"}])
    assert excinfo.value.error_type == error_type
    assert excinfo.value.retryable is retryable
    assert excinfo.value.status_code == status


async def test_timeout_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    with pytest.raises(ProviderError) as excinfo:
        await _client(handler).chat(model="m", messages=[{"role": "user", "content": "hi"}])
    assert excinfo.value.error_type == TIMEOUT
    assert excinfo.value.retryable is True


async def test_transport_error_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(ProviderError) as excinfo:
        await _client(handler).chat(model="m", messages=[{"role": "user", "content": "hi"}])
    assert excinfo.value.error_type == NETWORK_ERROR
    assert excinfo.value.retryable is True


async def test_malformed_payload_raises_invalid_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    with pytest.raises(ProviderError) as excinfo:
        await _client(handler).chat(model="m", messages=[{"role": "user", "content": "hi"}])
    assert excinfo.value.error_type == "invalid_response"


async def test_list_models_returns_ids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://integrate.api.nvidia.com/v1/models"
        return httpx.Response(200, json={"data": [{"id": "model-a"}, {"id": "model-b"}]})

    assert await _client(handler).list_models() == ["model-a", "model-b"]


async def test_mock_provider_records_calls_and_scripts_errors() -> None:
    from app.providers import MockProviderClient

    mock = MockProviderClient(script=[ProviderError(SERVER_ERROR, "boom", retryable=True)])
    with pytest.raises(ProviderError):
        await mock.chat(model="m", messages=[{"role": "user", "content": "hi"}], max_tokens=5)
    assert mock.calls == [
        {"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5}
    ]
