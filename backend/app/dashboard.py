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
RECENT_FLAGS = 50

StatusFn = Callable[[], dict[str, Any]]


def flag_matches(edit: Edit, f: StatsFilter) -> bool:
    """Flags follow the wiki filter only: a warning shouldn't be hidden by the bot or
    article toggles (an attack can come from a bot account)."""
    return not f.wiki or edit.wiki == f.wiki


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
        self._flags: deque[tuple[Edit, dict[str, Any]]] = deque(maxlen=RECENT_FLAGS)
        self._pending_flags: deque[tuple[Edit, dict[str, Any]]] = deque(maxlen=RECENT_FLAGS)
        self.summary: dict[str, Any] | None = None
        self.ticks = 0

    def add(self, edit: Edit) -> None:
        self.stats.add(edit)
        item = (edit, edit.to_dict())
        self._recent.append(item)
        self._pending.append(item)

    def add_flag(self, edit: Edit, flag: dict[str, Any]) -> None:
        """Called by the vandalism detector, possibly seconds after the edit itself."""
        self._flags.append((edit, flag))
        self._pending_flags.append((edit, flag))

    def recent_edits(self) -> list[Edit]:
        return [edit for edit, _ in self._recent]

    def flag_count(self) -> int:
        return len(self._flags)

    def set_summary(self, summary: dict[str, Any]) -> None:
        """A new Pulse summary: kept for snapshots and sent to every browser now."""
        self.summary = summary
        for client in self._hub.clients:
            client.offer(summary)

    def _matching(self, items, f: StatsFilter, limit: int, match=edit_matches) -> list[dict]:
        """Newest first, at most `limit`."""
        out = []
        for edit, data in reversed(items):
            if match(edit, f):
                out.append(data)
                if len(out) == limit:
                    break
        return out

    def snapshot(self, f: StatsFilter) -> dict[str, Any]:
        return {
            "type": "snapshot",
            "stats": self.stats.snapshot(f),
            "edits": self._matching(self._recent, f, SNAPSHOT_EDITS),
            "flags": self._matching(self._flags, f, RECENT_FLAGS, flag_matches),
            "summary": self.summary,
            "status": self._status(),
        }

    def tick(self) -> int:
        """Send every connected browser its update. Returns the number of messages sent."""
        self.ticks += 1
        self.stats.evict()  # even when no events arrive, old data must expire
        pending = list(self._pending)
        self._pending.clear()
        pending_flags = list(self._pending_flags)
        self._pending_flags.clear()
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
                    "flags": self._matching(pending_flags, f, RECENT_FLAGS, flag_matches),
                    "status": status,
                }
            )
        return len(clients)
