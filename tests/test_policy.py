"""Phase 3 policy plumbing: default policy, X-Policy header, and policy_tag."""

from __future__ import annotations

from app.providers import Completion

CHAT_BODY = {"messages": [{"role": "user", "content": "hello"}]}


def _ok(model: str = "cheap-test") -> Completion:
    return Completion(text="hi", model=model, prompt_tokens=10, completion_tokens=5)


async def test_default_policy_uses_the_cheap_model(make_harness) -> None:
    async with make_harness([_ok()]) as harness:
        response = await harness.client.post("/v1/chat", json=CHAT_BODY)
        rows = await harness.logs()

    assert response.status_code == 200
    assert response.json()["model_used"] == "cheap-test"
    assert rows[0].policy_tag == "always_cheap"
    assert rows[0].route_reason == "policy:always_cheap"


async def test_x_policy_always_strong_wins_over_the_default(make_harness) -> None:
    async with make_harness([_ok("strong-test")]) as harness:
        response = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Policy": "always_strong"}
        )
        rows = await harness.logs()

    assert response.status_code == 200
    assert response.json()["model_used"] == "strong-test"
    assert harness.provider.calls[0]["model"] == "strong-test"
    assert rows[0].policy_tag == "always_strong"
    assert rows[0].route_reason == "policy:always_strong"


async def test_x_policy_always_cheap_overrides_a_router_default(make_harness, settings) -> None:
    router_default = settings.model_copy(update={"default_policy": "router"})
    async with make_harness([_ok()], router_default) as harness:
        response = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Policy": "always_cheap"}
        )
        rows = await harness.logs()

    assert response.status_code == 200
    assert response.json()["model_used"] == "cheap-test"
    assert rows[0].policy_tag == "always_cheap"


async def test_explicit_model_beats_the_policy(make_harness) -> None:
    async with make_harness([_ok("explicit-model")]) as harness:
        response = await harness.client.post(
            "/v1/chat",
            json={**CHAT_BODY, "model": "explicit-model"},
            headers={"X-Policy": "always_strong"},
        )
        rows = await harness.logs()

    assert response.json()["model_used"] == "explicit-model"
    assert rows[0].route_reason == "client_override"
    assert rows[0].policy_tag == "always_strong"


async def test_unknown_policy_is_rejected_and_logged(make_harness) -> None:
    async with make_harness([]) as harness:
        response = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Policy": "turbo"}
        )
        rows = await harness.logs()

    assert response.status_code == 400
    assert response.json()["detail"]["error_type"] == "invalid_policy"
    assert len(rows) == 1
    assert rows[0].status == "error"
    assert rows[0].error_type == "invalid_policy"
    assert rows[0].policy_tag == "turbo"
    assert harness.provider.calls == []


async def test_blank_policy_header_falls_back_to_the_default(make_harness) -> None:
    async with make_harness([_ok()]) as harness:
        response = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Policy": "   "}
        )
        rows = await harness.logs()

    assert response.status_code == 200
    assert rows[0].policy_tag == "always_cheap"


async def test_policy_header_is_case_insensitive(make_harness) -> None:
    async with make_harness([_ok("strong-test")]) as harness:
        response = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Policy": "Always_Strong"}
        )

    assert response.status_code == 200
    assert response.json()["model_used"] == "strong-test"


async def test_missing_strong_model_is_a_config_error(make_harness, settings) -> None:
    without_strong = settings.model_copy(update={"strong_model": ""})
    async with make_harness([], without_strong) as harness:
        response = await harness.client.post(
            "/v1/chat", json=CHAT_BODY, headers={"X-Policy": "always_strong"}
        )
        rows = await harness.logs()

    assert response.status_code == 503
    assert response.json()["detail"]["error_type"] == "config_error"
    assert rows[0].error_type == "config_error"
    assert rows[0].policy_tag == "always_strong"
