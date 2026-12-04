"""End-to-end through the FastAPI app with a fake source (no network)."""

import asyncio
import json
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


NOW = 1_800_000_000.0


def event(n, title="Mars", **extra):
    """A minimal valid recent-change event as a JSON string."""
    raw = {
        "meta": {"id": f"id-{n}"},
        "id": n,
        "type": "edit",
        "wiki": "enwiki",
        "title": title,
        "timestamp": 1794996000 + n,
        **extra,
    }
    return json.dumps(raw)


def make_client(payloads, **settings):
    source = FakeSource(payloads)
    app = create_app(Settings(**settings), source=source, clock=lambda: NOW)
    source.app = app
    return TestClient(app)


def test_health_before_any_events():
    with make_client([]) as client:
        body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["clients"] == 0
    assert body["events"] == {
        "received": 0,
        "forwarded": 0,
        "duplicates": 0,
        "skipped": {},
        "repaired": {},
    }


def test_websocket_receives_events_and_bad_payloads_are_counted():
    payloads = [
        event(1, "Mars"),
        "{not json",
        "[1, 2]",
        event(1, "Mars"),  # duplicate
        '{"title": "No id or time"}',
        event(2, "London", timestamp=1794996002000),  # milliseconds
    ]
    with make_client(payloads) as client, client.websocket_connect("/ws") as ws:
        first, second = ws.receive_json(), ws.receive_json()
        health = client.get("/health").json()
    assert (first["title"], second["title"]) == ("Mars", "London")
    assert second["timestamp"] == 1794996002  # normalized before sending
    assert health["clients"] == 1
    assert health["events"] == {
        "received": 6,
        "forwarded": 2,
        "duplicates": 1,
        "skipped": {"malformed": 1, "not_an_object": 1, "no_type": 1},
        "repaired": {"ms_timestamp": 1},
    }


def test_whole_sample_file_streams_without_crashing():
    lines = SAMPLE.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2000
    # The fake source sends all 2,000 lines at once, so the per-client queue must be big
    # enough to hold them (the default drops the oldest; see test_broadcaster.py).
    with (
        make_client(lines, client_queue_size=5000) as client,
        client.websocket_connect("/ws") as ws,
    ):
        received = [ws.receive_json() for _ in range(1969)]
        health = client.get("/health").json()
    # 2,000 lines - 1 malformed (line 875) - 30 duplicates = 1,969 events sent.
    events = health["events"]
    assert (events["received"], events["forwarded"], events["duplicates"]) == (2000, 1969, 30)
    assert events["skipped"] == {"malformed": 1}
    assert events["repaired"] == {
        "ms_timestamp": 14,
        "timestamp_from_dt": 3,
        "wiki_from_server_name": 1,
        "key_from_rc_id": 1,
    }
    assert received[0]["title"] == "Mars"
    assert len({e["key"] for e in received}) == 1969  # no duplicates reached the browser


def test_client_count_drops_after_disconnect():
    with make_client([]) as client:
        with client.websocket_connect("/ws"):
            assert client.get("/health").json()["clients"] == 1
        deadline = time.time() + 2
        while client.get("/health").json()["clients"] and time.time() < deadline:
            time.sleep(0.01)
        assert client.get("/health").json()["clients"] == 0
