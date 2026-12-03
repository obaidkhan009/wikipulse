import asyncio

import httpx
import pytest

from app.sources import LiveSource, SSEParser


def parse_all(lines):
    parser = SSEParser()
    return [m for m in (parser.feed(line) for line in lines) if m is not None]


class TestSSEParser:
    def test_single_message(self):
        [msg] = parse_all(["id: 1", 'data: {"a": 1}', ""])
        assert msg.data == '{"a": 1}'
        assert msg.id == "1"

    def test_multi_line_data_is_joined_with_newlines(self):
        [msg] = parse_all(["data: line one", "data: line two", ""])
        assert msg.data == "line one\nline two"

    def test_comments_and_keepalives_are_ignored(self):
        assert parse_all([":ok", ": keep-alive", ""]) == []

    def test_crlf_is_stripped(self):
        [msg] = parse_all(['data: {"a": 1}\r', "\r"])
        assert msg.data == '{"a": 1}'

    def test_only_one_leading_space_is_removed(self):
        [msg] = parse_all(["data:  two spaces", "data:none", ""])
        assert msg.data == " two spaces\nnone"

    def test_event_field_and_unknown_fields(self):
        [msg] = parse_all(["event: message", "retry: 1000", "foo: bar", "data: x", ""])
        assert msg.event == "message"
        assert msg.data == "x"

    def test_blank_line_without_data_dispatches_nothing(self):
        assert parse_all(["", "", "id: 5", ""]) == []

    def test_id_carries_over_to_later_messages(self):
        msgs = parse_all(["id: 7", "data: a", "", "data: b", ""])
        assert [m.id for m in msgs] == ["7", "7"]


def sse_body(*events):
    """Build a Wikimedia-style SSE body from (id, data) pairs."""
    parts = [":ok\n\n"]
    for event_id, data in events:
        parts.append(f"event: message\nid: {event_id}\ndata: {data}\n\n")
    return "".join(parts).encode()


async def take(agen, n):
    out = []
    async for item in agen:
        out.append(item)
        if len(out) == n:
            break
    await agen.aclose()
    return out


class TestLiveSource:
    async def test_reads_messages_and_reconnects_with_last_event_id(self):
        requests = []
        responses = [
            httpx.Response(200, content=sse_body(("id-1", '{"n": 1}'), ("id-2", '{"n": 2}'))),
            httpx.Response(503),
            httpx.Response(200, content=sse_body(("id-3", '{"n": 3}'))),
        ]

        def handler(request):
            requests.append(request)
            return responses.pop(0)

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            source = LiveSource(
                client,
                "https://example.test/stream",
                "WikiPulse-test/1.0",
                min_backoff=1,
                max_backoff=30,
                sleep=fake_sleep,
            )
            got = await take(source.messages(), 3)

        assert got == ['{"n": 1}', '{"n": 2}', '{"n": 3}']
        assert requests[0].headers["User-Agent"] == "WikiPulse-test/1.0"
        assert "Last-Event-ID" not in requests[0].headers
        # Both reconnects resume from the last id seen.
        assert requests[1].headers["Last-Event-ID"] == "id-2"
        assert requests[2].headers["Last-Event-ID"] == "id-2"
        # Normal close -> 1s; after the 503 the wait doubles to 2s.
        assert sleeps == [1, 2]
        assert source.status.connects == 2
        assert source.status.reconnects == 2
        assert source.status.last_error is None  # cleared after a good reconnect

    async def test_backoff_is_capped_and_errors_are_recorded(self):
        def handler(request):
            raise httpx.ConnectError("network down", request=request)

        sleeps = []

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 7:
                raise asyncio.CancelledError

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            source = LiveSource(
                client,
                "https://example.test/stream",
                "ua",
                min_backoff=1,
                max_backoff=30,
                sleep=fake_sleep,
            )
            with pytest.raises(asyncio.CancelledError):
                await take(source.messages(), 1)

        assert sleeps == [1, 2, 4, 8, 16, 30, 30]
        assert source.status.connected is False
        assert "ConnectError" in source.status.last_error
