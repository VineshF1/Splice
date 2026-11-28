# Splice - LLM Gateway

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
| 3 | Router: policies and `route()` rules | done |
| 4 | Agent, tools, 30-task exam, three scorers | done |
| 5 | Exam runner, report, Docker, CI, AWS notes | done |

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
python -m venv .venv
.venv/Scripts/activate            # Windows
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
python -m uvicorn app.main:app --reload --port 8000
```

Docker:

```bash
docker compose up --build      # needs .env to exist at the repo root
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
python -m evals.run_exam --policy always_cheap --max-requests 150
python -m evals.run_exam --policy always_strong --max-requests 150
python -m evals.run_exam --policy router --max-requests 150
python -m evals.report
```

Exam rules: cache is off (the agent sends `X-Bypass-Cache: 1` on every step), every
raw trace is written to `evals/runs/<policy>/<run_id>/<task>.json` before scoring,
and `--resume` continues the newest run directory without re-spending requests. The
budget counts requests already stored in that directory. A task in flight can take
the total slightly over the limit; the actual number is printed and reported.

## Results

One run per policy, 30 tasks each, real NVIDIA calls, cache off. No policy was run
more than once, so there is no range to report. Costs are `simulated_cost_usd`.

| Policy | Run | Tasks | Pass rate | Simulated cost (USD) | Avg latency (ms) | Fallbacks | Errors | Requests |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| always_cheap | 20261128T091001Z | 30 | 66.7% | 0.009391 | 4493.0 | 0 | 0 | 66 |
| always_strong | 20261128T091240Z | 30 | 60.0% | 0.104970 | 2262.7 | 0 | 0 | 63 |
| router | 20261128T091354Z | 30 | 63.3% | 0.022773 | 4243.9 | 0 | 0 | 65 |

```
Router vs always_strong: simulated cost change -78.3%, pass-rate change +3.3 points
```

![simulated cost vs pass rate](evals/results/chart.png)

`evals/results/report.md` is the generated version of this table.

### What the numbers actually say

- The router spent 78% less simulated money than `always_strong` and still scored
  slightly higher, because most of this exam is one-step lookups and arithmetic the
  cheap model handles.
- `always_strong` scored **lower** than `always_cheap`, and that is the interesting
  part. It was not a knowledge problem: 8 of its 12 failures come from the tool-use
  scorer, where the model answered correctly from memory (`"Jupiter"`, steps=1) and
  never called `lookup`. Two more are protocol failures — it emitted two JSON tool
  calls in one message, which the agent's single-object parser cannot consume, so
  the reply became the "final answer".
- The cheap model fails differently: it loops on a fact it cannot find (asked
  `lookup` three times with reworded keys for Brazil's language and hit the step
  limit) or does arithmetic in its head and skips the calculator.

So the exam measures **protocol compliance and tool discipline**, not just correct
answers. A model that knows the answer but ignores the tool contract fails by
design — that is what makes the routing comparison meaningful.

## How routing and scoring decide

- `route()` reads the conversation once and returns `(model, reason)` by the first
  rule that fires: code → strong, over 400 estimated tokens → strong, a reasoning
  keyword as a whole word → strong, two or more tool results → strong, else cheap.
  Keyword matching is case-insensitive; the reasoning list is matched with word
  boundaries so "approve" never matches "prove".
- `score_answer` normalizes both sides (case, punctuation, whitespace, `6.0` vs
  `6`) and accepts an exact match, a numeric match, or the expected value as a
  whole word inside the answer ("The capital is Paris."). Empty answers fail.
- `score_tools` requires every expected tool to be called and no tool outside the
  list; calling an expected tool twice is allowed.
- `score_steps` is `run.steps <= task.max_steps` and says nothing about correctness.

## Tests and lint

```bash
python -m pytest                 # 163 passed
ruff check . && ruff format --check .
python -m evals.mock_exam        # offline eval smoke run, 3 tasks
python -m evals.metrics          # accuracy, latency, cost per request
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

- **The tool-use scorer penalizes correct-but-lazy answers.** A model that answers
  "Jupiter" from memory fails a task that expects `lookup`. That is deliberate (the
  exam is about tool discipline), but it is a choice, not a universal truth.
- **The agent parses one JSON action per turn.** A model that emits two tool calls
  in one reply is treated as having given a final answer. Handling arrays in
  `parse_action` would likely raise `always_strong`'s pass rate.
- **The router is keyword and length based.** It sends a short prompt that needs
  deep reasoning to the cheap model, and a long pasted document to the strong one.
  Code detection is a keyword list, so SQL without `SELECT`/`INSERT`, or Haskell,
  can slip through to the cheap model.
- **`len(text) / 4` is a crude token estimate**, used only when the provider omits
  `usage`; the row then says `token_source="estimated"`.
- **The provider echoes a different model id** than the one requested
  (`private/nvidia/...`). Pricing and `model_used` key on the routed model on
  purpose, so cost stays correct; the echo is ignored.
- **The cache is in-process.** Two replicas do not share it, and a restart clears it.
- **SQLite is single-writer.** Fine for one instance, not for a fleet.
- **The fallback model equals the strong model** in the current `.env`, so a strong
  model failure has no fallback. That is why the exam shows 0 fallbacks.
- **Free-tier limits are real:** the 30 RPM token bucket makes a 90-task exam take
  minutes, not seconds.
- **The exam is 30 tasks.** It shows whether routing survives tool use; it does not
  prove anything about prompts outside this set.

## Deploy

`Dockerfile` and `docker-compose.yml` are here. AWS steps, starting with the
zero-spend budget alert, are in [AWS.md](AWS.md).

## Layout

```
app/           main.py config.py providers.py router.py reliability.py cache.py cost.py db.py models.py
agent/         agent.py tools.py facts.json
evals/         tasks.json scorers.py run_exam.py report.py metrics.py mock_exam.py results/
tests/         163 tests, mock provider only
list_models.py Dockerfile docker-compose.yml AWS.md .env.example
.github/workflows/ci.yml
README.md      this file (single README for the whole project)
```
