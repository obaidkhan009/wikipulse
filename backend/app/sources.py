"""Event sources: the live Wikimedia Server-Sent Events (SSE) stream.

The starter used the blocking `requests` library inside an async function, which froze
the whole server while it waited for data. This module uses `httpx`'s async streaming
instead, and reconnects with exponential backoff when the stream drops.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

import httpx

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
        self.status = SourceStatus()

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
