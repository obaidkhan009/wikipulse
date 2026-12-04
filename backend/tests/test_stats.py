"""Rolling statistics: window edges, ordering, filters, rising pages, and a brute-force check."""

import random
from collections import Counter
from itertools import count

from app.config import SAMPLE_FILE
from app.models import Deduper, Edit, SkipEvent, parse_event
from app.stats import HISTORY_S, RollingStats, StatsFilter

ALL = StatsFilter(wiki="", include_bots=True, articles_only=False)
DEFAULT = StatsFilter()  # human edits, articles, all wikis
T0 = 1_800_000_000
_ids = count()


def edit(ts, title="Mars", wiki="enwiki", bot=False, namespace=0, type="edit"):
    n = next(_ids)
    return Edit(
        key=f"k{n}", id=n, type=type, wiki=wiki, title=title,
        title_url=f"https://en.wikipedia.org/wiki/{title}" if title else None,
        user="ExampleBot" if bot else "Someone", user_kind="bot" if bot else "registered",
        bot=bot, namespace=namespace, comment="", timestamp=ts, minor=False,
        length_old=None, length_new=None, delta=None, rev_old=None, rev_new=None,
        server_url="https://en.wikipedia.org",
    )  # fmt: skip


def stats_with(*edits):
    s = RollingStats()
    for e in edits:
        s.add(e)
    return s


def top(s, f=ALL):
    return [(p["title"], p["count"]) for p in s.top_pages(f)]


class TestWindows:
    def test_top_pages_cover_exactly_the_last_five_minutes(self):
        s = stats_with(edit(T0 - 300, "Old"), edit(T0 - 299, "Edge"), edit(T0, "Now"))
        assert dict(top(s)) == {"Edge": 1, "Now": 1}  # T0-300 is just outside

    def test_edits_per_minute_cover_exactly_the_last_sixty_seconds(self):
        s = stats_with(edit(T0 - 60), edit(T0 - 59), edit(T0))
        assert s.edits_per_minute(ALL) == 2

    def test_out_of_order_events_give_the_same_result(self):
        times = [T0 - 10, T0, T0 - 200, T0 - 5, T0 - 299]
        ordered = stats_with(*(edit(t) for t in sorted(times)))
        shuffled = stats_with(*(edit(t) for t in times))
        assert ordered.snapshot(ALL) == shuffled.snapshot(ALL)

    def test_events_older_than_history_are_rejected_and_counted(self):
        s = stats_with(edit(T0))
        assert s.add(edit(T0 - HISTORY_S)) is False
        assert s.add(edit(T0 - HISTORY_S + 1)) is True
        assert s.too_old == 1

    def test_old_buckets_and_links_are_evicted_as_time_moves_on(self):
        s = stats_with(edit(T0, "Gone"))
        s.add(edit(T0 + HISTORY_S + 61, "Fresh"))
        assert [p["title"] for p in s.top_pages(ALL)] == ["Fresh"]
        assert s.wikis(ALL) == [{"wiki": "enwiki", "count": 1}]
        assert ("enwiki", "Gone") not in s._urls  # no memory leak

    def test_now_is_the_newest_event_time_not_the_wall_clock(self):
        s = stats_with(edit(T0), edit(T0 - 50))
        assert s.now == T0


class TestTopPages:
    def test_sorted_by_count_then_name_and_limited_to_ten(self):
        edits = [edit(T0, f"Page {i:02d}") for i in range(15)]  # 15 pages, 1 edit each
        edits += [edit(T0, "Busy") for _ in range(3)]
        edits += [edit(T0, "Second") for _ in range(2)]
        result = top(stats_with(*edits))
        assert result[0] == ("Busy", 3)
        assert result[1] == ("Second", 2)
        assert len(result) == 10
        assert result[2:4] == [("Page 00", 1), ("Page 01", 1)]  # ties in a fixed order

    def test_same_title_on_two_wikis_is_two_pages(self):
        s = stats_with(edit(T0, "Berlin", "enwiki"), edit(T0, "Berlin", "dewiki"))
        assert len(s.top_pages(ALL)) == 2

    def test_untitled_and_non_edit_events_are_not_counted(self):
        s = RollingStats()
        assert s.add(edit(T0, title=None)) is False
        assert s.add(edit(T0, type="log")) is False
        assert s.add(edit(T0, type="new")) is True
        assert s.edits_per_minute(ALL) == 1

    def test_top_page_has_a_link(self):
        [page] = stats_with(edit(T0, "Mars")).top_pages(ALL)
        assert page["url"] == "https://en.wikipedia.org/wiki/Mars"


class TestFilters:
    def setup_method(self):
        self.s = stats_with(
            edit(T0, "Mars"),  # human article
            edit(T0, "Mars", bot=True),  # bot article
            edit(T0, "Talk:Mars", namespace=1),  # human, not an article
            edit(T0, "Berlin", wiki="dewiki"),  # other wiki
        )

    def test_default_is_human_article_edits_on_all_wikis(self):
        assert sorted(top(self.s, DEFAULT)) == [("Berlin", 1), ("Mars", 1)]

    def test_include_bots(self):
        f = StatsFilter(include_bots=True)
        assert dict(top(self.s, f))["Mars"] == 2

    def test_all_namespaces(self):
        f = StatsFilter(articles_only=False)
        assert "Talk:Mars" in dict(top(self.s, f))

    def test_one_wiki(self):
        assert top(self.s, StatsFilter(wiki="dewiki")) == [("Berlin", 1)]
        assert top(self.s, StatsFilter(wiki="frwiki")) == []

    def test_epm_shows_total_and_human(self):
        snap = self.s.snapshot(StatsFilter(include_bots=True, articles_only=False))
        assert (snap["epm"], snap["epm_human"]) == (4, 3)

    def test_wiki_list_ignores_the_wiki_filter_so_the_dropdown_keeps_every_option(self):
        wikis = self.s.wikis(StatsFilter(wiki="dewiki"))
        assert {w["wiki"] for w in wikis} == {"enwiki", "dewiki"}


class TestSeries:
    def test_thirty_minute_points_with_human_counts(self):
        s = stats_with(edit(T0), edit(T0, bot=True), edit(T0 - 600))
        series = s.series(ALL)
        assert len(series) == 30
        assert series[-1]["t"] == T0 - T0 % 60
        assert series[-1] == {"t": T0 - T0 % 60, "count": 2, "human": 1}
        assert sum(p["count"] for p in series) == 3
        assert all(b["t"] - a["t"] == 60 for a, b in zip(series, series[1:], strict=False))


class TestRising:
    def test_new_burst_is_rising_but_steady_page_is_not(self):
        edits = []
        for minute in range(5, 30):  # "Steady": one edit a minute for the last 30 min
            edits.append(edit(T0 - minute * 60, "Steady"))
        for second in range(4):
            edits.append(edit(T0 - second, "Steady"))
            edits.append(edit(T0 - second, "Burst"))
        pages = {p["title"]: p["rising"] for p in stats_with(*edits).top_pages(ALL)}
        assert pages == {"Burst": True, "Steady": False}

    def test_two_edits_are_not_enough_to_be_rising(self):
        [page] = stats_with(edit(T0, "Quiet"), edit(T0, "Quiet")).top_pages(ALL)
        assert page["rising"] is False

    def test_rising_pages_only_lists_rising_ones(self):
        s = stats_with(*(edit(T0, "Burst") for _ in range(3)), edit(T0, "Once"))
        assert [p["title"] for p in s.rising_pages(ALL)] == ["Burst"]


def test_matches_a_brute_force_count_on_random_out_of_order_data():
    """The fast bucket code must agree with a slow, obviously-correct recount."""
    rng = random.Random(42)
    titles = [f"Page {i}" for i in range(25)]
    filters = [
        ALL,
        DEFAULT,
        StatsFilter(wiki="dewiki", include_bots=True),
        StatsFilter(wiki="enwiki", articles_only=False),
    ]
    s, accepted = RollingStats(), []
    clock = T0
    for step in range(3000):
        clock += rng.choice([0, 0, 1, 1, 2])  # about 40 minutes of data
        ts = clock - rng.choice([0, 0, 0, 3, 30, 400])  # some events arrive late
        e = edit(
            ts,
            rng.choice(titles),
            wiki=rng.choice(["enwiki", "dewiki"]),
            bot=rng.random() < 0.3,
            namespace=rng.choice([0, 0, 0, 1]),
        )
        newest = max([a.timestamp for a in accepted], default=0)
        if s.add(e):
            accepted.append(e)
        else:  # rejected only when too old for the history window
            assert e.timestamp <= newest - HISTORY_S

        if step % 250 == 249:
            now = s.now
            for f in filters:

                def ok(a, f=f):
                    return (
                        (not f.wiki or a.wiki == f.wiki)
                        and (f.include_bots or not a.bot)
                        and (not f.articles_only or a.is_article)
                    )

                live = [a for a in accepted if ok(a) and a.timestamp > now - HISTORY_S]
                expected_epm = sum(1 for a in live if a.timestamp > now - 60)
                recent = Counter((a.wiki, a.title) for a in live if a.timestamp > now - 300)
                expected_top = sorted(recent.items(), key=lambda i: (-i[1], i[0]))[:10]

                assert s.edits_per_minute(f) == expected_epm
                got = [((p["wiki"], p["title"]), p["count"]) for p in s.top_pages(f)]
                assert got == expected_top
                first = (now - now % 60) - 29 * 60
                expected_series = sum(1 for a in live if a.timestamp >= first)
                assert sum(p["count"] for p in s.series(f)) == expected_series


def test_whole_sample_with_no_filters_matches_raw_counts():
    s, dedupe = RollingStats(), Deduper()
    raw_pages: Counter[tuple[str, str]] = Counter()
    for text in SAMPLE_FILE.read_text(encoding="utf-8").splitlines():
        try:
            e = parse_event(text, 1_900_000_000)
        except SkipEvent:
            continue
        if dedupe.seen(e.key):
            continue
        if s.add(e):
            raw_pages[(e.wiki, e.title)] += 1

    # The sample spans 12 minutes, so all of it is inside the 30-minute history.
    assert sum(w["count"] for w in s.wikis(ALL)) == sum(raw_pages.values()) == 1732
    assert sum(p["count"] for p in s.series(ALL)) == 1732
    assert raw_pages.most_common(1)[0] == (("enwiki", "Artificial intelligence"), 179)
    # Top pages only cover the last 5 minutes, so their counts are smaller.
    first = s.top_pages(ALL)[0]
    assert (first["wiki"], first["title"]) == ("enwiki", "Artificial intelligence")
