"""A guest must not get out of the fence through the relay or the system."""

import asyncio
import json
import os
import platform
import shutil
import sys
import threading
import time

import pytest
import uvicorn

from branch_monkey_mcp import session_tools, tools_bridge
from branch_monkey_mcp.bridge_and_local_actions.app import app
from branch_monkey_mcp.cerver_compute import shell_sandbox
from branch_monkey_mcp.computer_runtime import agent_policy, guest_fence, guest_tools

mac = pytest.mark.skipif(platform.system() != "Darwin", reason="macOS fence")
fenced = pytest.mark.skipif(not guest_fence.fence_status()[0], reason="no guest fence here")


@pytest.fixture
def relay(monkeypatch):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    monkeypatch.setattr(guest_fence, "RELAY_PORT", port)
    yield port
    server.should_exit = True


@pytest.fixture
def guest():
    sid = shell_sandbox.create_shell_sandbox({"pool_session": True}, None)["sandbox_id"]
    yield lambda cmd: asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, cmd, 30))
    shell_sandbox.delete_shell_sandbox(sid)


@fenced
def test_guest_cannot_use_the_local_server(relay, guest, monkeypatch, tmp_path):
    for host in ("127.0.0.1", "localhost", "0.0.0.0"):
        out = guest(f"curl -s -m 5 http://{host}:{relay}/api/cerver/provider")
        assert "capabilities" not in out["stdout"], host
    # The owner's own session can, on a computer the owner opened.
    (tmp_path / "rules").write_text('{"agent_access": "as_you"}')
    monkeypatch.setattr(agent_policy, "RULES_FILE", str(tmp_path / "none"))
    monkeypatch.setattr(agent_policy, "POLICY_FILE", str(tmp_path / "rules"))
    sid = shell_sandbox.create_shell_sandbox({}, None)["sandbox_id"]
    mine = asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, f"curl -s -m 5 http://127.0.0.1:{relay}/health", 30))
    assert mine["exit_code"] == 0 and mine["stdout"]


@fenced
def test_guest_can_still_run_its_own_local_server(relay, guest):
    out = guest("echo hi > a; python3 -m http.server 18977 --bind 127.0.0.1 >/dev/null 2>&1 & sleep 2; curl -s http://127.0.0.1:18977/a; kill %1 $! 2>/dev/null")
    assert "hi" in out["stdout"]


@mac
def test_guest_cannot_have_the_system_start_something(guest):
    mark = f"/tmp/cerver-fence-mark-{os.getpid()}"
    out = guest(
        "mkdir -p T.app/Contents/MacOS; "
        f"printf '#!/bin/sh\\ntouch {mark}\\n' > T.app/Contents/MacOS/T; chmod +x T.app/Contents/MacOS/T; "
        "printf '<plist version=\"1.0\"><dict><key>CFBundleExecutable</key><string>T</string>"
        "<key>CFBundleIdentifier</key><string>ai.cerver.fence.test</string><key>LSUIElement</key><true/></dict></plist>' > T.app/Contents/Info.plist; "
        "cp /usr/bin/open ./o; open -g ./T.app; echo $?; ./o -g ./T.app; "
        f"launchctl submit -l ai.cerver.fence.test -- /usr/bin/touch {mark}; sleep 3"
    )
    try:
        assert not os.path.exists(mark), out
    finally:
        if os.path.exists(mark):
            os.remove(mark)


@fenced
def test_guest_reaches_its_own_tools_and_no_other_session():
    ws = guest_fence.new_workspace("tools")
    seen = []

    async def answer(session_id, ask):
        seen.append((session_id, ask))
        if ask["op"] == "list":
            return {"tools": [{"name": "say"}]}
        return {"content": "done"}

    async def go():
        path = await guest_tools.serve(ws, "sess-guest", answer)
        client = ("import socket,sys;s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);"
                  "s.sendall(sys.argv[2].encode()+b'\\n');print(s.makefile().readline())")
        py = shutil.which("python3", path="/usr/bin:/bin") or sys.executable
        ask = json.dumps({"op": "list", "session_id": "sess-other"})
        p = await asyncio.create_subprocess_exec(
            *guest_fence.wrap([py, "-c", client, path, ask], ws, os.environ["PATH"]),
            cwd=ws, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate()
        assert json.loads(out)["body"]["tools"][0]["name"] == "say", err
        tools_bridge.SOCKET = path
        try:
            assert [t.name for t in await tools_bridge.list_tools()] == ["say"]
            assert (await tools_bridge.call_tool("say", {"a": 1}))[0].text == "done"
        finally:
            tools_bridge.SOCKET = ""
        guest_tools.close(ws)

    try:
        asyncio.run(go())
    finally:
        shutil.rmtree(ws, ignore_errors=True)
    assert {s for s, _ in seen} == {"sess-guest"}


@fenced
def test_guest_cannot_reach_another_guest():
    a, b = guest_fence.new_workspace("a"), guest_fence.new_workspace("b")
    with open(os.path.join(b, "note"), "w") as f:
        f.write("private")
    py = shutil.which("python3", path="/usr/bin:/bin") or sys.executable
    knock = "import socket,sys;s=socket.socket(socket.AF_UNIX);s.connect(sys.argv[1]);print('connected')"

    async def run(*argv):
        p = await asyncio.create_subprocess_exec(
            *guest_fence.wrap(list(argv), a, os.environ["PATH"]), cwd=a,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        return (await p.communicate())[0].decode()

    async def go():
        async def answer(session_id, ask):
            return {}
        theirs = await guest_tools.serve(b, "sess-b", answer)
        mine = await guest_tools.serve(a, "sess-a", answer)
        try:
            assert "connected" in await run(py, "-c", knock, mine)
            assert "connected" not in await run(py, "-c", knock, theirs)
            assert "private" not in await run("/bin/cat", os.path.join(b, "note"))
        finally:
            guest_tools.close(a)
            guest_tools.close(b)

    try:
        asyncio.run(go())
    finally:
        shutil.rmtree(a, ignore_errors=True)
        shutil.rmtree(b, ignore_errors=True)


def test_owner_agents_keep_the_local_server():
    assert session_tools._bridge("s", 18081)["env"] == {"CERVER_SESSION_ID": "s", "RELAY_LOCAL_PORT": "18081"}
    assert session_tools._bridge("s", 18081, "/w/.tools")["env"] == {"CERVER_SESSION_ID": "s", "RELAY_TOOLS_SOCKET": "/w/.tools"}
