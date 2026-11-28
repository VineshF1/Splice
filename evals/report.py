"""Compare stored exam runs across routing policies.

Reads the raw traces written by ``run_exam.py`` and produces:

- a markdown table of pass rate, simulated cost, latency, fallbacks, errors and
  requests per policy and run,
- a PNG chart of simulated cost vs pass rate,
- the one line the project asks for:

      Router vs always_strong: simulated cost change X%, pass-rate change Y points

Everything is recomputed from stored traces only. Nothing is invented, nothing is
extrapolated, and a policy with no stored run is reported as missing instead of
being given a number. Simulated cost is simulated: NVIDIA's free tier does not
bill per token.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent.agent import AgentRun
from evals.run_exam import EVALS_ROOT, run_from_dict
from evals.scorers import score_task

DEFAULT_RUNS = EVALS_ROOT / "runs"
DEFAULT_RESULTS = EVALS_ROOT / "results"
POLICIES = ("always_cheap", "always_strong", "router")


@dataclass(frozen=True)
class RunSummary:
    """Aggregated numbers for one policy run."""

    policy: str
    run_id: str
    tasks: int
    passed: int
    scored: int
    pass_rate: float | None
    simulated_cost_usd: float
    avg_latency_ms: float
    fallbacks: int
    errors: int
    requests: int


def load_payloads(runs_root: Path) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Group stored task files by (policy, run_id)."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if not runs_root.is_dir():
        return grouped
    for policy_dir in sorted(path for path in runs_root.iterdir() if path.is_dir()):
        for run_dir in sorted(path for path in policy_dir.iterdir() if path.is_dir()):
            payloads: list[dict[str, Any]] = []
            for path in sorted(run_dir.glob("*.json")):
                try:
                    payloads.append(json.loads(path.read_text(encoding="utf-8")))
                except (json.JSONDecodeError, OSError):
                    continue
            if payloads:
                grouped[(policy_dir.name, run_dir.name)] = payloads
    return grouped


def summarize(policy: str, run_id: str, payloads: list[dict[str, Any]]) -> RunSummary:
    """Aggregate one run. Scores are recomputed from the stored traces."""
    total_cost = 0.0
    total_latency = 0.0
    fallbacks = 0
    requests = 0
    errors = 0
    scored = 0
    passed = 0

    for payload in payloads:
        if payload.get("status") != "ok":
            errors += 1
            continue
        run: AgentRun = run_from_dict(payload.get("run") or {})
        total_cost += run.simulated_cost_usd
        total_latency += run.latency_ms
        fallbacks += run.fallback_steps
        requests += len(run.request_ids)
        try:
            task_score = score_task(payload["task"], run)
        except NotImplementedError:
            continue
        scored += 1
        if task_score.passed:
            passed += 1

    tasks = len(payloads)
    return RunSummary(
        policy=policy,
        run_id=run_id,
        tasks=tasks,
        passed=passed,
        scored=scored,
        pass_rate=(passed / scored) if scored else None,
        simulated_cost_usd=total_cost,
        avg_latency_ms=(total_latency / scored) if scored else 0.0,
        fallbacks=fallbacks,
        errors=errors,
        requests=requests,
    )


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def render_table(summaries: list[RunSummary]) -> str:
    """Markdown table, one row per policy run."""
    lines = [
        "| Policy | Run | Tasks | Pass rate | Simulated cost (USD) | Avg latency (ms) "
        "| Fallbacks | Errors | Requests |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in summaries:
        lines.append(
            f"| {item.policy} | {item.run_id} | {item.tasks} | {_pct(item.pass_rate)} "
            f"| {item.simulated_cost_usd:.6f} | {item.avg_latency_ms:.1f} "
            f"| {item.fallbacks} | {item.errors} | {item.requests} |"
        )
    return "\n".join(lines)


def range_note(summaries: list[RunSummary]) -> str:
    """Say how many times each policy was run, with the range across runs."""
    by_policy: dict[str, list[RunSummary]] = {}
    for item in summaries:
        by_policy.setdefault(item.policy, []).append(item)

    notes: list[str] = []
    for policy, items in by_policy.items():
        if len(items) < 2:
            continue
        rates = [item.pass_rate for item in items if item.pass_rate is not None]
        costs = [item.simulated_cost_usd for item in items]
        rate_text = (
            f"pass rate {min(rates) * 100:.1f}%-{max(rates) * 100:.1f}%"
            if rates
            else "pass rate n/a"
        )
        notes.append(
            f"- `{policy}` was run {len(items)} times: {rate_text}, "
            f"simulated cost ${min(costs):.6f}-${max(costs):.6f}"
        )
    return "\n".join(notes)


def latest(summaries: list[RunSummary], policy: str) -> RunSummary | None:
    """The newest run for a policy (run ids are UTC timestamps, so they sort)."""
    candidates = [item for item in summaries if item.policy == policy]
    return max(candidates, key=lambda item: item.run_id) if candidates else None


def compute_delta(
    router: RunSummary | None, strong: RunSummary | None
) -> tuple[float | None, float | None]:
    """(simulated cost change %, pass-rate change in points) for router vs strong."""
    if router is None or strong is None:
        return None, None
    cost_change: float | None = None
    if strong.simulated_cost_usd > 0:
        cost_change = (
            (router.simulated_cost_usd - strong.simulated_cost_usd)
            / strong.simulated_cost_usd
            * 100
        )
    pass_change: float | None = None
    if router.pass_rate is not None and strong.pass_rate is not None:
        pass_change = (router.pass_rate - strong.pass_rate) * 100
    return cost_change, pass_change


def delta_line(router: RunSummary | None, strong: RunSummary | None) -> str:
    """The required one-liner, or an honest statement that it cannot be computed."""
    if router is None:
        return "Router vs always_strong: no stored router run yet, nothing to compare."
    if strong is None:
        return "Router vs always_strong: no stored always_strong run yet, nothing to compare."
    cost_change, pass_change = compute_delta(router, strong)
    cost_text = (
        "not computable (always_strong simulated cost is $0.000000)"
        if cost_change is None
        else f"{cost_change:+.1f}%"
    )
    pass_text = (
        "not computable (unscored runs)" if pass_change is None else f"{pass_change:+.1f} points"
    )
    return (
        f"Router vs always_strong: simulated cost change {cost_text}, pass-rate change {pass_text}"
    )


def write_chart(summaries: list[RunSummary], path: Path) -> bool:
    """Bar chart of simulated cost and pass rate per policy. False if unavailable."""
    plottable = [item for item in summaries if item.pass_rate is not None]
    if not plottable:
        return False
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False

    labels = [f"{item.policy}\n{item.run_id}" for item in plottable]
    costs = [item.simulated_cost_usd for item in plottable]
    rates = [(item.pass_rate or 0.0) * 100 for item in plottable]

    figure, (cost_axis, rate_axis) = plt.subplots(1, 2, figsize=(11, 4.5))
    cost_axis.bar(labels, costs, color="#3b6ea5")
    cost_axis.set_title("Simulated cost per run (USD)")
    cost_axis.set_ylabel("simulated_cost_usd")
    rate_axis.bar(labels, rates, color="#8a6f3b")
    rate_axis.set_title("Pass rate")
    rate_axis.set_ylabel("percent of scored tasks")
    rate_axis.set_ylim(0, 100)
    figure.suptitle("LLM Gateway exam: simulated cost vs pass rate")
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=120)
    plt.close(figure)
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compare stored exam runs.")
    parser.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    parser.add_argument("--out-dir", default=str(DEFAULT_RESULTS))
    return parser


def main(args: argparse.Namespace) -> int:
    grouped = load_payloads(Path(args.runs_dir))
    if not grouped:
        print(f"No stored runs under {args.runs_dir}. Run evals/run_exam.py first.")
        return 1

    summaries = [
        summarize(policy, run_id, payloads)
        for (policy, run_id), payloads in sorted(grouped.items())
    ]

    table = render_table(summaries)
    notes = range_note(summaries)
    line = delta_line(latest(summaries, "router"), latest(summaries, "always_strong"))

    print(table)
    if notes:
        print()
        print(notes)
    print()
    print(line)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    chart_path = out_dir / "chart.png"
    chart_written = write_chart(summaries, chart_path)

    unscored = any(item.scored < item.tasks - item.errors for item in summaries)
    report = [
        "# Exam report",
        "",
        f"Generated {datetime.now(UTC).isoformat()} from stored runs in `{args.runs_dir}`.",
        "",
        "All cost numbers are **simulated**: NVIDIA's free tier does not bill per token, "
        "so real spend is $0. `simulated_cost_usd` uses the price table in `app/config.py`.",
        "",
        table,
        "",
    ]
    if notes:
        report += ["Repeated policies:", "", notes, ""]
    report += ["", line, ""]
    if unscored:
        report += [
            "Some tasks are unscored because `evals/scorers.py` is still a stub. "
            "Pass rate is computed over scored tasks only.",
            "",
        ]
    if chart_written:
        report += [f"![chart]({chart_path.name})", ""]
    (out_dir / "report.md").write_text("\n".join(report), encoding="utf-8")

    print(f"wrote {out_dir / 'report.md'}")
    if chart_written:
        print(f"wrote {chart_path}")
    else:
        print("chart skipped: no scored runs (or matplotlib is not installed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(build_parser().parse_args()))
