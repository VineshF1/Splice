"""Contract tests for the three scorers.

The scorer bodies are written by the project owner, so these tests are expected
to fail for now: ``xfail(strict=True)``. When the scorers are implemented they
start passing, strict xfail turns that into a failure, and the markers come off.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent.agent import AgentRun, ToolCall
from evals.scorers import score_answer, score_steps, score_task, score_tools

pytestmark = pytest.mark.xfail(
    strict=True, reason="scorers are stubs: implement them, then remove this marker"
)

TASK: dict[str, Any] = {
    "id": "t01",
    "question": "How many moons does Mars have, multiplied by 3?",
    "expected_answer": "6",
    "expected_tools": ["lookup", "calculator"],
    "max_steps": 5,
    "difficulty": "medium",
}


def _run(
    *,
    answer: str = "6",
    tools: tuple[str, ...] = ("lookup", "calculator"),
    steps: int = 3,
) -> AgentRun:
    calls = [ToolCall(tool=name, arguments={}, result="ok") for name in tools]
    return AgentRun(
        final_answer=answer,
        tool_calls=calls,
        steps=steps,
        request_ids=[f"r{i}" for i in range(steps)],
    )


def test_answer_exact_match_passes() -> None:
    assert score_answer(TASK, _run(answer="6")).passed is True


@pytest.mark.parametrize("answer", [" 6 ", "6.", "6.0", "The answer is 6."])
def test_answer_normalization_passes(answer: str) -> None:
    assert score_answer(TASK, _run(answer=answer)).passed is True


def test_wrong_answer_fails_with_a_readable_detail() -> None:
    score = score_answer(TASK, _run(answer="9"))
    assert score.passed is False
    assert "6" in score.detail and "9" in score.detail


def test_empty_answer_fails() -> None:
    assert score_answer(TASK, _run(answer="")).passed is False


def test_tools_exact_set_passes() -> None:
    assert score_tools(TASK, _run()).passed is True


def test_missing_tool_fails() -> None:
    score = score_tools(TASK, _run(tools=("lookup",)))
    assert score.passed is False
    assert "calculator" in score.detail


def test_unexpected_tool_fails() -> None:
    score = score_tools(TASK, _run(tools=("lookup", "calculator", "telepathy")))
    assert score.passed is False
    assert "telepathy" in score.detail


def test_repeating_an_expected_tool_is_allowed() -> None:
    run = _run(tools=("lookup", "lookup", "calculator"))
    assert score_tools(TASK, run).passed is True


def test_steps_within_limit_pass() -> None:
    assert score_steps(TASK, _run(steps=5)).passed is True


def test_steps_over_limit_fail() -> None:
    score = score_steps(TASK, _run(steps=6))
    assert score.passed is False
    assert "6" in score.detail


def test_task_passes_only_when_all_three_pass() -> None:
    good = score_task(TASK, _run())
    assert good.passed is True
    assert good.task_id == "t01"

    bad = score_task(TASK, _run(answer="9"))
    assert bad.passed is False
    assert bad.answer.passed is False
    assert bad.tools.passed is True
    assert bad.steps.passed is True


def test_task_breakdown_is_serialisable() -> None:
    payload = score_task(TASK, _run()).to_dict()
    assert payload["task_id"] == "t01"
    assert set(payload) == {"task_id", "passed", "answer", "tools", "steps"}
    assert set(payload["answer"]) == {"passed", "detail"}
