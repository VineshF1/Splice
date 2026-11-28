"""Retry, exponential backoff, model fallback, and a client-side rate limiter.

Retry rules (fixed by the project spec):
- Retry only on timeout, HTTP 429, and HTTP 5xx.
- Never retry 400, 401, 403, 404.
- At most ``max_attempts`` attempts per model.
- A 429 with a Retry-After header waits that long, capped at ``retry_after_cap_s``.
- When a model's attempts are used up, try ``fallback_model`` (which must differ
  from the model that failed). If that fails too, raise ``ProviderExhausted``.

The rate limiter is a token bucket: requests wait for a slot instead of failing,
because the free tier caps requests per minute.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from .config import Settings
from .providers import RATE_LIMITED, Completion, ProviderClient, ProviderError

Sleeper = Callable[[float], Awaitable[None]]


@dataclass
class TokenBucket:
    """Client-side token bucket. ``acquire`` waits until a token is free."""

    rate_per_minute: int
    capacity: float | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Sleeper = asyncio.sleep
    _tokens: float = field(init=False, default=0.0)
    _updated: float = field(init=False, default=0.0)
    _lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        self._capacity = float(self.capacity if self.capacity is not None else self.rate_per_minute)
        self._rate_per_second = self.rate_per_minute / 60.0
        self._tokens = self._capacity
        self._updated = self.clock()

    async def acquire(self, tokens: float = 1.0) -> None:
        """Take ``tokens`` from the bucket, sleeping while it is empty."""
        async with self._lock:
            while True:
                now = self.clock()
                elapsed = now - self._updated
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate_per_second)
                self._updated = now
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return
                missing = tokens - self._tokens
                await self.sleep(missing / self._rate_per_second)


def backoff_delay(
    attempt: int,
    *,
    base_delay_s: float,
    max_delay_s: float,
    rng: random.Random,
) -> float:
    """Exponential backoff with full jitter for the given 1-based attempt."""
    ceiling = min(max_delay_s, base_delay_s * (2 ** (attempt - 1)))
    if ceiling <= 0:
        return 0.0
    return rng.uniform(0.0, ceiling)


@dataclass(frozen=True, slots=True)
class CallResult:
    """A successful call, plus what it took to get it.

    ``model_used`` is the model id the gateway asked for (primary or fallback),
    not the provider's echo: providers sometimes answer with an internal alias,
    and pricing, logging, and the response must key on the routed model.
    """

    completion: Completion
    retries: int
    fallback_used: bool
    model_used: str


class ProviderExhausted(ProviderError):
    """Every attempt, including the fallback model, failed."""

    def __init__(
        self,
        message: str,
        *,
        retries: int,
        fallback_used: bool,
        last_error: ProviderError,
    ) -> None:
        super().__init__(last_error.error_type, message)
        self.retries = retries
        self.fallback_used = fallback_used
        self.last_error = last_error


class _ModelFailed(Exception):
    """Internal: one model used all of its attempts (or hit a permanent error)."""

    def __init__(self, error: ProviderError, attempts: int, *, permanent: bool) -> None:
        super().__init__(str(error))
        self.error = error
        self.attempts = attempts
        self.permanent = permanent


class ReliableProvider:
    """Wraps a ProviderClient with retries, backoff, rate limiting, and fallback."""

    def __init__(
        self,
        provider: ProviderClient,
        settings: Settings,
        *,
        limiter: TokenBucket | None = None,
        sleep: Sleeper | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._limiter = limiter
        self._sleep: Sleeper = sleep if sleep is not None else asyncio.sleep
        self._rng = rng or random.Random()

    async def chat(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, str]],
        max_tokens: int | None = None,
    ) -> CallResult:
        """Call ``model``, falling back to ``fallback_model`` when it is exhausted."""
        try:
            completion, attempts = await self._attempt_model(model, messages, max_tokens)
        except _ModelFailed as failure:
            fallback = self._settings.fallback_model
            # A permanent error (400/401/403/404) would fail the same way on the
            # fallback model, so it never triggers one.
            if failure.permanent or not fallback or fallback == model:
                raise ProviderExhausted(
                    f"model {model!r} failed after {failure.attempts} attempt(s): {failure.error}",
                    retries=0 if failure.permanent else failure.attempts - 1,
                    fallback_used=False,
                    last_error=failure.error,
                ) from failure.error

            try:
                completion, fallback_attempts = await self._attempt_model(
                    fallback, messages, max_tokens
                )
            except _ModelFailed as fallback_failure:
                raise ProviderExhausted(
                    f"model {model!r} and fallback {fallback!r} both failed",
                    retries=failure.attempts - 1 + fallback_failure.attempts - 1,
                    fallback_used=True,
                    last_error=fallback_failure.error,
                ) from fallback_failure.error

            return CallResult(
                completion=completion,
                retries=failure.attempts - 1 + fallback_attempts - 1,
                fallback_used=True,
                model_used=fallback,
            )

        return CallResult(
            completion=completion,
            retries=attempts - 1,
            fallback_used=False,
            model_used=model,
        )

    async def _attempt_model(
        self,
        model: str,
        messages: Sequence[dict[str, str]],
        max_tokens: int | None,
    ) -> tuple[Completion, int]:
        attempts = 0
        while True:
            attempts += 1
            if self._limiter is not None:
                await self._limiter.acquire()
            try:
                completion = await self._provider.chat(
                    model=model, messages=messages, max_tokens=max_tokens
                )
            except ProviderError as error:
                if not error.retryable or attempts >= self._settings.max_attempts:
                    raise _ModelFailed(error, attempts, permanent=not error.retryable) from error
                await self._sleep(self._delay_for(attempts, error))
                continue
            return completion, attempts

    def _delay_for(self, attempt: int, error: ProviderError) -> float:
        if error.error_type == RATE_LIMITED and error.retry_after is not None:
            return min(error.retry_after, self._settings.retry_after_cap_s)
        return backoff_delay(
            attempt,
            base_delay_s=self._settings.retry_base_delay_s,
            max_delay_s=self._settings.retry_max_delay_s,
            rng=self._rng,
        )
