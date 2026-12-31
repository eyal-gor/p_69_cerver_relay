"""A guest agent's only way to the relay: its own session's tools.

The guest fence cuts a guest off from the relay's local server, which can run
commands as the owner. A guest agent still needs the tools Cerver gave its
session (tools_bridge.py), so the relay opens a socket file inside that guest's
workspace. It answers two questions, "which tools" and "call this tool", and
the session is fixed when the socket is made: a guest can't name another one.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Awaitable, Callable, Dict

NAME = ".tools"            # short: a socket path is limited to about 100 characters
LIMIT = 4 * 1024 * 1024    # one request line

_servers: Dict[str, asyncio.AbstractServer] = {}


def path_for(workspace: str) -> str:
    return os.path.join(workspace, NAME)


async def _answer(session_id: str, ask: Dict[str, Any]) -> Any:
    from ..bridge_and_local_actions.routes import agents
    if ask.get("op") == "list":
        return await agents.session_tools_list(session_id)
    if ask.get("op") == "call":
        return await agents.call_session_tool(
            session_id, {"tool_name": str(ask.get("tool_name") or ""), "tool_input": ask.get("tool_input") or {}})
    raise ValueError("Unknown request.")


async def serve(workspace: str, session_id: str,
                answer: Callable[[str, Dict[str, Any]], Awaitable[Any]] = _answer) -> str:
    """Open the socket for one guest workspace (once) and return its path."""
    path = path_for(workspace)
    if path in _servers:
        return path

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            ask = json.loads(await reader.readline())
            if not isinstance(ask, dict):
                raise ValueError("Unknown request.")
            out = {"ok": True, "body": await answer(session_id, ask)}
        except Exception as exc:  # noqa: BLE001
            out = {"ok": False, "error": str(getattr(exc, "detail", None) or exc)[:300]}
        try:
            writer.write(json.dumps(out).encode() + b"\n")
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    _servers[path] = await asyncio.start_unix_server(handle, path, limit=LIMIT)
    return path


def close(workspace: str) -> None:
    server = _servers.pop(path_for(workspace), None)
    if server:
        server.close()


async def ask(path: str, request: Dict[str, Any]) -> Any:
    """The guest's side (tools_bridge.py)."""
    reader, writer = await asyncio.open_unix_connection(path, limit=64 * LIMIT)
    try:
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        out = json.loads(await reader.readline())
    finally:
        writer.close()
    if not out.get("ok"):
        raise RuntimeError(out.get("error") or "The tool call failed.")
    return out.get("body")
