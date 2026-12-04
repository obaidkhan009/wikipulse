"""What each browser sees: a snapshot on connect, then one `tick` message per second.

Edits aren't pushed one by one (the live stream sends ~30 a second, which would flood
the browser). Instead, every tick each client gets the stats for its own filter plus
the new edits that match it. Stats are computed once per distinct filter, not once
per client. See docs/PLAN.md §4.5 for the message format.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any

from .broadcaster import Hub
from .models import Edit
from .stats import RollingStats, StatsFilter

RECENT_EDITS = 500  # kept for snapshots, so a new or re-filtered browser isn't empty
SNAPSHOT_EDITS = 50
TICK_EDITS = 50  # at most this many new edits per tick; the feed can't show more anyway

StatusFn = Callable[[], dict[str, Any]]


def edit_matches(edit: Edit, f: StatsFilter) -> bool:
    if f.wiki and edit.wiki != f.wiki:
        return False
    if edit.bot and not f.include_bots:
        return False
    return not (f.articles_only and not edit.is_article)


class Dashboard:
    def __init__(self, stats: RollingStats, hub: Hub, status: StatusFn) -> None:
        self.stats = stats
        self._hub = hub
        self._status = status
        # (edit, its JSON-ready dict), newest last; the dict is built once per edit.
        self._recent: deque[tuple[Edit, dict[str, Any]]] = deque(maxlen=RECENT_EDITS)
        self._pending: deque[tuple[Edit, dict[str, Any]]] = deque(maxlen=RECENT_EDITS)
        self.ticks = 0

    def add(self, edit: Edit) -> None:
        self.stats.add(edit)
        item = (edit, edit.to_dict())
        self._recent.append(item)
        self._pending.append(item)

    def _matching(self, items, f: StatsFilter, limit: int) -> list[dict[str, Any]]:
        """Newest first, at most `limit`."""
        out = []
        for edit, data in reversed(items):
            if edit_matches(edit, f):
                out.append(data)
                if len(out) == limit:
                    break
        return out

    def snapshot(self, f: StatsFilter) -> dict[str, Any]:
        return {
            "type": "snapshot",
            "stats": self.stats.snapshot(f),
            "edits": self._matching(self._recent, f, SNAPSHOT_EDITS),
            "status": self._status(),
        }

    def tick(self) -> int:
        """Send every connected browser its update. Returns the number of messages sent."""
        self.ticks += 1
        self.stats.evict()  # even when no events arrive, old data must expire
        pending = list(self._pending)
        self._pending.clear()
        clients = self._hub.clients
        if not clients:
            return 0
        status = self._status()
        by_filter: dict[StatsFilter, dict[str, Any]] = {}
        for client in clients:
            f = client.filter
            if f not in by_filter:
                by_filter[f] = self.stats.snapshot(f)
            client.offer(
                {
                    "type": "tick",
                    "stats": by_filter[f],
                    "edits": self._matching(pending, f, TICK_EDITS),
                    "status": status,
                }
            )
        return len(clients)
