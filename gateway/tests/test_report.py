"""Tests for the exam report: aggregation and the router-vs-strong delta."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals.report import (
    RunSummary,
    compute_delta,
    delta_line,
    latest,
    load_payloads,
    render_table,
    summarize,
)


def _payload(
    task_id: str = "e01",
    *,
    answer: str = "Paris",
    cost: float = 0.0,
    latency: float = 100.0,
    steps: int = 2,
    requests: int = 2,
    fallbacks: int = 0,
    status: str = "ok",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "task_id": task_id,
        "policy": "always_cheap",
        "status": status,
        "task": {
            "id": task_id,
            "question": "q",
            "expected_answer": "Paris",
            "expected_tools": ["lookup"],
            "max_steps": 3,
        },
        "recorded_at": "2026-01-01T00:00:00+00:00",
    }
    if status == "ok":
        payload["run"] = {
            "final_answer": answer,
            "tool_calls": [{"tool": "lookup", "arguments": {}, "result": "Paris"}],
            "steps": steps,
            "request_ids": [f"r{i}" for i in range(requests)],
            "simulated_cost_usd": cost,
            "latency_ms": latency,
            "fallback_steps": fallbacks,
        }
    else:
        payload["error"] = "gateway returned HTTP 502"
    return payload


def _write_run(root: Path, policy: str, run_id: str, payloads: list[dict]) -> None:
    run_dir = root / policy / run_id
    run_dir.mkdir(parents=True)
    for payload in payloads:
        (run_dir / f"{payload['task_id']}.json").write_text(json.dumps(payload), encoding="utf-8")


def test_load_payloads_groups_by_policy_and_run(tmp_path: Path) -> None:
    _write_run(tmp_path, "always_cheap", "20260101T000000Z", [_payload("e01")])
    _write_run(tmp_path, "always_strong", "20260101T010000Z", [_payload("e01")])

    grouped = load_payloads(tmp_path)

    assert set(grouped) == {
        ("always_cheap", "20260101T000000Z"),
        ("always_strong", "20260101T010000Z"),
    }


def test_load_payloads_ignores_missing_root(tmp_path: Path) -> None:
    assert load_payloads(tmp_path / "nope") == {}


def test_summarize_sums_cost_latency_requests_and_fallbacks() -> None:
    payloads = [
        _payload("e01", cost=0.001, latency=100.0, requests=2, fallbacks=1),
        _payload("e02", cost=0.002, latency=300.0, requests=3, fallbacks=0),
    ]

    summary = summarize("always_cheap", "run-1", payloads)

    assert summary.tasks == 2
    assert summary.simulated_cost_usd == 0.003
    assert summary.requests == 5
    assert summary.fallbacks == 1
    assert summary.errors == 0
    assert summary.pass_rate is None or 0.0 <= summary.pass_rate <= 1.0


def test_summarize_counts_errors_without_a_run() -> None:
    payloads = [_payload("e01"), _payload("e02", status="error")]

    summary = summarize("always_cheap", "run-1", payloads)

    assert summary.tasks == 2
    assert summary.errors == 1


def test_delta_math() -> None:
    router = RunSummary(
        policy="router",
        run_id="r2",
        tasks=10,
        passed=9,
        scored=10,
        pass_rate=0.9,
        simulated_cost_usd=0.003,
        avg_latency_ms=100.0,
        fallbacks=1,
        errors=0,
        requests=20,
    )
    strong = RunSummary(
        policy="always_strong",
        run_id="r1",
        tasks=10,
        passed=10,
        scored=10,
        pass_rate=1.0,
        simulated_cost_usd=0.004,
        avg_latency_ms=120.0,
        fallbacks=0,
        errors=0,
        requests=10,
    )

    cost_change, pass_change = compute_delta(router, strong)

    assert cost_change == pytest.approx(-25.0)
    assert pass_change == pytest.approx(-10.0)


def test_delta_needs_both_sides() -> None:
    assert compute_delta(None, None) == (None, None)
    assert "no stored router run" in delta_line(None, None)
    assert "no stored always_strong run" in delta_line(
        RunSummary("router", "r", 1, 1, 1, 1.0, 0.0, 1.0, 0, 0, 1), None
    )


def test_delta_line_formats_both_changes() -> None:
    router = RunSummary("router", "r2", 10, 9, 10, 0.9, 0.003, 100.0, 1, 0, 20)
    strong = RunSummary("always_strong", "r1", 10, 10, 10, 1.0, 0.004, 120.0, 0, 0, 10)

    line = delta_line(router, strong)

    assert line.startswith("Router vs always_strong: simulated cost change -25.0%")
    assert "pass-rate change -10.0 points" in line


def test_delta_line_refuses_to_divide_by_zero() -> None:
    router = RunSummary("router", "r2", 1, 1, 1, 1.0, 0.0, 1.0, 0, 0, 1)
    strong = RunSummary("always_strong", "r1", 1, 1, 1, 1.0, 0.0, 1.0, 0, 0, 1)

    assert "not computable" in delta_line(router, strong)


def test_render_table_has_one_row_per_run() -> None:
    router = RunSummary("router", "r2", 10, 9, 10, 0.9, 0.003, 100.0, 1, 0, 20)
    table = render_table([router])

    assert "| router | r2 | 10 | 90.0% |" in table
    assert "0.003000" in table


def test_latest_picks_the_newest_run_id() -> None:
    older = RunSummary("router", "20260101T000000Z", 1, 1, 1, 1.0, 0.0, 1.0, 0, 0, 1)
    newer = RunSummary("router", "20260102T000000Z", 1, 1, 1, 1.0, 0.0, 1.0, 0, 0, 1)

    assert latest([older, newer], "router") is newer
    assert latest([older, newer], "always_strong") is None
