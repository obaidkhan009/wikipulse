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
    """A minimal valid recent-change event (a human edit to an article) as JSON."""
    raw = {
        "meta": {"id": f"id-{n}"},
        "id": n,
        "type": "edit",
        "wiki": "enwiki",
        "namespace": 0,
        "title": title,
        "timestamp": 1794996000 + n,
        **extra,
    }
    return json.dumps(raw)


def make_client(payloads, **settings):
    settings.setdefault("tick_interval_s", 0.02)
    source = FakeSource(payloads)
    app = create_app(Settings(**settings), source=source, clock=lambda: NOW)
    source.app = app
    return TestClient(app)


def wait_for(client, predicate, timeout=5.0):
    deadline = time.time() + timeout
    while not predicate(client.get("/health").json()):
        assert time.time() < deadline, "timed out"
        time.sleep(0.02)
    return client.get("/health").json()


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


def test_edits_reach_the_browser_cleaned_and_bad_payloads_are_counted():
    payloads = [
        event(1, "Mars"),
        "{not json",
        "[1, 2]",
        event(1, "Mars"),  # duplicate
        '{"title": "No id or time"}',
        event(2, "London", timestamp=1794996002000),  # milliseconds
    ]
    with make_client(payloads) as client, client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        edits = []
        for _ in range(200):
            message = ws.receive_json()
            edits += message.get("edits", [])
            if len(edits) >= 2:
                break
        health = client.get("/health").json()
    by_title = {e["title"]: e for e in edits}
    assert set(by_title) == {"Mars", "London"}  # the duplicate and bad payloads never arrive
    assert by_title["London"]["timestamp"] == 1794996002  # normalized before sending
    assert health["clients"] == 1
    assert health["events"] == {
        "received": 6,
        "forwarded": 2,
        "duplicates": 1,
        "skipped": {"malformed": 1, "not_an_object": 1, "no_type": 1},
        "repaired": {"ms_timestamp": 1},
    }


def test_whole_sample_file_is_processed():
    lines = SAMPLE.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2000
    with make_client(lines) as client, client.websocket_connect("/ws"):
        health = wait_for(client, lambda h: h["events"]["received"] == 2000)
        snapshot = client.get(
            "/api/snapshot", params={"include_bots": True, "articles_only": False}
        ).json()
    # 2,000 lines - 1 malformed (line 875) - 30 duplicates = 1,969 events.
    events = health["events"]
    assert (events["received"], events["forwarded"], events["duplicates"]) == (2000, 1969, 30)
    assert events["skipped"] == {"malformed": 1}
    assert events["repaired"] == {
        "ms_timestamp": 14,
        "timestamp_from_dt": 3,
        "wiki_from_server_name": 1,
        "key_from_rc_id": 1,
    }
    assert sum(p["count"] for p in snapshot["stats"]["series"]) == 1732
    # Attacks are always decided by the rules. There are 5 attack lines, but lines
    # 1064 and 1173 are the same event sent twice, so 4 unique edits are flagged, once each.
    assert health["vandalism"]["rules_flagged"] == health["vandalism"]["attacks"] == 4
    assert {f["reason"] for f in snapshot["flags"]} == {
        "Edit summary tries to give instructions to an AI",
        "Edit summary contains HTML or script code",
    }
    assert snapshot["stats"]["top_pages"][0]["title"] == "Artificial intelligence"


def test_client_count_drops_after_disconnect():
    with make_client([]) as client:
        with client.websocket_connect("/ws"):
            assert client.get("/health").json()["clients"] == 1
        wait_for(client, lambda h: h["clients"] == 0)


async def test_loop_monitor_notices_a_blocked_event_loop():
    from app.main import LoopMonitor

    monitor = LoopMonitor(interval=0.01)
    task = asyncio.create_task(monitor.run())
    await asyncio.sleep(0.03)
    time.sleep(0.2)  # noqa: ASYNC251 (blocks the loop on purpose, like a slow sync call)
    await asyncio.sleep(0.03)
    task.cancel()
    assert monitor.status()["worst_ever_ms"] >= 150
