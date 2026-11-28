# Handoff — LLM Gateway

## State

- Repo initialised at `C:\Users\LVST\Desktop\Codebases\Splice` (commit `6fc65c6`, `Feat: add gateway core with request logging`).
- Task spec: `.hermes/Splice.md` (phases 1–5). Working rule: one phase at a time, tests shown, commit, then wait for OK.
- Phase 1 complete and committed. Phases 2–5 not started.

## Done (Phase 1)

- `gateway/app/main.py`: `POST /v1/chat`, `GET /v1/stats`, `GET /health`; `create_app(settings, provider)` for test injection; one `request_logs` row per request including failures.
- `gateway/app/config.py`: `Settings` from env/.env (no pydantic-settings, no python-dotenv), `PRICE_TABLE` placeholders at 0.0 for the user to fill.
- `gateway/app/providers.py`: `ProviderClient` protocol, `NvidiaProviderClient` (httpx, `stream=false`, optional transport injection), `MockProviderClient`, `ProviderError` with `error_type`/`retryable`/`status_code`, `classify_status` (429 + 5xx retryable, 4xx not).
- `gateway/app/cost.py`: `simulated_cost_usd`, `estimate_tokens` (ceil len/4), `resolve_usage` (provider usage else estimate).
- `gateway/app/models.py` + `db.py`: `RequestLog` with all 18 spec columns; async engine, SQLite dir auto-created.
- `gateway/list_models.py`: prints NVIDIA model ids.
- `.gitignore` (root), `gateway/.env.example`, `gateway/pyproject.toml` (ruff + pytest), `gateway/README.md`.
- Verified: `43 passed`, `ruff check` clean, `ruff format --check` clean, live uvicorn smoke test on port 8099 (`/health` ok, `/v1/chat` → 503 `config_error`, `/v1/stats` counted it).

## Decisions made (flag to user if they disagree)

- `request_count` = 1 per row (one row = one inbound request).
- `model` omitted → `CHEAP_MODEL`, `route_reason="default_cheap"`, `policy_tag="none"` until Phase 3.
- Failed calls log 0 tokens / 0.0 simulated cost.
- `POST /v1/chat` with no `CHEAP_MODEL` and no `model` → 503 `config_error`, logged.
- Venv lives at `Splice/.venv` on Python 3.11.15 (only 3.12 was on PATH; 3.11 via uv-managed interpreter).

## Pending

- User must run `python list_models.py` and fill `CHEAP_MODEL` / `STRONG_MODEL` / `FALLBACK_MODEL` plus `PRICE_TABLE` numbers in `gateway/app/config.py`.
- Phase 2 (reliability), Phase 3 (router stubs + failing tests, then STOP), Phase 4 (agent + eval stubs, then STOP), Phase 5 (exam runs, report, Docker, CI, AWS notes).
- Phase 5 needs a zero-spend AWS budget alert as the first step.

## Learnings

- `ruff` isort treats `app` as third-party when `src = ["app"]`; use `known-first-party = ["app", "tests"]`.
- SQLAlchemy asyncio needs `greenlet`: depend on `sqlalchemy[asyncio]`, not plain `sqlalchemy`.
- httpx base_url path joining drops the `/v1` prefix on leading-slash relative URLs; build full URLs instead.
- `httpx.ASGITransport` does not run lifespan; wrap with `app.router.lifespan_context(app)`.
- Installed versions in venv: fastapi 0.165.0, httpx 0.29.0, sqlalchemy 2.1.9, pydantic 2.14.4, pytest 9.2.0, pytest-asyncio 1.5.0, ruff 0.17.6, uvicorn 0.54.0.

[SKILLS CHECKED: academic-cv-builder, animate, animate-expo, animation-performance, animation-vocabulary, apollo-13, apple-design, application-form-filler, ask-sonner, autopilot-chaos, basement-hacker, brandkit, break-ui, browser, caffeine-overdose, career-changer-translator, cavecrew, caveman, caveman-commit, caveman-compress, caveman-help, caveman-review, caveman-stats, chinese-grandpa, ckm-banner-design, ckm-brand, ckm-design, ckm-design-system, ckm-slides, ckm-ui-styling, cold-email-writer, compress, cover-letter-generator, cowboy-coder, crackhead-energy, creative-portfolio-resume, design-taste-frontend, design-taste-frontend-v1, divorced-dad, duct-tape-dev, emil-design-eng, executive-resume-writer, feral-goblin, find-animation-opportunities, find-skills, frontend-design, full-output-enforcement, gas-station-genius, goblin-mode, gpt-taste, high-end-visual-design, image-to-code, imagegen-frontend-mobile, imagegen-frontend-web, impeccable, improve-animations, industrial-brutalist-ui, interview-prep-generator, job-description-analyzer, keyboard-gremlin, linkedin-profile-optimizer, macgyver, meth-lab, minimalist-ui, mobile-native, offer-comparison-analyzer, opencode, panic-mode, portfolio-case-study-writer, ppt-master, questionable-engineering, rage-compile, react-doctor, redesign-existing-projects, redneck-engineer, reference-list-builder, report, resume-ats-optimizer, resume-bullet-writer, resume-formatter, resume-quantifier, resume-section-builder, resume-tailor, resume-version-manager, salary-negotiation-prep, schizotech, sleep-deprived-founder, speedrun, stitch-design-taste, tax-fraud, tech-resume-optimizer, understand, understand-chat, understand-dashboard, understand-diff, understand-domain, understand-explain, understand-knowledge, understand-onboard, weaponized-autism, write-swift, zero-sleep]
[SKILLS USED: none]
[CAPABILITIES USED: shell, file read/write/edit, glob, git]
