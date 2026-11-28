"""Unit tests for the simulated cost and token accounting."""

from __future__ import annotations

import pytest

from app import config, cost


def test_cost_formula_matches_spec() -> None:
    price = config.ModelPrice(input_per_mtok=0.5, output_per_mtok=1.5)
    # 1M prompt tokens at $0.5 + 1M completion tokens at $1.5
    assert cost.simulated_cost_usd(1_000_000, 1_000_000, price) == pytest.approx(2.0)
    # 1,000 prompt and 500 completion
    assert cost.simulated_cost_usd(1_000, 500, price) == pytest.approx(0.0005 + 0.00075)


def test_unknown_model_costs_zero() -> None:
    assert cost.simulated_cost_usd(1_000_000, 1_000_000, None) == 0.0


def test_zero_tokens_cost_zero() -> None:
    price = config.ModelPrice(input_per_mtok=10.0, output_per_mtok=10.0)
    assert cost.simulated_cost_usd(0, 0, price) == 0.0


def test_price_for_reads_the_config_table() -> None:
    assert cost.price_for("cheap-test") is None
    for model_id, price in config.PRICE_TABLE.items():
        assert cost.price_for(model_id) is price


@pytest.mark.parametrize(
    ("text", "expected"),
    [("", 0), ("abcd", 1), ("abcde", 2), ("a" * 400, 100)],
)
def test_estimate_tokens_rounds_up(text: str, expected: int) -> None:
    assert cost.estimate_tokens(text) == expected


def test_resolve_usage_prefers_provider_counts() -> None:
    assert cost.resolve_usage(11, 22, "some prompt", "some answer") == (
        11,
        22,
        cost.TOKEN_SOURCE_PROVIDER,
    )


def test_resolve_usage_estimates_when_usage_missing() -> None:
    prompt_tokens, completion_tokens, source = cost.resolve_usage(None, None, "a" * 40, "b" * 8)
    assert (prompt_tokens, completion_tokens) == (10, 2)
    assert source == cost.TOKEN_SOURCE_ESTIMATED


def test_resolve_usage_estimates_when_only_one_count_present() -> None:
    prompt_tokens, completion_tokens, source = cost.resolve_usage(5, None, "a" * 4, "b" * 4)
    assert (prompt_tokens, completion_tokens) == (1, 1)
    assert source == cost.TOKEN_SOURCE_ESTIMATED
