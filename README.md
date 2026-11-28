# Splice - LLM Gateway

FastAPI gateway in front of NVIDIA's OpenAI-compatible API: routes each call to a
cheap or strong model, survives failures, logs every request, and proves the
routing with a 30-task agent exam.

**Cost is simulated** (`simulated_cost_usd`); NVIDIA's free tier bills $0. Prices
are in `app/config.py`.

## Setup

Python 3.11.

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows
pip install -e ".[dev]"
cp .env.example .env
```

Fill `.env`:

1. `NVIDIA_API_KEY` ΓÇö your NVIDIA Build key.
2. Run `python list_models.py` and pick three model ids from the output.
3. Put them in `CHEAP_MODEL`, `STRONG_MODEL`, `FALLBACK_MODEL`.
4. Add the same three ids to `PRICE_TABLE` in `app/config.py` with your simulated
   USD per 1M input/output tokens.

No model name is hardcoded anywhere in the code.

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

## Run

```bash
pip install -e ".[dev]"
cp .env.example .env       # add your key and the model ids from `python list_models.py`
python -m uvicorn app.main:app --port 8000
```

## API

- `POST /v1/chat` ΓÇö `{messages, model?, max_tokens?}` ΓåÆ `answer`, `request_id`,
  `model_used`, tokens, `latency_ms`, `simulated_cost_usd`, `cache_hit`.
  Headers: `X-Policy: always_cheap|always_strong|router`, `X-Bypass-Cache: 1`.
- `GET /v1/stats` ΓÇö totals. `GET /health` ΓÇö `{"status":"ok"}`.

## Results

30 tasks per policy, real NVIDIA calls, cache off:

| Policy | Pass rate | Simulated cost | Cost/request | p50 |
| --- | --- | --- | --- | --- |
| always_cheap | 66.7% | $0.009391 | $0.00014228 | 1616 ms |
| always_strong | 60.0% | $0.104970 | $0.00166619 | 903 ms |
| router | 63.3% | $0.022773 | $0.00035035 | 1593 ms |

Router vs always_strong: -78.3% simulated cost, +3.3 points pass rate.

### What the numbers actually say

- The router spent 78% less simulated money than `always_strong` and still scored
  slightly higher, because most of this exam is one-step lookups and arithmetic the
  cheap model handles.
- `always_strong` scored **lower** than `always_cheap`, and that is the interesting
  part. It was not a knowledge problem: 8 of its 12 failures come from the tool-use
  scorer, where the model answered correctly from memory (`"Jupiter"`, steps=1) and
  never called `lookup`. Two more are protocol failures ΓÇö it emitted two JSON tool
  calls in one message, which the agent's single-object parser cannot consume, so
  the reply became the "final answer".
- The cheap model fails differently: it loops on a fact it cannot find (asked
  `lookup` three times with reworded keys for Brazil's language and hit the step
  limit) or does arithmetic in its head and skips the calculator.

So the exam measures **protocol compliance and tool discipline**, not just correct
answers. A model that knows the answer but ignores the tool contract fails by
design ΓÇö that is what makes the routing comparison meaningful.

Full metrics (also in `evals/results/metrics.md`):

| Policy | Tasks | Accuracy | Answer | Tools | Steps | Cost (USD) | Cost/request | Cost/passed task | Latency p50 | Latency p95 | Tokens/request | Requests |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| always_cheap (20261128T091001Z) | 30 | 66.7% | 86.7% | 73.3% | 100.0% | 0.00939060 | 0.00014228 | 0.00046953 | 1616 ms | 5650 ms | 379 | 66 |
| always_strong (20261128T091240Z) | 30 | 60.0% | 86.7% | 66.7% | 100.0% | 0.10497000 | 0.00166619 | 0.00583167 | 903 ms | 2127 ms | 328 | 63 |
| router (20261128T091354Z) | 30 | 63.3% | 86.7% | 70.0% | 100.0% | 0.02277260 | 0.00035035 | 0.00119856 | 1593 ms | 4816 ms | 365 | 65 |

| Policy | easy | medium | hard | errors | cache hits | retries | fallbacks |
| --- | --- | --- | --- | --- | --- | --- | --- |
| always_cheap (20261128T091001Z) | 83.3% | 28.6% | 60.0% | 0 | 0 | 0 | 0 |
| always_strong (20261128T091240Z) | 77.8% | 14.3% | 60.0% | 0 | 0 | 0 | 0 |
| router (20261128T091354Z) | 77.8% | 42.9% | 40.0% | 0 | 0 | 0 | 0 |

## How routing and scoring decide

- `route()` reads the conversation once and returns `(model, reason)` by the first
  rule that fires: code ΓåÆ strong, over 400 estimated tokens ΓåÆ strong, a reasoning
  keyword as a whole word ΓåÆ strong, two or more tool results ΓåÆ strong, else cheap.
  Keyword matching is case-insensitive; the reasoning list is matched with word
  boundaries so "approve" never matches "prove".
- `score_answer` normalizes both sides (case, punctuation, whitespace, `6.0` vs
  `6`) and accepts an exact match, a numeric match, or the expected value as a
  whole word inside the answer ("The capital is Paris."). Empty answers fail.
- `score_tools` requires every expected tool to be called and no tool outside the
  list; calling an expected tool twice is allowed.
- `score_steps` is `run.steps <= task.max_steps` and says nothing about correctness.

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

## Test

```bash
python -m pytest -q        # 163 passed, no network
python -m evals.mock_exam  # offline eval smoke run
python -m evals.metrics    # accuracy, latency, cost per request
```
