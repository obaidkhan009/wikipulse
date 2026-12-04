"""Dashboard.tick: one stats calculation per filter, edits filtered per browser."""

from test_broadcaster import FakeWebSocket, settle
from test_stats import T0, edit

from app.broadcaster import Hub
from app.dashboard import TICK_EDITS, Dashboard, edit_matches
from app.stats import RollingStats, StatsFilter


def make():
    hub = Hub()
    return hub, Dashboard(RollingStats(), hub, lambda: {"source": "test"})


async def test_each_browser_gets_edits_for_its_own_filter_newest_first():
    hub, dash = make()
    en_ws, de_ws = FakeWebSocket(), FakeWebSocket()
    (await hub.connect(en_ws)).filter = StatsFilter(wiki="enwiki")
    (await hub.connect(de_ws)).filter = StatsFilter(wiki="dewiki")
    for e in [edit(T0, "A"), edit(T0, "B", wiki="dewiki"), edit(T0 + 1, "C")]:
        dash.add(e)
    assert dash.tick() == 2
    await settle()
    assert [e["title"] for e in en_ws.sent[0]["edits"]] == ["C", "A"]
    assert [e["title"] for e in de_ws.sent[0]["edits"]] == ["B"]
    assert en_ws.sent[0]["status"] == {"source": "test"}
    await hub.close_all()


async def test_stats_are_computed_once_per_distinct_filter(monkeypatch):
    hub, dash = make()
    for _ in range(5):
        await hub.connect(FakeWebSocket())  # all use the default filter
    calls = []
    real = dash.stats.snapshot
    monkeypatch.setattr(dash.stats, "snapshot", lambda f: calls.append(f) or real(f))
    dash.tick()
    assert len(calls) == 1
    await hub.close_all()


async def test_edits_are_sent_once_and_capped_per_tick():
    hub, dash = make()
    ws = FakeWebSocket()
    await hub.connect(ws)
    for i in range(TICK_EDITS + 20):
        dash.add(edit(T0, f"P{i}"))
    dash.tick()
    dash.tick()
    await settle()
    assert len(ws.sent[0]["edits"]) == TICK_EDITS
    assert ws.sent[0]["edits"][0]["title"] == f"P{TICK_EDITS + 19}"  # newest kept
    assert ws.sent[1]["edits"] == []  # not repeated on the next tick
    await hub.close_all()


def test_tick_with_no_browsers_sends_nothing_and_forgets_pending_edits():
    _, dash = make()
    dash.add(edit(T0))
    assert dash.tick() == 0
    assert list(dash._pending) == []


def test_snapshot_has_recent_edits_for_the_filter():
    _, dash = make()
    dash.add(edit(T0, "Human"))
    dash.add(edit(T0, "Robot", bot=True))
    assert [e["title"] for e in dash.snapshot(StatsFilter())["edits"]] == ["Human"]
    both = dash.snapshot(StatsFilter(include_bots=True))["edits"]
    assert [e["title"] for e in both] == ["Robot", "Human"]


def test_edit_matches():
    f = StatsFilter(wiki="enwiki", include_bots=False, articles_only=True)
    assert edit_matches(edit(T0), f)
    assert not edit_matches(edit(T0, wiki="dewiki"), f)
    assert not edit_matches(edit(T0, bot=True), f)
    assert not edit_matches(edit(T0, "Talk:X", namespace=1), f)


async def test_flags_follow_the_wiki_filter_only():
    hub, dash = make()
    en_ws, de_ws = FakeWebSocket(), FakeWebSocket()
    (await hub.connect(en_ws)).filter = StatsFilter(wiki="enwiki")  # bots hidden here
    (await hub.connect(de_ws)).filter = StatsFilter(wiki="dewiki")
    bot_edit = edit(T0, "Open-source software", bot=True)
    dash.add_flag(bot_edit, {"key": bot_edit.key, "title": bot_edit.title})
    dash.tick()
    await settle()
    assert [f["title"] for f in en_ws.sent[0]["flags"]] == ["Open-source software"]
    assert de_ws.sent[0]["flags"] == []
    assert [f["title"] for f in dash.snapshot(StatsFilter())["flags"]] == ["Open-source software"]
    await hub.close_all()
