# Splice - LLM Gateway

FastAPI gateway in front of NVIDIA's OpenAI-compatible API: routes each call to a
cheap or strong model, survives failures, logs every request, and proves the
routing with a 30-task agent exam.

**Cost is simulated** (`simulated_cost_usd`); NVIDIA's free tier bills $0. Prices
are in `app/config.py`.

## Run

```bash
pip install -e ".[dev]"
cp .env.example .env       # add your key and the model ids from `python list_models.py`
python -m uvicorn app.main:app --port 8000
```

## API

- `POST /v1/chat` — `{messages, model?, max_tokens?}` → `answer`, `request_id`,
  `model_used`, tokens, `latency_ms`, `simulated_cost_usd`, `cache_hit`.
  Headers: `X-Policy: always_cheap|always_strong|router`, `X-Bypass-Cache: 1`.
- `GET /v1/stats` — totals. `GET /health` — `{"status":"ok"}`.

## Results

30 tasks per policy, real NVIDIA calls, cache off:

| Policy | Pass rate | Simulated cost | Cost/request | p50 |
| --- | --- | --- | --- | --- |
| always_cheap | 66.7% | $0.009391 | $0.00014228 | 1616 ms |
| always_strong | 60.0% | $0.104970 | $0.00166619 | 903 ms |
| router | 63.3% | $0.022773 | $0.00035035 | 1593 ms |

Router vs always_strong: -78.3% simulated cost, +3.3 points pass rate.

## Test

```bash
python -m pytest -q        # 163 passed, no network
python -m evals.mock_exam  # offline eval smoke run
python -m evals.metrics    # accuracy, latency, cost per request
```
