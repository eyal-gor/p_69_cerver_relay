"""The gateway's two calls for an approved push (computer_runtime/approved_push.py)."""

import os
import threading
import time
from typing import Any, Dict
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ...cerver_compute.client import DEFAULT_CERVER_URL, CerverComputeClient
from ...computer_runtime import approved_push

router = APIRouter()


class LookRequest(BaseModel):
    project: str
    branch: str


class RunRequest(BaseModel):
    request_id: str
    # Sent to this computer only. Without it the gateway gives nothing.
    ticket: str = ""


@router.post("/push/look")
def look(r: LookRequest):
    try:
        return approved_push.look(r.project, r.branch)
    except approved_push.PushRefused as e:
        raise HTTPException(status_code=409, detail=str(e))


def _gateway(action: str, request_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    c = CerverComputeClient(cerver_url=None, owner_id=None, local_port=int(os.environ.get("P69_LOCAL_PORT", "18081")), machine_name="")
    res = httpx.post(f"{c.cerver_url or DEFAULT_CERVER_URL}/v2/push-requests/{quote(request_id, safe='')}/{action}", headers=c._headers(), json=body, timeout=30)
    res.raise_for_status()
    return res.json()


def _tell(request_id: str, body: Dict[str, Any], tries: int = 4) -> None:
    """Report, and try again when the line is down. Never raises: a lost report must not stop or repeat the work."""
    for n in range(tries):
        try:
            _gateway("result", request_id, body)
            return
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:
                return
        except Exception:
            pass
        if n < tries - 1:
            time.sleep(2 ** n)


@router.post("/push/run")
def run(r: RunRequest):
    """Starts an approved push. Calling this proves nothing: what to push, and the yes, are fetched from the gateway."""
    threading.Thread(
        target=approved_push.carry_out,
        args=(r.request_id, lambda i: _gateway("claim", i, {"ticket": r.ticket}), lambda i, b: _tell(i, {**b, "ticket": r.ticket}), r.ticket),
        daemon=True,
    ).start()
    return {"started": True}
