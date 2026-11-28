# LLM Gateway

FastAPI service that sits between apps and AI models: routes each request to a
cheap or a strong model, logs every call, survives provider failures, and proves
the routing is safe with agent evals.

Provider: NVIDIA Build (OpenAI-compatible chat completions, `stream=false`).

> **All cost numbers in this project are simulated.** NVIDIA's free tier does
> not bill per token, so real spend is $0. The field is `simulated_cost_usd`
> everywhere and is computed from the price table in `app/config.py`.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| 1 | Gateway: `/v1/chat`, `/v1/stats`, `/health`, request logging | done |
| 2 | Reliability: retry/backoff, fallback, rate limiter, cache | not started |
| 3 | Router: policies and `route()` rules | not started |
| 4 | Agent + evals | not started |
| 5 | Prove and ship: exam runs, report, Docker, CI, AWS notes | not started |

## Setup

Python 3.11.

```bash
cd gateway
python -m venv ../.venv
../.venv/Scripts/activate        # Windows
pip install -e ".[dev]"          # or: pip install fastapi httpx pydantic sqlalchemy[asyncio] aiosqlite uvicorn pytest pytest-asyncio ruff
cp .env.example .env
```

Fill `.env`:

1. `NVIDIA_API_KEY` — your NVIDIA Build key.
2. Run `python list_models.py` and pick three ids from the output.
3. Put them in `CHEAP_MODEL`, `STRONG_MODEL`, `FALLBACK_MODEL`.
4. Add the same three ids to `PRICE_TABLE` in `app/config.py` with your
   simulated USD per 1M input/output tokens.

Nothing in the code hardcodes a model name.

## Run

```bash
cd gateway
python -m uvicorn app.main:app --reload --port 8000
```

## Endpoints (Phase 1)

`POST /v1/chat`

```json
{"messages": [{"role": "user", "content": "hello"}], "model": null, "max_tokens": null}
```

Returns `answer`, `request_id`, `model_used`, `prompt_tokens`,
`completion_tokens`, `latency_ms`, `simulated_cost_usd`, `cache_hit`.

`GET /v1/stats` returns totals: `requests`, `errors`, `prompt_tokens`,
`completion_tokens`, `total_tokens`, `simulated_cost_usd`, `avg_latency_ms`,
`cache_hits`.

`GET /health` returns `{"status": "ok"}`.

Every request writes exactly one row to `request_logs` — including failures,
which return `502` with `{"detail": {"request_id", "error_type", "message"}}`.

## Tests and lint

```bash
cd gateway
python -m pytest
ruff check . && ruff format --check .
```

Tests never touch the network: the real provider client is exercised through
`httpx.MockTransport`, and app tests use `MockProviderClient`.

## Notes on Phase 1 behaviour

- `model` omitted → `CHEAP_MODEL`, logged as `route_reason="default_cheap"`.
  Phase 3 replaces this with the router.
- `policy_tag` is `"none"` until Phase 3 adds policies.
- `request_count` is `1` per row: one row is one inbound request.
- Failed calls log `prompt_tokens = completion_tokens = 0` and
  `simulated_cost_usd = 0.0`, because no tokens were billed.
- Token counts come from the provider's `usage` field; when it is missing they
  are estimated as `len(text) / 4` and `token_source="estimated"`.
