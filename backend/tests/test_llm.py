"""LLM client and budget. No real API calls: the Gemini SDK is replaced by fakes."""

import asyncio
from types import SimpleNamespace

import pytest
from google.genai import errors

from app.ai.llm import (
    Budget,
    BudgetedLLM,
    GeminiClient,
    LLMUnavailable,
    NullClient,
    RateLimited,
    build_llm,
)
from app.config import Settings

DAY = 1_800_000_000.0  # 2027-01-15 08:00 UTC


class FakeClock:
    def __init__(self, now=DAY):
        self.now = now

    def __call__(self):
        return self.now


class FakeSDK:
    """Stands in for google.genai.Client: returns `reply` or raises it."""

    def __init__(self, reply=None, delay=0.0):
        self.reply = reply
        self.delay = delay
        self.calls = []
        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self._generate))

    async def _generate(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(text=self.reply)


class ScriptedClient:
    name, model = "fake", "fake-1"

    def __init__(self, *results):
        self.results = list(results)

    async def generate_json(self, system, prompt):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class TestBudget:
    def test_per_minute_limit_then_frees_up(self):
        clock = FakeClock()
        budget = Budget(per_minute=2, per_day=100, clock=clock)
        assert [budget.try_acquire() for _ in range(3)] == [True, True, False]
        clock.now += 60
        assert budget.try_acquire() is True

    def test_daily_limit_resets_at_utc_midnight(self):
        clock = FakeClock(DAY)
        budget = Budget(per_minute=100, per_day=2, clock=clock)
        assert [budget.try_acquire() for _ in range(3)] == [True, True, False]
        clock.now += 16 * 3600  # next UTC day
        assert budget.try_acquire() is True
        assert budget.used_today == 1

    def test_pause_blocks_calls_until_it_ends(self):
        clock = FakeClock()
        budget = Budget(per_minute=10, per_day=10, clock=clock)
        budget.pause(30)
        assert budget.try_acquire() is False
        assert budget.paused_for() == 30
        clock.now += 30
        assert budget.try_acquire() is True


class TestGeminiClient:
    async def test_returns_parsed_json_and_sends_system_prompt_separately(self):
        sdk = FakeSDK('{"summary": "ok"}')
        client = GeminiClient("key", "gemini-test", sdk=sdk)
        assert await client.generate_json("RULES", "DATA") == {"summary": "ok"}
        [call] = sdk.calls
        assert call["model"] == "gemini-test"
        assert call["contents"] == "DATA"
        assert call["config"].system_instruction == "RULES"
        assert call["config"].response_mime_type == "application/json"

    @pytest.mark.parametrize("reply", ["not json", "", None])
    async def test_bad_or_empty_reply_is_unavailable(self, reply):
        with pytest.raises(LLMUnavailable):
            await GeminiClient("key", "m", sdk=FakeSDK(reply)).generate_json("s", "p")

    async def test_timeout_is_unavailable(self):
        client = GeminiClient("key", "m", timeout_s=0.01, sdk=FakeSDK("{}", delay=1))
        with pytest.raises(LLMUnavailable, match="timed out"):
            await client.generate_json("s", "p")

    async def test_overloaded_model_falls_back_to_the_backup_model(self):
        overloaded = errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}})
        sdk = FakeSDK()
        replies = {"main": overloaded, "backup": '{"ok": true}'}

        async def generate(model, contents, config):
            sdk.calls.append(model)
            reply = replies[model]
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(text=reply)

        sdk.aio.models.generate_content = generate
        client = GeminiClient("key", "main", sdk=sdk, backup_models=["backup"])
        assert await client.generate_json("s", "p") == {"ok": True}
        assert sdk.calls == ["main", "backup"]
        assert client.last_model == "backup"

    async def test_backup_is_not_tried_for_client_errors(self):
        bad_request = errors.ClientError(400, {"error": {"code": 400, "status": "INVALID"}})
        sdk = FakeSDK(bad_request)
        client = GeminiClient("key", "main", sdk=sdk, backup_models=["backup"])
        with pytest.raises(LLMUnavailable, match="400"):
            await client.generate_json("s", "p")
        assert [c["model"] for c in sdk.calls] == ["main"]

    async def test_when_every_model_is_overloaded_it_is_unavailable(self):
        overloaded = errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}})
        sdk = FakeSDK(overloaded)
        client = GeminiClient("key", "main", sdk=sdk, backup_models=["backup"])
        with pytest.raises(LLMUnavailable, match="503"):
            await client.generate_json("s", "p")
        assert [c["model"] for c in sdk.calls] == ["main", "backup"]

    async def test_429_becomes_rate_limited_with_the_requested_delay(self):
        body = {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "31s"}
                ],
            }
        }
        client = GeminiClient("key", "m", sdk=FakeSDK(errors.ClientError(429, body)))
        with pytest.raises(RateLimited) as exc:
            await client.generate_json("s", "p")
        assert exc.value.retry_after_s == 31

    async def test_other_api_errors_are_unavailable(self):
        body = {"error": {"code": 500, "status": "INTERNAL", "message": "boom"}}
        client = GeminiClient("key", "m", sdk=FakeSDK(errors.ServerError(500, body)))
        with pytest.raises(LLMUnavailable, match="500"):
            await client.generate_json("s", "p")

    async def test_network_errors_are_unavailable(self):
        client = GeminiClient("key", "m", sdk=FakeSDK(ConnectionError("down")))
        with pytest.raises(LLMUnavailable, match="ConnectionError"):
            await client.generate_json("s", "p")


class TestBudgetedLLM:
    async def test_null_client_is_never_called(self):
        llm = BudgetedLLM(NullClient(), Budget(10, 10))
        assert llm.enabled is False
        with pytest.raises(LLMUnavailable, match="no LLM"):
            await llm.generate_json("s", "p")
        assert llm.budget.used_today == 0

    async def test_no_calls_when_nobody_is_watching(self):
        llm = BudgetedLLM(ScriptedClient({"a": 1}), Budget(10, 10), is_watched=lambda: False)
        with pytest.raises(LLMUnavailable, match="watching"):
            await llm.generate_json("s", "p")
        assert llm.calls == 0

    async def test_over_budget_is_unavailable_without_calling(self):
        llm = BudgetedLLM(ScriptedClient({"a": 1}), Budget(per_minute=1, per_day=10))
        assert await llm.generate_json("s", "p") == {"a": 1}
        with pytest.raises(LLMUnavailable, match="budget"):
            await llm.generate_json("s", "p")
        assert llm.calls == 1

    async def test_rate_limit_pauses_the_budget(self):
        clock = FakeClock()
        llm = BudgetedLLM(ScriptedClient(RateLimited(45)), Budget(10, 10, clock=clock))
        with pytest.raises(RateLimited):
            await llm.generate_json("s", "p")
        assert llm.budget.paused_for() == 45
        assert llm.status()["paused_for_s"] == 45
        assert llm.failures == 1 and "rate limited" in llm.last_error


class TestBuildFromSettings:
    def test_tests_never_see_a_real_key(self):
        # conftest.py overrides any developer .env, so the default here is rules only.
        llm = build_llm(Settings(), is_watched=lambda: True)
        assert llm.enabled is False

    def test_gemini_needs_a_key(self):
        llm = build_llm(Settings(llm_provider="gemini", gemini_api_key=""), lambda: True)
        assert llm.enabled is False

    def test_gemini_with_a_key(self):
        settings = Settings(llm_provider="gemini", gemini_api_key="test-key", gemini_model="m1")
        llm = build_llm(settings, lambda: True)
        assert (llm.client.name, llm.client.model) == ("gemini", "m1")

    def test_key_is_not_shown_in_settings_or_status(self):
        settings = Settings(llm_provider="gemini", gemini_api_key="super-secret-key")
        assert "super-secret-key" not in repr(settings)
        assert "super-secret-key" not in str(build_llm(settings, lambda: True).status())
