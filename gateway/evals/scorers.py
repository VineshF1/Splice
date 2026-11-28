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
    ``normalize_answer(task["expected_answer"])`` and pass only on equality.
    The detail must name what was expected and what was produced, so a failure
    is readable in the report. An empty final answer always fails.
    """
    raise NotImplementedError("score_answer() is yours to implement; see the docstring")


def score_tools(task: Mapping[str, Any], run: AgentRun) -> Score:
    """Did the agent use the right tools and no useless ones?

    ``task["expected_tools"]`` is the list of tool names the task needs. Pass only
    when every expected tool appears at least once in ``run.tool_calls`` and no
    tool outside that list was called. Calling an expected tool more than once is
    allowed. Detail must list missing and unexpected tools.
    """
    raise NotImplementedError("score_tools() is yours to implement; see the docstring")


def score_steps(task: Mapping[str, Any], run: AgentRun) -> Score:
    """Did the agent finish within ``task["max_steps"]``?

    Pass when ``run.steps <= task["max_steps"]``. This scorer says nothing about
    whether the answer is right; that is ``score_answer``. Detail must show the
    steps used against the limit.
    """
    raise NotImplementedError("score_steps() is yours to implement; see the docstring")


def score_task(task: Mapping[str, Any], run: AgentRun) -> TaskScore:
    """Run all three scorers for one task and combine them."""
    return TaskScore(
        task_id=str(task["id"]),
        answer=score_answer(task, run),
        tools=score_tools(task, run),
        steps=score_steps(task, run),
    )
