"""Simulated cost calculation and token accounting.

Every value produced here is simulated: NVIDIA's free tier does not bill per
token. The formula is fixed by the project spec:

    simulated_cost_usd = prompt_tokens / 1_000_000 * input_price
                       + completion_tokens / 1_000_000 * output_price
"""

from __future__ import annotations

import math

from . import config

TOKEN_SOURCE_PROVIDER = "provider"
TOKEN_SOURCE_ESTIMATED = "estimated"


def price_for(model: str) -> config.ModelPrice | None:
    """Return the simulated price for ``model``, or None when unconfigured."""
    return config.PRICE_TABLE.get(model)


def estimate_tokens(text: str) -> int:
    """Estimate tokens as len(text) / 4, rounded up. Empty text is 0 tokens."""
    if not text:
        return 0
    return math.ceil(len(text) / 4)


def resolve_usage(
    prompt_tokens: int | None,
    completion_tokens: int | None,
    prompt_text: str,
    completion_text: str,
) -> tuple[int, int, str]:
    """Return (prompt_tokens, completion_tokens, token_source).

    Uses the provider's ``usage`` field when both counts are present. If either
    is missing, both are estimated from the text and the source is "estimated".
    """
    if prompt_tokens is not None and completion_tokens is not None:
        return prompt_tokens, completion_tokens, TOKEN_SOURCE_PROVIDER
    return (
        estimate_tokens(prompt_text),
        estimate_tokens(completion_text),
        TOKEN_SOURCE_ESTIMATED,
    )


def simulated_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    price: config.ModelPrice | None,
) -> float:
    """Simulated USD cost for one call. Unknown models cost 0.0."""
    if price is None:
        return 0.0
    return (
        prompt_tokens / 1_000_000 * price.input_per_mtok
        + completion_tokens / 1_000_000 * price.output_per_mtok
    )
