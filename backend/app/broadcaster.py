"""Fan-out of messages to connected browsers.

Each browser gets its own bounded queue and sender task, so one slow or dead
connection can't hold up the others (the starter awaited every send in turn, and
never removed a socket whose send failed).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from fastapi import WebSocket

log = logging.getLogger(__name__)


class Client:
    def __init__(self, ws: WebSocket, queue_size: int) -> None:
        self.ws = ws
        self.queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=queue_size)
        self.dropped = 0
        self.task: asyncio.Task[None] | None = None

    def offer(self, message: Any) -> None:
        """Queue a message without waiting; if full, drop the oldest one."""
        if self.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(message)


class Hub:
    def __init__(self, queue_size: int = 1000) -> None:
        self._queue_size = queue_size
        self._clients: set[Client] = set()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def connect(self, ws: WebSocket) -> Client:
        await ws.accept()
        client = Client(ws, self._queue_size)
        client.task = asyncio.create_task(self._send_loop(client))
        self._clients.add(client)
        log.info("Client connected (%d total)", len(self._clients))
        return client

    async def disconnect(self, client: Client) -> None:
        if client not in self._clients:
            return
        self._clients.discard(client)
        if client.task and client.task is not asyncio.current_task():
            client.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await client.task
        log.info("Client disconnected (%d total)", len(self._clients))

    def broadcast(self, message: Any) -> None:
        for client in list(self._clients):
            client.offer(message)

    async def close_all(self) -> None:
        for client in list(self._clients):
            await self.disconnect(client)

    async def _send_loop(self, client: Client) -> None:
        try:
            while True:
                message = await client.queue.get()
                await client.ws.send_json(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # any send failure means the socket is gone
            log.info("Dropping client after send error: %s", type(exc).__name__)
            self._clients.discard(client)
