"""Who may call the relay's local server.

The server listens on 127.0.0.1 and can run commands as the owner. Being local
is no protection from the owner's own browser: any page it opens can send
requests to 127.0.0.1. So a request a browser sends for another site is
refused, before it reaches any route:

  - its Origin is not this server's own address
  - it carries no Origin (an image, a script, a link) but the browser marks it
    as coming from another site (Sec-Fetch-Site)
  - its Host is not this computer, which is how a site that points its own
    domain at 127.0.0.1 (DNS rebinding) looks

Programs (the Cerver app, the CLI, curl) send none of these headers and work as
before. Requests from the gateway were checked there, and
relay_forwarding.execute_local_request drops their browser headers.

For local development of a page on another port, list its origin in
CERVER_ALLOWED_ORIGINS (comma separated).

Commands in the guest fence are refused too: by the fence itself on macOS, and
here on Linux (guest_caller.py).
"""

import asyncio
import os
from typing import List
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from ..computer_runtime import guest_caller, guest_fence

LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")


def allowed_origins() -> List[str]:
    raw = os.environ.get("CERVER_ALLOWED_ORIGINS", "")
    return [o.strip().rstrip("/") for o in raw.split(",") if o.strip() and o.strip() != "*"]


def refusal(method: str, path: str, headers: Headers) -> str:
    """Why this request is refused, or '' when it may go on."""
    host = headers.get("host", "")
    try:
        name = urlsplit("//" + host).hostname
    except ValueError:
        name = None
    if name not in LOCAL_NAMES:
        return "This server only answers to this computer's own address."
    origin = headers.get("origin")
    if origin is not None:
        if origin in (f"http://{host}", *allowed_origins()):
            return ""
        return "Requests from other sites are not allowed."
    if headers.get("sec-fetch-site", "none") not in ("none", "same-origin"):
        # Following a link to the dashboard is fine; reaching the API is not.
        opens_page = method == "GET" and headers.get("sec-fetch-mode") == "navigate" and headers.get("sec-fetch-dest") == "document"
        if not (opens_page and not path.startswith("/api")):
            return "Requests from other sites are not allowed."
    return ""


class LocalAccessMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            why = refusal(scope.get("method", "GET"), scope["path"], Headers(scope=scope))
            client = scope.get("client")
            if not why and guest_fence.had_guest and client:
                if await asyncio.to_thread(guest_caller.is_guest, client[1]):
                    why = "Guest sessions can't use this computer's local server."
            if why:
                if scope["type"] == "websocket":
                    await receive()
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": why}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)
