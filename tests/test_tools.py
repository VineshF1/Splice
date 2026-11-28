"""Tests for the safe calculator and the local fact lookup."""

from __future__ import annotations

import pytest

from agent.tools import calculator, facts, lookup, normalize_key, run_tool


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2+2", "4"),
        ("17 * 23", "391"),
        ("144 / 12", "12"),
        ("10 / 4", "2.5"),
        ("2 ** 10", "1024"),
        ("(45 + 55) * 3", "300"),
        ("-5 + 8", "3"),
        ("81 / 9 + 12", "21"),
        ("15 % 4", "3"),
        ("7 // 2", "3"),
    ],
)
def test_calculator_arithmetic(expression: str, expected: str) -> None:
    assert calculator(expression) == expected


def test_calculator_integral_float_has_no_trailing_zero() -> None:
    assert calculator("4 / 2") == "2"


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('echo hi')",
        "os.system('echo hi')",
        "open('x')",
        "x + 1",
        "2 ** 1000",
        "1 / 0",
        "",
        "2 +",
    ],
)
def test_calculator_rejects_unsafe_or_invalid_input(expression: str) -> None:
    assert calculator(expression).startswith("error:")


def test_normalize_key_strips_punctuation_and_case() -> None:
    assert normalize_key("  Capital of   FRANCE? ") == "capital of france"


def test_lookup_finds_a_fact_regardless_of_case_and_punctuation() -> None:
    assert lookup("Capital of France?") == "Paris"
    assert lookup("capital of france") == "Paris"


def test_lookup_misses_clearly() -> None:
    assert lookup("capital of atlantis") == "not found: capital of atlantis"


def test_facts_keys_are_all_normalized() -> None:
    for key in facts():
        assert key == normalize_key(key)


def test_run_tool_dispatches_and_reports_bad_calls() -> None:
    assert run_tool("calculator", {"expression": "2+2"}) == "4"
    assert run_tool("lookup", {"key": "capital of japan"}) == "Tokyo"
    assert run_tool("calculator", {}).startswith("error:")
    assert run_tool("lookup", {"key": "   "}).startswith("error:")
    assert run_tool("telepathy", {}).startswith("error: unknown tool")
