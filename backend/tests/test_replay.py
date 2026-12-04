"""Replay mode: the sample file played back as if it were the live stream."""

import json
import time
from collections import Counter

from fastapi.testclient import TestClient

from app.config import SAMPLE_FILE, Settings
from app.main import create_app
from app.models import Deduper, SkipEvent, parse_event
from app.sources import ReplaySource

NOW = 1_800_000_000.0
FIRST_TS = 1794996000  # earliest timestamp in the sample
LAST_TS = 1794996719  # latest (line 1998, stored in ms)


class FakeTime:
    """A clock that only moves when the code sleeps, so pacing tests run instantly."""

    def __init__(self, start=NOW):
        self.now = start
        self.slept = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


async def collect(source, limit=None):
    out = []
    async for payload in source.messages():
        out.append(payload)
        if limit and len(out) >= limit:
            break
    return out


def clean(payloads):
    """Run payloads through the same cleaning + dedupe as the app."""
    dedupe, kept, skipped, dupes = Deduper(), [], Counter(), 0
    for payload in payloads:
        try:
            edit = parse_event(payload, NOW + 10_000)
        except SkipEvent as skip:
            skipped[skip.reason] += 1
            continue
        if dedupe.seen(edit.key):
            dupes += 1
            continue
        kept.append(edit)
    return kept, skipped, dupes


async def test_one_pass_gives_the_same_totals_as_the_raw_file():
    fake = FakeTime()
    source = ReplaySource(SAMPLE_FILE, speed=0, loop=False, clock=fake.clock, sleep=fake.sleep)
    payloads = await collect(source)
    assert len(payloads) == 2000
    kept, skipped, dupes = clean(payloads)
    assert (len(kept), dupes, dict(skipped)) == (1969, 30, {"malformed": 1})
    assert fake.slept == []  # speed 0 never waits
    assert source.status.extra["loops"] == 1
    assert source.status.connected is False  # finished


async def test_timestamps_are_moved_to_now_and_keep_their_spacing():
    fake = FakeTime()
    source = ReplaySource(SAMPLE_FILE, speed=0, loop=False, clock=fake.clock, sleep=fake.sleep)
    kept, _, _ = clean(await collect(source))
    times = [e.timestamp for e in kept]
    assert min(times) == int(NOW)
    assert max(times) == int(NOW) + (LAST_TS - FIRST_TS)


async def test_quirks_survive_the_replay_so_cleaning_still_sees_them():
    fake = FakeTime()
    source = ReplaySource(SAMPLE_FILE, speed=0, loop=False, clock=fake.clock, sleep=fake.sleep)
    payloads = await collect(source)
    line49, line813, line875 = payloads[48], payloads[812], payloads[874]
    assert json.loads(line49)["timestamp"] > 10**11  # still milliseconds, just shifted
    assert json.loads(line813).get("timestamp") is None  # still missing...
    assert json.loads(line813)["meta"]["dt"].startswith("2027-01-15")  # ...but dt moved to now
    assert line875 == SAMPLE_FILE.read_text(encoding="utf-8").splitlines()[874]  # untouched
    assert "café" in payloads[469]  # unicode written as-is


async def test_real_time_pacing_follows_the_original_gaps():
    fake = FakeTime()
    source = ReplaySource(SAMPLE_FILE, speed=2, loop=False, clock=fake.clock, sleep=fake.sleep)
    await collect(source)
    # The recording spans 719s; at 2x speed the replay takes about half that.
    assert abs(sum(fake.slept) - (LAST_TS - FIRST_TS) / 2) < 1
    assert all(s > 0 for s in fake.slept)  # out-of-order events never cause negative sleeps


async def test_second_loop_is_not_dropped_as_duplicates():
    fake = FakeTime()
    source = ReplaySource(SAMPLE_FILE, speed=0, loop=True, clock=fake.clock, sleep=fake.sleep)
    kept, skipped, dupes = clean(await collect(source, limit=4000))
    assert len(kept) == 1969 * 2  # both loops get through
    assert dupes == 30 * 2  # but repeats within each loop are still caught
    assert skipped["malformed"] == 2
    # The event with no meta (line 1974) is also kept apart between loops.
    assert sum(1 for e in kept if e.key.startswith("enwiki:")) == 2


def test_app_runs_in_replay_mode_from_settings():
    settings = Settings(source="replay", replay_speed=0, replay_loop=False)
    app = create_app(settings, clock=lambda: NOW)
    with TestClient(app) as client:
        deadline = time.time() + 5
        while client.get("/health").json()["events"]["received"] < 2000:
            assert time.time() < deadline, "replay did not finish"
            time.sleep(0.02)
        health = client.get("/health").json()
    assert health["stream"]["mode"] == "replay"
    assert health["stream"]["file"] == "sample_events.jsonl"
    assert health["events"]["forwarded"] == 1969
