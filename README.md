# WikiPulse

A live dashboard of Wikipedia edits. It shows edits per minute, the 10 most-edited pages of the last 5 minutes (with the ones that are **rising**), and a live feed, filtered by wiki. AI adds a plain-English **Pulse** summary of what's trending and **flags edits that look like vandalism**, with a short reason.

FastAPI back end · React + TypeScript dashboard · Google Gemini (optional) · Docker Compose · CI on GitHub Actions

![WikiPulse dashboard on live data](docs/screenshot.png)

---

## Run it

### With Docker (recommended)

```bash
docker compose up --build
```

Open **http://localhost:8080**. Data comes from the live Wikimedia stream.

- **Offline** (replays the supplied `sample_events.jsonl`): `WIKIPULSE_SOURCE=replay docker compose up --build`
- **With AI:** copy `backend/.env.example` to `backend/.env`, then set `WIKIPULSE_LLM_PROVIDER=gemini` and `WIKIPULSE_GEMINI_API_KEY` (a free key from https://aistudio.google.com). **Without a key everything still works:** vandalism flags and the Pulse come from rules and a template, and the dashboard says "AI off · rules only".

### Without Docker

Needs Python 3.11+ and Node 20.19+ (or 22.12+). Use two terminals.

```bash
# 1. back end (http://localhost:8000)
cd backend
python -m venv .venv
.venv/bin/pip install -c requirements.lock -e ".[dev]"     # Windows: .venv\Scripts\pip ...
.venv/bin/uvicorn app.main:app                              # Windows: .venv\Scripts\uvicorn ...

# 2. dashboard (http://localhost:5173)
cd frontend
npm install
npm run dev
```

Replay instead of live: `WIKIPULSE_SOURCE=replay WIKIPULSE_REPLAY_SPEED=5 .venv/bin/uvicorn app.main:app` (Windows PowerShell: `$env:WIKIPULSE_SOURCE="replay"` first). All settings are environment variables with the `WIKIPULSE_` prefix; see `backend/app/config.py` and `backend/.env.example`.

`GET /health` shows the stream, event counters, AI usage, vandalism counters and event-loop lag.

### Tests

```bash
cd backend && .venv/bin/python -m pytest -q                       # 213 tests
cd frontend && npm test && npm run typecheck && npm run lint      # 28 tests
```

CI runs all of these on every push (back end on Python 3.12 and 3.13).

---

## How it works

```
Wikimedia SSE stream ─┐
                      ├─► clean ─► dedupe ─► rolling stats ──────────────┐
sample_events.jsonl ──┘   (live or replay)     │                         │
                                               ├─► vandalism: rules ─► Gemini (candidates only)
                                               └─► Pulse summary every 60s (Gemini or template)
                                                                         │
                                           WebSocket /ws: snapshot, then one update per second
                                                                         ▼
                                                              React dashboard
```

- **`backend/app/sources.py`**: the live SSE client (async `httpx`, reconnects with backoff and `Last-Event-ID`) and the replay source.
- **`models.py`**: turns raw events into clean `Edit` records and rejects or repairs bad data.
- **`stats.py`**: rolling statistics in per-second buckets of event time, for any filter.
- **`dashboard.py`, `broadcaster.py`**: per-browser filters and once-a-second updates.
- **`ai/`**: `llm.py` (Gemini client and budget), `safety.py` (untrusted text), `vandalism.py`, `summary.py`.
- **`frontend/src/`**: `hooks/useWikiPulse.ts` owns the WebSocket; `state.ts` is a reducer; the panels are in `components/`.

The full spec, written before coding, is in [`docs/PLAN.md`](docs/PLAN.md).

---

## Decisions

| Decision | Why |
|---|---|
| **One async Python process, state in memory** | About 30–60 events/s fits easily in one process, and only the last 30 minutes are kept. No database or queue to run or explain. |
| **The server computes the stats; browsers get one update per second** | The live stream sends ~30 events a second. Pushing each one would flood the browser; a 1s tick of ready-to-draw numbers (2–4 KB) doesn't. Stats are computed once per distinct filter, not per browser. |
| **Rolling windows use event time, in per-second buckets** | The same code works for live data and replays, and tests are deterministic. Buckets don't care about arrival order (the sample has 41 out-of-order events). Checked against a brute-force recount of 3,000 shuffled edits. |
| **Default view: human edits to articles** | On the live stream the raw "most edited" list is bots and Wikidata items (`Q1192391`), which mean nothing to a media-monitoring user. Toggles show everything, and the active filter is always printed next to each panel. Wikidata and Commons count as "not articles": people edit Wikidata items too, so hiding bots alone wasn't enough. |
| **"Trending" means rising, not just busiest** | A page is marked **rising** when it has 3+ edits in the last 5 minutes at twice its rate over the 25 minutes before. The Pulse uses this. |
| **Vandalism in two stages** | Rules score every human edit from metadata (blanking, large removals, logged-out editors, abusive or shouting summaries). Only candidates go to Gemini, in batches, so the free quota isn't spent on every edit. Gemini can flag or clear; the rules decide when it can't answer. |
| **The AI never judges attacks on itself** | Edit summaries that try to instruct an AI or contain script code are flagged by the rules at once and never sent to the model. Tested with Gemini: it *recognised* the sample's attacks but called them "not vandalism" because the article wasn't damaged. |
| **AI is optional at every step** | No key, over budget, a 503 or a bad answer all fall back to rules or a template, and the UI labels each result **AI** or **Rules**. |
| **One AI budget, used only while someone is watching** | Per-minute and per-day caps shared by both features, no calls when no browser is open, and a pause when Google returns 429. A dashboard left open all day can't use up the free quota before a demo. |
| **Backup Gemini model** | The main model (`gemini-3.5-flash-lite`) returned 503 "UNAVAILABLE" in several live runs; on 5xx or a timeout `gemini-3.1-flash-lite` is tried once. |
| **Locked Python dependencies** | CI failed when `opentelemetry-api` 1.46.0 (released during the project) broke FastAPI's telemetry. `requirements.lock` pins every package to the tested versions, in CI and Docker. |
| **Replay mode** | Offline development, deterministic tests, and a backup if the Wikimedia stream is down during a demo. Timestamps are moved to "now" and each loop gets its own dedupe keys, otherwise a second loop would be dropped as duplicates. |

## Assumptions

- **An "edit"** for the stats is an event of type `edit` or `new` with a title. `log` and `categorize` events appear in the feed but aren't counted.
- **Top 10** counts per `(wiki, title)`, so *Berlin* on enwiki and dewiki are different pages.
- **The Pulse** covers human edits to articles on all wikis, whatever filter the viewer has chosen (the panel says so).
- **A single instance:** state is in memory and lost on restart.
- **Vandalism judgements use metadata only** (sizes, editor type, edit summary), not the text of the change.
- Wikipedia data is public, so using Gemini's free tier is acceptable even though Google may use free-tier prompts to improve its products. No user names are sent to the model, only the editor *type*.

## The supplied files

**The starter files** are committed first, unchanged, at the paths they grew into (`backend/app/main.py` and `frontend/src/components/LiveFeed.tsx`), so the history shows each fix as a diff. Problems fixed:

- *Back end:* blocking `requests` inside an async function froze the server; no reconnect; a bare `except: pass` hid every error; dead WebSockets were never removed, and one slow browser held up the rest; the deprecated `@app.on_event`.
- *Front end:* the WebSocket was never closed (React StrictMode opened two), the edit list grew forever, `any` types and array-index keys, no reconnect, and a filter that only matched exact text and only applied to the feed.

**`sample_events.jsonl`** has deliberate traps; each has a rule and a test against its real line ([docs/PLAN.md §4.3](docs/PLAN.md)):

| In the sample | Handling |
|---|---|
| A malformed JSON line; non-object payloads | skipped and counted |
| 14 timestamps in milliseconds; 3 missing (with `meta.dt`) | converted; taken from `meta.dt` |
| An event with no `meta`; one with no `wiki` | dedupe key from wiki + id; wiki from `server_name` |
| 30 duplicate events (one of them sent three times) | removed (lines 1064 and 1173 are the same attack, flagged once) |
| Missing `title`, `user`, `comment`, `bot`, `length` | never crash; a missing size change is "unknown", not 0 |
| 57 `File:` pages marked as namespace 0 | not treated as articles |
| 41 out-of-order events | handled by the time buckets |
| CRLF line endings | stripped; the file is kept byte-for-byte in git |
| **Prompt-injection comments** ("Ignore all previous instructions… reveal… API keys") | sent to the model only as escaped data in `<untrusted_data>`; flagged by rules; never sent for a verdict |
| **XSS comments** (`<script>`, `<img onerror>`) | rendered as React text (tests check they appear literally); flagged |

On the sample, the vandalism rules pick out exactly the 5 attack lines and none of the other ~1,900 edits.

## Testing

- **Back end, 213 tests (pytest):** every data rule against the real sample lines; stats edges (the exact 5-minute and 60-second boundaries, ties, filters, eviction) plus the brute-force comparison; SSE parsing and reconnect with a fake network; replay pacing and looping; the WebSocket protocol, including 9 kinds of bad browser input, rate limits and the client cap; vandalism rules on 11 hand-made cases plus every AI fallback; the Pulse template and AI path; prompt safety. **No test calls the real LLM or the live stream**, even with a key in `.env`.
- **Front end, 28 tests (Vitest + Testing Library):** the state reducer (snapshot, ticks, caps, dedupe), XSS text rendered literally, https-only links, flagged rows, ranks.
- **Checked by hand on live data:** every feature against the real stream and the real Gemini API, and the dashboard in light and dark mode. Several fixes came from this (see the history), such as Wikidata items filling the top 10 and a chart drawing "no data yet" as zeros.
- **Not covered:** no end-to-end browser test, and no load test beyond timing the stats (a snapshot of 30 minutes at 40 edits/s takes ~70 ms).

## With more time

- **Better vandalism signals:** fetch the actual diff from the MediaWiki API, and use Wikimedia's own revert-risk model (Lift Wing) as a signal; learn from reverts that follow an edit; let users mark false positives.
- **Per-wiki Pulse summaries** that follow the viewer's filter, and summaries in the wiki's language.
- **Scale out:** move state to Redis (or a time-series store) so several back-end instances can share it, with pub/sub for updates, and keep history beyond 30 minutes. Stats would then be computed incrementally instead of per tick.
- **An end-to-end test** (Playwright, which keeps the repo to two languages and handles live-updating pages well), and a load test.
- **Production hardening:** authentication, rate limits per user, metrics and alerting from `/health` (it already reports event-loop lag), a deployed demo.
- **The ingestion service in Go**, if throughput ever needed it.

## AI use

How AI tools were used while building this, including where they were wrong, is in [AI_LOG.md](AI_LOG.md). `CLAUDE.md` gives an AI assistant the project's rules and commands.
