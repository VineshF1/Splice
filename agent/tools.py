"""Tools the agent can call: a safe calculator and a local fact lookup."""

from __future__ import annotations

import ast
import json
import operator
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

FACTS_PATH = Path(__file__).with_name("facts.json")

_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_MAX_EXPONENT = 64


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        if isinstance(node.value, bool):
            raise ValueError("booleans are not numbers")
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_EXPONENT:
            raise ValueError("exponent too large")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    raise ValueError(f"unsupported expression element: {type(node).__name__}")


def calculator(expression: str) -> str:
    """Evaluate arithmetic without eval(). Returns a string, or "error: ..."."""
    try:
        value = _eval_node(ast.parse(expression, mode="eval"))
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, TypeError) as exc:
        return f"error: {exc}"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(round(value, 6))
    return str(value)


def normalize_key(text: str) -> str:
    """Lowercase, strip punctuation, and collapse whitespace."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


_facts_cache: dict[str, str] | None = None


def facts() -> dict[str, str]:
    """Load and cache the local fact list. Keys are already normalized."""
    global _facts_cache
    if _facts_cache is None:
        raw: dict[str, str] = json.loads(FACTS_PATH.read_text(encoding="utf-8"))
        _facts_cache = {normalize_key(key): value for key, value in raw.items()}
    return _facts_cache


def lookup(key: str) -> str:
    """Answer from the local fact list, or "not found: <key>"."""
    value = facts().get(normalize_key(key))
    if value is None:
        return f"not found: {key}"
    return value


TOOL_NAMES = ("calculator", "lookup")


def run_tool(name: str, arguments: dict[str, Any]) -> str:
    """Dispatch a tool call. Unknown tools and bad arguments return an error string."""
    if name == "calculator":
        expression = arguments.get("expression")
        if not isinstance(expression, str) or not expression.strip():
            return "error: calculator needs a non-empty 'expression' string"
        return calculator(expression)
    if name == "lookup":
        key = arguments.get("key")
        if not isinstance(key, str) or not key.strip():
            return "error: lookup needs a non-empty 'key' string"
        return lookup(key)
    return f"error: unknown tool {name!r}; available tools: {', '.join(TOOL_NAMES)}"
