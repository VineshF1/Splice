# LLM Gateway

A FastAPI service between your apps and AI models. It sends each request to a
cheap or a strong model, logs every call, survives provider failures, and measures
whether the routing is safe with an agent exam.

Provider: NVIDIA Build, OpenAI-compatible chat completions, `stream=false`.

> **All cost numbers here are simulated.** NVIDIA's free tier does not bill per
> token, so real spend is $0. The field is `simulated_cost_usd` everywhere — logs,
> API responses, reports, this README — and it is computed from the price table in
> `app/config.py`. It is never real spend.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| 1 | Gateway: `/v1/chat`, `/v1/stats`, `/health`, request logging | done |
| 2 | Reliability: retry/backoff, fallback, rate limiter, cache | done |
| 3 | Router: policies, `route()` contract | done — `route()` body is yours |
| 4 | Agent, tools, 30-task exam, scorer contract | done — scorer bodies are yours |
| 5 | Exam runner, report, Docker, CI, AWS notes | done — no real exam run yet |

Two functions are intentionally unimplemented, with their specs written and their
contract tests in place: `app/router.py::route` and the three scorers in
`evals/scorers.py`. See "What is yours to write" below.

## Architecture

```mermaid
flowchart LR
    app[Client app] -->|POST /v1/chat| gw[Gateway]

    subgraph gw[Gateway]
        direction TB
        pol[policy: X-Policy or DEFAULT_POLICY]
        rt[router.route]
        cache[(cache: sha256 model+messages+max_tokens)]
        rel[retry / backoff / fallback / token bucket]
        prov[ProviderClient]
        log[(request_logs)]
    end

    pol --> rt
    rt --> cache
    cache -->|miss| rel
    rel -->|attempt| prov
    prov -->|chat completions| nvidia[NVIDIA Build]
    prov --> log
    log --> stats[GET /v1/stats]

    agent[Agent: max 6 steps] -->|POST /v1/chat| gw
    agent --> tools[calculator / lookup]
    exam[run_exam.py] --> agent
    exam --> raw[(raw traces on disk)]
    raw --> report[report.py: table + PNG]
```

## Setup

Python 3.11.

```bash
cd gateway
python -m venv ../.venv
../.venv/Scripts/activate          # Windows
pip install -e ".[dev]"
cp .env.example .env
```

Fill `.env`:

1. `NVIDIA_API_KEY` — your NVIDIA Build key.
2. Run `python list_models.py` and pick three model ids from the output.
3. Put them in `CHEAP_MODEL`, `STRONG_MODEL`, `FALLBACK_MODEL`.
4. Add the same three ids to `PRICE_TABLE` in `app/config.py` with your simulated
   USD per 1M input/output tokens.

No model name is hardcoded anywhere in the code.

## Run

```bash
cd gateway
python -m uvicorn app.main:app --reload --port 8000
```

Docker:

```bash
docker compose up --build      # needs gateway/.env to exist
```

## API

`POST /v1/chat`

```json
{"messages": [{"role": "user", "content": "hello"}], "model": null, "max_tokens": null}
```

Headers: `X-Policy: always_cheap | always_strong | router`,
`X-Bypass-Cache: 1`.

Response: `answer`, `request_id`, `model_used`, `prompt_tokens`,
`completion_tokens`, `latency_ms`, `simulated_cost_usd`, `cache_hit`, plus
`retries` and `fallback_used` (extras the eval harness uses).

`GET /v1/stats` — `requests`, `errors`, `prompt_tokens`, `completion_tokens`,
`total_tokens`, `simulated_cost_usd`, `avg_latency_ms`, `cache_hits`.

`GET /health` — `{"status": "ok"}`.

Every request writes exactly one row to `request_logs`, including failures.
Failures return `502` with `{"detail": {"request_id", "error_type", "message"}}`.

## Reliability

- Retries only on timeout, `429`, `5xx`. Never on `400/401/403/404`.
- At most `MAX_ATTEMPTS` (3) per model, exponential backoff with full jitter.
- A `429` with `Retry-After` waits exactly that long, capped at 30s.
- When a model is exhausted the request moves to `FALLBACK_MODEL` (only if it
  differs). If that fails too: `502`, with `retries` and `fallback_used` logged.
- A permanent error is never retried and never falls back — it would fail the same
  way on the fallback model.
- Token bucket at `RATE_LIMIT_RPM` (30): requests wait for a slot, they do not fail.
- Cache key `sha256(model, messages, max_tokens)`, TTL `CACHE_TTL_S` (1h),
  `CACHE_ENABLED` global switch, `X-Bypass-Cache: 1` per request. A hit is logged
  with `cache_hit = true` and `simulated_cost_usd = 0.0`.

## Routing

- Policies: `always_cheap`, `always_strong`, `router`. Chosen by `DEFAULT_POLICY`
  or per request with `X-Policy`. An explicit `model` in the body beats the policy.
- `route(messages, settings=None) -> (model_name, reason)`. Rules, first match
  wins: code present → strong; estimated prompt length over threshold → strong;
  reasoning keyword → strong; ≥2 tool results → strong; otherwise cheap.
- Thresholds and keyword lists live in `config.py`; the exact `reason` strings
  (`rule:code`, `rule:long_prompt`, `rule:reasoning_keyword`,
  `rule:tool_results`, `rule:default_cheap`) are in the docstring.
- Every row logs `policy_tag` and `route_reason`.

## Agent and exam

- `agent/agent.py` runs a question to an answer in at most 6 steps. Every step is
  a real `POST /v1/chat` to this gateway, never straight to NVIDIA.
- Tools: `calculator` (AST-walked arithmetic, no `eval`) and `lookup` (30 facts in
  `agent/facts.json`).
- `evals/tasks.json` holds 30 tasks: 10 facts, 8 arithmetic, 7 two-tool, 5 hard.
  Each has `expected_answer`, `expected_tools`, `max_steps`, `difficulty`.
- Scorers: answer correctness, tool use, step limit. A task passes only if all
  three pass.

```bash
# terminal 1
python -m uvicorn app.main:app --port 8000
# terminal 2
python evals/run_exam.py --policy always_cheap --max-requests 60
python evals/run_exam.py --policy always_strong --max-requests 60
python evals/run_exam.py --policy router --max-requests 60
python evals/report.py
```

Exam rules: cache is off (the agent sends `X-Bypass-Cache: 1` on every step), every
raw trace is written to `evals/runs/<policy>/<run_id>/<task>.json` before scoring,
and `--resume` continues the newest run directory without re-spending requests. The
budget counts requests already stored in that directory. A task in flight can take
the total slightly over the limit; the actual number is printed and reported.

## Results

**Not run yet.** No exam has been executed against NVIDIA in this repository, so
there are no numbers here. When you run the three policies, `evals/report.py`
writes `evals/results/report.md` and `evals/results/chart.png`; paste the table
below and commit the chart.

| Policy | Run | Tasks | Pass rate | Simulated cost (USD) | Avg latency (ms) | Fallbacks | Errors | Requests |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| _pending_ | | | | | | | | |

The line the project asks for is printed by `report.py` and computed only from
stored traces:

```
Router vs always_strong: simulated cost change X%, pass-rate change Y points
```

## What is yours to write

| File | Function | Contract |
| --- | --- | --- |
| `app/router.py` | `route()` | docstring spec + `tests/test_router.py` |
| `evals/scorers.py` | `score_answer()`, `score_tools()`, `score_steps()` | docstrings + `tests/test_scorers.py` |

Those tests are marked `xfail(strict=True)` so the suite stays green while the
bodies are missing. When you implement a function, its tests start passing, strict
xfail turns that into a failure, and you delete the marker. Then set
`DEFAULT_POLICY=router`.

## Tests and lint

```bash
cd gateway
python -m pytest                 # 122 passed, 36 xfailed
ruff check . && ruff format --check .
python -m evals.mock_exam        # offline eval smoke run, 3 tasks
```

Tests never touch the network: the real provider client is exercised through
`httpx.MockTransport`, the app uses `MockProviderClient`, and CI runs only the mock
exam.

## Design decisions

- **One provider interface.** `ProviderClient` is a protocol with a real and a mock
  implementation, so every test path and CI run is offline by construction.
- **Failures still write a row.** The log is the source of truth for stats and for
  "did the fallback save us"; a request that dies must not disappear from it.
- **Retry classification lives in the provider.** `ProviderError` carries
  `error_type`, `retryable`, `status_code`, and `retry_after`, so reliability code
  has no HTTP knowledge and the mock can script any failure.
- **Permanent errors skip the fallback.** A 400 is about the request, not the
  model; sending it to a second model only burns free-tier requests.
- **The agent talks HTTP to the gateway.** If it called the provider directly, an
  exam would measure the agent, not the router.
- **Raw traces before scores.** Scoring is cheap and repeatable; provider requests
  are not. A crash after the call must not cost a second call.
- **Simulated cost is a config table, not a guess.** Every number traces back to
  `PRICE_TABLE` and the provider's `usage` field, with `token_source` saying when
  it had to estimate.
- **No dependency for the report.** `report.py` uses matplotlib only for the chart,
  lazily; if it is missing, the table still gets written.

## Honest limits

- The router is keyword and length based. It will send a short prompt that needs
  deep reasoning to the cheap model, and a long prompt that is just pasted text to
  the strong model. Code detection is a keyword list, so code in an unusual style
  (Haskell, SQL without `SELECT`/`INSERT`) can slip through to the cheap model.
- `len(text) / 4` is a crude token estimate. It is only used when the provider omits
  `usage`, and the row says `token_source="estimated"` when that happens.
- The exam is 30 tasks with a mockable agent. It shows whether routing survives
  tool use; it does not prove anything about prompts outside this set.
- The cache is in-process. Two replicas do not share it, and a restart clears it.
- SQLite is single-writer. Fine for one instance, not for a fleet.
- Free-tier limits are real: the rate limiter makes requests wait, so a large exam
  is slow rather than fast.

## Deploy

`Dockerfile` and `docker-compose.yml` are here. AWS steps, starting with the
zero-spend budget alert, are in [AWS.md](AWS.md).

## Layout

```
gateway/
  app/        main.py config.py providers.py router.py reliability.py cache.py cost.py db.py models.py
  agent/      agent.py tools.py facts.json
  evals/      tasks.json scorers.py run_exam.py report.py mock_exam.py
  tests/      122 tests, mock provider only
  list_models.py  Dockerfile  docker-compose.yml  AWS.md  .env.example
.github/workflows/ci.yml
```
