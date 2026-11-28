"""FastAPI app: POST /v1/chat, GET /v1/stats, GET /health."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from . import cost
from .config import Settings, load_settings
from .db import Database
from .models import RequestLog
from .providers import Completion, NvidiaProviderClient, ProviderClient, ProviderError

STATUS_SUCCESS = "success"
STATUS_ERROR = "error"

# Phase 3 replaces these with always_cheap / always_strong / router.
POLICY_TAG_NONE = "none"
ROUTE_CLIENT_OVERRIDE = "client_override"
ROUTE_DEFAULT_CHEAP = "default_cheap"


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
    """Successful answer plus the accounting for it."""

    answer: str
    request_id: str
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    simulated_cost_usd: float
    cache_hit: bool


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


def _now() -> datetime:
    return datetime.now(UTC)


def _new_log(
    *,
    request_id: str,
    model: str,
    route_reason: str,
    latency_ms: float,
) -> RequestLog:
    return RequestLog(
        timestamp=_now(),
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
        policy_tag=POLICY_TAG_NONE,
        request_count=1,
    )


def create_app(
    settings: Settings | None = None,
    provider: ProviderClient | None = None,
) -> FastAPI:
    """Build the app. Tests pass a Settings and a MockProviderClient."""
    active_settings = settings or load_settings()
    database = Database(active_settings.database_url)
    provider_client: ProviderClient = provider or NvidiaProviderClient(active_settings)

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

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(request: ChatRequest) -> ChatResponse:
        request_id = uuid.uuid4().hex
        started = time.perf_counter()

        model = request.model or active_settings.cheap_model
        route_reason = ROUTE_CLIENT_OVERRIDE if request.model else ROUTE_DEFAULT_CHEAP

        if not model:
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model="",
                route_reason="no_model_configured",
                latency_ms=round(latency_ms, 3),
            )
            log.error_type = "config_error"
            async with database.session() as session:
                session.add(log)
                await session.commit()
            raise HTTPException(
                status_code=503,
                detail={
                    "request_id": request_id,
                    "error_type": "config_error",
                    "message": "No model configured: set CHEAP_MODEL in .env or pass `model`.",
                },
            )

        messages = [message.model_dump() for message in request.messages]

        try:
            completion: Completion = await provider_client.chat(
                model=model,
                messages=messages,
                max_tokens=request.max_tokens,
            )
        except ProviderError as exc:
            latency_ms = (time.perf_counter() - started) * 1000
            log = _new_log(
                request_id=request_id,
                model=model,
                route_reason=route_reason,
                latency_ms=round(latency_ms, 3),
            )
            log.error_type = exc.error_type
            async with database.session() as session:
                session.add(log)
                await session.commit()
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
            )
            log.error_type = "internal_error"
            async with database.session() as session:
                session.add(log)
                await session.commit()
            raise HTTPException(
                status_code=500,
                detail={
                    "request_id": request_id,
                    "error_type": "internal_error",
                    "message": f"{type(exc).__name__}: {exc}",
                },
            ) from exc

        latency_ms = (time.perf_counter() - started) * 1000
        prompt_tokens, completion_tokens, token_source = cost.resolve_usage(
            completion.prompt_tokens,
            completion.completion_tokens,
            _prompt_text(request.messages),
            completion.text,
        )
        simulated_cost = cost.simulated_cost_usd(
            prompt_tokens, completion_tokens, cost.price_for(completion.model)
        )

        log = _new_log(
            request_id=request_id,
            model=completion.model,
            route_reason=route_reason,
            latency_ms=round(latency_ms, 3),
        )
        log.prompt_tokens = prompt_tokens
        log.completion_tokens = completion_tokens
        log.token_source = token_source
        log.simulated_cost_usd = simulated_cost
        log.status = STATUS_SUCCESS
        async with database.session() as session:
            session.add(log)
            await session.commit()

        return ChatResponse(
            answer=completion.text,
            request_id=request_id,
            model_used=completion.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=round(latency_ms, 3),
            simulated_cost_usd=round(simulated_cost, 8),
            cache_hit=False,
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
