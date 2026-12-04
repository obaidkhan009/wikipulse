"""Every data rule in docs/PLAN.md §4.3, checked against the real sample lines."""

import json
from collections import Counter
from functools import cache
from pathlib import Path

import pytest

from app.models import (
    Deduper,
    SkipEvent,
    has_namespace_prefix,
    normalize,
    parse_event,
    user_kind,
    wiki_from_server_name,
)

SAMPLE = Path(__file__).parent / "data" / "sample_events.jsonl"
NOW = 1_800_000_000.0  # after every sample timestamp (Nov 2026), so nothing is clamped


@cache
def lines() -> list[str]:
    return SAMPLE.read_text(encoding="utf-8").splitlines()


def line(n: int) -> str:
    """Sample line n, counted from 1 like an editor does."""
    return lines()[n - 1]


def edit_at(n: int):
    return parse_event(line(n), NOW)


def base(**overrides):
    raw = {
        "meta": {"id": "abc", "dt": "2026-11-18T10:00:00Z", "domain": "en.wikipedia.org"},
        "id": 1,
        "type": "edit",
        "namespace": 0,
        "title": "Mars",
        "title_url": "https://en.wikipedia.org/wiki/Mars",
        "comment": "fix",
        "timestamp": 1794996000,
        "user": "Someone",
        "bot": False,
        "server_url": "https://en.wikipedia.org",
        "server_name": "en.wikipedia.org",
        "wiki": "enwiki",
        "length": {"old": 100, "new": 150},
        "revision": {"old": 10, "new": 11},
    }
    raw.update(overrides)
    return raw


class TestSampleQuirks:
    def test_file_uses_crlf_line_endings_and_they_are_handled(self):
        assert SAMPLE.read_bytes().count(b"\r\n") == 2000
        assert edit_at(1).title == "Mars"  # a trailing \r doesn't break parsing

    def test_malformed_json_line_875(self):
        with pytest.raises(SkipEvent) as exc:
            edit_at(875)
        assert exc.value.reason == "malformed"

    def test_millisecond_timestamp_line_49(self):
        raw = json.loads(line(49))
        assert raw["timestamp"] > 10**11
        edit = edit_at(49)
        assert edit.timestamp == raw["timestamp"] // 1000
        assert "ms_timestamp" in edit.fixes

    @pytest.mark.parametrize(
        ("n", "expected"),
        [
            (813, "2026-11-18T10:04:31Z"),
            (1211, "2026-11-18T10:06:30Z"),
            (1669, "2026-11-18T10:08:59Z"),
        ],
    )
    def test_missing_timestamp_uses_meta_dt(self, n, expected):
        from datetime import datetime

        edit = edit_at(n)
        assert edit.timestamp == int(datetime.fromisoformat(expected).timestamp())
        assert "timestamp_from_dt" in edit.fixes

    def test_event_without_meta_line_1974_uses_wiki_and_rc_id_as_key(self):
        edit = edit_at(1974)
        assert edit.key == "enwiki:176201941"
        assert edit.timestamp == 1794996706

    def test_missing_wiki_line_986_is_derived_from_server_name(self):
        edit = edit_at(986)
        assert edit.wiki == "enwiki"
        assert "wiki_from_server_name" in edit.fixes

    @pytest.mark.parametrize("n", [226, 1104, 1347])
    def test_missing_title_is_kept_but_not_counted(self, n):
        edit = edit_at(n)
        assert edit.title is None
        assert edit.counted is False
        assert edit.is_article is False

    @pytest.mark.parametrize("n", [395, 1777])
    def test_missing_user(self, n):
        edit = edit_at(n)
        assert edit.user is None
        assert edit.user_kind in ("unknown", "bot")

    def test_missing_bot_flag_line_1894_means_not_a_bot(self):
        assert edit_at(1894).bot is False

    def test_missing_comment_line_82_becomes_empty_string(self):
        assert edit_at(82).comment == ""

    def test_edit_without_length_line_650_has_unknown_size_change(self):
        edit = edit_at(650)
        assert edit.length_old is None and edit.length_new is None
        assert edit.delta is None  # unknown, not zero
        assert edit.rev_new == 10000644  # revision info still kept

    def test_file_page_marked_namespace_0_is_not_an_article(self):
        edit = edit_at(3)
        assert edit.namespace == 0
        assert edit.title.startswith("File:")
        assert edit.is_article is False

    def test_wikidata_items_and_commons_files_are_not_articles(self):
        assert normalize(base(wiki="wikidatawiki", title="Q42"), NOW).is_article is False
        assert normalize(base(wiki="commonswiki", title="Sunset.jpg"), NOW).is_article is False
        assert normalize(base(wiki="enwiki", title="Mars"), NOW).is_article is True

    def test_log_events_are_kept_but_not_counted(self):
        edit = edit_at(1)
        assert edit.type == "log"
        assert edit.counted is False

    def test_unicode_is_preserved_line_470(self):
        assert "café" in edit_at(470).comment

    @pytest.mark.parametrize("n", [171, 1064, 1173, 1209, 1730])
    def test_injection_and_xss_comments_are_kept_verbatim_as_data(self, n):
        raw = json.loads(line(n))
        assert edit_at(n).comment == raw["comment"]

    def test_duplicates_lines_56_and_127_share_a_key(self):
        a, b = edit_at(56), edit_at(127)
        assert a.key == b.key
        dedupe = Deduper()
        assert dedupe.seen(a.key) is False
        assert dedupe.seen(b.key) is True


class TestWholeSample:
    """Totals the rest of the app (and its tests) can rely on. See docs/PLAN.md §4.3."""

    def test_totals_after_cleaning_and_dedupe(self):
        dedupe = Deduper()
        types: Counter[str] = Counter()
        pages: Counter[tuple[str, str]] = Counter()
        skipped: Counter[str] = Counter()
        duplicates = 0
        for text in lines():
            try:
                edit = parse_event(text, NOW)
            except SkipEvent as skip:
                skipped[skip.reason] += 1
                continue
            if dedupe.seen(edit.key):
                duplicates += 1
                continue
            types[edit.type] += 1
            if edit.counted:
                pages[(edit.wiki, edit.title)] += 1

        assert skipped == {"malformed": 1}
        assert duplicates == 30
        assert sum(types.values()) == 1969
        assert types == {"edit": 1495, "new": 239, "log": 158, "categorize": 77}
        # 179, not 178: line 986 has no `wiki` but is an enwiki edit (derived from server_name).
        assert pages.most_common(1) == [(("enwiki", "Artificial intelligence"), 179)]


class TestRules:
    def test_future_timestamp_is_clamped_to_now(self):
        edit = normalize(base(timestamp=int(NOW) + 3600), NOW)
        assert edit.timestamp == int(NOW)
        assert "future_timestamp" in edit.fixes

    def test_small_clock_skew_is_allowed(self):
        assert normalize(base(timestamp=int(NOW) + 30), NOW).timestamp == int(NOW) + 30

    def test_no_timestamp_and_no_dt_is_skipped(self):
        with pytest.raises(SkipEvent) as exc:
            normalize(base(timestamp=None, meta={"id": "x"}), NOW)
        assert exc.value.reason == "no_timestamp"

    def test_boolean_timestamp_is_not_a_number(self):
        edit = normalize(base(timestamp=True), NOW)
        assert "timestamp_from_dt" in edit.fixes

    def test_canary_events_are_skipped(self):
        with pytest.raises(SkipEvent) as exc:
            normalize(base(meta={"id": "c", "domain": "canary"}), NOW)
        assert exc.value.reason == "canary"

    @pytest.mark.parametrize("payload", ["[1, 2]", '"text"', "null"])
    def test_non_object_json_is_skipped(self, payload):
        with pytest.raises(SkipEvent):
            parse_event(payload, NOW)

    def test_no_id_anywhere_is_skipped(self):
        with pytest.raises(SkipEvent) as exc:
            normalize(base(meta={"dt": "2026-11-18T10:00:00Z"}, id=None), NOW)
        assert exc.value.reason == "no_id"

    def test_size_change(self):
        assert normalize(base(), NOW).delta == 50
        new_page = normalize(base(type="new", length={"new": 500}), NOW)
        assert new_page.delta is None and new_page.length_new == 500

    def test_untrusted_link_is_replaced_with_one_built_from_the_title(self):
        edit = normalize(base(title_url="javascript:alert(1)", title="Côte d'Ivoire"), NOW)
        assert edit.title_url == "https://en.wikipedia.org/wiki/C%C3%B4te_d%27Ivoire"

    def test_link_to_another_site_is_dropped(self):
        edit = normalize(base(title_url="https://evil.example/wiki/Mars", server_url=None), NOW)
        assert edit.title_url is None

    def test_long_comment_is_truncated(self):
        assert len(normalize(base(comment="x" * 5000), NOW).comment) == 500

    def test_to_dict_is_json_ready_and_keeps_starter_fields(self):
        data = normalize(base(), NOW).to_dict()
        json.dumps(data)
        for field in ("title", "wiki", "user", "comment"):  # used by the starter LiveFeed
            assert field in data
        assert data["is_article"] is True
        assert "fixes" not in data


@pytest.mark.parametrize(
    ("user", "bot", "kind"),
    [
        ("ExampleEditor1", False, "registered"),
        ("ExampleBot1", True, "bot"),
        ("203.0.113.5", False, "anonymous"),
        ("2001:db8::1", False, "anonymous"),
        ("~2026-12345-67", False, "temporary"),
        (None, False, "unknown"),
        ("999.1.1.1", False, "registered"),  # not a valid IP
    ],
)
def test_user_kind(user, bot, kind):
    assert user_kind(user, bot) == kind


@pytest.mark.parametrize(
    ("server", "wiki"),
    [
        ("en.wikipedia.org", "enwiki"),
        ("zh-yue.wikipedia.org", "zh_yuewiki"),
        ("de.wiktionary.org", "dewiktionary"),
        ("commons.wikimedia.org", "commonswiki"),
        ("www.wikidata.org", "wikidatawiki"),
        ("www.mediawiki.org", "mediawikiwiki"),
        ("meta.wikimedia.org", "metawiki"),
        (None, "unknown"),
        ("localhost", "unknown"),
    ],
)
def test_wiki_from_server_name(server, wiki):
    assert wiki_from_server_name(server) == wiki


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("File:Solar.png", True),
        ("User talk:Someone", True),
        ("Catégorie:Lemmes en allemand", True),
        ("Diskussion:Berlin", True),
        ("Star Wars: Episode IV", False),
        ("Mars", False),
    ],
)
def test_namespace_prefix(title, expected):
    assert has_namespace_prefix(title) is expected


def test_deduper_forgets_oldest_keys_when_full():
    dedupe = Deduper(max_size=2)
    for key in ("a", "b", "c"):
        dedupe.seen(key)
    assert len(dedupe) == 2
    assert dedupe.seen("a") is False  # forgotten, so treated as new
