"""Turn raw recent-change events into clean `Edit` records.

The stream (and the supplied sample) contains messy data. Every rule here is listed
in docs/PLAN.md §4.3 and has a test in tests/test_models.py. Bad events are rejected
with `SkipEvent(reason)` so the caller can count them; nothing here raises anything else.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

# A timestamp above this is in milliseconds (10^11 seconds is the year 5138).
MS_THRESHOLD = 10**11
# How far ahead of the server clock an event may claim to be before it is clamped.
MAX_FUTURE_S = 60
MAX_COMMENT_LEN = 500

COUNTED_TYPES = {"edit", "new"}  # what "an edit" means for stats (log/categorize are not)
# Wikis whose main namespace holds data records or media, not readable articles.
# Wikidata items are titled like "Q1192391", which means nothing on a trending list.
NON_ARTICLE_WIKIS = {"wikidatawiki", "commonswiki"}

# Hosts we will link to. Anything else (or a non-https URL) is not trusted as a link.
TRUSTED_HOST_SUFFIXES = (
    ".wikipedia.org",
    ".wikimedia.org",
    ".wikidata.org",
    ".wiktionary.org",
    ".wikisource.org",
    ".wikiquote.org",
    ".wikibooks.org",
    ".wikinews.org",
    ".wikiversity.org",
    ".wikivoyage.org",
    ".mediawiki.org",
)

# Namespace prefixes for en/fr/de/es. The sample marks some `File:` pages as
# namespace 0, so "is this an article?" also checks the title.
NON_ARTICLE_PREFIXES = {
    # English
    "File", "Image", "Category", "Template", "User", "Talk", "Wikipedia", "Help",
    "Portal", "Draft", "Module", "MediaWiki", "Special", "Media",
    # French
    "Fichier", "Catégorie", "Modèle", "Utilisateur", "Utilisatrice", "Discussion",
    "Wikipédia", "Aide", "Portail", "Projet", "Spécial",
    # German
    "Datei", "Kategorie", "Vorlage", "Benutzer", "Benutzerin", "Diskussion", "Hilfe",
    "Spezial",
    # Spanish
    "Archivo", "Categoría", "Plantilla", "Usuario", "Usuaria", "Discusión", "Ayuda",
    "Anexo", "Especial",
}  # fmt: skip
TALK_SUFFIX = re.compile(r"(?i)(\btalk|^discussion\b|^diskussion\b|^discusión\b)")


class SkipEvent(Exception):  # noqa: N818 (it's a signal, not an error)
    """The event can't be used. `reason` is a short counter name, e.g. "no_timestamp"."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Edit:
    key: str  # unique id used for dedupe (meta.id, or wiki:id)
    id: int | None
    type: str
    wiki: str
    title: str | None
    title_url: str | None
    user: str | None
    user_kind: str  # registered | anonymous | temporary | bot | unknown
    bot: bool
    namespace: int | None
    comment: str
    timestamp: int  # seconds since epoch
    minor: bool
    length_old: int | None
    length_new: int | None
    delta: int | None  # size change in bytes; None when unknown (not 0)
    rev_old: int | None
    rev_new: int | None
    server_url: str | None
    fixes: tuple[str, ...] = field(default=())  # data repairs applied, for counters

    @property
    def counted(self) -> bool:
        """Counts towards edits/min and top pages."""
        return self.type in COUNTED_TYPES and bool(self.title)

    @property
    def is_article(self) -> bool:
        """A readable article: main namespace, a real title, not a data or media wiki."""
        return (
            self.namespace == 0
            and bool(self.title)
            and self.wiki not in NON_ARTICLE_WIKIS
            and not has_namespace_prefix(self.title)
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("fixes")
        data["is_article"] = self.is_article
        return data


def has_namespace_prefix(title: str) -> bool:
    prefix, sep, _ = title.partition(":")
    if not sep:
        return False
    prefix = prefix.strip()
    return prefix in NON_ARTICLE_PREFIXES or bool(TALK_SUFFIX.search(prefix))


def wiki_from_server_name(server_name: str | None) -> str:
    """en.wikipedia.org -> enwiki, de.wiktionary.org -> dewiktionary, commons -> commonswiki."""
    if not server_name:
        return "unknown"
    parts = server_name.lower().split(".")
    if len(parts) < 3:
        return "unknown"
    sub, project = parts[0], parts[1]
    if project in ("wikidata", "mediawiki"):
        return f"{project}wiki"  # www.wikidata.org -> wikidatawiki
    name = f"{sub}wiki" if project in ("wikipedia", "wikimedia") else f"{sub}{project}"
    return name.replace("-", "_")


def user_kind(user: str | None, bot: bool) -> str:
    if bot:
        return "bot"
    if not user:
        return "unknown"
    if user.startswith("~"):  # Wikimedia temporary accounts for logged-out editors
        return "temporary"
    try:
        ipaddress.ip_address(user)
        return "anonymous"
    except ValueError:
        return "registered"


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _timestamp(raw: dict[str, Any], meta: dict[str, Any], now: float) -> tuple[int, list[str]]:
    fixes: list[str] = []
    ts = _int_or_none(raw.get("timestamp"))
    if ts is not None and ts > MS_THRESHOLD:
        ts //= 1000
        fixes.append("ms_timestamp")
    if ts is None or ts <= 0:
        dt = meta.get("dt")
        if not isinstance(dt, str):
            raise SkipEvent("no_timestamp")
        try:
            ts = int(datetime.fromisoformat(dt.replace("Z", "+00:00")).timestamp())
        except ValueError as exc:
            raise SkipEvent("no_timestamp") from exc
        fixes.append("timestamp_from_dt")
    if ts > now + MAX_FUTURE_S:
        ts = int(now)
        fixes.append("future_timestamp")
    return ts, fixes


def _safe_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not ("." + host).endswith(TRUSTED_HOST_SUFFIXES):
        return None
    return url


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value != "" else None


def normalize(raw: Any, now: float) -> Edit:
    """Validate and clean one decoded event. `now` is the server clock in seconds."""
    if not isinstance(raw, dict):
        raise SkipEvent("not_an_object")
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    if meta.get("domain") == "canary":  # Wikimedia's stream health-check events
        raise SkipEvent("canary")

    event_type = _str_or_none(raw.get("type"))
    if event_type is None:
        raise SkipEvent("no_type")

    fixes: list[str] = []
    timestamp, ts_fixes = _timestamp(raw, meta, now)
    fixes += ts_fixes

    server_name = _str_or_none(raw.get("server_name"))
    wiki = _str_or_none(raw.get("wiki"))
    if wiki is None:
        wiki = wiki_from_server_name(server_name)
        fixes.append("wiki_from_server_name")

    rc_id = _int_or_none(raw.get("id"))
    if isinstance(meta.get("id"), str) and meta["id"]:
        key = meta["id"]
    elif rc_id is not None:
        key = f"{wiki}:{rc_id}"  # rc ids are only unique within one wiki
        fixes.append("key_from_rc_id")
    else:
        raise SkipEvent("no_id")

    title = _str_or_none(raw.get("title"))
    server_url = _safe_url(raw.get("server_url"))
    title_url = _safe_url(raw.get("title_url"))
    if title_url is None and title and server_url:
        title_url = f"{server_url}/wiki/{quote(title.replace(' ', '_'))}"

    user = _str_or_none(raw.get("user"))
    bot = raw.get("bot") is True
    comment = raw.get("comment") if isinstance(raw.get("comment"), str) else ""

    length = raw.get("length") if isinstance(raw.get("length"), dict) else {}
    length_old = _int_or_none(length.get("old"))
    length_new = _int_or_none(length.get("new"))
    revision = raw.get("revision") if isinstance(raw.get("revision"), dict) else {}

    return Edit(
        key=key,
        id=rc_id,
        type=event_type,
        wiki=wiki,
        title=title,
        title_url=title_url,
        user=user,
        user_kind=user_kind(user, bot),
        bot=bot,
        namespace=_int_or_none(raw.get("namespace")),
        comment=comment[:MAX_COMMENT_LEN],
        timestamp=timestamp,
        minor=raw.get("minor") is True,
        length_old=length_old,
        length_new=length_new,
        delta=(length_new - length_old)
        if length_old is not None and length_new is not None
        else None,
        rev_old=_int_or_none(revision.get("old")),
        rev_new=_int_or_none(revision.get("new")),
        server_url=server_url,
        fixes=tuple(fixes),
    )


def parse_event(payload: str, now: float) -> Edit:
    """Decode a JSON payload (one stream message or one JSONL line) and normalize it."""
    try:
        raw = json.loads(payload)
    except (json.JSONDecodeError, TypeError) as exc:
        raise SkipEvent("malformed") from exc
    return normalize(raw, now)


class Deduper:
    """Remembers the last `max_size` keys; `seen(key)` is True for a repeat."""

    def __init__(self, max_size: int = 50_000) -> None:
        self._max_size = max_size
        self._keys: OrderedDict[str, None] = OrderedDict()

    def seen(self, key: str) -> bool:
        if key in self._keys:
            self._keys.move_to_end(key)
            return True
        self._keys[key] = None
        if len(self._keys) > self._max_size:
            self._keys.popitem(last=False)
        return False

    def __len__(self) -> int:
        return len(self._keys)
