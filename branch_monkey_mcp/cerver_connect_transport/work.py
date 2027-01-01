"""
Coming for the work, instead of waiting for it on a line.

This computer asks Cerver "is there work?" in a plain HTTPS request, tells it
which jobs it is working on, and gets new ones. Each time it asks, it keeps its
jobs for another minute. The answer goes back in a request of its own, and is
sent again until Cerver has it. So no line can swallow it.

The line (client.py) only rings: "ask now". Without it the computer still asks
every 20 seconds.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List

import httpx

ASK_EVERY = 20.0          # nothing to do
ASK_EVERY_WORKING = 15.0  # a job is ours for 60 s from the last time we asked
ASK_TIMEOUT = 15.0
ASK_OLD_CERVER = 60.0
AFTER_A_MISS = (1.0, 2.0, 5.0, 10.0)
# Questions for the owner's Claude at the same time. Sessions aren't counted.
QUESTIONS_AT_ONCE = 3
GIVE_UP_ANSWER_AFTER = 30 * 60.0

Run = Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]


class WorkTaker:
    def __init__(self, *, cerver_url: str, api_token: str, compute_id: str, run: Run):
        self.url = cerver_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_token}"}
        self.compute_id = compute_id
        self.run_job = run
        # New at every start: Cerver then knows the earlier start's jobs are gone.
        self.boot = uuid.uuid4().hex
        self.n = 0
        self.tasks: Dict[str, asyncio.Task] = {}
        self._bell = asyncio.Event()

    def ring(self) -> None:
        self._bell.set()

    async def run(self) -> None:
        misses = 0
        async with httpx.AsyncClient(headers=self.headers, timeout=ASK_TIMEOUT) as http:
            try:
                while True:
                    # Cleared before asking: a ring during the question counts.
                    self._bell.clear()
                    try:
                        await self._ask(http)
                        if misses:
                            print("[Cerver] Work: Cerver answers again")
                        misses = 0
                        wait = ASK_EVERY_WORKING if self.tasks else ASK_EVERY
                    except (httpx.HTTPError, ValueError) as exc:
                        if not misses:
                            print(f"[Cerver] Work: couldn't ask Cerver ({type(exc).__name__}: {exc})")
                        wait = AFTER_A_MISS[min(misses, len(AFTER_A_MISS) - 1)]
                        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                            wait = ASK_OLD_CERVER  # it has no queue (yet): work comes on the line
                        misses += 1
                    try:
                        await asyncio.wait_for(self._bell.wait(), wait)
                    except asyncio.TimeoutError:
                        pass
            finally:
                for t in list(self.tasks.values()):
                    t.cancel()

    async def _ask(self, http: httpx.AsyncClient) -> None:
        self.n += 1
        questions = sum(1 for j in self.tasks if j.startswith("q_"))
        r = await http.post(f"{self.url}/v2/work/next", json={
            "compute_id": self.compute_id,
            "boot": self.boot,
            "n": self.n,
            "holding": list(self.tasks),
            "room": max(0, QUESTIONS_AT_ONCE - questions),
        })
        r.raise_for_status()
        got = r.json()
        for job_id in got.get("drop") or []:
            t = self.tasks.get(job_id)
            if t:
                t.cancel()
        jobs: List[Dict[str, Any]] = got.get("jobs") or []
        for job in jobs:
            if job["id"] not in self.tasks:
                self.tasks[job["id"]] = asyncio.create_task(self._work(http, job))

    async def _work(self, http: httpx.AsyncClient, job: Dict[str, Any]) -> None:
        try:
            try:
                out = await self.run_job(job)
                answer = {"status": out.get("status", 500), "headers": out.get("headers") or {}, "body": out.get("body")}
            except Exception as exc:  # noqa: BLE001
                answer = {"status": 500, "headers": {}, "body": {"error": str(exc) or type(exc).__name__}}
            await self._answer(http, job["id"], answer)
        finally:
            # Ours until Cerver has the answer: letting go earlier would let
            # it hand the same job out again.
            self.tasks.pop(job["id"], None)
            self.ring()

    async def _answer(self, http: httpx.AsyncClient, job_id: str, answer: Dict[str, Any]) -> None:
        until = time.monotonic() + GIVE_UP_ANSWER_AFTER
        tries = 0
        while True:
            try:
                r = await http.post(f"{self.url}/v2/work/done", json={"compute_id": self.compute_id, "id": job_id, "answer": answer}, timeout=60.0)
                if r.status_code < 400:
                    return
                if r.status_code < 500 and r.status_code not in (408, 429):
                    print(f"[Cerver] Work: Cerver refused an answer ({r.status_code})")
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() > until:
                print("[Cerver] Work: gave up sending an answer")
                return
            await asyncio.sleep(AFTER_A_MISS[min(tries, len(AFTER_A_MISS) - 1)])
            tries += 1
