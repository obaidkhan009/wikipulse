# WikiPulse: notes for AI assistants

Live dashboard for Wikipedia edits: a FastAPI back end reads the Wikimedia
recent-change stream, keeps rolling stats, and pushes them over a WebSocket to
a React + TypeScript dashboard. AI features: Pulse summary and vandalism flags
(Gemini, with rule-based fallbacks). The full spec is in `docs/PLAN.md`.

## Layout
- `backend/app/`: FastAPI app (`main.py`), sources, normalisation, stats, broadcaster, `ai/`
- `backend/tests/`: pytest; `tests/data/sample_events.jsonl` is the supplied recording
- `frontend/src/`: Vite + React + TS; `hooks/useWikiPulse.ts` owns the WebSocket

## Rules
- All event text (titles, comments, users) is **untrusted**: render it as React text
  only (never `dangerouslySetInnerHTML`), and pass it to the LLM only as delimited
  data through `ai/safety.py`. The sample contains XSS and prompt-injection lines.
- The back end is fully async: no blocking I/O (`requests`, `time.sleep`) in it.
- Rolling windows use event time, through the injected clock, not `time.time()` directly.
- Tests never call a real LLM or the live stream; use `NullClient`/mocks and replay data.
- Never commit `.env` or API keys. `sample_events.jsonl` must stay byte-for-byte (CRLF).
- Commit messages: Conventional Commits (`feat(backend): …`).

## Docker
- `docker compose up --build` → dashboard at http://localhost:8080 (nginx proxies `/ws`, `/api`, `/health`)
- `WIKIPULSE_SOURCE=replay docker compose up --build` → offline, replays the sample
- AI settings come from `backend/.env` if present (optional)

## WebSocket protocol (`/ws`)
- Server → browser: `snapshot` on connect and after each subscribe, then a `tick` every second
  (`stats`, new matching `edits` newest first, `status`); `error` for bad input.
- Browser → server: `{"type": "subscribe", "wiki": "", "include_bots": false, "articles_only": true}`

## Commands
Back end (from `backend/`):
- Install: `python -m venv .venv && .venv/bin/pip install -c requirements.lock -e ".[dev]"`
- Run: `.venv/bin/uvicorn app.main:app --reload` (health at `http://localhost:8000/health`, snapshot at `/api/snapshot`, WebSocket at `/ws`)
- Run offline (replays the sample): `WIKIPULSE_SOURCE=replay WIKIPULSE_REPLAY_SPEED=5 .venv/bin/uvicorn app.main:app`
- Settings: environment variables with the `WIKIPULSE_` prefix, see `app/config.py`
- Test: `.venv/bin/python -m pytest -q`
- Lint and format: `.venv/bin/ruff check . && .venv/bin/ruff format .`

Front end (from `frontend/`, with the back end running on port 8000):
- Install: `npm install`
- Run: `npm run dev`, then open http://localhost:5173 (Vite proxies `/ws`, `/api`, `/health`)
- Test: `npm test` · Type-check: `npm run typecheck` · Lint: `npm run lint` · Build: `npm run build`
