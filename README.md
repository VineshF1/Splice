# LLM Gateway

A FastAPI service that sits between an app and NVIDIA's OpenAI-compatible API. It
routes each request to a cheap or a strong model, survives provider failures, logs
every call with a simulated cost, and measures whether the routing is safe with a
30-task agent exam.

> **All cost numbers are simulated.** NVIDIA's free tier does not bill per token, so
> real spend is $0. The field is `simulated_cost_usd` everywhere and comes from a
> price table in `gateway/app/config.py`.

## Results

30 tasks per policy, real NVIDIA calls, cache off, one run each:

| Policy | Pass rate | Simulated cost | Cost/request | p50 latency |
| --- | --- | --- | --- | --- |
| always_cheap | 66.7% | $0.009391 | $0.00014228 | 1616 ms |
| always_strong | 60.0% | $0.104970 | $0.00166619 | 903 ms |
| router | 63.3% | $0.022773 | $0.00035035 | 1593 ms |

```
Router vs always_strong: simulated cost change -78.3%, pass-rate change +3.3 points
```

Answer accuracy was identical (86.7%) for all three policies; the gap is tool
discipline, not knowledge. Full breakdown in
[`gateway/evals/results/`](gateway/evals/results/).

![simulated cost vs pass rate](gateway/evals/results/chart.png)

## What it does

- `POST /v1/chat` — one endpoint, policy chosen by `X-Policy` or `DEFAULT_POLICY`.
- Retries only on timeout, 429, 5xx; jittered backoff; `Retry-After` up to 30s;
  falls back to `FALLBACK_MODEL`; then a clean 502.
- Token bucket at 30 req/min so free-tier limits make requests wait, not fail.
- Cache keyed on `sha256(model, messages, max_tokens)`, TTL 1h, `X-Bypass-Cache`.
- One `request_logs` row per request, including failures; `GET /v1/stats` totals.
- `agent/` — tool-using loop (max 6 steps) whose every call goes back through the
  gateway, so exams measure the router and not the agent.

## Quickstart

```bash
cd gateway
python -m venv ../.venv && ../.venv/Scripts/activate
pip install -e ".[dev]"
cp .env.example .env            # then fill the key and the three model ids
python list_models.py           # prints the ids your key can use
python -m uvicorn app.main:app --port 8000
```

```bash
python -m pytest -q             # 163 tests, no network
python evals/mock_exam.py       # offline eval smoke run
python evals/run_exam.py --policy router --max-requests 150
python evals/report.py          # table + chart from stored traces
python evals/metrics.py         # accuracy, latency, cost per request
```

## Layout

```
gateway/
  app/      gateway: main, config, providers, router, reliability, cache, cost, db
  agent/    agent loop, safe calculator, fact lookup
  evals/    tasks, scorers, run_exam, report, metrics, mock_exam, results/
  tests/    163 tests, mock provider only
.github/workflows/ci.yml    ruff + pytest + mock exam
```

Details: [`gateway/README.md`](gateway/README.md) · Deploy: [`gateway/AWS.md`](gateway/AWS.md)
