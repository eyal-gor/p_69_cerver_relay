"""The real relay against the gateway's real queue: every job starts at most once.

Needs bun and the gateway's code: CERVER_GATEWAY=<path to api/cerver-api>.
"""

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from branch_monkey_mcp.cerver_connect_transport import work

GATEWAY = Path(os.environ.get("CERVER_GATEWAY") or Path(__file__).parents[2] / "p_75_cerver_ai" / "api" / "cerver-api")
SERVER = GATEWAY / "test" / "queue-server.ts"
pytestmark = pytest.mark.skipif(not (SERVER.exists() and shutil.which("bun")), reason="the gateway's code or bun isn't here")
LOST = "its answer was lost"


@pytest.fixture
def cerver():
    p = subprocess.Popen(["bun", str(SERVER)], stdout=subprocess.PIPE, text=True)
    try:
        yield f"http://127.0.0.1:{int(p.stdout.readline())}"
    finally:
        p.kill()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(work, "STARTED", set())
    monkeypatch.setattr(work, "ASK_EVERY", 0.05)
    monkeypatch.setattr(work, "ASK_EVERY_WORKING", 0.03)
    monkeypatch.setattr(work, "AFTER_A_MISS", (0.02,))


class Computer:
    def __init__(self, url, run=None, name="mini"):
        self.ran = []

        async def one(job):
            self.ran.append(job["id"])
            return await run(job) if run else {"status": 200, "body": "fine"}
        self.taker = work.WorkTaker(cerver_url=url, api_token="t", compute_id=name, run=one)

    async def __aenter__(self):
        self.task = asyncio.create_task(self.taker.run())
        await asyncio.sleep(0.15)  # it has asked once, so Cerver knows it is there
        return self

    async def __aexit__(self, *_):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


async def post(url, path, body=None):
    async with httpx.AsyncClient(timeout=20) as h:
        return (await h.post(url + path, json=body or {})).json()


def once(url, kind, run=None, fail=None):
    """One job through both. What the caller got, and how often it started."""
    async def go():
        async with Computer(url, run) as c:
            if fail:
                await post(url, "/fail", fail)
            got = await (post(url, "/command", {"computer": "mini"}) if kind == "command" else post(url, "/question", {"among": ["mini"]}))
            await asyncio.sleep(0.4)  # time to do it again, if it would
            assert c.taker.tasks == {} and c.taker.lost == set()
            return got, len(c.ran)
    return asyncio.run(go())


kinds = pytest.mark.parametrize("kind", ["command", "question"])
body = lambda got: (got.get("answer") or got).get("body")


@kinds
@pytest.mark.parametrize("code", [401, 403, 404, 408, 429, 500, 502, 503])
def test_refused_for_now_is_kept_and_sent_again(cerver, kind, code):
    got, ran = once(cerver, kind, fail={"path": "/v2/work/done", "code": code, "times": 4})
    assert body(got) == "fine" and ran == 1


@kinds
@pytest.mark.parametrize("code", [400, 413, 422])
def test_an_answer_that_is_refused_becomes_a_short_error(cerver, kind, code):
    got, ran = once(cerver, kind, fail={"path": "/v2/work/done", "code": code, "times": 1})
    assert str(code) in body(got)["error"] and ran == 1


@kinds
@pytest.mark.parametrize("code", [400, 413, 422])
def test_when_the_short_one_is_refused_too_it_fails_as_lost(cerver, kind, code):
    got, ran = once(cerver, kind, fail={"path": "/v2/work/done", "code": code, "times": 99})
    assert LOST in got["error"] and ran == 1


@kinds
@pytest.mark.parametrize("bad", ["\ud800", float("nan")])
def test_an_answer_that_cant_be_sent_becomes_a_short_error(cerver, kind, bad):
    async def run(_):
        return {"status": 200, "body": bad}
    got, ran = once(cerver, kind, run)
    assert "couldn't be delivered" in body(got)["error"] and ran == 1


@kinds
def test_giving_up_on_an_answer_fails_as_lost(cerver, kind, monkeypatch):
    monkeypatch.setattr(work, "GIVE_UP_ANSWER_AFTER", 0.2)
    got, ran = once(cerver, kind, fail={"path": "/v2/work/done", "code": 403, "times": 9999})
    assert LOST in got["error"] and ran == 1


@kinds
@pytest.mark.parametrize("after", [False, True])
def test_the_answer_is_cut_off_on_the_way(cerver, kind, after):
    got, ran = once(cerver, kind, fail={"path": "/v2/work/done", "code": 0, "times": 3, "after": after})
    assert body(got) == "fine" and ran == 1


@kinds
@pytest.mark.parametrize("code", [0, 500])
def test_the_job_itself_is_lost_on_the_way(cerver, kind, code):
    """Cerver handed it out, the computer never got it: it comes again, and starts once."""
    got, ran = once(cerver, kind, fail={"path": "/v2/work/next", "code": code, "times": 3, "after": True})
    assert body(got) == "fine" and ran == 1
    assert len(asyncio.run(post(cerver, "/handed"))) > 1


def test_a_restart_in_the_middle_fails_a_command_and_never_runs_it_again(cerver):
    async def slow(_):
        await asyncio.sleep(30)

    async def go():
        async with Computer(cerver, slow) as before:
            asked = asyncio.create_task(post(cerver, "/command", {"computer": "mini"}))
            while not before.ran:
                await asyncio.sleep(0.01)
        work.STARTED.clear()  # a new program remembers nothing
        async with Computer(cerver) as after:
            got = await asyncio.wait_for(asked, 5)
            await asyncio.sleep(0.4)
            return got, len(before.ran), len(after.ran)
    got, before, after = asyncio.run(go())
    assert "restarted on the computer" in got["error"] and (before, after) == (1, 0)


def test_a_question_moves_to_another_computer_but_never_back_to_one_that_started_it(cerver):
    async def slow(_):
        await asyncio.sleep(30)

    async def go():
        async with Computer(cerver, name="air") as air:
            async with Computer(cerver, slow) as mini:
                asked = asyncio.create_task(post(cerver, "/question", {"among": ["mini", "air"]}))
                while not mini.ran:
                    await asyncio.sleep(0.01)
            async with Computer(cerver) as again:  # same program, new connection
                got = await asyncio.wait_for(asked, 8)
                return got, mini.ran, again.ran, air.ran
    got, mini, again, air = asyncio.run(go())
    assert again == [] and len(mini) == 1 and len(air) <= 1
    assert LOST in got.get("error", "") or got["computer"] == "air"


def test_a_lost_project_list_never_empties_the_computers(cerver, tmp_path, monkeypatch):
    """The real list code on both sides, with the page used before the computer is back."""
    import json
    from branch_monkey_mcp.computer_runtime import agent_policy, cloud_projects as cp, project_scope
    for d in ("shop", "blog", "new", "later"):
        (tmp_path / "Code" / d).mkdir(parents=True)
    f = tmp_path / ".cerver" / "projects.json"
    f.parent.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(project_scope, "PROJECTS_FILE", str(f))
    monkeypatch.setattr(cp, "SYNCED_FILE", str(f.parent / "synced.json"))
    monkeypatch.setattr(agent_policy, "RULES_FILE", str(tmp_path / "none"))
    monkeypatch.setattr(agent_policy, "POLICY_FILE", str(tmp_path / "none2"))

    def send(path, body):
        r = httpx.post(cerver + path, json=body, timeout=10)
        r.raise_for_status()
        return r.json()

    def sync():
        return cp.sync(lambda b: send("/v2/project-folders/sync", {"compute_id": "mini", **b}), lambda listed: ({}, []))

    def page(project, *folders):
        send("/page", {"computer": "mini", "project": project, "folders": list(folders)})
    f.write_text(json.dumps({"shop": "~/Code/shop", "blog": "~/Code/blog"}))
    for used_first in (0, 1, 3):
        send("/forget", {})
        for _ in range(used_first):
            page("new", "~/Code/new")
        sync()
        sync()
        got = json.loads(f.read_text())
        assert set(got) == {"shop", "blog"} | ({"new"} if used_first else set())
    page("blog")
    page("later", "~/Code/later")
    sync()
    assert set(json.loads(f.read_text())) == {"shop", "new", "later"}
