"""Unit tests for retry, backoff, fallback, and the token bucket."""

from __future__ import annotations

import random

import pytest

from app.config import Settings
from app.providers import (
    CLIENT_ERROR,
    RATE_LIMITED,
    SERVER_ERROR,
    TIMEOUT,
    Completion,
    MockProviderClient,
    ProviderError,
)
from app.reliability import (
    ProviderExhausted,
    ReliableProvider,
    TokenBucket,
    backoff_delay,
)

MESSAGES = [{"role": "user", "content": "hi"}]


def _ok(model: str = "cheap-test") -> Completion:
    return Completion(text="ok", model=model, prompt_tokens=1, completion_tokens=1)


def _err(
    error_type: str = SERVER_ERROR,
    *,
    retryable: bool = True,
    retry_after: float | None = None,
    status_code: int | None = 500,
) -> ProviderError:
    return ProviderError(
        error_type,
        error_type,
        status_code=status_code,
        retryable=retryable,
        retry_after=retry_after,
    )


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "cheap_model": "cheap-test",
        "strong_model": "strong-test",
        "fallback_model": "fallback-test",
        "max_attempts": 3,
        "retry_base_delay_s": 1.0,
        "retry_max_delay_s": 8.0,
        "retry_after_cap_s": 30.0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class RecordingSleep:
    """Fake sleep that records delays instead of waiting."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def _provider(script: list[Completion | Exception]) -> MockProviderClient:
    return MockProviderClient(script=script)


async def test_retry_then_success_counts_one_retry() -> None:
    provider = _provider([_err(TIMEOUT), _ok()])
    sleep = RecordingSleep()
    reliable = ReliableProvider(provider, _settings(), sleep=sleep, rng=random.Random(0))

    result = await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert result.completion.text == "ok"
    assert result.retries == 1
    assert result.fallback_used is False
    assert len(provider.calls) == 2
    assert len(sleep.delays) == 1
    assert 0.0 <= sleep.delays[0] <= 1.0


async def test_429_with_retry_after_waits_exactly_that_long() -> None:
    provider = _provider([_err(RATE_LIMITED, retry_after=5.0, status_code=429), _ok()])
    sleep = RecordingSleep()
    reliable = ReliableProvider(provider, _settings(), sleep=sleep, rng=random.Random(0))

    await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert sleep.delays == [5.0]


async def test_429_retry_after_is_capped() -> None:
    provider = _provider([_err(RATE_LIMITED, retry_after=120.0, status_code=429), _ok()])
    sleep = RecordingSleep()
    reliable = ReliableProvider(provider, _settings(), sleep=sleep, rng=random.Random(0))

    await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert sleep.delays == [30.0]


async def test_429_without_retry_after_uses_backoff() -> None:
    provider = _provider([_err(RATE_LIMITED, retry_after=None, status_code=429), _ok()])
    sleep = RecordingSleep()
    reliable = ReliableProvider(provider, _settings(), sleep=sleep, rng=random.Random(0))

    await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert len(sleep.delays) == 1
    assert 0.0 <= sleep.delays[0] <= 1.0


async def test_permanent_error_is_not_retried_and_skips_fallback() -> None:
    provider = _provider([_err(CLIENT_ERROR, retryable=False, status_code=400), _ok()])
    sleep = RecordingSleep()
    reliable = ReliableProvider(provider, _settings(), sleep=sleep, rng=random.Random(0))

    with pytest.raises(ProviderExhausted) as excinfo:
        await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert len(provider.calls) == 1
    assert sleep.delays == []
    assert excinfo.value.error_type == CLIENT_ERROR
    assert excinfo.value.retries == 0
    assert excinfo.value.fallback_used is False


async def test_fallback_is_used_after_primary_exhaustion() -> None:
    provider = _provider(
        [
            _err(SERVER_ERROR),
            _err(SERVER_ERROR),
            _err(SERVER_ERROR),
            _ok("fallback-test"),
        ]
    )
    reliable = ReliableProvider(provider, _settings(), sleep=RecordingSleep())

    result = await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert result.completion.model == "fallback-test"
    assert result.retries == 2
    assert result.fallback_used is True
    assert [call["model"] for call in provider.calls] == [
        "cheap-test",
        "cheap-test",
        "cheap-test",
        "fallback-test",
    ]


async def test_total_failure_counts_every_retry() -> None:
    provider = _provider([_err(SERVER_ERROR) for _ in range(6)])
    reliable = ReliableProvider(provider, _settings(), sleep=RecordingSleep())

    with pytest.raises(ProviderExhausted) as excinfo:
        await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert len(provider.calls) == 6
    assert excinfo.value.retries == 4
    assert excinfo.value.fallback_used is True
    assert excinfo.value.error_type == SERVER_ERROR


async def test_fallback_skipped_when_it_is_the_same_model() -> None:
    provider = _provider([_err(SERVER_ERROR) for _ in range(3)])
    reliable = ReliableProvider(
        provider, _settings(fallback_model="cheap-test"), sleep=RecordingSleep()
    )

    with pytest.raises(ProviderExhausted) as excinfo:
        await reliable.chat(model="cheap-test", messages=MESSAGES)

    assert len(provider.calls) == 3
    assert excinfo.value.fallback_used is False


async def test_max_attempts_is_configurable() -> None:
    provider = _provider([_err(SERVER_ERROR), _ok()])
    reliable = ReliableProvider(
        provider, _settings(max_attempts=1, fallback_model=""), sleep=RecordingSleep()
    )

    with pytest.raises(ProviderExhausted) as excinfo:
        await reliable.chat(model="cheap-test", messages=MESSAGES)
    assert len(provider.calls) == 1
    assert excinfo.value.retries == 0


async def test_backoff_is_bounded_and_jittered() -> None:
    rng = random.Random(7)
    first = backoff_delay(1, base_delay_s=1.0, max_delay_s=8.0, rng=rng)
    fifth = backoff_delay(5, base_delay_s=1.0, max_delay_s=8.0, rng=rng)
    assert 0.0 <= first <= 1.0
    assert 0.0 <= fifth <= 8.0
    assert backoff_delay(3, base_delay_s=0.0, max_delay_s=8.0, rng=rng) == 0.0


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_token_bucket_waits_instead_of_failing() -> None:
    clock = FakeClock()

    async def sleep(delay: float) -> None:
        clock.now += delay

    bucket = TokenBucket(rate_per_minute=60, capacity=1, clock=clock, sleep=sleep)
    await bucket.acquire()
    assert clock.now == 0.0
    await bucket.acquire()  # 1 token per second at 60 rpm
    assert clock.now == pytest.approx(1.0)
    await bucket.acquire()
    assert clock.now == pytest.approx(2.0)


async def test_token_bucket_allows_a_burst_up_to_capacity() -> None:
    clock = FakeClock()

    async def sleep(delay: float) -> None:
        clock.now += delay

    bucket = TokenBucket(rate_per_minute=60, capacity=3, clock=clock, sleep=sleep)
    for _ in range(3):
        await bucket.acquire()
    assert clock.now == 0.0
    await bucket.acquire()
    assert clock.now == pytest.approx(1.0)
