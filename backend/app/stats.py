"""Rolling statistics over the last 30 minutes of edits.

Edits are counted in one bucket per second, keyed by event time. Buckets don't care
about arrival order (the sample has 41 out-of-order events), adding an edit is O(1),
and old buckets are simply deleted. Every number the dashboard shows is computed from
these buckets, for whatever filter a browser has chosen.

"Now" is the newest event time seen, not the wall clock, so live data and replays
behave the same and tests are deterministic. See docs/PLAN.md §4.4.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from .models import Edit

HISTORY_S = 30 * 60  # how much history is kept
TOP_WINDOW_S = 5 * 60  # "top pages in the last 5 minutes"
EPM_WINDOW_S = 60
SERIES_MINUTES = 30
TOP_N = 10
# A page is "rising" when its recent rate is at least this many times its earlier rate.
RISING_FACTOR = 2.0
RISING_MIN_EDITS = 3


@dataclass(frozen=True, slots=True)
class StatsFilter:
    """What a browser wants to see. The default is human edits to articles, all wikis."""

    wiki: str = ""  # "" means all wikis
    include_bots: bool = False
    articles_only: bool = True


# (wiki, title, is_bot, is_article): enough to apply any StatsFilter later.
PageKey = tuple[str, str, bool, bool]


def _matches(key: PageKey, f: StatsFilter) -> bool:
    wiki, _title, is_bot, is_article = key
    if f.wiki and wiki != f.wiki:
        return False
    if is_bot and not f.include_bots:
        return False
    return not (f.articles_only and not is_article)


class RollingStats:
    def __init__(self) -> None:
        self._buckets: dict[int, Counter[PageKey]] = {}
        self._urls: dict[tuple[str, str], str] = {}
        self.now: int = 0  # newest event time seen
        self.too_old = 0  # events older than the history window when they arrived
        self._last_prune = 0
        self._last_evict = 0

    def add(self, edit: Edit) -> bool:
        """Count an edit. Returns False if it isn't counted (wrong type, or too old)."""
        if not edit.counted or edit.title is None:
            return False
        second = edit.timestamp
        if self.now and second <= self.now - HISTORY_S:
            self.too_old += 1
            return False
        if second > self.now:
            self.now = second
        key: PageKey = (edit.wiki, edit.title, edit.bot, edit.is_article)
        self._buckets.setdefault(second, Counter())[key] += 1
        if edit.title_url:
            self._urls[(edit.wiki, edit.title)] = edit.title_url
        if self.now > self._last_evict:  # at most once per second of event time
            self.evict()
            self._last_evict = self.now
        return True

    def evict(self) -> None:
        """Drop buckets that have left the 30-minute window (called once per tick)."""
        cutoff = self.now - HISTORY_S
        for second in [s for s in self._buckets if s <= cutoff]:
            del self._buckets[second]
        if self.now - self._last_prune >= 60:  # forget links for pages no longer present
            alive = {(k[0], k[1]) for bucket in self._buckets.values() for k in bucket}
            self._urls = {page: url for page, url in self._urls.items() if page in alive}
            self._last_prune = self.now

    # ---- queries -------------------------------------------------------------------

    def _window(self, start: int, end: int):
        """(second, bucket) pairs with start < second <= end."""
        if end - start <= len(self._buckets):  # short window: look the seconds up
            for second in range(start + 1, end + 1):
                bucket = self._buckets.get(second)
                if bucket:
                    yield second, bucket
        else:
            for second, bucket in self._buckets.items():
                if start < second <= end:
                    yield second, bucket

    def _count(self, start: int, end: int, f: StatsFilter) -> tuple[int, int]:
        """(matching edits, of which human) with start < time <= end."""
        total = human = 0
        for _, bucket in self._window(start, end):
            for key, n in bucket.items():
                if _matches(key, f):
                    total += n
                    if not key[2]:
                        human += n
        return total, human

    def _pages(self, start: int, end: int, f: StatsFilter) -> Counter[tuple[str, str]]:
        pages: Counter[tuple[str, str]] = Counter()
        for _, bucket in self._window(start, end):
            for key, n in bucket.items():
                if _matches(key, f):
                    pages[(key[0], key[1])] += n
        return pages

    def edits_between(self, start: int, end: int, f: StatsFilter) -> int:
        """Matching edits with start < time <= end."""
        return self._count(start, end, f)[0]

    def edits_per_minute(self, f: StatsFilter) -> int:
        return self._count(self.now - EPM_WINDOW_S, self.now, f)[0]

    def series(self, f: StatsFilter) -> list[dict[str, int]]:
        """One point per clock minute for the last 30 minutes, in a single pass."""
        last_minute = self.now - self.now % 60
        first = last_minute - (SERIES_MINUTES - 1) * 60
        counts = [0] * SERIES_MINUTES
        humans = [0] * SERIES_MINUTES
        for second, bucket in self._window(first - 1, last_minute + 59):
            i = (second - first) // 60
            for key, n in bucket.items():
                if _matches(key, f):
                    counts[i] += n
                    if not key[2]:
                        humans[i] += n
        return [
            {"t": first + i * 60, "count": counts[i], "human": humans[i]}
            for i in range(SERIES_MINUTES)
        ]

    def top_pages(self, f: StatsFilter, n: int = TOP_N) -> list[dict[str, Any]]:
        recent = self._pages(self.now - TOP_WINDOW_S, self.now, f)
        earlier = self._pages(self.now - HISTORY_S, self.now - TOP_WINDOW_S, f)
        earlier_minutes = (HISTORY_S - TOP_WINDOW_S) / 60
        recent_minutes = TOP_WINDOW_S / 60
        # Highest count first; ties in a fixed order so the list doesn't flicker.
        ranked = sorted(recent.items(), key=lambda item: (-item[1], item[0]))[:n]
        result = []
        for (wiki, title), count in ranked:
            recent_rate = count / recent_minutes
            earlier_rate = earlier[(wiki, title)] / earlier_minutes
            rising = count >= RISING_MIN_EDITS and recent_rate >= RISING_FACTOR * earlier_rate
            result.append(
                {
                    "wiki": wiki,
                    "title": title,
                    "count": count,
                    "url": self._urls.get((wiki, title)),
                    "rising": rising,
                }
            )
        return result

    def rising_pages(self, f: StatsFilter, n: int = TOP_N) -> list[dict[str, Any]]:
        """Pages whose edit rate jumped, for the Pulse summary (not just the busiest)."""
        return [p for p in self.top_pages(f, n=50) if p["rising"]][:n]

    def wikis(self, f: StatsFilter) -> list[dict[str, Any]]:
        """Edit counts per wiki over the whole history, for the filter dropdown."""
        everywhere = StatsFilter("", f.include_bots, f.articles_only)
        counts: Counter[str] = Counter()
        for bucket in self._buckets.values():
            for key, n in bucket.items():
                if _matches(key, everywhere):
                    counts[key[0]] += n
        return [
            {"wiki": w, "count": c} for w, c in sorted(counts.items(), key=lambda i: (-i[1], i[0]))
        ]

    def snapshot(self, f: StatsFilter) -> dict[str, Any]:
        epm, epm_human = self._count(self.now - EPM_WINDOW_S, self.now, f)
        return {
            "now": self.now,
            "filter": {
                "wiki": f.wiki,
                "include_bots": f.include_bots,
                "articles_only": f.articles_only,
            },
            "epm": epm,
            "epm_human": epm_human,
            "series": self.series(f),
            "top_pages": self.top_pages(f),
            "wikis": self.wikis(f),
        }
