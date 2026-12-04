"""WikiPulse back end: reads the Wikimedia recent-change stream, keeps rolling stats, and
sends each browser a snapshot on connect and an update every second over a WebSocket.

Run (from the backend/ folder):
    pip install -e ".[dev]"
    uvicorn app.main:app --reload
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Any, Literal, Protocol

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from .ai.llm import build_llm
from .ai.summary import PulseSummarizer, TooSoon
from .ai.vandalism import VandalismDetector
from .broadcaster import Client, Hub
from .config import Settings
from .dashboard import Dashboard
from .models import Deduper, SkipEvent, parse_event
from .sources import LiveSource, ReplaySource, SourceStatus
from .stats import RollingStats, StatsFilter

log = logging.getLogger("wikipulse")


class Source(Protocol):
    status: SourceStatus

    def messages(self) -> AsyncIterator[str]: ...


Clock = Callable[[], float]


class Counters:
    def __init__(self) -> None:
        self.received = 0
        self.forwarded = 0
        self.duplicates = 0
        self.skipped: Counter[str] = Counter()  # reason -> count
        self.repaired: Counter[str] = Counter()  # fix applied -> count

    def as_dict(self) -> dict[str, Any]:
        return {
            "received": self.received,
            "forwarded": self.forwarded,
            "duplicates": self.duplicates,
            "skipped": dict(self.skipped),
            "repaired": dict(self.repaired),
        }


async def ingest(
    source: Source,
    dashboard: Dashboard,
    counters: Counters,
    deduper: Deduper,
    clock: Clock,
    detector: VandalismDetector,
) -> None:
    """Read messages, clean them, drop repeats, and hand each edit to the dashboard.

    Bad payloads are logged and counted (the starter hid every error with a bare
    `except: pass`). If the source itself fails unexpectedly, wait and start again,
    so one bug can't silently stop the dashboard.
    """
    while True:
        try:
            async for payload in source.messages():
                counters.received += 1
                try:
                    edit = parse_event(payload, clock())
                except SkipEvent as skip:
                    counters.skipped[skip.reason] += 1
                    if skip.reason != "canary":
                        log.warning("Skipping event (%s): %.120s", skip.reason, payload)
                    continue
                if deduper.seen(edit.key):
                    counters.duplicates += 1
                    continue
                counters.repaired.update(edit.fixes)
                dashboard.add(edit)
                detector.check(edit)
                counters.forwarded += 1
            return  # a finite source (used in tests) has ended
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ingest loop crashed; restarting in 5s")
            await asyncio.sleep(5)


class LoopMonitor:
    """Measures how late the event loop wakes up. Anything that blocks it (a slow sync
    call) delays every browser's updates, so /health reports the worst recent delay."""

    def __init__(self, interval: float = 0.5, window: int = 120) -> None:
        self._interval = interval
        self._lags: deque[float] = deque(maxlen=window)  # about the last minute
        self.worst_ever_ms = 0.0

    async def run(self) -> None:
        while True:
            start = time.monotonic()
            await asyncio.sleep(self._interval)
            lag_ms = max(0.0, (time.monotonic() - start - self._interval) * 1000)
            self._lags.append(lag_ms)
            if lag_ms > self.worst_ever_ms:
                self.worst_ever_ms = lag_ms
            if lag_ms > 1000:
                log.warning("Event loop was blocked for %.0f ms", lag_ms)

    def status(self) -> dict[str, float]:
        return {
            "worst_last_minute_ms": round(max(self._lags, default=0.0), 1),
            "worst_ever_ms": round(self.worst_ever_ms, 1),
        }


async def run_ticker(dashboard: Dashboard, interval: float) -> None:
    """Send every browser its update, once per `interval` seconds."""
    while True:
        await asyncio.sleep(interval)
        try:
            dashboard.tick()
        except Exception:
            log.exception("Tick failed")  # keep ticking; one bad tick shouldn't stop updates


MAX_MESSAGE_CHARS = 1000  # a subscribe message is well under 200 characters


class Subscribe(BaseModel):
    """The only message a browser sends: which data it wants to see."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["subscribe"]
    wiki: str = Field(default="", max_length=64, pattern=r"^[a-z0-9_]*$")
    include_bots: StrictBool = False
    articles_only: StrictBool = True


def handle_message(
    text: str, client: Client, dashboard: Dashboard, max_per_s: int, now: float
) -> dict[str, Any]:
    """Reply to one browser message: a fresh snapshot, or an error. Never raises."""
    try:
        message = Subscribe.model_validate_json(text)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'message'}: {e['msg']}" for e in exc.errors()[:3]
        )
        return {"type": "error", "message": f"Invalid message: {problems}"[:300]}
    client.subscribe_times = [t for t in client.subscribe_times if now - t < 1.0]
    if len(client.subscribe_times) >= max_per_s:
        return {"type": "error", "message": "Too many subscribe messages; slow down."}
    client.subscribe_times.append(now)
    client.filter = StatsFilter(message.wiki, message.include_bots, message.articles_only)
    return dashboard.snapshot(client.filter)


def create_app(
    settings: Settings | None = None,
    source: Source | None = None,
    clock: Clock = time.time,
) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        http_client: httpx.AsyncClient | None = None
        src = source
        if src is None and settings.source == "replay":
            src = ReplaySource(
                settings.replay_file,
                speed=settings.replay_speed,
                loop=settings.replay_loop,
                clock=clock,
            )
        elif src is None:
            timeout = httpx.Timeout(10.0, read=settings.stream_read_timeout_s)
            http_client = httpx.AsyncClient(timeout=timeout, follow_redirects=True)
            src = LiveSource(
                http_client,
                settings.stream_url,
                settings.user_agent,
                min_backoff=settings.reconnect_min_s,
                max_backoff=settings.reconnect_max_s,
            )
        app.state.source = src
        app.state.started_at = time.time()
        dashboard: Dashboard = app.state.dashboard
        tasks = [
            asyncio.create_task(
                ingest(src, dashboard, app.state.counters, Deduper(), clock, app.state.detector)
            ),
            asyncio.create_task(run_ticker(dashboard, settings.tick_interval_s)),
            asyncio.create_task(app.state.detector.run()),
            asyncio.create_task(app.state.summarizer.run()),
            asyncio.create_task(app.state.loop_monitor.run()),
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await app.state.hub.close_all()
            if http_client is not None:
                await http_client.aclose()

    app = FastAPI(title="WikiPulse", lifespan=lifespan)
    app.state.settings = settings
    app.state.hub = Hub(queue_size=settings.client_queue_size, max_clients=settings.max_clients)
    app.state.counters = Counters()
    app.state.loop_monitor = LoopMonitor()

    def stream_status() -> dict[str, Any]:
        """Short status for every browser message: is data flowing, and from where."""
        src = getattr(app.state, "source", None)  # set once the app has started
        if src is None:
            return {
                "source": settings.source,
                "connected": False,
                "last_event_age_s": None,
                "llm": "rules",
            }
        status: SourceStatus = src.status
        last = status.last_message_at
        return {
            "source": status.extra.get("mode", settings.source),
            "connected": status.connected,
            "last_event_age_s": round(time.time() - last, 1) if last else None,
            "llm": app.state.llm.client.name if app.state.llm.enabled else "rules",
        }

    app.state.llm = build_llm(settings, is_watched=lambda: app.state.hub.client_count > 0)
    app.state.dashboard = Dashboard(RollingStats(), app.state.hub, stream_status)
    app.state.detector = VandalismDetector(app.state.llm, app.state.dashboard.add_flag)
    dash: Dashboard = app.state.dashboard
    app.state.summarizer = PulseSummarizer(
        dash.stats,
        app.state.llm,
        dash.recent_edits,
        dash.flag_count,
        dash.set_summary,
        interval_s=settings.summary_interval_s,
        first_after_s=settings.summary_first_after_s,
        min_refresh_s=settings.summary_min_refresh_s,
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        status: SourceStatus = app.state.source.status
        counters: Counters = app.state.counters
        last = status.last_message_at
        return {
            "status": "ok",
            "clients": app.state.hub.client_count,
            "stream": {
                "connected": status.connected,
                "connects": status.connects,
                "reconnects": status.reconnects,
                "last_message_age_s": round(time.time() - last, 1) if last else None,
                "last_error": status.last_error,
                **status.extra,
            },
            "events": counters.as_dict(),
            "llm": app.state.llm.status(),
            "vandalism": {
                **asdict(app.state.detector.counters),
                "queued": app.state.detector.queued,
            },
            "summary": app.state.summarizer.counts,
            "event_loop_lag": app.state.loop_monitor.status(),
        }

    @app.get("/api/snapshot")
    async def snapshot(
        wiki: str = "", include_bots: bool = False, articles_only: bool = True
    ) -> dict[str, Any]:
        """The same snapshot a browser gets over the WebSocket (handy for debugging)."""
        return app.state.dashboard.snapshot(StatsFilter(wiki, include_bots, articles_only))

    @app.post("/api/summary/refresh", response_model=None)
    async def refresh_summary() -> dict[str, Any] | JSONResponse:
        """Rebuild the Pulse summary now (at most every 20s; it may cost an AI call)."""
        try:
            return await app.state.summarizer.refresh()
        except TooSoon as exc:
            wait = max(1, round(exc.retry_after_s))
            return JSONResponse(
                {"type": "error", "message": f"Refreshed recently; try again in {wait}s."},
                status_code=429,
                headers={"Retry-After": str(wait)},
            )

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        hub: Hub = app.state.hub
        dashboard: Dashboard = app.state.dashboard
        client = await hub.connect(ws)
        if client is None:
            return  # server full; the connection was refused
        client.offer(dashboard.snapshot(client.filter))
        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                text = message.get("text")
                if text is None or len(text) > MAX_MESSAGE_CHARS:
                    client.offer({"type": "error", "message": "Send a short JSON text message."})
                    continue
                reply = handle_message(
                    text, client, dashboard, settings.max_subscribes_per_s, time.monotonic()
                )
                client.offer(reply)
        except WebSocketDisconnect:
            pass
        finally:
            await hub.disconnect(client)

    return app


app = create_app()
