"""Agent loop tests, driven by a scripted httpx transport (no gateway, no network)."""

from __future__ import annotations

import json

import httpx
import pytest

from agent.agent import AgentError, GatewayAgent, parse_action


def _client(responses: list[dict], seen: list[dict] | None = None) -> httpx.AsyncClient:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat"
        assert request.headers["X-Bypass-Cache"] == "1"
        if seen is not None:
            seen.append(json.loads(request.read()))
        return httpx.Response(200, json=queue.pop(0))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gateway")


def _answer(text: str, request_id: str) -> dict:
    return {"answer": text, "request_id": request_id}


def test_parse_action_handles_plain_and_fenced_json() -> None:
    assert parse_action('{"final_answer": "Paris"}') == {"final_answer": "Paris"}
    assert parse_action('```json\n{"final_answer": "Paris"}\n```') == {"final_answer": "Paris"}
    assert parse_action("Paris") is None
    assert parse_action('["not", "an", "object"]') is None


async def test_tool_call_then_final_answer() -> None:
    seen: list[dict] = []
    client = _client(
        [
            _answer('{"tool": "lookup", "arguments": {"key": "capital of france"}}', "r1"),
            _answer('{"final_answer": "Paris"}', "r2"),
        ],
        seen,
    )
    agent = GatewayAgent(client=client, policy="always_cheap")

    run = await agent.run("What is the capital of France?")

    assert run.final_answer == "Paris"
    assert run.steps == 2
    assert run.request_ids == ["r1", "r2"]
    assert len(run.tool_calls) == 1
    assert run.tool_calls[0].tool == "lookup"
    assert run.tool_calls[0].result == "Paris"

    second_turn = seen[1]["messages"]
    assert second_turn[-1]["role"] == "user"
    assert second_turn[-1]["content"].startswith("TOOL RESULT (lookup): Paris")
    assert second_turn[-2] == {
        "role": "assistant",
        "content": '{"tool": "lookup", "arguments": {"key": "capital of france"}}',
    }


async def test_policy_is_sent_on_every_step() -> None:
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers["X-Policy"])
        return httpx.Response(200, json=_answer('{"final_answer": "ok"}', "r"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gateway")
    agent = GatewayAgent(client=client, policy="always_strong")
    await agent.run("hi")

    assert captured == ["always_strong"]


async def test_unparseable_reply_becomes_the_final_answer() -> None:
    client = _client([_answer("The capital of France is Paris.", "r1")])
    run = await GatewayAgent(client=client).run("What is the capital of France?")

    assert run.final_answer == "The capital of France is Paris."
    assert run.steps == 1
    assert run.tool_calls == []


async def test_step_budget_is_capped_at_six() -> None:
    looping = [
        _answer('{"tool": "calculator", "arguments": {"expression": "1+1"}}', f"r{i}")
        for i in range(10)
    ]
    agent = GatewayAgent(client=_client(looping), max_steps=10)

    run = await agent.run("loop forever")

    assert agent.max_steps == 6
    assert run.steps == 6
    assert len(run.tool_calls) == 6
    assert run.request_ids == [f"r{i}" for i in range(6)]


async def test_tool_errors_are_fed_back_not_raised() -> None:
    seen: list[dict] = []
    client = _client(
        [
            _answer(
                '{"tool": "calculator", "arguments": {"expression": "__import__(\'os\')"}}', "r1"
            ),
            _answer('{"final_answer": "cannot"}', "r2"),
        ],
        seen,
    )
    run = await GatewayAgent(client=client).run("hack the planet")

    assert run.tool_calls[0].result.startswith("error:")
    assert "error:" in seen[1]["messages"][-1]["content"]


async def test_gateway_error_raises_agent_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"detail": {"error_type": "server_error"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gateway")
    with pytest.raises(AgentError) as excinfo:
        await GatewayAgent(client=client).run("hi")

    assert excinfo.value.status_code == 502
