"""WikiPulse back end: reads the Wikimedia recent-change stream and forwards edits to browsers.

Run (from the backend/ folder):
    pip install -e ".[dev]"
    uvicorn app.main:app --reload
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from .broadcaster import Hub
from .config import Settings
from .sources import LiveSource, SourceStatus

log = logging.getLogger("wikipulse")


class Source(Protocol):
    status: SourceStatus

    def messages(self) -> AsyncIterator[str]: ...


class Counters:
    def __init__(self) -> None:
        self.received = 0
        self.forwarded = 0
        self.malformed = 0


async def ingest(source: Source, hub: Hub, counters: Counters) -> None:
    """Read messages from the source and forward each valid JSON event to every browser.

    Bad payloads are logged and counted (the starter hid every error with a bare
    `except: pass`). If the source itself fails unexpectedly, wait and start again,
    so one bug can't silently stop the dashboard.
    """
    while True:
        try:
            async for payload in source.messages():
                counters.received += 1
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError as exc:
                    counters.malformed += 1
                    log.warning("Skipping malformed event (%s): %.120s", exc, payload)
                    continue
                if not isinstance(event, dict):
                    counters.malformed += 1
                    continue
                hub.broadcast(event)
                counters.forwarded += 1
            return  # a finite source (used in tests) has ended
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ingest loop crashed; restarting in 5s")
            await asyncio.sleep(5)


def create_app(settings: Settings | None = None, source: Source | None = None) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        http_client: httpx.AsyncClient | None = None
        src = source
        if src is None:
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
        task = asyncio.create_task(ingest(src, app.state.hub, app.state.counters))
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await app.state.hub.close_all()
            if http_client is not None:
                await http_client.aclose()

    app = FastAPI(title="WikiPulse", lifespan=lifespan)
    app.state.settings = settings
    app.state.hub = Hub(queue_size=settings.client_queue_size)
    app.state.counters = Counters()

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
            },
            "events": {
                "received": counters.received,
                "forwarded": counters.forwarded,
                "malformed": counters.malformed,
            },
        }

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        hub: Hub = app.state.hub
        client = await hub.connect(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            await hub.disconnect(client)

    return app


app = create_app()
