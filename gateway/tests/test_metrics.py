"""Tests for the metric math in evals/metrics.py."""

from __future__ import annotations

from typing import Any

from evals.metrics import accuracy, percentile, summarize_policy


def _payload(answer: str = "Paris", tools: tuple[str, ...] = ("lookup",)) -> dict[str, Any]:
    return {
        "status": "ok",
        "task": {
            "id": "e01",
            "question": "q",
            "expected_answer": "Paris",
            "expected_tools": ["lookup"],
            "max_steps": 3,
            "difficulty": "easy",
        },
        "run": {
            "final_answer": answer,
            "tool_calls": [{"tool": name, "arguments": {}, "result": "x"} for name in tools],
            "steps": 2,
            "request_ids": ["r1", "r2"],
            "simulated_cost_usd": 0.001,
            "latency_ms": 100.0,
            "fallback_steps": 0,
        },
    }


def _row(cost: float = 0.001, latency: float = 100.0, status: str = "success") -> dict[str, Any]:
    return {
        "policy_tag": "router",
        "model": "m",
        "status": status,
        "simulated_cost_usd": cost,
        "latency_ms": latency,
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cache_hit": 0,
        "retries": 0,
        "fallback_used": 0,
        "token_source": "provider",
    }


def test_percentile_uses_real_values() -> None:
    values = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert percentile(values, 0.50) == 30.0
    assert percentile(values, 0.95) == 50.0
    assert percentile([], 0.95) == 0.0


def test_accuracy_counts_each_scorer() -> None:
    result = accuracy([_payload(), _payload(tools=())])

    assert result["scored"] == 2
    assert result["passed"] == 1
    assert result["answer"] == 1.0
    assert result["tools"] == 0.5
    assert result["steps"] == 1.0


def test_summarize_policy_computes_per_request_numbers() -> None:
    rows = [_row(cost=0.002, latency=100.0), _row(cost=0.004, latency=300.0)]
    summary = summarize_policy(rows, accuracy([_payload()]))

    assert summary["requests"] == 2
    assert summary["cost"] == 0.006
    assert summary["cost_per_request"] == 0.003
    assert summary["latency_mean"] == 200.0
    assert summary["latency_p50"] in (100.0, 300.0)
    assert summary["tokens_per_request"] == 15
    assert summary["cost_per_passed_task"] == 0.006


def test_summarize_policy_handles_no_rows() -> None:
    summary = summarize_policy([], accuracy([]))

    assert summary["requests"] == 0
    assert summary["cost_per_request"] == 0.0
    assert summary["cost_per_passed_task"] is None
