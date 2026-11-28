"""Test fixtures: a temp SQLite database, a mock provider, and an ASGI client."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select

from app.config import Settings
from app.main import create_app
from app.models import RequestLog
from app.providers import Completion, MockProviderClient


@dataclass
class Harness:
    """One running app instance plus the tools to inspect what it logged."""

    client: httpx.AsyncClient
    app: FastAPI
    provider: MockProviderClient

    async def logs(self) -> list[RequestLog]:
        async with self.app.state.db.session() as session:
            result = await session.execute(select(RequestLog).order_by(RequestLog.id))
            return list(result.scalars().all())


MakeHarness = Callable[..., Any]


@pytest.fixture
def settings(tmp_path) -> Settings:
    db_path = (tmp_path / "test.db").as_posix()
    return Settings(
        nvidia_api_key="test-key",
        cheap_model="cheap-test",
        strong_model="strong-test",
        fallback_model="fallback-test",
        database_url=f"sqlite+aiosqlite:///{db_path}",
        # Tests opt into the cache explicitly and never wait on real backoff.
        cache_enabled=False,
        retry_base_delay_s=0.0,
        # Router tests set the policy they exercise; everything else is cheap.
        default_policy="always_cheap",
    )


@pytest_asyncio.fixture
async def make_harness(settings: Settings) -> AsyncIterator[MakeHarness]:
    """Yield a factory that starts an app with a scripted mock provider."""

    @asynccontextmanager
    async def _make(
        script: list[Completion | Exception],
        active_settings: Settings | None = None,
    ) -> AsyncIterator[Harness]:
        provider = MockProviderClient(script=script)
        app = create_app(settings=active_settings or settings, provider=provider)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
                yield Harness(client=client, app=app, provider=provider)

    yield _make
