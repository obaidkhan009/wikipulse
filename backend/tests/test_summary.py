"""Pulse summary: what it's based on, the template, the AI path and its fallbacks."""

from test_llm import FakeClock, ScriptedClient
from test_stats import T0, edit

from app.ai.llm import Budget, BudgetedLLM, LLMUnavailable, NullClient
from app.ai.summary import (
    SCOPE_LABEL,
    PulseSummarizer,
    TooSoon,
    build_context,
    template_summary,
)
from app.stats import RollingStats


def busy_stats():
    """Mars: steady all along. Comet X: a sudden burst. Plus some bot and dewiki noise."""
    s, edits = RollingStats(), []
    for minute in range(11, 30):
        edits.append(edit(T0 - minute * 60, "Mars"))
    edits += [edit(T0 - 650, "Mars"), edit(T0 - 640, "Berlin", wiki="dewiki")]
    for second in range(6):
        edits.append(edit(T0 - second * 10, "Comet X"))
    edits += [edit(T0 - 5, "Mars"), edit(T0 - 4, "Berlin", wiki="dewiki")]
    edits.append(edit(T0, "Bot page", bot=True))  # outside the summary's scope
    for e in edits:
        s.add(e)
    return s, edits


def context(flagged=0):
    stats, edits = busy_stats()
    return build_context(stats, edits, flagged)


def ctx_with(top_pages, now=10, before=10, flagged=0):
    return {
        "top_pages": top_pages,
        "edits_per_minute_now": now,
        "edits_per_minute_10_min_ago": before,
        "possible_vandalism_flags": flagged,
    }


def page(title, edits=5, wiki="enwiki", rising=False):
    return {"title": title, "wiki": wiki, "edits": edits, "rising": rising}


class TestContext:
    def test_uses_human_article_edits_and_marks_rising_pages(self):
        ctx = context()
        top = {p["title"]: p for p in ctx["top_pages"]}
        assert "Bot page" not in top
        assert top["Comet X"]["edits"] == 6 and top["Comet X"]["rising"] is True
        assert top["Mars"]["rising"] is False
        assert ctx["scope"] == SCOPE_LABEL

    def test_compares_activity_with_ten_minutes_ago(self):
        ctx = context()
        assert ctx["edits_per_minute_now"] == 8  # 6 Comet X + Mars + Berlin in the last 60s
        assert ctx["edits_per_minute_10_min_ago"] == 2

    def test_includes_a_few_distinct_edit_summaries_per_top_page(self):
        stats = RollingStats()
        edits = []
        for i, comment in enumerate(["a", "b", "b", "c", "d"]):
            e = edit(T0 + i, "Mars")
            e = e.__class__(**{**{f: getattr(e, f) for f in e.__slots__}, "comment": comment})
            edits.append(e)
            stats.add(e)
        [mars] = build_context(stats, edits, 0)["top_pages"]
        assert mars["sample_edit_summaries"] == ["d", "c", "b"]  # newest first, no repeats


class TestTemplate:
    def test_nothing_yet(self):
        assert template_summary(ctx_with([])).startswith("No human edits")

    def test_leaders_rising_and_trend(self):
        text = template_summary(
            ctx_with(
                [page("Comet X", 6, rising=True), page("Mars", 3), page("Berlin", 2, "dewiki")],
                now=30,
                before=20,
                flagged=2,
            )
        )
        assert text == (
            "Most edited in the last 5 minutes: Comet X (6 edits on enwiki), Mars (3) and "
            "Berlin (2). Rising fast: Comet X. Overall activity is up 50% on 10 minutes ago. "
            "2 edits were flagged as possible vandalism."
        )

    def test_steady_down_and_single_page_wording(self):
        assert "steady" in template_summary(ctx_with([page("Mars")], now=102, before=100))
        text = template_summary(ctx_with([page("Mars", 1)], now=5, before=10, flagged=1))
        assert text == (
            "Most edited in the last 5 minutes: Mars (1 edits on enwiki). "
            "Overall activity is down 50% on 10 minutes ago. "
            "1 edit was flagged as possible vandalism."
        )

    def test_no_trend_sentence_without_earlier_data(self):
        assert "activity" not in template_summary(ctx_with([page("Mars")], before=0))


def summarizer(*llm_results, enabled=True, clock=None):
    published = []
    stats, edits = busy_stats()
    client = ScriptedClient(*llm_results) if enabled else NullClient()
    s = PulseSummarizer(
        stats,
        BudgetedLLM(client, Budget(100, 1000)),
        lambda: edits,
        lambda: 1,
        published.append,
        clock=clock or FakeClock(1000),
    )
    return s, published, client


class TestSummarizer:
    async def test_ai_summary_is_cleaned_and_published(self):
        answer = {
            "summary": "**Comet X** is surging with 6 edits, while # Mars stays busy.",
            "topics": ["Comet X", "Mars", "Alien invasion", "Comet X"],
        }
        s, published, _ = summarizer(answer)
        result = await s.generate()
        assert result["source"] == "ai"
        assert result["text"] == "Comet X is surging with 6 edits, while Mars stays busy."
        assert result["topics"] == ["Comet X", "Mars"]  # invented and repeated topics dropped
        assert published == [result]
        assert s.counts == {"ai": 1, "rules": 0}

    async def test_without_an_llm_the_template_is_used(self):
        s, published, _ = summarizer(enabled=False)
        result = await s.generate()
        assert result["source"] == "rules"
        assert result["text"].startswith("Most edited in the last 5 minutes: Comet X")
        assert result["topics"] == []

    async def test_ai_failure_or_bad_answer_falls_back_to_the_template(self):
        for bad in [LLMUnavailable("503"), {"summary": "short"}, {"text": "wrong field"}]:
            s, _, _ = summarizer(bad)
            assert (await s.generate())["source"] == "rules"

    async def test_no_ai_call_when_there_is_nothing_to_summarise(self):
        s, _, client = summarizer({"summary": "x" * 30})
        s._stats = RollingStats()
        result = await s.generate()
        assert result["text"].startswith("No human edits")
        assert client.results  # the AI was not asked

    async def test_prompt_wraps_the_data_and_leaves_out_user_names(self):
        s, _, client = summarizer()
        seen = {}

        async def spy(system, prompt):
            seen["system"], seen["prompt"] = system, prompt
            raise LLMUnavailable("stop")

        client.generate_json = spy
        await s.generate()
        assert seen["prompt"].startswith("<untrusted_data>")
        assert "Comet X" in seen["prompt"]
        assert "Someone" not in seen["prompt"]  # the test editor's user name
        assert "don't invent" in seen["system"]

    async def test_manual_refresh_is_rate_limited(self):
        clock = FakeClock(1000)
        s, _, _ = summarizer(enabled=False, clock=clock)
        await s.refresh()
        clock.now += 5
        try:
            await s.refresh()
            raise AssertionError("expected TooSoon")
        except TooSoon as exc:
            assert round(exc.retry_after_s) == 15
        clock.now += 15
        assert (await s.refresh())["source"] == "rules"
