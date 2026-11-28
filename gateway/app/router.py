"""Routing rules: pick the cheap or the strong model for a conversation.

This module holds exactly one function, ``route``. Its body is written by the
project owner; everything else here is the contract the rest of the gateway and
the tests rely on.
"""

from __future__ import annotations

from collections.abc import Sequence

from .config import Settings, load_settings


def route(
    messages: Sequence[dict[str, str]],
    settings: Settings | None = None,
) -> tuple[str, str]:
    """Choose a model for ``messages`` and say exactly why.

    Parameters
    ----------
    messages:
        The conversation as OpenAI-style dicts with ``role`` and ``content``.
        ``role`` is one of "system", "user", "assistant", or "tool". A "tool"
        message is one tool result. The list may be empty.
    settings:
        Configuration holding the model ids. Defaults to ``load_settings()`` so
        the function still works when called as ``route(messages)``.

    Returns
    -------
    (model_name, reason)
        ``model_name`` is ``settings.strong_model`` or ``settings.cheap_model``.
        ``reason`` is one of the exact strings below, naming the rule that fired.

    Rules, first match wins
    -----------------------
    1. Code is present -> strong, reason ``"rule:code"``.
       Code means a fenced block (````` ``` `````) or any string from
       ``config.ROUTER_CODE_KEYWORDS``. Detection is on the raw text of all
       messages joined by newlines; it must work for non-English prompts too.
    2. The estimated prompt length is over the threshold -> strong, reason
       ``"rule:long_prompt"``. Estimate tokens as ``len(text) / 4`` (rounded up)
       and compare against ``config.ROUTER_PROMPT_TOKEN_THRESHOLD``.
    3. A reasoning keyword is present -> strong, reason
       ``"rule:reasoning_keyword"``. Keywords come from
       ``config.ROUTER_REASONING_KEYWORDS`` and must match whole words only, so
       "approve" must not match "prove" and "improve" must not either.
    4. The conversation already has at least
       ``config.ROUTER_TOOL_RESULT_THRESHOLD`` tool results -> strong, reason
       ``"rule:tool_results"``. A tool result is a message whose role is "tool",
       or whose content starts with ``config.TOOL_RESULT_PREFIX`` (the agent uses
       the prefix form so providers accept it).
    5. Otherwise -> cheap, reason ``"rule:default_cheap"``.

    Notes
    -----
    - Keyword matching is case-insensitive.
    - An empty or whitespace-only conversation is cheap.
    - Do not raise on empty input; return the cheap model with the default reason.
    """
    if settings is None:
        settings = load_settings()
    raise NotImplementedError("route() is yours to implement; the docstring is the spec")
