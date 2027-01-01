"""The computer comes for its work, and its answers arrive whatever the line does."""

import asyncio

import httpx
import pytest

from branch_monkey_mcp.cerver_connect_transport import work


class Cerver:
    """Hands out jobs, and can fail the next requests."""

    def __init__(self, jobs=()):
        self.jobs, self.asks, self.answers, self.drop, self.fail_ask, self.fail_done = list(jobs), [], {}, [], 0, 0

    def __call__(self, request):
        import json
        b = json.loads(request.content)
        if request.url.path == "/v2/work/next":
            self.asks.append(b)
            if self.fail_ask:
                self.fail_ask -= 1
                return httpx.Response(500)
            jobs, self.jobs = self.jobs, []
            drop, self.drop = self.drop, []
            return httpx.Response(200, json={"jobs": jobs, "drop": drop})
        if self.fail_done:
            self.fail_done -= 1
            raise httpx.ConnectError("cut off")
        self.answers[b["id"]] = b["answer"]
        return httpx.Response(200, json={"accepted": True})


@pytest.fixture
def taker(monkeypatch):
    def make(cerver, run):
        real = httpx.AsyncClient
        monkeypatch.setattr(work.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(cerver), **k))
        monkeypatch.setattr(work, "ASK_EVERY", 0.05)
        monkeypatch.setattr(work, "STARTED", set())
        monkeypatch.setattr(work, "ASK_EVERY_WORKING", 0.03)
        monkeypatch.setattr(work, "AFTER_A_MISS", (0.01,))
        return work.WorkTaker(cerver_url="https://c", api_token="t", compute_id="mini", run=run)
    return make


async def during(t, true, seconds=3):
    task = asyncio.create_task(t.run())
    try:
        for _ in range(int(seconds * 100)):
            if true():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("it didn't happen in time")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def job(i, **k):
    return {"id": i, "method": "POST", "path": "/x", "timeout_ms": 1000, **k}


async def ok(j):
    return {"status": 200, "body": j["id"]}


def test_takes_work_and_sends_the_answer(taker):
    c = Cerver([job("r1"), job("q_1")])
    asyncio.run(during(taker(c, ok), lambda: len(c.answers) == 2))
    assert c.answers["r1"] == {"status": 200, "headers": {}, "body": "r1"}


def test_an_answer_is_sent_until_cerver_has_it_and_held_until_then(taker):
    c = Cerver([job("r1")])
    c.fail_done = 5
    ran = []

    async def once(j):
        ran.append(j["id"])
        return {"status": 200, "body": 1}

    asyncio.run(during(taker(c, once), lambda: "r1" in c.answers))
    assert ran == ["r1"]


def test_says_what_it_holds_and_how_many_questions_fit(taker):
    c = Cerver([job("q_1"), job("r1")])
    stay = {}

    async def slow(j):
        await stay.setdefault("e", asyncio.Event()).wait()

    asyncio.run(during(taker(c, slow), lambda: len(c.asks) > 2))
    assert set(c.asks[-1]["holding"]) == {"q_1", "r1"}
    assert c.asks[-1]["room"] == work.QUESTIONS_AT_ONCE - 1
    assert [a["n"] for a in c.asks] == list(range(1, len(c.asks) + 1))


def test_a_dropped_job_is_stopped_and_not_answered(taker):
    c = Cerver([job("q_1")])
    stopped = []

    async def slow(j):
        c.drop = ["q_1"]
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            stopped.append(1)
            raise

    asyncio.run(during(taker(c, slow), lambda: stopped and c.asks[-1]["holding"] == []))
    assert c.answers == {}


def test_keeps_asking_when_cerver_is_down(taker):
    c = Cerver([job("r1")])
    c.fail_ask = 4
    asyncio.run(during(taker(c, ok), lambda: "r1" in c.answers))


def test_a_failing_job_is_an_answer_too(taker):
    c = Cerver([job("r1")])

    async def bad(j):
        raise RuntimeError("no disk")

    asyncio.run(during(taker(c, bad), lambda: "r1" in c.answers))
    assert c.answers["r1"]["status"] == 500 and c.answers["r1"]["body"] == {"error": "no disk"}


def test_the_bell_makes_it_ask_now(taker, monkeypatch):
    c = Cerver()
    t = taker(c, ok)
    monkeypatch.setattr(work, "ASK_EVERY", 60)

    async def go():
        task = asyncio.create_task(t.run())
        await asyncio.sleep(0.05)
        assert len(c.asks) == 1
        t.ring()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert len(c.asks) == 2


def test_only_a_question_for_claude_is_taken_as_a_question():
    from fastapi import HTTPException
    from branch_monkey_mcp.bridge_and_local_actions.routes.cerver_provider import QuestionRequest, answer_question

    with pytest.raises(HTTPException) as e:
        asyncio.run(answer_question(QuestionRequest(command="rm -rf /tmp/x")))
    assert e.value.status_code == 400
