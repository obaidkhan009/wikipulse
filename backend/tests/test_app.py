"""End-to-end through the FastAPI app with a fake source (no network)."""

import asyncio
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.sources import SourceStatus

SAMPLE = Path(__file__).parent / "data" / "sample_events.jsonl"


class FakeSource:
    """Yields the given payloads once a browser is connected, then stays open."""

    def __init__(self, payloads):
        self.payloads = payloads
        self.status = SourceStatus(connected=True)
        self.app = None

    async def messages(self):
        while self.app.state.hub.client_count == 0:  # noqa: ASYNC110 (simple test polling)
            await asyncio.sleep(0.01)
        for payload in self.payloads:
            self.status.messages += 1
            self.status.last_message_at = time.time()
            yield payload
        await asyncio.Event().wait()  # like the real stream: never ends by itself


def make_client(payloads, **settings):
    source = FakeSource(payloads)
    app = create_app(Settings(**settings), source=source)
    source.app = app
    return TestClient(app)


def test_health_before_any_events():
    with make_client([]) as client:
        body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["clients"] == 0
    assert body["events"] == {"received": 0, "forwarded": 0, "malformed": 0}


def test_websocket_receives_events_and_bad_payloads_are_counted():
    payloads = ['{"title": "Mars", "wiki": "enwiki"}', "{not json", "[1, 2]", '{"title": "London"}']
    with make_client(payloads) as client, client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["title"] == "Mars"
        assert ws.receive_json()["title"] == "London"
        health = client.get("/health").json()
        assert health["clients"] == 1
        assert health["events"] == {"received": 4, "forwarded": 2, "malformed": 2}


def test_whole_sample_file_streams_without_crashing():
    lines = SAMPLE.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2000
    # The fake source sends all 2,000 lines at once, so the per-client queue must be big
    # enough to hold them (the default drops the oldest; see test_broadcaster.py).
    with (
        make_client(lines, client_queue_size=5000) as client,
        client.websocket_connect("/ws") as ws,
    ):
        received = [ws.receive_json() for _ in range(1999)]
        health = client.get("/health").json()
    # One line in the sample is malformed JSON (line 875); the other 1,999 get through.
    assert health["events"] == {"received": 2000, "forwarded": 1999, "malformed": 1}
    assert received[0]["title"] == "Mars"


def test_client_count_drops_after_disconnect():
    with make_client([]) as client:
        with client.websocket_connect("/ws"):
            assert client.get("/health").json()["clients"] == 1
        deadline = time.time() + 2
        while client.get("/health").json()["clients"] and time.time() < deadline:
            time.sleep(0.01)
        assert client.get("/health").json()["clients"] == 0
