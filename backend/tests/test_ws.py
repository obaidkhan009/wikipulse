"""The WebSocket protocol: snapshot, ticks, filters, and bad input from browsers."""

import pytest
from starlette.websockets import WebSocketDisconnect
from test_app import event, make_client

MIXED = [
    event(1, "Mars"),
    event(2, "Berlin", wiki="dewiki"),
    event(3, "Botted", bot=True),
    event(4, "Talk:Mars", namespace=1),
]


def next_of(ws, kind, limit=300):
    """Read messages until one of the given type arrives (ticks keep flowing meanwhile)."""
    for _ in range(limit):
        message = ws.receive_json()
        if message["type"] == kind:
            return message
    raise AssertionError(f"no {kind} message")


def next_reply(ws, limit=300):
    """The next message that isn't a periodic tick (a snapshot or an error)."""
    for _ in range(limit):
        message = ws.receive_json()
        if message["type"] != "tick":
            return message
    raise AssertionError("no reply")


def edits_until(ws, n, limit=300):
    edits = []
    for _ in range(limit):
        message = ws.receive_json()
        edits += message.get("edits", [])
        if len(edits) >= n:
            return edits
    raise AssertionError(f"only got {len(edits)} edits")


def test_snapshot_first_then_ticks_with_stats_and_status():
    with make_client([event(1)]) as client, client.websocket_connect("/ws") as ws:
        snapshot = ws.receive_json()
        tick = next_of(ws, "tick")
    assert snapshot["type"] == "snapshot"
    assert snapshot["stats"]["filter"] == {
        "wiki": "",
        "include_bots": False,
        "articles_only": True,
    }
    assert {"epm", "epm_human", "series", "top_pages", "wikis"} <= set(tick["stats"])
    assert tick["status"]["connected"] is True


def test_default_view_hides_bots_and_non_articles():
    with make_client(MIXED) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        edits = edits_until(ws, 2)
        later = next_of(ws, "tick")
    assert {e["title"] for e in edits + later["edits"]} == {"Mars", "Berlin"}


def test_subscribe_changes_the_feed_and_stats_for_that_browser_only():
    with (
        make_client(MIXED) as client,
        client.websocket_connect("/ws") as de,
        client.websocket_connect("/ws") as everything,
    ):
        assert de.receive_json()["type"] == everything.receive_json()["type"] == "snapshot"
        de.send_json({"type": "subscribe", "wiki": "dewiki"})
        everything.send_json({"type": "subscribe", "include_bots": True, "articles_only": False})
        de_snap = next_of(de, "snapshot")
        all_snap = next_of(everything, "snapshot")
        # Wait until all four events are in, then compare the views.
        while sum(w["count"] for w in next_of(everything, "tick")["stats"]["wikis"]) < 4:
            pass
        de_tick = next_of(de, "tick")
        all_tick = next_of(everything, "tick")

    assert de_snap["stats"]["filter"]["wiki"] == "dewiki"
    assert all_snap["stats"]["filter"]["include_bots"] is True
    assert [p["title"] for p in de_tick["stats"]["top_pages"]] == ["Berlin"]
    assert {p["title"] for p in all_tick["stats"]["top_pages"]} == {
        "Mars",
        "Berlin",
        "Botted",
        "Talk:Mars",
    }


def test_snapshot_after_subscribe_includes_recent_matching_edits():
    with make_client(MIXED) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        edits_until(ws, 2)  # events have arrived
        ws.send_json({"type": "subscribe", "include_bots": True, "articles_only": False})
        snapshot = next_of(ws, "snapshot")
    # Newest first, and the browser doesn't start with an empty feed.
    assert [e["title"] for e in snapshot["edits"]] == ["Talk:Mars", "Botted", "Berlin", "Mars"]


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        '{"type": "subscribe", "wiki": "../etc/passwd"}',
        '{"type": "subscribe", "wiki": "' + "a" * 65 + '"}',
        '{"type": "subscribe", "include_bots": "yes"}',
        '{"type": "subscribe", "extra": 1}',
        '{"type": "delete_everything"}',
        "[]",
    ],
)
def test_bad_messages_get_an_error_and_the_connection_keeps_working(bad):
    with make_client([]) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text(bad)
        error = next_of(ws, "error")
        ws.send_json({"type": "subscribe", "wiki": "frwiki"})
        snapshot = next_of(ws, "snapshot")
    assert "Invalid message" in error["message"]
    assert snapshot["stats"]["filter"]["wiki"] == "frwiki"


def test_binary_and_oversized_messages_are_rejected():
    with make_client([]) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_bytes(b"\x00\x01")
        assert "short JSON text" in next_of(ws, "error")["message"]
        ws.send_text("x" * 5000)
        assert "short JSON text" in next_of(ws, "error")["message"]


def test_too_many_subscribes_are_rate_limited():
    with make_client([]) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        for _ in range(12):
            ws.send_json({"type": "subscribe"})
        kinds = [next_reply(ws)["type"] for _ in range(12)]
    assert kinds.count("snapshot") == 10
    assert kinds.count("error") == 2


def test_server_refuses_clients_beyond_the_limit():
    with make_client([], max_clients=1) as client, client.websocket_connect("/ws") as first:
        first.receive_json()
        with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect("/ws") as ws:
            ws.receive_json()
        assert refused.value.code == 1013
        assert client.get("/health").json()["clients"] == 1


def test_ticks_keep_coming_when_no_events_arrive():
    with make_client([]) as client, client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ticks = [next_of(ws, "tick") for _ in range(3)]
    assert all(t["edits"] == [] for t in ticks)


def test_api_snapshot_has_the_same_shape_as_the_websocket_snapshot():
    with make_client([event(1)]) as client, client.websocket_connect("/ws") as ws:
        ws_snapshot = ws.receive_json()
        api_snapshot = client.get("/api/snapshot").json()
    assert api_snapshot.keys() == ws_snapshot.keys()
    assert api_snapshot["stats"].keys() == ws_snapshot["stats"].keys()


def test_summary_is_sent_to_browsers_and_included_in_snapshots():
    with (
        make_client([event(1, "Mars"), event(2, "Mars")], summary_first_after_s=0.05) as client,
        client.websocket_connect("/ws") as ws,
    ):
        ws.receive_json()
        summary = next_of(ws, "summary")
        snapshot = client.get("/api/snapshot").json()
    assert summary["source"] == "rules"  # tests never use a real LLM
    assert "Mars" in summary["text"]
    assert snapshot["summary"]["text"] == summary["text"]


def test_summary_refresh_endpoint_is_rate_limited():
    with make_client([event(1)], summary_first_after_s=3600) as client:
        first = client.post("/api/summary/refresh")
        second = client.post("/api/summary/refresh")
    assert first.status_code == 200 and first.json()["type"] == "summary"
    assert second.status_code == 429
    assert 1 <= int(second.headers["Retry-After"]) <= 20
