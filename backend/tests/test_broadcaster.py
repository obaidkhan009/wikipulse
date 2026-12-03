import asyncio

from app.broadcaster import Client, Hub


class FakeWebSocket:
    def __init__(self, fail=False, delay=0.0):
        self.sent = []
        self.fail = fail
        self.delay = delay

    async def accept(self):
        pass

    async def send_json(self, message):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("socket closed")
        self.sent.append(message)


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_broadcast_reaches_every_client():
    hub = Hub()
    a, b = FakeWebSocket(), FakeWebSocket()
    ca, cb = await hub.connect(a), await hub.connect(b)
    hub.broadcast({"n": 1})
    await settle()
    assert a.sent == [{"n": 1}] and b.sent == [{"n": 1}]
    await hub.close_all()
    assert hub.client_count == 0
    assert ca.task.done() and cb.task.done()


async def test_dead_client_is_removed_and_others_still_receive():
    hub = Hub()
    dead, alive = FakeWebSocket(fail=True), FakeWebSocket()
    await hub.connect(dead)
    await hub.connect(alive)
    hub.broadcast({"n": 1})
    await settle()
    assert hub.client_count == 1
    hub.broadcast({"n": 2})
    await settle()
    assert alive.sent == [{"n": 1}, {"n": 2}]
    await hub.close_all()


async def test_slow_client_does_not_block_fast_client():
    hub = Hub()
    slow, fast = FakeWebSocket(delay=10), FakeWebSocket()
    await hub.connect(slow)
    await hub.connect(fast)
    for n in range(3):
        hub.broadcast({"n": n})
    await settle()
    assert [m["n"] for m in fast.sent] == [0, 1, 2]
    assert slow.sent == []
    await hub.close_all()


def test_full_queue_drops_oldest_message():
    client = Client(ws=None, queue_size=2)
    for n in range(4):
        client.offer(n)
    assert client.dropped == 2
    assert [client.queue.get_nowait(), client.queue.get_nowait()] == [2, 3]
