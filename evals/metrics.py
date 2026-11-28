"""Per-policy metrics from stored exam traces and the gateway log.

Accuracy comes from the scorers, latency and cost per request come from
``request_logs``, and only requests that appear in a stored trace are counted, so
a stray manual call cannot skew the numbers.

    python evals/metrics.py                 # print the table
    python evals/metrics.py --write         # also write evals/results/metrics.md
"""

from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

from evals.report import DEFAULT_RUNS, load_payloads
from evals.run_exam import run_from_dict
from evals.scorers import score_task

RESULTS_DIR = Path(__file__).resolve().parent / "results"
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "gateway.db"


def request_ids(payloads: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for payload in payloads:
        ids.extend(str(item) for item in (payload.get("run") or {}).get("request_ids", []))
    return ids


def percentile(values: list[float], fraction: float) -> float:
    """Nearest-rank percentile, so the number always exists in the data."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def load_requests(db_path: Path, ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Rows from request_logs grouped by policy_tag, restricted to ``ids``."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if not db_path.is_file() or not ids:
        return grouped
    placeholders = ",".join("?" for _ in ids)
    query = (
        "SELECT policy_tag, model, status, simulated_cost_usd, latency_ms, "
        "prompt_tokens, completion_tokens, cache_hit, retries, fallback_used, token_source "
        f"FROM request_logs WHERE request_id IN ({placeholders})"
    )
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        for row in connection.execute(query, ids):
            grouped[str(row["policy_tag"])].append(dict(row))
    return grouped


def accuracy(payloads: list[dict[str, Any]]) -> dict[str, Any]:
    """Pass rates overall, per difficulty, and per scorer."""
    per_scorer = {"answer": 0, "tools": 0, "steps": 0}
    per_difficulty: dict[str, list[int]] = defaultdict(list)
    passed = scored = 0
    for payload in payloads:
        if payload.get("status") != "ok":
            continue
        run = run_from_dict(payload.get("run") or {})
        try:
            result = score_task(payload["task"], run)
        except NotImplementedError:
            continue
        scored += 1
        passed += int(result.passed)
        per_scorer["answer"] += int(result.answer.passed)
        per_scorer["tools"] += int(result.tools.passed)
        per_scorer["steps"] += int(result.steps.passed)
        per_difficulty[str(payload["task"].get("difficulty", "?"))].append(int(result.passed))
    return {
        "scored": scored,
        "passed": passed,
        "pass_rate": (passed / scored) if scored else None,
        "answer": (per_scorer["answer"] / scored) if scored else None,
        "tools": (per_scorer["tools"] / scored) if scored else None,
        "steps": (per_scorer["steps"] / scored) if scored else None,
        "difficulty": {
            name: (sum(values) / len(values)) for name, values in sorted(per_difficulty.items())
        },
    }


def summarize_policy(rows: list[dict[str, Any]], acc: dict[str, Any]) -> dict[str, Any]:
    requests = len(rows)
    cost = sum(float(row["simulated_cost_usd"]) for row in rows)
    latencies = [float(row["latency_ms"]) for row in rows]
    tokens = sum(int(row["prompt_tokens"]) + int(row["completion_tokens"]) for row in rows)
    passed = acc["passed"]
    return {
        "requests": requests,
        "cost": cost,
        "cost_per_request": (cost / requests) if requests else 0.0,
        "cost_per_passed_task": (cost / passed) if passed else None,
        "latency_mean": (sum(latencies) / requests) if requests else 0.0,
        "latency_p50": percentile(latencies, 0.50),
        "latency_p95": percentile(latencies, 0.95),
        "tokens": tokens,
        "tokens_per_request": (tokens / requests) if requests else 0.0,
        "errors": sum(1 for row in rows if row["status"] == "error"),
        "cache_hits": sum(1 for row in rows if row["cache_hit"]),
        "retries": sum(int(row["retries"]) for row in rows),
        "fallbacks": sum(1 for row in rows if row["fallback_used"]),
        "estimated_tokens": sum(1 for row in rows if row["token_source"] == "estimated"),
        "models": sorted({str(row["model"]) for row in rows}),
        **acc,
    }


def pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def money(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.8f}"


def render(summaries: dict[str, dict[str, Any]]) -> str:
    """Two markdown tables: accuracy, then latency and cost."""
    head = (
        "| Policy | Tasks | Accuracy | Answer | Tools | Steps | Cost (USD) "
        "| Cost/request | Cost/passed task | Latency p50 | Latency p95 "
        "| Tokens/request | Requests |"
    )
    lines = [head, "| " + " | ".join(["---"] * 13) + " |"]
    for policy, item in summaries.items():
        lines.append(
            f"| {policy} | {item['scored']} | {pct(item['pass_rate'])} | {pct(item['answer'])} "
            f"| {pct(item['tools'])} | {pct(item['steps'])} | {money(item['cost'])} "
            f"| {money(item['cost_per_request'])} | {money(item['cost_per_passed_task'])} "
            f"| {item['latency_p50']:.0f} ms | {item['latency_p95']:.0f} ms "
            f"| {item['tokens_per_request']:.0f} | {item['requests']} |"
        )
    lines += [
        "",
        "| Policy | easy | medium | hard | errors | cache hits | retries | fallbacks |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for policy, item in summaries.items():
        diff = item["difficulty"]
        lines.append(
            f"| {policy} | {pct(diff.get('easy'))} | {pct(diff.get('medium'))} "
            f"| {pct(diff.get('hard'))} | {item['errors']} | {item['cache_hits']} "
            f"| {item['retries']} | {item['fallbacks']} |"
        )
    return "\n".join(lines)


def collect(db_path: Path, runs_root: Path) -> dict[str, dict[str, Any]]:
    grouped = load_payloads(runs_root)
    summaries: dict[str, dict[str, Any]] = {}
    for policy, run_id in sorted(grouped):
        payloads = grouped[(policy, run_id)]
        by_policy = load_requests(db_path, request_ids(payloads))
        rows = [row for items in by_policy.values() for row in items]
        summaries[f"{policy} ({run_id})"] = summarize_policy(rows, accuracy(payloads))
    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-policy exam metrics.")
    parser.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--write", action="store_true", help="write evals/results/metrics.md")
    args = parser.parse_args(argv)

    summaries = collect(Path(args.db), Path(args.runs_dir))
    if not summaries:
        print(f"No stored runs under {args.runs_dir}.")
        return 1

    table = render(summaries)
    print(table)
    print()
    print("All cost numbers are simulated_cost_usd; NVIDIA's free tier bills $0.")

    if args.write:
        out = RESULTS_DIR / "metrics.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            "# Exam metrics\n\n" + table + "\n\nAll cost numbers are simulated.\n",
            encoding="utf-8",
        )
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
