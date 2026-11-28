# Splice - LLM Gateway

FastAPI gateway in front of NVIDIA's OpenAI-compatible API: routes each call to a
cheap or strong model, survives failures, logs every request, and proves the
routing with a 30-task agent exam.

**Cost is simulated** (`simulated_cost_usd`); NVIDIA's free tier bills $0. Prices
are in `app/config.py`.

## The idea in one example

Imagine a homework/helpdesk chatbot. It has to answer easy factual questions and
hard coding questions without paying strong-model prices for everything.

- **Easy question — "What is the capital of France?"** The router sees a short,
  plain question, so it picks the cheap model. The gateway checks the cache, waits
  for a free slot in a 30-requests-per-minute line, calls NVIDIA, gets 29 input and
  34 output tokens, works out `$0.0000262` simulated cost, and writes one log row.
- **Hard question — "Debug this Python function, step by step"** Code and
  "step by step" send it to the strong model. `prove`, `analyze`, `compare` and
  `debug` do the same.
- **NVIDIA has a bad moment** A timeout or 503 is retried up to three times; a
  `Retry-After` header is obeyed; then a backup model is tried. If that fails too,
  the caller gets a clear 502 — and still exactly one log row.
- **Same question again** The cache recognises it, skips the provider, costs `0`,
  and marks `cache_hit: true`. `X-Bypass-Cache: 1` forces a fresh call.
- **How do we know the router was right?** The agent is a student taking a
  30-question test with a calculator and a fact sheet. It calls the *same gateway*
  every step, so the test measures the router. Every answer is graded on three
  things — correct answer, right tools, finished in time — and all three must pass.

The awkward words are simple ideas: **token bucket** = a waiting line,
**fallback** = a backup model, **simulated cost** = price tags for comparison,
**eval** = the student's exam.

**Interview version:** "It's a smart switchboard for an AI chatbot. Simple
questions go to a cheap model, hard ones to a strong model, failures are retried
and redirected, repeated questions are cached, every call is logged with a
simulated price, and a 30-task agent exam proves the switchboard isn't sacrificing
quality for cost."

## What went wrong, and what fixed it

Imagine a support bot built on this gateway. "What is the capital of France?" goes
to the cheap model. "Debug this Python function, step by step" goes to the strong
one. If NVIDIA times out, the gateway retries and then falls back. If someone asks
the exact same question twice, the second answer comes from the cache. Every call
lands in `request_logs` with its simulated cost.

The problems we hit, in plain terms:

- **Provider hiccups** — retries, a fallback model, and a rate limiter.
- **Wrong cost** — NVIDIA replied with an internal alias, so we price the model
  we asked for, not the name it echoed back.
- **Wasted exam requests** — traces are saved before scoring, so a crash resumes
  instead of calling the provider again.
- **The strong model answered from memory** instead of using the required tool.
  The exam caught it; we left it as a known limit rather than hiding the result.
- **The cheap model repeated itself** when it could not find a fact. The step
  budget stops the loop and the tool scorer marks it.
- **Keyword routing is a shortcut** — a short but hard question may still go to
  the cheap model. A classifier is the obvious next step.

## Setup and run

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

```bash
pip install -e ".[dev]"
cp .env.example .env       # add your key and the model ids from `python list_models.py`
python -m uvicorn app.main:app --port 8000
```

## Architecture

```mermaid
flowchart TB
    app[Client app] -->|POST /v1/chat| gateway

    subgraph gateway[Gateway]
        direction TB
        pol[policy: X-Policy or DEFAULT_POLICY]:::choice --> rt[router.route]:::choice
        rt --> cache[(cache: key = hash of model + messages + max_tokens)]:::store
        cache -->|miss| rel[retry / backoff / fallback / token bucket]:::core
        rel -->|attempt| prov[ProviderClient]:::core
        prov --> log[(request_logs)]:::store
    end

    prov -->|chat completions| nvidia[NVIDIA Build]:::outside
    log --> stats[GET /v1/stats]:::outside

    agent[Agent: max 6 steps]:::agent -->|POST /v1/chat| gateway
    agent --> tools[calculator / lookup]:::agent
    exam[run_exam.py]:::agent --> agent
    exam --> raw[(raw traces on disk)]:::store
    raw --> report[report.py: table + PNG]:::agent

    classDef choice fill:#fff3cd,stroke:#b8860b,color:#4a3b00
    classDef store fill:#d1ecf1,stroke:#0c5460,color:#0c5460
    classDef core fill:#d4edda,stroke:#155724,color:#155724
    classDef outside fill:#f8d7da,stroke:#721c24,color:#721c24
    classDef agent fill:#e2d9f3,stroke:#4b2c83,color:#4b2c83
```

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

## How routing and scoring decide

Think of `route()` as a triage nurse. It reads the conversation and asks four
questions in order. The first "yes" sends the job to the strong model; no "yes"
means the cheap model is enough.

1. Is there code? Fenced blocks, `def`, `import`, `SELECT` and similar markers.
2. Is the prompt long? Over 400 estimated tokens, roughly 1600 characters.
3. Is there a reasoning word? `prove`, `analyze`, `step by step`, `debug`,
   `compare` — matched as whole words, so "approve" does not count as "prove".
4. Have two or more tool results already appeared in the conversation?

A task passes only if all three checks pass:

- **Answer** — the final answer matches the expected one after normalizing case,
  punctuation and spacing; `6` and `6.0` count as the same answer.
- **Tools** — every tool the task needed was called, and no irrelevant tool was.
- **Steps** — the agent finished within the task's step budget.

We require all three because a lucky guess, or an answer given without using the
tools we asked for, is not what the exam is trying to measure.

## Design decisions

- **One provider door.** Real and mock providers share one interface, so tests can
  run offline and a provider change stays in one file.
- **Every request gets a row, even failures.** Otherwise the stats would quietly
  hide the times things went wrong.
- **Retry only what might work.** A timeout or a 503 may succeed next time; a 400
  will fail the same way every time, so retrying it just burns quota.
- **The agent calls the gateway, not NVIDIA.** That way the exam measures the
  routing decisions, not the agent's own cleverness.
- **Save the trace before scoring.** A crash must not cost another round of real
  requests, so the expensive part is written to disk first.
- **Cost is simulated.** The free tier bills nothing, so a small price table makes
  the policies comparable without pretending anyone spent money.
- **Price the model we asked for.** The provider echoes back an internal alias;
  using that alias would silently price every strong call at zero.

## Honest limits

- The exam rewards using tools. A model that answers correctly from memory fails
  the tool check. That is deliberate, but it is a choice, not a universal truth.
- The agent reads one JSON action per turn. If a model emits two tool calls in one
  message, the reply is treated as a final answer.
- Keyword routing is a shortcut, not understanding. A short prompt that needs deep
  thought still goes to the cheap model.
- The token estimate (`len(text) / 4`) is rough. It is only used when the provider
  does not report token counts.
- The cache lives in one process and SQLite has one writer: this is a single-instance
  service, not a fleet.
- `FALLBACK_MODEL` currently equals `STRONG_MODEL`, so a strong-model failure has
  nowhere to fall back to. That is why the exam shows zero fallbacks.
- 30 tasks is a smoke test, enough to catch a routing regression, not a benchmark.
- All cost figures are simulated; real spend is $0.
