"""LLM access with a budget. The AI features call `BudgetedLLM.generate_json` and fall
back to rules whenever it raises `LLMUnavailable`, so the dashboard never depends on it.

- `GeminiClient` talks to Google Gemini; `NullClient` is used when no key is set.
- `Budget` is one shared limit for every AI feature, per minute *and* per day, so a
  dashboard left open all day can't use up the free quota before a demo.
- No calls are made while no browser is watching.
- On a 429 (rate limited) answer, calls pause for as long as the API asks.

Adding another provider means writing one class with `generate_json`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

log = logging.getLogger(__name__)

Clock = Callable[[], float]


class LLMUnavailable(Exception):
    """No answer this time: use the rule-based fallback instead."""


class RateLimited(LLMUnavailable):
    def __init__(self, retry_after_s: float) -> None:
        super().__init__(f"rate limited, retry after {retry_after_s:.0f}s")
        self.retry_after_s = retry_after_s


class LLMClient(Protocol):
    name: str
    model: str

    async def generate_json(self, system: str, prompt: str) -> Any: ...


class NullClient:
    name = "none"
    model = ""

    async def generate_json(self, system: str, prompt: str) -> Any:
        raise LLMUnavailable("no LLM configured")


def _retry_after(details: Any, default: float = 60.0) -> float:
    """Find a retryDelay like "31s" anywhere in a Google error body."""
    match = re.search(
        r'"?retryDelay"?\s*[:=]\s*"?(\d+(?:\.\d+)?)s', json.dumps(details, default=str)
    )
    return float(match.group(1)) if match else default


class _Overloaded(LLMUnavailable):
    """The model is busy or slow (5xx, timeout): another model may still answer."""


class GeminiClient:
    """Gemini, with an optional backup model for when the main one is overloaded.

    Gemini answers 503 "UNAVAILABLE" when a model is busy; this happened in two of our
    first live runs. A different model has separate capacity, so on 5xx or a timeout
    the next model in the list is tried once. Other errors are not retried.
    """

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_s: float = 20.0,
        sdk: Any = None,
        backup_models: list[str] | tuple[str, ...] = (),
    ) -> None:
        if sdk is None:  # imported here so tests and key-less runs don't need the SDK set up
            from google import genai

            sdk = genai.Client(api_key=api_key)
        self._sdk = sdk
        self.model = model
        self._models = [model, *(m for m in backup_models if m and m != model)]
        self._timeout_s = timeout_s
        self.last_model: str | None = None  # the model that answered last

    async def generate_json(self, system: str, prompt: str) -> Any:
        for i, model in enumerate(self._models):
            try:
                return await self._generate(model, system, prompt)
            except _Overloaded:
                if i == len(self._models) - 1:
                    raise
                log.info("Gemini model %s overloaded; trying %s", model, self._models[i + 1])
        raise LLMUnavailable("no model configured")  # unreachable with at least one model

    async def _generate(self, model: str, system: str, prompt: str) -> Any:
        from google.genai import errors, types

        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            temperature=0.2,
            max_output_tokens=1024,
        )
        try:
            response = await asyncio.wait_for(
                self._sdk.aio.models.generate_content(model=model, contents=prompt, config=config),
                timeout=self._timeout_s,
            )
        except TimeoutError as exc:
            raise _Overloaded(f"{model} timed out after {self._timeout_s:.0f}s") from exc
        except errors.APIError as exc:
            if exc.code == 429:
                raise RateLimited(_retry_after(exc.details)) from exc
            message = f"Gemini error {exc.code} {exc.status or ''}".strip() + f" ({model})"
            if exc.code and exc.code >= 500:
                raise _Overloaded(message) from exc
            raise LLMUnavailable(message) from exc
        except Exception as exc:  # network errors and anything unexpected
            raise LLMUnavailable(f"{type(exc).__name__}") from exc
        self.last_model = model

        text = getattr(response, "text", None)
        if not text:
            raise LLMUnavailable("empty response")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMUnavailable("response was not valid JSON") from exc


class Budget:
    """At most `per_minute` calls in any 60s and `per_day` calls per UTC day."""

    def __init__(self, per_minute: int, per_day: int, clock: Clock = time.time) -> None:
        self.per_minute = per_minute
        self.per_day = per_day
        self._clock = clock
        self._recent: deque[float] = deque()
        self._day = ""
        self.used_today = 0
        self.paused_until = 0.0

    def _today(self, now: float) -> str:
        return datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")

    def try_acquire(self) -> bool:
        now = self._clock()
        if now < self.paused_until:
            return False
        day = self._today(now)
        if day != self._day:
            self._day, self.used_today = day, 0
        while self._recent and now - self._recent[0] >= 60:
            self._recent.popleft()
        if len(self._recent) >= self.per_minute or self.used_today >= self.per_day:
            return False
        self._recent.append(now)
        self.used_today += 1
        return True

    def pause(self, seconds: float) -> None:
        self.paused_until = max(self.paused_until, self._clock() + seconds)

    def paused_for(self) -> float:
        return max(0.0, self.paused_until - self._clock())


class BudgetedLLM:
    """The only way the app calls an LLM."""

    def __init__(
        self,
        client: LLMClient,
        budget: Budget,
        is_watched: Callable[[], bool] = lambda: True,
    ) -> None:
        self.client = client
        self.budget = budget
        self._is_watched = is_watched
        self.calls = 0
        self.failures = 0
        self.last_error: str | None = None

    @property
    def enabled(self) -> bool:
        return not isinstance(self.client, NullClient)

    async def generate_json(self, system: str, prompt: str) -> Any:
        if not self.enabled:
            raise LLMUnavailable("no LLM configured")
        if not self._is_watched():
            raise LLMUnavailable("nobody is watching")
        if not self.budget.try_acquire():
            raise LLMUnavailable("over budget")
        self.calls += 1
        try:
            return await self.client.generate_json(system, prompt)
        except RateLimited as exc:
            self.budget.pause(exc.retry_after_s)
            self._fail(str(exc))
            raise
        except LLMUnavailable as exc:
            self._fail(str(exc))
            raise

    def _fail(self, reason: str) -> None:
        self.failures += 1
        self.last_error = reason
        log.warning("LLM call failed: %s", reason)

    def status(self) -> dict[str, Any]:
        b = self.budget
        return {
            "provider": self.client.name,
            "model": self.client.model,
            "calls": self.calls,
            "failures": self.failures,
            "used_today": b.used_today,
            "daily_limit": b.per_day,
            "per_minute_limit": b.per_minute,
            "paused_for_s": round(b.paused_for()),
            "last_error": self.last_error,
        }


def build_llm(settings: Any, is_watched: Callable[[], bool]) -> BudgetedLLM:
    """Gemini if configured with a key, otherwise the null client (rules only)."""
    client: LLMClient = NullClient()
    key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
    if settings.llm_provider == "gemini" and key:
        client = GeminiClient(
            key,
            settings.gemini_model,
            settings.llm_timeout_s,
            backup_models=settings.gemini_backup_models,
        )
    elif settings.llm_provider == "gemini":
        log.warning("WIKIPULSE_LLM_PROVIDER=gemini but no WIKIPULSE_GEMINI_API_KEY; rules only")
    budget = Budget(settings.llm_max_calls_per_min, settings.llm_max_calls_per_day)
    log.info("LLM: %s %s", client.name, client.model)
    return BudgetedLLM(client, budget, is_watched)
