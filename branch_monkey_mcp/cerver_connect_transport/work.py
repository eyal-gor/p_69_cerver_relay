"""
Coming for the work, instead of waiting for it on a line.

This computer asks Cerver "is there work?" in a plain HTTPS request, tells it
which jobs it is working on, and gets new ones. Each time it asks, it keeps its
jobs for another minute. The answer goes back in a request of its own, and is
sent again until Cerver has it. So no line can swallow it.

A job is started once, ever. Cerver can only tell "never arrived" from "ran, but
the answer got lost" if we say so: a job we started and no longer hold is named
in `lost` until Cerver confirms it, and it never goes back in the queue.

The line (client.py) only rings: "ask now". Without it the computer still asks
every 20 seconds.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Set

import httpx

ASK_EVERY = 20.0          # nothing to do
ASK_EVERY_WORKING = 15.0  # a job is ours for 60 s from the last time we asked
ASK_TIMEOUT = 15.0
ASK_OLD_CERVER = 60.0
AFTER_A_MISS = (1.0, 2.0, 5.0, 10.0)
# Questions for the owner's Claude at the same time. Sessions aren't counted.
QUESTIONS_AT_ONCE = 3
GIVE_UP_ANSWER_AFTER = 30 * 60.0
# Refused for now: signed out, not found, too busy. Any other 4xx is about the
# answer itself, and sending the same one again won't help.
TRY_AGAIN = (401, 403, 404, 408, 429)

# Every job started since this program did. Outside the class: a new connection
# in the same program must know them too.
STARTED: Set[str] = set()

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
        self.lost: Set[str] = set()  # started, not held, and Cerver has no answer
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
        lost = list(self.lost)
        questions = sum(1 for j in self.tasks if j.startswith("q_"))
        r = await http.post(f"{self.url}/v2/work/next", json={
            "compute_id": self.compute_id,
            "boot": self.boot,
            "n": self.n,
            "holding": list(self.tasks),
            "lost": lost,
            "room": max(0, QUESTIONS_AT_ONCE - questions),
        })
        r.raise_for_status()
        got = r.json()
        self.lost.difference_update(got.get("lost") or [])
        for job_id in got.get("drop") or []:
            t = self.tasks.get(job_id)
            if t:
                t.cancel()
        jobs: List[Dict[str, Any]] = got.get("jobs") or []
        for job in jobs:
            if job["id"] in self.tasks:
                continue
            if job["id"] in STARTED:
                self.lost.add(job["id"])
                continue
            STARTED.add(job["id"])
            self.tasks[job["id"]] = asyncio.create_task(self._work(http, job))

    async def _work(self, http: httpx.AsyncClient, job: Dict[str, Any]) -> None:
        settled = False
        try:
            try:
                out = await self.run_job(job)
                answer = {"status": out.get("status", 500), "headers": out.get("headers") or {}, "body": out.get("body")}
            except Exception as exc:  # noqa: BLE001
                answer = {"status": 500, "headers": {}, "body": {"error": str(exc) or type(exc).__name__}}
            settled = await self._answer(http, job["id"], answer)
        except asyncio.CancelledError:
            settled = True  # Cerver told us to stop: it isn't ours any more
            raise
        finally:
            # Ours until Cerver has the answer. In one step, so no question to
            # Cerver can go out with this job in neither list.
            if not settled:
                self.lost.add(job["id"])
            self.tasks.pop(job["id"], None)
            self.ring()

    async def _answer(self, http: httpx.AsyncClient, job_id: str, answer: Dict[str, Any]) -> bool:
        """Send the answer until Cerver has it. False when it never will."""
        until = time.monotonic() + GIVE_UP_ANSWER_AFTER
        tries = 0
        short = False
        while True:
            refused = None
            try:
                r = await http.post(f"{self.url}/v2/work/done", json={"compute_id": self.compute_id, "id": job_id, "answer": answer}, timeout=60.0)
                if r.status_code < 400:
                    return r.json().get("accepted") is True
                if r.status_code < 500 and r.status_code not in TRY_AGAIN:
                    refused = f"Cerver refused it, {r.status_code}"
            except httpx.HTTPError:
                pass
            except (ValueError, TypeError) as exc:
                refused = f"it can't be sent, {type(exc).__name__}"
            if refused:
                print(f"[Cerver] Work: an answer couldn't be delivered ({refused})")
                if short:
                    return False
                short = True
                answer = {"status": 500, "headers": {}, "body": {"error": f"The work ran, but its answer couldn't be delivered ({refused})."}}
                continue
            if time.monotonic() > until:
                print("[Cerver] Work: gave up sending an answer")
                return False
            await asyncio.sleep(AFTER_A_MISS[min(tries, len(AFTER_A_MISS) - 1)])
            tries += 1
