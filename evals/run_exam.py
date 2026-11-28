"""Run the agent exam under one routing policy and save every raw trace.

Cache is off during exams: the agent sends ``X-Bypass-Cache: 1`` on every step,
so a later policy never gets a free hit from an earlier one.

Every finished task is written to disk immediately, before scoring, so a crashed
or interrupted run can be resumed without spending credits twice:

    python evals/run_exam.py --policy always_cheap --max-requests 60
    python evals/run_exam.py --policy always_cheap --max-requests 60 --resume

A task that is already in the run directory is skipped. The request budget counts
the requests already stored in that run directory, so resuming does not reset it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from agent.agent import AgentError, AgentRun, GatewayAgent, ToolCall
from evals.scorers import score_task

EVALS_ROOT = Path(__file__).resolve().parent
DEFAULT_TASKS = EVALS_ROOT / "tasks.json"
DEFAULT_RUNS = EVALS_ROOT / "runs"
POLICIES = ("always_cheap", "always_strong", "router")
MAX_STEPS_CAP = 6


def load_tasks(path: Path) -> list[dict[str, Any]]:
    """Read and validate the task list."""
    tasks: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    if not tasks:
        raise SystemExit(f"{path} has no tasks")
    required = {"id", "question", "expected_answer", "expected_tools", "max_steps"}
    for task in tasks:
        missing = required - set(task)
        if missing:
            raise SystemExit(f"task {task.get('id')!r} is missing {sorted(missing)}")
    return tasks


def run_to_dict(run: AgentRun) -> dict[str, Any]:
    return {
        "final_answer": run.final_answer,
        "tool_calls": [
            {"tool": call.tool, "arguments": call.arguments, "result": call.result}
            for call in run.tool_calls
        ],
        "steps": run.steps,
        "request_ids": run.request_ids,
        "simulated_cost_usd": run.simulated_cost_usd,
        "latency_ms": run.latency_ms,
        "fallback_steps": run.fallback_steps,
    }


def run_from_dict(payload: dict[str, Any]) -> AgentRun:
    """Rebuild an AgentRun from a stored trace (used by report.py and rescoring)."""
    return AgentRun(
        final_answer=str(payload.get("final_answer", "")),
        tool_calls=[
            ToolCall(
                tool=str(call.get("tool", "")),
                arguments=dict(call.get("arguments") or {}),
                result=str(call.get("result", "")),
            )
            for call in payload.get("tool_calls", [])
        ],
        steps=int(payload.get("steps", 0)),
        request_ids=[str(item) for item in payload.get("request_ids", [])],
        simulated_cost_usd=float(payload.get("simulated_cost_usd", 0.0) or 0.0),
        latency_ms=float(payload.get("latency_ms", 0.0) or 0.0),
        fallback_steps=int(payload.get("fallback_steps", 0)),
    )


def new_run_dir(runs_root: Path, policy: str) -> Path:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = runs_root / policy / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def latest_run_dir(runs_root: Path, policy: str) -> Path | None:
    policy_dir = runs_root / policy
    if not policy_dir.is_dir():
        return None
    runs = sorted((path for path in policy_dir.iterdir() if path.is_dir()), reverse=True)
    return runs[0] if runs else None


def stored_requests(run_dir: Path) -> int:
    """Count gateway requests already recorded in a run directory."""
    total = 0
    for path in run_dir.glob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        total += len(payload.get("run", {}).get("request_ids", []))
    return total


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


async def run_task(
    task: dict[str, Any],
    policy: str,
    client: httpx.AsyncClient,
    run_dir: Path,
) -> dict[str, Any]:
    """Run one task, store the raw trace first, then attach scores."""
    path = run_dir / f"{task['id']}.json"
    agent = GatewayAgent(
        client=client,
        policy=policy,
        max_steps=min(int(task["max_steps"]), MAX_STEPS_CAP),
    )
    try:
        run = await agent.run(str(task["question"]))
    except AgentError as exc:
        payload = {
            "task_id": task["id"],
            "policy": policy,
            "status": "error",
            "error": str(exc),
            "task": task,
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        _write(path, payload)
        return payload

    payload: dict[str, Any] = {
        "task_id": task["id"],
        "policy": policy,
        "status": "ok",
        "task": task,
        "run": run_to_dict(run),
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    _write(path, payload)

    try:
        payload["scores"] = score_task(task, run).to_dict()
        payload["scoring"] = "ok"
    except NotImplementedError:
        payload["scores"] = None
        payload["scoring"] = "not_implemented"
    _write(path, payload)
    return payload


async def main(args: argparse.Namespace) -> int:
    tasks = load_tasks(Path(args.tasks))
    runs_root = Path(args.runs_dir)

    if args.resume:
        run_dir = latest_run_dir(runs_root, args.policy)
        if run_dir is None:
            print(f"--resume given but no run exists for {args.policy}; starting a new one.")
            run_dir = new_run_dir(runs_root, args.policy)
    else:
        run_dir = new_run_dir(runs_root, args.policy)

    async with httpx.AsyncClient(
        base_url=args.gateway_url.rstrip("/"),
        timeout=httpx.Timeout(args.timeout_s),
    ) as client:
        try:
            health = await client.get("/health")
        except httpx.HTTPError as exc:
            print(f"Cannot reach the gateway at {args.gateway_url}: {exc}", file=sys.stderr)
            return 1
        if health.status_code != 200:
            print(f"Gateway health check failed: HTTP {health.status_code}", file=sys.stderr)
            return 1

        used = stored_requests(run_dir)
        print(f"policy={args.policy} run={run_dir.name} requests_already_used={used}")
        ran = 0
        skipped_existing = 0
        stopped_for_budget = False

        for task in tasks:
            path = run_dir / f"{task['id']}.json"
            if path.exists():
                skipped_existing += 1
                continue
            if used >= args.max_requests:
                stopped_for_budget = True
                break

            payload = await run_task(task, args.policy, client, run_dir)
            used += len(payload.get("run", {}).get("request_ids", []))
            ran += 1
            if payload["status"] == "error":
                print(f"  {task['id']}: error {payload['error'][:120]}")
            else:
                scores = payload.get("scores")
                verdict = "unscored" if scores is None else ("pass" if scores["passed"] else "fail")
                print(f"  {task['id']}: {verdict} steps={payload['run']['steps']}")

    print(
        f"done: ran={ran} skipped_existing={skipped_existing} "
        f"requests_used={used} budget={args.max_requests}"
    )
    if stopped_for_budget:
        print("stopped: request budget reached")
    if used > args.max_requests:
        print(
            "note: the last task started before the budget was reached, "
            f"so the total went over by {used - args.max_requests} request(s)"
        )
    print(f"raw traces: {run_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the agent exam under one policy.")
    parser.add_argument("--policy", required=True, choices=POLICIES)
    parser.add_argument(
        "--max-requests",
        type=int,
        default=60,
        help="stop once this many gateway requests have been spent in this run",
    )
    parser.add_argument("--tasks", default=str(DEFAULT_TASKS))
    parser.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8000")
    parser.add_argument("--timeout-s", type=float, default=120.0)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="continue the newest run directory for this policy instead of starting one",
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(build_parser().parse_args())))
