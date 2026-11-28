"""Offline exam smoke run: a few tasks against the mock provider.

This is what CI runs instead of a real exam. It starts the app in-process, points
it at a scripted provider, drives the real agent through the real HTTP endpoints,
and checks the answers. No key, no network, no simulated spend beyond $0.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx

from agent.agent import GatewayAgent
from app.config import Settings
from app.main import create_app
from app.providers import Completion, MockProviderClient

EVALS_ROOT = Path(__file__).resolve().parent

# task id -> the exact turns the fake model takes
PLAN: dict[str, list[str]] = {
    "e01": [
        '{"tool": "lookup", "arguments": {"key": "capital of france"}}',
        '{"final_answer": "Paris"}',
    ],
    "m01": [
        '{"tool": "calculator", "arguments": {"expression": "17 * 23"}}',
        '{"final_answer": "391"}',
    ],
    "h01": [
        '{"tool": "lookup", "arguments": {"key": "number of moons of mars"}}',
        '{"tool": "calculator", "arguments": {"expression": "2 * 3"}}',
        '{"final_answer": "6"}',
    ],
}


def _tasks() -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = json.loads((EVALS_ROOT / "tasks.json").read_text("utf-8"))
    return [task for task in tasks if task["id"] in PLAN]


async def main() -> int:
    tasks = _tasks()
    script: list[Completion | Exception] = []
    for task in tasks:
        for turn in PLAN[task["id"]]:
            script.append(Completion(text=turn, model="mock-cheap"))

    settings = Settings(
        cheap_model="mock-cheap",
        strong_model="mock-strong",
        fallback_model="mock-fallback",
        database_url="sqlite+aiosqlite:///./data/mock_exam.db",
        cache_enabled=False,
        retry_base_delay_s=0.0,
    )
    app = create_app(settings=settings, provider=MockProviderClient(script=script))

    failures = 0
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            for task in tasks:
                agent = GatewayAgent(client=client, policy="always_cheap")
                run = await agent.run(str(task["question"]))
                ok = run.final_answer.strip().lower() == str(task["expected_answer"]).lower()
                failures += 0 if ok else 1
                print(
                    f"{task['id']}: {'pass' if ok else 'fail'} "
                    f"answer={run.final_answer!r} steps={run.steps} "
                    f"tools={[call.tool for call in run.tool_calls]}"
                )

    print(f"mock exam: {len(tasks) - failures}/{len(tasks)} tasks passed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
