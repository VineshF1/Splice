"""FastAPI app: POST /v1/chat, GET /v1/stats, GET /health."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from . import cost
from .cache import InMemoryCache, ResponseCache, make_cache_key
from .config import POLICIES, Settings, load_settings
from .db import Database
from .models import RequestLog
from .providers import Completion, NvidiaProviderClient, ProviderClient, ProviderError
from .reliability import ProviderExhausted, ReliableProvider, Sleeper, TokenBucket
from .router import route

STATUS_SUCCESS = "success"
STATUS_ERROR = "error"

ROUTE_CLIENT_OVERRIDE = "client_override"
ROUTE_POLICY_CHEAP = "policy:always_cheap"
ROUTE_POLICY_STRONG = "policy:always_strong"

_TRUTHY = {"1", "true", "yes", "on"}


class Message(BaseModel):
    """One chat message."""

    role: str
    content: str


class ChatRequest(BaseModel):
    """Body for POST /v1/chat."""

    messages: list[Message] = Field(min_length=1)
    model: str | None = None
    max_tokens: int | None = Field(default=None, gt=0)


class ChatResponse(BaseModel):
    """Successful answer plus the accounting for it.

    ``retries`` and ``fallback_used`` are extras beyond the required fields; the
    eval harness uses them so a report can be built from stored traces alone.
    """

    answer: str
    request_id: str
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    simulated_cost_usd: float
    cache_hit: bool
    retries: int = 0
    fallback_used: bool = False


class StatsResponse(BaseModel):
    """Totals over every logged request."""

    requests: int
    errors: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    simulated_cost_usd: float
    avg_latency_ms: float
    cache_hits: int


def _prompt_text(messages: list[Message]) -> str:
    return "\n".join(message.content for message in messages)


def _is_truthy(value: str | None) -> bool:
    return value is not None and value.strip().lower() in _TRUTHY


def _resolve_policy(header_value: str | None, settings: Settings) -> str:
    """X-Policy wins over the configured default. Unknown policies raise ValueError."""
    if header_value is None or not header_value.strip():
        return settings.default_policy
    policy = header_value.strip().lower()
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}; expected one of {', '.join(POLICIES)}")
    return policy


def _new_log(
    *,
    request_id: str,
    model: str,
    route_reason: str,
    latency_ms: float,
    policy_tag: str,
) -> RequestLog:
    return RequestLog(
        timestamp=datetime.now(UTC),
        request_id=request_id,
        model=model,
        route_reason=route_reason,
        prompt_tokens=0,
        completion_tokens=0,
        token_source=cost.TOKEN_SOURCE_ESTIMATED,
        latency_ms=latency_ms,
        simulated_cost_usd=0.0,
        status=STATUS_ERROR,
        error_type=None,
        cache_hit=False,
        retries=0,
        fallback_used=False,
        policy_tag=policy_tag,
        request_count=1,
    )


async def _write_log(database: Database, log: RequestLog) -> None:
    async with database.session() as session:
        session.add(log)
        await session.commit()


def create_app(
    settings: Settings | None = None,
    provider: ProviderClient | None = None,
    *,
    cache: ResponseCache | None = None,
    sleep: Sleeper | None = None,
) -> FastAPI:
    """Build the app. Tests pass a Settings and a MockProviderClient."""
    active_settings = settings or load_settings()
    database = Database(active_settings.database_url)
    provider_client: ProviderClient = provider or NvidiaProviderClient(active_settings)
    response_cache: ResponseCache = cache if cache is not None else InMemoryCache()
    reliable = ReliableProvider(
        provider_client,
        active_settings,
        limiter=TokenBucket(active_settings.rate_limit_rpm),
        sleep=sleep,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await database.init()
        try:
            yield
        finally:
            await provider_client.aclose()
            await database.dispose()

    app = FastAPI(title="LLM Gateway", version="0.1.0", lifespan=lifespan)
    app.state.settings = active_settings
    app.state.db = database
    app.state.provider = provider_client
    app.state.cache = response_cache
    app.state.reliable = reliable

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(
        request: ChatRequest,
        x_policy: str | None = Header(default=None, alias="X-Policy"),
        x_bypass_cache: str | None = Header(default=None, alias="X-Bypass-Cache"),
    ) -> ChatResponse:
        request_id = uuid.uuid4().hex
        started = time.perf_counter()

        try:
            policy = _resolve_policy(x_policy, active_settings)
        except ValueError as exc:
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model="",
                route_reason="invalid_policy",
                latency_ms=round(latency_ms, 3),
                policy_tag=(x_policy or "").strip().lower(),
            )
            log.error_type = "invalid_policy"
            await _write_log(database, log)
            raise HTTPException(
                status_code=400,
                detail={
                    "request_id": request_id,
                    "error_type": "invalid_policy",
                    "message": str(exc),
                },
            ) from exc

        messages = [message.model_dump() for message in request.messages]

        if request.model:
            model, route_reason = request.model, ROUTE_CLIENT_OVERRIDE
        elif policy == "always_cheap":
            model, route_reason = active_settings.cheap_model, ROUTE_POLICY_CHEAP
        elif policy == "always_strong":
            model, route_reason = active_settings.strong_model, ROUTE_POLICY_STRONG
        else:
            try:
                model, route_reason = route(messages, active_settings)
            except NotImplementedError as exc:
                latency_ms = (time.perf_counter() - started) * 1000
                log = _new_log(
                    request_id=request_id,
                    model="",
                    route_reason="router_not_implemented",
                    latency_ms=round(latency_ms, 3),
                    policy_tag=policy,
                )
                log.error_type = "not_implemented"
                await _write_log(database, log)
                raise HTTPException(
                    status_code=501,
                    detail={
                        "request_id": request_id,
                        "error_type": "not_implemented",
                        "message": "router.route() is not implemented yet.",
                    },
                ) from exc

        if not model:
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model="",
                route_reason=f"{route_reason}:no_model_configured",
                latency_ms=round(latency_ms, 3),
                policy_tag=policy,
            )
            log.error_type = "config_error"
            await _write_log(database, log)
            raise HTTPException(
                status_code=503,
                detail={
                    "request_id": request_id,
                    "error_type": "config_error",
                    "message": "No model configured: set CHEAP_MODEL/STRONG_MODEL in .env "
                    "or pass `model`.",
                },
            )

        prompt_text = _prompt_text(request.messages)
        cache_key = make_cache_key(model, messages, request.max_tokens)
        use_cache = active_settings.cache_enabled and not _is_truthy(x_bypass_cache)

        if use_cache:
            cached = await response_cache.get(cache_key)
            if cached is not None:
                latency_ms = (time.perf_counter() - started) * 1000
                prompt_tokens, completion_tokens, token_source = cost.resolve_usage(
                    cached.prompt_tokens,
                    cached.completion_tokens,
                    prompt_text,
                    cached.text,
                )
                log = _new_log(
                    request_id=request_id,
                    model=model,
                    route_reason=route_reason,
                    latency_ms=round(latency_ms, 3),
                    policy_tag=policy,
                )
                log.prompt_tokens = prompt_tokens
                log.completion_tokens = completion_tokens
                log.token_source = token_source
                log.simulated_cost_usd = 0.0
                log.status = STATUS_SUCCESS
                log.cache_hit = True
                await _write_log(database, log)
                return ChatResponse(
                    answer=cached.text,
                    request_id=request_id,
                    model_used=model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=round(latency_ms, 3),
                    simulated_cost_usd=0.0,
                    cache_hit=True,
                )

        try:
            result = await reliable.chat(
                model=model,
                messages=messages,
                max_tokens=request.max_tokens,
            )
        except ProviderExhausted as exc:
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model=model,
                route_reason=route_reason,
                latency_ms=round(latency_ms, 3),
                policy_tag=policy,
            )
            log.error_type = exc.error_type
            log.retries = exc.retries
            log.fallback_used = exc.fallback_used
            await _write_log(database, log)
            raise HTTPException(
                status_code=502,
                detail={
                    "request_id": request_id,
                    "error_type": exc.error_type,
                    "message": str(exc),
                    "retries": exc.retries,
                    "fallback_used": exc.fallback_used,
                },
            ) from exc
        except ProviderError as exc:
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model=model,
                route_reason=route_reason,
                latency_ms=round(latency_ms, 3),
                policy_tag=policy,
            )
            log.error_type = exc.error_type
            await _write_log(database, log)
            raise HTTPException(
                status_code=502,
                detail={
                    "request_id": request_id,
                    "error_type": exc.error_type,
                    "message": str(exc),
                },
            ) from exc
        except Exception as exc:  # noqa: BLE001 - one row per request, always
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model=model,
                route_reason=route_reason,
                latency_ms=round(latency_ms, 3),
                policy_tag=policy,
            )
            log.error_type = "internal_error"
            await _write_log(database, log)
            raise HTTPException(
                status_code=500,
                detail={
                    "request_id": request_id,
                    "error_type": "internal_error",
                    "message": f"{type(exc).__name__}: {exc}",
                },
            ) from exc

        completion: Completion = result.completion
        used_model = result.model_used
        latency_ms = (time.perf_counter() - started) * 1000
        prompt_tokens, completion_tokens, token_source = cost.resolve_usage(
            completion.prompt_tokens,
            completion.completion_tokens,
            prompt_text,
            completion.text,
        )
        simulated_cost = cost.simulated_cost_usd(
            prompt_tokens, completion_tokens, cost.price_for(used_model)
        )

        if use_cache:
            await response_cache.set(cache_key, completion, active_settings.cache_ttl_s)

        log = _new_log(
            request_id=request_id,
            model=used_model,
            route_reason=route_reason,
            latency_ms=round(latency_ms, 3),
            policy_tag=policy,
        )
        log.prompt_tokens = prompt_tokens
        log.completion_tokens = completion_tokens
        log.token_source = token_source
        log.simulated_cost_usd = simulated_cost
        log.status = STATUS_SUCCESS
        log.retries = result.retries
        log.fallback_used = result.fallback_used
        await _write_log(database, log)

        return ChatResponse(
            answer=completion.text,
            request_id=request_id,
            model_used=used_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=round(latency_ms, 3),
            simulated_cost_usd=round(simulated_cost, 8),
            cache_hit=False,
            retries=result.retries,
            fallback_used=result.fallback_used,
        )

    @app.get("/v1/stats", response_model=StatsResponse)
    async def stats() -> StatsResponse:
        statement = select(
            func.count(RequestLog.id),
            func.coalesce(func.sum(case((RequestLog.status == STATUS_ERROR, 1), else_=0)), 0),
            func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
            func.coalesce(func.sum(RequestLog.completion_tokens), 0),
            func.coalesce(func.sum(RequestLog.simulated_cost_usd), 0.0),
            func.coalesce(func.avg(RequestLog.latency_ms), 0.0),
            func.coalesce(func.sum(case((RequestLog.cache_hit.is_(True), 1), else_=0)), 0),
        )
        async with database.session() as session:
            row = (await session.execute(statement)).one()

        requests, errors, prompt_tokens, completion_tokens, total_cost, avg_latency, cache_hits = (
            row
        )
        return StatsResponse(
            requests=int(requests),
            errors=int(errors),
            prompt_tokens=int(prompt_tokens),
            completion_tokens=int(completion_tokens),
            total_tokens=int(prompt_tokens) + int(completion_tokens),
            simulated_cost_usd=round(float(total_cost), 8),
            avg_latency_ms=round(float(avg_latency), 3),
            cache_hits=int(cache_hits),
        )

    return app


app = create_app()
