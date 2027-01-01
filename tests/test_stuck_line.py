"""A line that is open but dead is noticed, and replaced without anyone's help."""

import asyncio
import json

import pytest
import websockets

from branch_monkey_mcp.cerver_connect_transport import client


class Gateway:
    """A small gateway. A deaf line stays open, answers the websocket's own
    pings and delivers questions, but drops everything the computer sends."""

    def __init__(self, deaf=(), miss=0):
        self.lines, self.deaf, self.miss, self.answers, self.pings = [], set(deaf), miss, {}, 0

    async def handle(self, ws):
        n = len(self.lines)
        self.lines.append(ws)
        await ws.send(json.dumps({"type": "connected", "compute_id": "c"}))
        async for raw in ws:
            m = json.loads(raw)
            if n in self.deaf:
                continue
            if m["type"] == "ping":
                self.pings += 1
                if self.miss:
                    self.miss -= 1
                    continue
                await ws.send(json.dumps({"type": "pong"}))
            elif m["type"] == "response":
                self.answers[m["request_id"]] = m

    async def start(self, port=0):
        self.server = await websockets.serve(self.handle, "127.0.0.1", port)
        return self.server.sockets[0].getsockname()[1]

    async def ask(self, rid):
        await self.lines[-1].send(json.dumps({"type": "request", "request_id": rid, "path": "/health"}))
        await until(lambda: rid in self.answers)


async def until(true, seconds=5):
    for _ in range(int(seconds * 100)):
        if true():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it didn't happen in time")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(client, "LINE_CHECK_EVERY", 0.05)
    monkeypatch.setattr(client, "LINE_CHECK_WAIT", 0.15)
    monkeypatch.setattr(client, "INITIAL_RECONNECT_DELAY", 0.05)

    async def local(port, request):
        return {"status": 200, "headers": {}, "body": {"ok": True}}
    monkeypatch.setattr(client, "execute_local_request", local)


def with_relay(gateway, test):
    async def go():
        port = await gateway.start()
        t = client.CerverConnectTransport(cerver_url=f"http://127.0.0.1:{port}", api_token="k", compute_id="c", local_port=1)
        task = asyncio.create_task(t.run())
        try:
            await until(lambda: gateway.lines)
            await test(port)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            gateway.server.close()
    asyncio.run(go())


def test_an_open_but_dead_line_is_replaced():
    g = Gateway(deaf=[0])

    async def test(_):
        await g.lines[0].send(json.dumps({"type": "request", "request_id": "lost", "path": "/health"}))
        await until(lambda: len(g.lines) == 2)
        assert "lost" not in g.answers
        await g.ask("after")
    with_relay(g, test)


def test_it_keeps_trying_when_the_new_line_is_dead_too():
    g = Gateway(deaf=[0, 1])

    async def test(_):
        await until(lambda: len(g.lines) == 3)
        await g.ask("after")
    with_relay(g, test)


def test_after_a_gateway_deploy_it_comes_back():
    g = Gateway()

    async def test(port):
        await g.ask("before")
        g.server.close()
        await g.server.wait_closed()
        await asyncio.sleep(0.2)
        await g.start(port)
        await until(lambda: len(g.lines) == 2)
        await g.ask("after")
    with_relay(g, test)


def test_a_line_that_works_is_left_alone_and_one_late_answer_is_forgiven():
    g = Gateway(miss=1)

    async def test(_):
        await until(lambda: g.pings > 6)
        await g.ask("still here")
        assert len(g.lines) == 1
    with_relay(g, test)


def test_messages_dont_depend_on_earlier_ones():
    g = Gateway()

    async def test(_):
        assert g.lines[0].protocol.extensions == []
    with_relay(g, test)
