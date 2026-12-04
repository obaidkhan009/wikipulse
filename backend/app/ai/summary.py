"""The Pulse summary: a few plain-English sentences on what's trending right now.

Every 60 seconds (and on a rate-limited manual refresh) the summary is rebuilt from the
current stats for human edits to articles on all wikis: the top pages, the pages whose
edit rate is rising, how activity compares with 10 minutes ago, and a few edit
summaries for context. Gemini writes it when available (source "ai"); otherwise a
template does (source "rules"), so the panel is never empty.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ..models import Edit
from ..stats import RollingStats, StatsFilter
from .llm import BudgetedLLM, LLMUnavailable
from .safety import SYSTEM_RULES, clean_text, untrusted_block

log = logging.getLogger(__name__)

SCOPE = StatsFilter()  # human edits to articles, all wikis
SCOPE_LABEL = "human edits to articles, all wikis, last 5 minutes"
MAX_SUMMARY_CHARS = 600
MAX_TOPICS = 5
COMMENTS_PER_PAGE = 3

TASK = """\
Write the "Pulse" for a media-monitoring dashboard: 2 or 3 short, plain-English
sentences on what is being edited most on Wikipedia right now and what is rising fast.
Name specific pages from the data. Only say what the data supports: don't invent news
events or reasons. If many edits or a rising page suggest a topic is in the news, you
may say it "may be in the news". No markdown, no lists, no emojis.

Return {"summary": "<2-3 sentences>", "topics": ["<up to 5 short topic names, taken
from page titles in the data>"]}"""


class _Answer(BaseModel):
    summary: str = Field(min_length=20, max_length=2000)
    topics: list[str] = Field(default_factory=list, max_length=20)


class TooSoon(Exception):
    def __init__(self, retry_after_s: float) -> None:
        super().__init__(f"try again in {retry_after_s:.0f}s")
        self.retry_after_s = retry_after_s


def build_context(
    stats: RollingStats, recent_edits: Iterable[Edit], flagged: int
) -> dict[str, Any]:
    """Everything the summary is based on, as plain data."""
    now = stats.now
    top = stats.top_pages(SCOPE)
    comments: dict[tuple[str, str], list[str]] = {(p["wiki"], p["title"]): [] for p in top}
    for edit in reversed(list(recent_edits)):  # newest first
        bucket = comments.get((edit.wiki, edit.title or ""))
        comment = clean_text(edit.comment, 120)
        if bucket is not None and comment and comment not in bucket:
            bucket.append(comment)
    for bucket in comments.values():
        del bucket[COMMENTS_PER_PAGE:]
    return {
        "scope": SCOPE_LABEL,
        "edits_per_minute_now": stats.edits_between(now - 60, now, SCOPE),
        "edits_per_minute_10_min_ago": stats.edits_between(now - 660, now - 600, SCOPE),
        "top_pages": [
            {
                "title": p["title"],
                "wiki": p["wiki"],
                "edits": p["count"],
                "rising": p["rising"],
                "sample_edit_summaries": comments[(p["wiki"], p["title"])],
            }
            for p in top
        ],
        "busiest_wikis": [w["wiki"] for w in stats.wikis(SCOPE)[:5]],
        "possible_vandalism_flags": flagged,
    }


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def template_summary(ctx: dict[str, Any]) -> str:
    """The no-AI summary: still useful, just less fluent."""
    top = ctx["top_pages"]
    if not top:
        return "No human edits to articles in the last 5 minutes yet. Waiting for activity."
    first = top[0]
    plural = "edit" if first["edits"] == 1 else "edits"
    leaders = [f"{first['title']} ({first['edits']} {plural} on {first['wiki']})"]
    leaders += [f"{p['title']} ({p['edits']})" for p in top[1:3]]
    sentences = [f"Most edited in the last 5 minutes: {_list(leaders)}."]
    rising = [p["title"] for p in top if p["rising"]][:3]
    if rising:
        sentences.append(f"Rising fast: {_list(rising)}.")
    now, before = ctx["edits_per_minute_now"], ctx["edits_per_minute_10_min_ago"]
    if before:
        change = round((now - before) / before * 100)
        if abs(change) < 5:
            sentences.append("Overall activity is steady compared with 10 minutes ago.")
        else:
            direction = "up" if change > 0 else "down"
            sentences.append(f"Overall activity is {direction} {abs(change)}% on 10 minutes ago.")
    if ctx["possible_vandalism_flags"]:
        n = ctx["possible_vandalism_flags"]
        sentences.append(f"{n} edit{'s were' if n != 1 else ' was'} flagged as possible vandalism.")
    return " ".join(sentences)


_MARKDOWN = re.compile(r"[*_#`>|]+")


def clean_ai_answer(answer: _Answer, ctx: dict[str, Any]) -> tuple[str, list[str]]:
    """Strip formatting, cap the length, and keep only topics found in the data."""
    text = clean_text(_MARKDOWN.sub("", answer.summary), MAX_SUMMARY_CHARS)
    titles = [p["title"].casefold() for p in ctx["top_pages"]]
    topics = []
    for topic in answer.topics:
        topic = clean_text(_MARKDOWN.sub("", topic), 60)
        folded = topic.casefold()
        if topic and any(folded in t or t in folded for t in titles) and topic not in topics:
            topics.append(topic)
    return text, topics[:MAX_TOPICS]


class PulseSummarizer:
    def __init__(
        self,
        stats: RollingStats,
        llm: BudgetedLLM,
        recent_edits: Callable[[], Iterable[Edit]],
        flagged: Callable[[], int],
        publish: Callable[[dict[str, Any]], None],
        *,
        interval_s: float = 60,
        first_after_s: float = 10,
        min_refresh_s: float = 20,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._stats = stats
        self._llm = llm
        self._recent_edits = recent_edits
        self._flagged = flagged
        self._publish = publish
        self._interval_s = interval_s
        self._first_after_s = first_after_s
        self._min_refresh_s = min_refresh_s
        self._clock = clock
        self._lock = asyncio.Lock()
        self.latest: dict[str, Any] | None = None
        self.counts = {"ai": 0, "rules": 0}

    async def run(self) -> None:
        await asyncio.sleep(self._first_after_s)  # let some data arrive first
        while True:
            try:
                await self.generate()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Pulse summary failed")
            await asyncio.sleep(self._interval_s)

    async def refresh(self) -> dict[str, Any]:
        """Manual refresh, at most once per `min_refresh_s` (it may cost an AI call)."""
        if self.latest:
            age = self._clock() - self.latest["generated_at"]
            if age < self._min_refresh_s:
                raise TooSoon(self._min_refresh_s - age)
        return await self.generate()

    async def generate(self) -> dict[str, Any]:
        async with self._lock:  # the timer and a manual refresh never run at once
            ctx = build_context(self._stats, self._recent_edits(), self._flagged())
            text, topics, source = template_summary(ctx), [], "rules"
            if ctx["top_pages"]:
                try:
                    answer = await self._llm.generate_json(
                        SYSTEM_RULES + "\n\n" + TASK, untrusted_block(ctx)
                    )
                    text, topics = clean_ai_answer(_Answer.model_validate(answer), ctx)
                    source = "ai"
                except (LLMUnavailable, ValidationError) as exc:
                    log.info("Pulse summary from template: %s", type(exc).__name__)
            self.counts[source] += 1
            self.latest = {
                "type": "summary",
                "text": text,
                "topics": topics,
                "source": source,
                "scope": SCOPE_LABEL,
                "generated_at": self._clock(),
            }
            self._publish(self.latest)
            return self.latest
