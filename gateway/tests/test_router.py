"""Contract tests for router.route().

route() is a stub on purpose: the project owner writes its body. Until then
these tests are expected to fail, so they are marked xfail(strict=True).

When route() is implemented these tests start *passing*, strict xfail turns that
into a failure, and that is the signal to delete the ``xfail`` markers below.
"""

from __future__ import annotations

import pytest

from app import config
from app.config import Settings
from app.providers import Completion
from app.router import route

pytestmark = pytest.mark.xfail(
    strict=True, reason="route() is a stub: implement it, then remove this marker"
)

SETTINGS = Settings(cheap_model="cheap-test", strong_model="strong-test")

CHEAP = "cheap-test"
STRONG = "strong-test"


def _user(text: str) -> list[dict[str, str]]:
    return [{"role": "user", "content": text}]


def _route(messages: list[dict[str, str]]) -> tuple[str, str]:
    return route(messages, SETTINGS)


def test_code_fence_routes_strong() -> None:
    model, reason = _route(_user("Fix this please:\n```python\nprint(1)\n```"))
    assert (model, reason) == (STRONG, "rule:code")


def test_code_keyword_routes_strong() -> None:
    model, reason = _route(_user("Why does def add(a, b): return a + b fail?"))
    assert (model, reason) == (STRONG, "rule:code")


def test_sql_keyword_routes_strong() -> None:
    model, reason = _route(_user("What does SELECT * FROM users return?"))
    assert (model, reason) == (STRONG, "rule:code")


def test_code_in_a_non_english_prompt_routes_strong() -> None:
    model, reason = _route(_user("Corrige esto, por favor:\n```js\nconst x = 1\n```"))
    assert (model, reason) == (STRONG, "rule:code")


def test_long_prompt_routes_strong() -> None:
    tokens = config.ROUTER_PROMPT_TOKEN_THRESHOLD
    text = "word " * ((tokens + 100) * 4 // 5)
    model, reason = _route(_user(text))
    assert (model, reason) == (STRONG, "rule:long_prompt")


def test_prompt_exactly_at_the_threshold_stays_cheap() -> None:
    tokens = config.ROUTER_PROMPT_TOKEN_THRESHOLD
    text = "a" * (tokens * 4)
    model, reason = _route(_user(text))
    assert (model, reason) == (CHEAP, "rule:default_cheap")


@pytest.mark.parametrize("keyword", config.ROUTER_REASONING_KEYWORDS)
def test_each_reasoning_keyword_routes_strong(keyword: str) -> None:
    model, reason = _route(_user(f"Please {keyword} this for me."))
    assert (model, reason) == (STRONG, "rule:reasoning_keyword")


def test_reasoning_keyword_is_case_insensitive() -> None:
    model, reason = _route(_user("STEP BY STEP, please."))
    assert (model, reason) == (STRONG, "rule:reasoning_keyword")


def test_keyword_inside_a_longer_word_does_not_fire() -> None:
    model, reason = _route(_user("Can you approve this request?"))
    assert (model, reason) == (CHEAP, "rule:default_cheap")


def test_improve_does_not_match_prove() -> None:
    model, reason = _route(_user("How can I improve my writing?"))
    assert (model, reason) == (CHEAP, "rule:default_cheap")


def test_two_tool_results_route_strong() -> None:
    messages = [
        {"role": "user", "content": "what is 2+2 and the capital of France?"},
        {"role": "assistant", "content": "let me check"},
        {"role": "tool", "content": "4"},
        {"role": "tool", "content": "Paris"},
    ]
    model, reason = _route(messages)
    assert (model, reason) == (STRONG, "rule:tool_results")


def test_one_tool_result_stays_cheap() -> None:
    messages = [
        {"role": "user", "content": "what is 2+2?"},
        {"role": "tool", "content": "4"},
    ]
    model, reason = _route(messages)
    assert (model, reason) == (CHEAP, "rule:default_cheap")


def test_short_plain_question_routes_cheap() -> None:
    model, reason = _route(_user("What is the capital of France?"))
    assert (model, reason) == (CHEAP, "rule:default_cheap")


def test_empty_conversation_routes_cheap() -> None:
    model, reason = _route([])
    assert (model, reason) == (CHEAP, "rule:default_cheap")


def test_whitespace_only_conversation_routes_cheap() -> None:
    model, reason = _route(_user("   \n\t  "))
    assert (model, reason) == (CHEAP, "rule:default_cheap")


def test_first_matching_rule_wins() -> None:
    tokens = config.ROUTER_PROMPT_TOKEN_THRESHOLD
    long_code = "def f():\n" + "x = 1\n" * (tokens)
    model, reason = _route(_user(long_code))
    assert (model, reason) == (STRONG, "rule:code")


async def test_router_policy_answers_through_the_api(make_harness, settings) -> None:
    router_default = settings.model_copy(update={"default_policy": "router"})
    completion = Completion(text="hi", model="cheap-test", prompt_tokens=1, completion_tokens=1)
    async with make_harness([completion], router_default) as harness:
        response = await harness.client.post(
            "/v1/chat", json={"messages": [{"role": "user", "content": "hello"}]}
        )

    assert response.status_code == 200
    assert response.json()["model_used"] == "cheap-test"
