"""Vandalism flags in two stages, so the free AI quota isn't spent on every edit.

1. Rules score every human edit to an article instantly (0 to 1, with reasons).
   A score of 0.4 or more makes the edit a *candidate*. Edits whose summary attacks
   this dashboard (instructions aimed at an AI, script code) are flagged at once and
   never sent to the model: the AI doesn't get a vote on whether it is being attacked.
   (Tested with Gemini: it recognised these attacks but called them "not vandalism"
   because the article itself wasn't damaged.)
2. Candidates are sent to the LLM in small batches, highest score first. The model's
   verdict wins: it can flag an edit (source "ai") or clear it.
3. If the model is briefly unavailable (an outage, the budget, nobody watching), the
   candidates wait and are retried 15s later. When there's no model at all, the answer
   is unusable, or an edit has waited 2 minutes, the rules decide: a score of 0.6 or
   more is flagged (source "rules").

The rules only see metadata (sizes, user type, edit summary). Fetching the actual
diff would make them much better; see the README's "with more time".
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ..models import Edit
from .llm import BudgetedLLM, LLMUnavailable
from .safety import SYSTEM_RULES, looks_like_injection, untrusted_block

log = logging.getLogger(__name__)

CANDIDATE_SCORE = 0.4
RULES_FLAG_SCORE = 0.6
AI_MIN_CONFIDENCE = 0.5
BATCH_SIZE = 5
MAX_WAIT_S = 120  # a candidate older than this is decided by the rules
RETRY_AFTER_S = 15  # wait after a temporary failure before asking the AI again
MAX_QUEUE = 200

_PROFANITY = re.compile(
    r"\b(fuck\w*|shit\w*|bitch\w*|cunt\w*|asshole\w*|dickhead|wanker|bollocks|"
    r"poo+p?|lo+l+|lmf?ao+|stupid|sucks?|idiot\w*|haha\w*)\b",
    re.IGNORECASE,
)
_REPEATED = re.compile(r"(.)\1{4,}")  # "!!!!!" or "aaaaa"
_MARKUP = re.compile(r"<\s*(script|img|iframe|svg|object)\b|\bon\w+\s*=|javascript:", re.I)
_REVERT = re.compile(r"\b(revert\w*|undid|undo|rv|rvv|restored?|rollback)\b", re.IGNORECASE)


@dataclass(frozen=True)
class RuleResult:
    score: float
    reasons: tuple[str, ...]
    attack: bool = False  # the summary targets this dashboard (AI instructions, script)

    @property
    def summary(self) -> str:
        return "; ".join(self.reasons)


def _shouting(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 10 and sum(c.isupper() for c in letters) / len(letters) > 0.7


def score_edit(edit: Edit) -> RuleResult | None:
    """Rule score for one edit, or None if it isn't checked at all.

    Attacks in the edit summary (instructions aimed at an AI, script code) count for
    every edit, bots included: they target this dashboard, not the article, and a bot
    sending one suggests a compromised account. Everything else only applies to human
    edits to articles, because bots routinely make large automated changes.
    """
    if edit.type not in ("edit", "new"):
        return None
    comment = edit.comment or ""
    signals: list[tuple[float, str]] = []
    if looks_like_injection(comment):
        signals.append((0.6, "Edit summary tries to give instructions to an AI"))
    if _MARKUP.search(comment):
        signals.append((0.6, "Edit summary contains HTML or script code"))
    attack = bool(signals)
    if edit.bot or not edit.is_article:
        return _result(signals, attack) if signals else None
    logged_out = edit.user_kind in ("anonymous", "temporary")

    # Reverts remove text to *undo* vandalism, so size signals don't apply to them.
    is_revert = bool(_REVERT.search(comment))
    old, new, delta = edit.length_old, edit.length_new, edit.delta
    if not is_revert and old and new is not None and delta is not None:
        if old >= 500 and new < 200:
            signals.append((0.5, f"Page blanked ({old:,} → {new:,} bytes)"))
        elif old >= 1000 and delta < -0.5 * old:
            signals.append((0.35, f"Removed {-delta / old:.0%} of the page"))
        if delta >= 5000 and logged_out:
            signals.append((0.2, f"Large addition (+{delta:,} bytes) by a logged-out editor"))
        if not comment.strip() and abs(delta) >= 1000:
            signals.append((0.15, "No edit summary for a large change"))

    if logged_out:
        signals.append((0.2, "Logged-out editor"))
    if _PROFANITY.search(comment):
        signals.append((0.4, "Offensive or joke words in the edit summary"))
    if _shouting(comment):
        signals.append((0.2, "Edit summary in capital letters"))
    if _REPEATED.search(comment):
        signals.append((0.2, "Repeated characters in the edit summary"))

    return _result(signals, attack)


def _result(signals: list[tuple[float, str]], attack: bool) -> RuleResult:
    score = min(1.0, round(sum(w for w, _ in signals), 2))
    reasons = tuple(r for _, r in sorted(signals, key=lambda s: -s[0]))  # strongest first
    return RuleResult(score, reasons, attack)


# ---- the AI stage --------------------------------------------------------------------

TASK = """\
Decide whether each edit below is likely vandalism (bad-faith damage to an article),
using only the metadata given. `rule_signals` are hints from simple rules and may be
wrong. Be conservative: normal editing, cleanup and reverts are not vandalism.

Return {"verdicts": [{"key": "<key from the data>", "is_vandalism": true|false,
"confidence": 0.0-1.0, "reason": "<at most 15 plain words, no quotes of offensive text>"}]}
with exactly one verdict per edit."""


class Verdict(BaseModel):
    key: str
    is_vandalism: bool
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(min_length=1)


class Verdicts(BaseModel):
    verdicts: list[Verdict]


def _short(reason: str, words: int = 15) -> str:
    parts = " ".join(reason.split()).split(" ")
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")


def diff_url(edit: Edit) -> str | None:
    if edit.server_url and edit.rev_old and edit.rev_new:
        return f"{edit.server_url}/w/index.php?diff={edit.rev_new}&oldid={edit.rev_old}"
    return None


@dataclass(order=True)
class _Candidate:
    priority: float  # negative score, so the highest score pops first
    seq: int
    edit: Edit = field(compare=False)
    rule: RuleResult = field(compare=False)
    queued_at: float = field(compare=False)


@dataclass
class VandalismCounters:
    checked: int = 0
    candidates: int = 0
    ai_calls: int = 0
    ai_flagged: int = 0
    ai_cleared: int = 0
    rules_flagged: int = 0
    rules_fallbacks: int = 0
    attacks: int = 0
    invalid_ai_answers: int = 0
    ai_unavailable: int = 0
    dropped: int = 0


FlagFn = Callable[[Edit, dict[str, Any]], None]


class VandalismDetector:
    def __init__(
        self,
        llm: BudgetedLLM,
        on_flag: FlagFn,
        clock: Callable[[], float] = time.monotonic,
        poll_s: float = 1.0,
    ) -> None:
        self._llm = llm
        self._on_flag = on_flag
        self._clock = clock
        self._poll_s = poll_s
        self._queue: list[_Candidate] = []
        self._seq = itertools.count()
        self._retry_at = 0.0
        self.counters = VandalismCounters()

    def check(self, edit: Edit) -> RuleResult | None:
        """Score an edit; queue it for the AI or decide by rules. Never blocks."""
        rule = score_edit(edit)
        if rule is None:
            return None
        self.counters.checked += 1
        if rule.score < CANDIDATE_SCORE:
            return rule
        self.counters.candidates += 1
        if rule.attack:  # never ask the model about an attack on the model
            self.counters.attacks += 1
            self._decide_by_rules(edit, rule)
            return rule
        if not self._llm.enabled:
            self._decide_by_rules(edit, rule)
            return rule
        heapq.heappush(
            self._queue, _Candidate(-rule.score, next(self._seq), edit, rule, self._clock())
        )
        if len(self._queue) > MAX_QUEUE:  # keep the highest scores
            self._queue = heapq.nsmallest(MAX_QUEUE, self._queue)
            heapq.heapify(self._queue)
            self.counters.dropped += 1
        return rule

    @property
    def queued(self) -> int:
        return len(self._queue)

    async def run(self) -> None:
        """Background task: send queued candidates to the AI in batches."""
        while True:
            try:
                await self.process_batch()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Vandalism batch failed")
            await asyncio.sleep(self._poll_s)

    async def process_batch(self) -> int:
        """Decide up to BATCH_SIZE candidates. Returns how many were decided."""
        now = self._clock()
        batch: list[_Candidate] = []
        waiting = now < self._retry_at  # after a temporary failure: only expire old ones
        while self._queue and (waiting or len(batch) < BATCH_SIZE):
            candidate = heapq.heappop(self._queue)
            if now - candidate.queued_at > MAX_WAIT_S:
                self._decide_by_rules(candidate.edit, candidate.rule)
                continue
            batch.append(candidate)
        if waiting:
            for candidate in batch:
                heapq.heappush(self._queue, candidate)
            return 0
        if not batch:
            return 0

        try:
            self.counters.ai_calls += 1
            answer = await self._llm.generate_json(
                SYSTEM_RULES + "\n\n" + TASK, self._prompt(batch)
            )
            verdicts = {v.key: v for v in Verdicts.model_validate(answer).verdicts}
        except LLMUnavailable:
            # Temporary (outage, timeout, budget, nobody watching): try again later.
            self.counters.ai_unavailable += 1
            self._retry_at = self._clock() + RETRY_AFTER_S
            for candidate in batch:
                heapq.heappush(self._queue, candidate)
            return 0
        except ValidationError:
            # The model answered, but not in the required format: don't ask again.
            self.counters.invalid_ai_answers += 1
            for candidate in batch:
                self._decide_by_rules(candidate.edit, candidate.rule)
            return len(batch)

        for candidate in batch:  # verdicts for keys we didn't ask about are ignored
            verdict = verdicts.get(candidate.edit.key)
            if verdict is None:
                self.counters.invalid_ai_answers += 1
                self._decide_by_rules(candidate.edit, candidate.rule)
            elif verdict.is_vandalism and verdict.confidence >= AI_MIN_CONFIDENCE:
                self.counters.ai_flagged += 1
                self._flag(candidate.edit, candidate.rule, _short(verdict.reason), "ai")
            else:
                self.counters.ai_cleared += 1
        return len(batch)

    def _prompt(self, batch: list[_Candidate]) -> str:
        edits = [
            {
                "key": c.edit.key,
                "wiki": c.edit.wiki,
                "title": c.edit.title,
                "editor": c.edit.user_kind,
                "new_page": c.edit.type == "new",
                "size_before": c.edit.length_old,
                "size_after": c.edit.length_new,
                "size_change": c.edit.delta,
                "edit_summary": c.edit.comment,
                "rule_signals": list(c.rule.reasons),
            }
            for c in batch
        ]
        return untrusted_block({"edits": edits})

    def _decide_by_rules(self, edit: Edit, rule: RuleResult) -> None:
        self.counters.rules_fallbacks += 1
        if rule.score >= RULES_FLAG_SCORE:
            self.counters.rules_flagged += 1
            self._flag(edit, rule, rule.reasons[0], "rules")

    def _flag(self, edit: Edit, rule: RuleResult, reason: str, source: str) -> None:
        self._on_flag(
            edit,
            {
                "key": edit.key,
                "wiki": edit.wiki,
                "title": edit.title,
                "url": edit.title_url,
                "diff_url": diff_url(edit),
                "user": edit.user,
                "user_kind": edit.user_kind,
                "timestamp": edit.timestamp,
                "score": rule.score,
                "reason": reason,
                "signals": list(rule.reasons),
                "source": source,
            },
        )
