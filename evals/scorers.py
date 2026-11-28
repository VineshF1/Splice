"""Scorers for the agent exam.

Three scorers, one per property we care about, plus ``score_task`` which combines
them. A task passes only if all three pass.

The bodies of ``score_answer``, ``score_tools`` and ``score_steps`` are written by
the project owner. Their docstrings are the specification; ``tests/test_scorers.py``
holds the contract tests, currently marked ``xfail(strict=True)``.

``score_task`` is implemented here: it only combines the three scorers and is not
part of the scoring logic you write.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent.agent import AgentRun


@dataclass(frozen=True, slots=True)
class Score:
    """One scorer's verdict on one task."""

    passed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class TaskScore:
    """Per-task breakdown: the three scores plus the combined verdict."""

    task_id: str
    answer: Score
    tools: Score
    steps: Score

    @property
    def passed(self) -> bool:
        """A task passes only when every scorer passes."""
        return self.answer.passed and self.tools.passed and self.steps.passed

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "passed": self.passed,
            "answer": {"passed": self.answer.passed, "detail": self.answer.detail},
            "tools": {"passed": self.tools.passed, "detail": self.tools.detail},
            "steps": {"passed": self.steps.passed, "detail": self.steps.detail},
        }


def normalize_answer(text: str) -> str:
    """Normalize an answer for comparison.

    Lowercase, strip surrounding whitespace and punctuation, collapse internal
    whitespace, and render integral floats without a trailing ".0" so "391" and
    "391.0" compare equal. Non-numeric text is left otherwise untouched.
    """
    cleaned = " ".join(text.strip().lower().split())
    cleaned = cleaned.strip(" .,;:!?\"'`")
    try:
        number = float(cleaned)
    except ValueError:
        return cleaned
    return str(int(number)) if number.is_integer() else repr(number)


def score_answer(task: Mapping[str, Any], run: AgentRun) -> Score:
    """Did the agent produce the expected answer?

    Compare ``normalize_answer(run.final_answer)`` with
    ``normalize_answer(task["expected_answer"])``. Pass when they are equal, when
    both parse as numbers and those numbers are equal, or when the expected value
    appears in the answer as a whole word ("The capital is Paris." contains
    "paris"). An empty final answer always fails. The detail names both values so
    a failure is readable in the report.
    """
    expected = normalize_answer(str(task["expected_answer"]))
    actual = normalize_answer(run.final_answer)

    if not actual:
        return Score(passed=False, detail=f"empty final answer; expected {expected!r}")

    if actual == expected:
        return Score(passed=True, detail=f"matched {expected!r}")

    try:
        if float(actual) == float(expected):
            return Score(passed=True, detail=f"matched {expected!r} numerically")
    except ValueError:
        pass

    if re.search(rf"(?<!\w){re.escape(expected)}(?!\w)", actual):
        return Score(passed=True, detail=f"answer contains {expected!r}")

    return Score(passed=False, detail=f"expected {expected!r}, got {actual!r}")


def score_tools(task: Mapping[str, Any], run: AgentRun) -> Score:
    """Did the agent use the right tools and no useless ones?

    ``task["expected_tools"]`` is the list of tool names the task needs. Pass only
    when every expected tool appears at least once in ``run.tool_calls`` and no
    tool outside that list was called. Calling an expected tool more than once is
    allowed. Detail lists missing and unexpected tools.
    """
    expected = {str(name) for name in task["expected_tools"]}
    called = {call.tool for call in run.tool_calls}

    missing = sorted(expected - called)
    unexpected = sorted(called - expected)
    if missing or unexpected:
        parts: list[str] = []
        if missing:
            parts.append(f"missing tools: {', '.join(missing)}")
        if unexpected:
            parts.append(f"unexpected tools: {', '.join(unexpected)}")
        return Score(passed=False, detail="; ".join(parts))

    return Score(passed=True, detail=f"used exactly {', '.join(sorted(expected)) or 'no tools'}")


def score_steps(task: Mapping[str, Any], run: AgentRun) -> Score:
    """Did the agent finish within ``task["max_steps"]``?

    Pass when ``run.steps <= task["max_steps"]``. This scorer says nothing about
    whether the answer is right; that is ``score_answer``. Detail shows the steps
    used against the limit.
    """
    limit = int(task["max_steps"])
    if run.steps <= limit:
        return Score(passed=True, detail=f"{run.steps} step(s) of {limit} allowed")
    return Score(passed=False, detail=f"used {run.steps} steps, limit is {limit}")


def score_task(task: Mapping[str, Any], run: AgentRun) -> TaskScore:
    """Run all three scorers for one task and combine them."""
    return TaskScore(
        task_id=str(task["id"]),
        answer=score_answer(task, run),
        tools=score_tools(task, run),
        steps=score_steps(task, run),
    )
