"""A small tool-using agent that talks to the gateway over HTTP.

Every model call goes through ``POST /v1/chat`` on this gateway, never straight
to NVIDIA. That is what makes the eval runs comparable across routing policies:
the gateway is the only place a model is chosen.

The model is asked to answer with one JSON object per turn:

    {"tool": "calculator", "arguments": {"expression": "2+2"}}
    {"tool": "lookup", "arguments": {"key": "capital of france"}}
    {"final_answer": "Paris"}

Anything that is not valid JSON is treated as a final answer, so a chatty model
still produces a usable trace instead of an exception.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import TOOL_RESULT_PREFIX

from .tools import TOOL_NAMES, run_tool

MAX_STEPS_CAP = 6


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool invocation and what it returned."""

    tool: str
    arguments: dict[str, Any]
    result: str


@dataclass(frozen=True, slots=True)
class AgentRun:
    """Everything one agent run produced.

    ``simulated_cost_usd``, ``latency_ms`` and ``fallback_steps`` are summed from
    the gateway's own response fields, so a report can be rebuilt from a stored
    trace without touching the database or the provider.
    """

    final_answer: str
    tool_calls: list[ToolCall]
    steps: int
    request_ids: list[str]
    simulated_cost_usd: float = 0.0
    latency_ms: float = 0.0
    fallback_steps: int = 0


class AgentError(RuntimeError):
    """The gateway returned a non-200 response while the agent was running."""

    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(f"gateway returned HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _system_prompt(max_steps: int) -> str:
    return (
        "You are a tool-using assistant. Answer the question using the tools when they help.\n"
        "Reply with exactly ONE JSON object and nothing else.\n"
        '- Tool call: {"tool": "calculator", "arguments": {"expression": "2+2"}}\n'
        '- Tool call: {"tool": "lookup", "arguments": {"key": "capital of france"}}\n'
        '- Final answer: {"final_answer": "Paris"}\n'
        f"Tools available: {', '.join(TOOL_NAMES)}.\n"
        "- calculator(expression): arithmetic only, numbers and + - * / // % ** ( ).\n"
        "- lookup(key): one fact from a small local fact list.\n"
        f'Tool results arrive as messages starting with "{TOOL_RESULT_PREFIX}".\n'
        f"You have at most {max_steps} steps. The final answer must be short: just the value.\n"
    )


def parse_action(text: str) -> dict[str, Any] | None:
    """Extract one JSON object from a model reply, or None when there is none."""
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        candidate = candidate.split("\n", 1)[-1] if "\n" in candidate else candidate
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(candidate[start : end + 1])
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


@dataclass
class GatewayAgent:
    """Runs a question to a final answer through the gateway, with a step budget."""

    client: httpx.AsyncClient
    policy: str = "always_cheap"
    max_steps: int = MAX_STEPS_CAP
    max_tokens: int | None = 512
    _steps_used: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        self.max_steps = min(self.max_steps, MAX_STEPS_CAP)

    async def run(self, question: str) -> AgentRun:
        """Ask ``question``, calling tools until the model answers or the budget ends."""
        messages: list[dict[str, str]] = [
            {"role": "system", "content": _system_prompt(self.max_steps)},
            {"role": "user", "content": question},
        ]
        tool_calls: list[ToolCall] = []
        request_ids: list[str] = []
        steps = 0
        answer = ""
        last_text = ""
        total_cost = 0.0
        total_latency = 0.0
        fallback_steps = 0

        while steps < self.max_steps:
            steps += 1
            body = await self._chat(messages)
            request_ids.append(str(body.get("request_id", "")))
            total_cost += float(body.get("simulated_cost_usd", 0.0) or 0.0)
            total_latency += float(body.get("latency_ms", 0.0) or 0.0)
            if body.get("fallback_used"):
                fallback_steps += 1
            last_text = str(body.get("answer", ""))
            action = parse_action(last_text)

            if action is None or "final_answer" in action:
                answer = (
                    str(action["final_answer"]).strip()
                    if action is not None and "final_answer" in action
                    else last_text.strip()
                )
                break

            tool_name = str(action.get("tool", ""))
            raw_arguments = action.get("arguments")
            arguments = raw_arguments if isinstance(raw_arguments, dict) else {}
            result = run_tool(tool_name, arguments)
            tool_calls.append(ToolCall(tool=tool_name, arguments=arguments, result=result))
            messages.append({"role": "assistant", "content": last_text})
            messages.append(
                {
                    "role": "user",
                    "content": f"{TOOL_RESULT_PREFIX} ({tool_name}): {result}",
                }
            )

        if not answer:
            answer = last_text.strip()

        self._steps_used = steps
        return AgentRun(
            final_answer=answer,
            tool_calls=tool_calls,
            steps=steps,
            request_ids=request_ids,
            simulated_cost_usd=total_cost,
            latency_ms=total_latency,
            fallback_steps=fallback_steps,
        )

    async def _chat(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        payload: dict[str, Any] = {"messages": messages}
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        response = await self.client.post(
            "/v1/chat",
            json=payload,
            headers={"X-Policy": self.policy, "X-Bypass-Cache": "1"},
        )
        if response.status_code != 200:
            raise AgentError(response.status_code, response.text[:500])
        body: dict[str, Any] = response.json()
        return body
