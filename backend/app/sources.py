"""Event sources: the live Wikimedia Server-Sent Events (SSE) stream, and a replay of a
recorded JSONL file. Both yield raw payload strings, so the rest of the app can't tell
them apart.

The starter used the blocking `requests` library inside an async function, which froze
the whole server while it waited for data. This module uses `httpx`'s async streaming
instead, and reconnects with exponential backoff when the stream drops.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from .models import MS_THRESHOLD

log = logging.getLogger(__name__)


@dataclass
class SSEMessage:
    data: str
    id: str | None = None
    event: str | None = None


class SSEParser:
    """Incremental parser for the text/event-stream format (one line at a time).

    Follows the WHATWG rules that matter here: `data:` lines are joined with newlines,
    a blank line ends a message, lines starting with `:` are comments (keep-alives),
    and one space after the colon is removed.
    """

    def __init__(self) -> None:
        self._data: list[str] = []
        self._id: str | None = None
        self._event: str | None = None

    def feed(self, line: str) -> SSEMessage | None:
        line = line.rstrip("\r\n")
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None
        name, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if name == "data":
            self._data.append(value)
        elif name == "id":
            self._id = value
        elif name == "event":
            self._event = value
        # "retry" and unknown fields are ignored.
        return None

    def _dispatch(self) -> SSEMessage | None:
        if not self._data:
            self._event = None
            return None
        message = SSEMessage(data="\n".join(self._data), id=self._id, event=self._event)
        self._data = []
        self._event = None
        # The id is kept: per the spec it stays as the "last event id" until replaced.
        return message


@dataclass
class SourceStatus:
    connected: bool = False
    connects: int = 0
    reconnects: int = 0
    messages: int = 0
    last_message_at: float | None = None
    last_error: str | None = None
    extra: dict[str, object] = field(default_factory=dict)


Sleep = Callable[[float], Awaitable[None]]


class LiveSource:
    """Yields the `data` payload of every message on the Wikimedia stream, forever.

    On any connection problem it waits (1s, 2s, 4s, ... up to `max_backoff`) and
    reconnects, sending `Last-Event-ID` so the stream resumes where it stopped.
    Cancelling the consuming task stops it cleanly.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        user_agent: str,
        *,
        min_backoff: float = 1.0,
        max_backoff: float = 30.0,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._client = client
        self._url = url
        self._user_agent = user_agent
        self._min_backoff = min_backoff
        self._max_backoff = max_backoff
        self._sleep = sleep
        self.last_event_id: str | None = None
        self.status = SourceStatus(extra={"mode": "live"})

    def _headers(self) -> dict[str, str]:
        headers = {"User-Agent": self._user_agent, "Accept": "text/event-stream"}
        if self.last_event_id:
            headers["Last-Event-ID"] = self.last_event_id
        return headers

    async def messages(self) -> AsyncIterator[str]:
        backoff = self._min_backoff
        while True:
            try:
                async with self._client.stream("GET", self._url, headers=self._headers()) as resp:
                    resp.raise_for_status()
                    self.status.connected = True
                    self.status.connects += 1
                    self.status.last_error = None
                    log.info("Connected to stream %s", self._url)
                    parser = SSEParser()
                    async for line in resp.aiter_lines():
                        message = parser.feed(line)
                        if message is None:
                            continue
                        if message.id:
                            self.last_event_id = message.id
                        self.status.messages += 1
                        self.status.last_message_at = time.time()
                        backoff = self._min_backoff  # healthy again
                        yield message.data
                # The server closed the connection normally; Wikimedia does this from
                # time to time, so it's routine.
                log.info("Stream closed by server; reconnecting")
            except httpx.HTTPStatusError as exc:
                self.status.last_error = f"HTTP {exc.response.status_code}"
                log.warning("Stream returned %s", exc.response.status_code)
            except httpx.HTTPError as exc:
                self.status.last_error = f"{type(exc).__name__}: {exc}"
                log.warning("Stream connection error: %s", self.status.last_error)
            finally:
                self.status.connected = False

            self.status.reconnects += 1
            log.info("Reconnecting in %.1fs", backoff)
            await self._sleep(backoff)
            backoff = min(backoff * 2, self._max_backoff)


class ReplaySource:
    """Plays a recorded JSONL file as if it were the live stream.

    - Events are spaced out by their original timestamps, `speed` times faster
      (speed 0 means "as fast as possible", for tests).
    - Each event's timestamps are moved to "now", otherwise the rolling windows (which
      use event time) would treat the whole recording as old news.
    - On every loop after the first, dedupe keys get a loop number, otherwise the
      second loop would be thrown away as duplicates. Repeats *within* a loop (the
      sample has 30 on purpose) keep their key, so they are still caught.
    - Lines that aren't valid JSON objects are passed through unchanged, so the normal
      cleaning code deals with them exactly as it would on the live stream.
    """

    LOOP_ID_OFFSET = 10**12  # added to rc ids per loop, for events with no meta.id

    def __init__(
        self,
        path: Path,
        *,
        speed: float = 1.0,
        loop: bool = True,
        clock: Callable[[], float] = time.time,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._path = path
        self._speed = speed
        self._loop = loop
        self._clock = clock
        self._sleep = sleep
        self.status = SourceStatus(extra={"mode": "replay", "file": path.name, "loops": 0})

    async def messages(self) -> AsyncIterator[str]:
        text = await asyncio.to_thread(self._path.read_text, encoding="utf-8")
        lines = text.splitlines()
        times = [t for t in (_event_seconds(_decode(line)) for line in lines) if t is not None]
        base = min(times) if times else 0.0
        scale = 1 / self._speed if self._speed > 0 else 1.0
        loop_no = 0
        while True:
            start = self._clock()
            self.status.connected = True
            self.status.connects += 1
            log.info("Replaying %s (loop %d, speed %sx)", self._path.name, loop_no + 1, self._speed)
            for line in lines:
                raw = _decode(line)
                if raw is None:
                    yield line  # let the normal cleaning code reject it
                    self._count()
                    continue
                seconds = _event_seconds(raw)
                if seconds is not None:
                    target = start + (seconds - base) * scale
                    if self._speed > 0:
                        delay = target - self._clock()
                        if delay > 0:
                            await self._sleep(delay)
                    _move_time(raw, target)
                if loop_no:
                    _tag_loop(raw, loop_no, self.LOOP_ID_OFFSET)
                yield json.dumps(raw, ensure_ascii=False)
                self._count()
            loop_no += 1
            self.status.extra["loops"] = loop_no
            if not self._loop:
                self.status.connected = False
                return

    def _count(self) -> None:
        self.status.messages += 1
        self.status.last_message_at = self._clock()


def _decode(line: str) -> dict[str, Any] | None:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        return None
    return raw if isinstance(raw, dict) else None


def _event_seconds(raw: dict[str, Any] | None) -> float | None:
    """The event's time in seconds, from `timestamp` (seconds or ms) or `meta.dt`."""
    if raw is None:
        return None
    ts = raw.get("timestamp")
    if isinstance(ts, int | float) and not isinstance(ts, bool) and ts > 0:
        return ts / 1000 if ts > MS_THRESHOLD else float(ts)
    meta = raw.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("dt"), str):
        try:
            return datetime.fromisoformat(meta["dt"].replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _move_time(raw: dict[str, Any], target: float) -> None:
    """Set the event's times to `target`, keeping each field's original format."""
    ts = raw.get("timestamp")
    if isinstance(ts, int | float) and not isinstance(ts, bool) and ts > 0:
        raw["timestamp"] = int(target * 1000) if ts > MS_THRESHOLD else int(target)
    meta = raw.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("dt"), str):
        meta["dt"] = datetime.fromtimestamp(int(target), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tag_loop(raw: dict[str, Any], loop_no: int, id_offset: int) -> None:
    meta = raw.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("id"), str) and meta["id"]:
        meta["id"] = f"{meta['id']}#loop{loop_no}"
    elif isinstance(raw.get("id"), int):
        raw["id"] += loop_no * id_offset
