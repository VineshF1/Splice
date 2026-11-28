You are a senior backend engineer. Build "LLM Gateway": a FastAPI service that sits between apps and AI models. It sends each request to a cheap or a strong model, logs every call, survives provider failures, and proves the routing is safe using agent evals.

HOW TO WORK
- Build one phase at a time. At the end of each phase: run tests, show me the results, make a git commit, then wait for my OK.
- Before writing code, show a plan of at most 10 lines.
- If something is unclear, ask me one short question. Do not guess.

TECH RULES
- Python 3.11, FastAPI (async), httpx, pydantic, SQLAlchemy with SQLite, pytest, pytest-asyncio, ruff.
- Provider: NVIDIA Build, OpenAI-compatible chat completions.
  Base URL: https://integrate.api.nvidia.com/v1
  Auth header: Authorization: Bearer <NVIDIA_API_KEY>
  Always send stream=false.
- Settings in .env: NVIDIA_API_KEY, NVIDIA_BASE_URL, CHEAP_MODEL, STRONG_MODEL, FALLBACK_MODEL, RATE_LIMIT_RPM (default 30).
- Do not hardcode model names. Add list_models.py that calls GET /v1/models with my key and prints the available models. I will pick the three models from that output.
- Keys only in .env. Add .env, *.db and data/ to .gitignore. Commit .env.example with empty values.
- All provider calls go through one ProviderClient class (real and mock versions) so tests never touch the network.
- Tests and CI must NEVER call NVIDIA.
- Keep code simple and typed. No extra frameworks.

COST RULE (important)
- NVIDIA's free tier does not bill per token, so real cost is $0.
- Use SIMULATED cost: a price table in config.py with USD per 1M input tokens and USD per 1M output tokens for each model (I will fill the numbers).
- Name the field simulated_cost_usd everywhere (logs, API response, reports, README, chart). Never call it real spend.
- Formula: simulated_cost_usd = prompt_tokens/1_000_000 * input_price + completion_tokens/1_000_000 * output_price.
- Take token counts from the provider's usage field. If it is missing, estimate with len(text)/4 and log token_source="estimated".
- A cache hit has simulated cost 0.

FOLDER STRUCTURE
gateway/
  app/
    main.py          (POST /v1/chat, GET /health, GET /v1/stats)
    config.py        (settings, price table, thresholds)
    providers.py     (ProviderClient: real + mock)
    router.py        (routing rules)
    reliability.py   (retry, backoff, fallback, rate limiter)
    cache.py         (in-memory cache behind an interface, so Redis can replace it)
    cost.py          (cost calculation)
    db.py, models.py (request_logs table)
  agent/
    agent.py         (small tool-using agent loop)
    tools.py         (calculator, lookup)
  evals/
    tasks.json       (25-50 tasks with known answers)
    scorers.py       (answer, tools, steps)
    run_exam.py      (runs the exam under one policy)
    report.py        (compares policies, table + chart)
  tests/
  list_models.py
  Dockerfile, docker-compose.yml, README.md, .env.example
  .github/workflows/ci.yml

PHASE 1: GATEWAY
- POST /v1/chat body: {messages: [{role, content}], model (optional), max_tokens (optional)}.
- Response: answer, request_id, model_used, prompt_tokens, completion_tokens, latency_ms, simulated_cost_usd, cache_hit.
- Table request_logs columns: id, timestamp, request_id, model, route_reason, prompt_tokens, completion_tokens, token_source, latency_ms, simulated_cost_usd, status (success/error), error_type, cache_hit, retries, fallback_used, policy_tag, request_count.
- Every request writes exactly one row, including failed ones.
- GET /v1/stats returns totals: requests, errors, tokens, simulated cost, average latency, cache hits.
- Tests (mock provider): successful call is logged, cost math is correct, error call is logged, stats are correct.

PHASE 2: RELIABILITY
- Retry only on: timeout, HTTP 429, HTTP 5xx. Never retry on 400, 401, 403, 404.
- Max 3 attempts per model. Exponential backoff with jitter. If a 429 has a Retry-After header, wait that long (cap it at 30 seconds).
- When attempts are used up, fall back to FALLBACK_MODEL (must be different from the model that failed). If the fallback also fails, return a clear 502 and log it.
- Client-side rate limiter (token bucket) using RATE_LIMIT_RPM, because the free tier has a requests-per-minute cap. Requests wait for a slot instead of failing.
- Cache: key = hash of (model, messages, max_tokens). TTL from config (default 1 hour). A global setting CACHE_ENABLED, and a per-request header X-Bypass-Cache. Log cache_hit.
- Tests (mock provider): timeout, 429 with and without Retry-After, 500, 400 (no retry), total failure, fallback success, cache hit, cache bypass.

PHASE 3: ROUTER
- Policies set by config or X-Policy header: always_cheap, always_strong, router. Log the policy in policy_tag.
- router.py has one function: route(messages) -> (model_name, reason_string).
- Intended rules, first match wins: code present (code fences or common code keywords) -> strong; estimated prompt length over a threshold (estimate with chars/4) -> strong; reasoning keywords ("prove", "analyze", "step by step", "debug", "compare") -> strong; conversation already has 2 or more tool results -> strong; otherwise cheap.
- Thresholds and keyword lists live in config.
- Log the chosen model and the exact rule that fired in route_reason.
- I WRITE the body of route() myself. You create: the function signature, a full docstring spec, a stub that raises NotImplementedError, and failing tests (one per rule plus edge cases: empty prompt, very long prompt, code in a non-English prompt, keyword inside a longer word).
- STOP after creating these and wait until I say the router is done.

PHASE 4: AGENT + EVALS
- agent.py: loop with max 6 steps. Each step is a model call THROUGH the gateway (HTTP to POST /v1/chat), never directly to NVIDIA. Tools: calculator (safe arithmetic only, no eval()), lookup (answers from a small local JSON of facts). The agent returns: final_answer, list of tool calls, number of steps, and the request_ids it used.
- tasks.json: 25-50 tasks. Each task: id, question, expected_answer, expected_tools (list), max_steps, difficulty (easy/medium/hard). Mix: easy facts, math that needs the calculator, multi-step tasks that need both tools, and enough hard tasks that a small model can realistically fail some.
- scorers.py has three scorers: answer correctness (normalized comparison with expected_answer), tool use (right tools used, no useless calls), step limit (finished within max_steps). A task passes only if all three pass. Return a per-task breakdown.
- I WRITE the scoring logic myself. You create: signatures, docstring specs, NotImplementedError stubs, and failing tests that use fake agent traces. STOP and wait until I say the scorers are done.

PHASE 5: PROVE AND SHIP
- run_exam.py --policy always_cheap|always_strong|router --max-requests N.
  Rules: cache OFF during exams (otherwise the later policies get free hits). Save every raw response to disk so a crashed run can resume without spending credits again. Stop when --max-requests is reached.
- report.py: for each policy output total simulated cost, pass rate, average latency, fallback count, error count, and number of requests used. Produce a markdown table and a PNG chart of simulated cost vs pass rate.
- Print: "Router vs always_strong: simulated cost change X%, pass-rate change Y points". Compute X and Y from stored results only. Never invent or round up numbers.
- Free-tier credits are limited. Start with one run per policy. Report if a policy was run more than once, and show the range.
- Dockerfile and docker-compose. GitHub Actions: ruff, pytest, and a small eval run using the MOCK provider only.
- README: mermaid architecture diagram, design decisions, how to run, results table and chart, honest limits (cases where the router chose wrong), and a clear note that cost is simulated.
- AWS deploy notes. First step: create a zero-spend budget alert.

FINAL CHECKS BEFORE YOU SAY DONE
- All tests pass and ruff is clean.
- No secret appears in git history or in any file.
- Every number in the README comes from a real run.

START
Do only the plan and Phase 1 now.