"""Provider access behind one interface.

``ProviderClient`` is the only way the gateway talks to a model provider.
``NvidiaProviderClient`` is the real implementation; ``MockProviderClient`` is
used by tests, CI, and offline demos so nothing ever touches the network.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx

from .config import Settings

# Error types written to request_logs.error_type.
TIMEOUT = "timeout"
RATE_LIMITED = "rate_limited"
SERVER_ERROR = "server_error"
CLIENT_ERROR = "client_error"
NETWORK_ERROR = "network_error"
INVALID_RESPONSE = "invalid_response"


@dataclass(frozen=True, slots=True)
class Completion:
    """One model response. Token counts are None when the provider omits usage."""

    text: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class ProviderError(Exception):
    """A provider call failed. ``retryable`` drives the retry policy."""

    def __init__(
        self,
        error_type: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after = retry_after


def classify_status(status_code: int) -> tuple[str, bool]:
    """Map an HTTP status to (error_type, retryable).

    Only 429 and 5xx are retryable. 400/401/403/404 and every other 4xx are
    permanent failures.
    """
    if status_code == 429:
        return RATE_LIMITED, True
    if 500 <= status_code <= 599:
        return SERVER_ERROR, True
    return CLIENT_ERROR, False


def parse_retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header (seconds or HTTP date) into seconds."""
    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class ProviderClient(Protocol):
    """Minimal surface the gateway needs from a provider."""

    async def chat(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, str]],
        max_tokens: int | None = None,
    ) -> Completion:
        """Send one chat completion request and return the parsed answer."""
        ...

    async def list_models(self) -> list[str]:
        """Return the provider's available model ids."""
        ...

    async def aclose(self) -> None:
        """Release any underlying connections."""
        ...


class NvidiaProviderClient:
    """NVIDIA Build, OpenAI-compatible chat completions. Never streams."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._base_url = settings.nvidia_base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.request_timeout_s),
            headers={"Authorization": f"Bearer {settings.nvidia_api_key}"},
            transport=transport,
        )

    async def chat(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, str]],
        max_tokens: int | None = None,
    ) -> Completion:
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        try:
            response = await self._client.post(f"{self._base_url}/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(TIMEOUT, f"provider timed out: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                NETWORK_ERROR, f"provider transport error: {exc}", retryable=True
            ) from exc

        if response.status_code != 200:
            error_type, retryable = classify_status(response.status_code)
            raise ProviderError(
                error_type,
                f"provider returned HTTP {response.status_code}: {response.text[:500]}",
                status_code=response.status_code,
                retryable=retryable,
                retry_after=parse_retry_after(response.headers.get("Retry-After")),
            )

        try:
            body = response.json()
            choice = body["choices"][0]
            text = choice["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                INVALID_RESPONSE, f"unexpected provider payload: {response.text[:500]}"
            ) from exc

        usage = body.get("usage") or {}
        return Completion(
            text=text,
            model=body.get("model") or model,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
        )

    async def list_models(self) -> list[str]:
        try:
            response = await self._client.get(f"{self._base_url}/models")
        except httpx.TimeoutException as exc:
            raise ProviderError(TIMEOUT, f"provider timed out: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                NETWORK_ERROR, f"provider transport error: {exc}", retryable=True
            ) from exc

        if response.status_code != 200:
            error_type, retryable = classify_status(response.status_code)
            raise ProviderError(
                error_type,
                f"provider returned HTTP {response.status_code}: {response.text[:500]}",
                status_code=response.status_code,
                retryable=retryable,
            )
        try:
            data = response.json()["data"]
            return [item["id"] for item in data]
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError(
                INVALID_RESPONSE, f"unexpected models payload: {response.text[:500]}"
            ) from exc

    async def aclose(self) -> None:
        await self._client.aclose()


@dataclass
class MockProviderClient:
    """Scripted provider for tests. Each ``chat`` call consumes one script entry.

    An entry is either a Completion to return or an exception to raise.
    """

    script: list[Completion | Exception] = field(default_factory=list)
    models: list[str] = field(default_factory=lambda: ["mock-model"])
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def chat(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, str]],
        max_tokens: int | None = None,
    ) -> Completion:
        self.calls.append({"model": model, "messages": list(messages), "max_tokens": max_tokens})
        if not self.script:
            raise ProviderError(INVALID_RESPONSE, "mock provider script is empty", retryable=False)
        entry = self.script.pop(0)
        if isinstance(entry, Exception):
            raise entry
        return entry

    async def list_models(self) -> list[str]:
        return list(self.models)

    async def aclose(self) -> None:
        return None
