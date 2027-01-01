"""The install script, for real: launchd, builds and restarts, with a stand-in relay and a stand-in Cerver.

Every version here is a small program that is good or broken in one way. The
labels, the port and the folders are the test's own; the real relay isn't touched.
"""

import json
import os
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

UV = shutil.which("uv") or os.path.expanduser("~/miniforge3/bin/uv")
pytestmark = pytest.mark.skipif(platform.system() != "Darwin" or not os.path.exists(UV), reason="launchd and uv")
SCRIPT = Path(__file__).parent.parent / "tools" / "relay_install.py"
DOMAIN = f"gui/{os.getuid()}"

RELAY = '''
import json, os, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
KIND, NAME = %r, %r
def main():
    if KIND == "crash": raise RuntimeError("broken")
    if KIND == "silent": time.sleep(999)
    if KIND == "dies": threading.Timer(7, lambda: os._exit(1)).start()
    if os.path.exists(%r): subprocess.Popen(["/bin/sleep", "12"])
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            out = {"open": "open\\nworks\\n", "deaf": ""}.get(KIND, "works\\n") if self.path.endswith("/run") else NAME
            b = json.dumps({"sandbox_id": "s1", "stdout": out}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        do_DELETE = do_GET = do_POST
        def log_message(self, *a): pass
    ThreadingHTTPServer(("127.0.0.1", %d), H).serve_forever()
'''


def sh(*a, **k):
    return subprocess.run([str(x) for x in a], capture_output=True, text=True, **k)


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def mac(tmp_path):
    home = tmp_path.resolve()
    port, told, me = free(), [], f"ai.cerver.try-{os.getpid()}-{free()}"

    class Cerver(BaseHTTPRequestHandler):
        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.headers["Authorization"] == "Bearer ck_test"
            code, out = 200, b"{}"
            if self.path.endswith("/result"):
                told.append((self.path, b))
            else:
                try:
                    q = urllib.request.Request(f"http://127.0.0.1:{port}{b['path']}", data=json.dumps(b["body"]).encode(), method=b["method"])
                    out = json.dumps({"status": 200, "body": json.loads(urllib.request.urlopen(q, timeout=5).read())}).encode()
                except OSError:
                    code, out = 503, b"{}"
            self.send_response(code)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Cerver)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    class M:
        pass
    m = M()
    m.home, m.told, m.busy, m.here = home, told, home / "busy", home / "install"
    m.venv, m.repo, m.bare = home / "venv", home / "repo", home / "push" / "relay.git"
    for d in (m.here, m.repo, home / "push", home / "agents"):
        d.mkdir(mode=0o700)
    (home / "env").write_text("CERVER_API_KEY=ck_test\n")
    s = SCRIPT.read_text()
    for k, v in {"VENV": m.venv, "HERE": m.here, "COPIES": home / "push", "KEYS": home / "env", "AGENTS": home / "agents", "UV": UV, "GATEWAY": f"http://127.0.0.1:{server.server_port}",
                 "COMPUTER": "comp_test", "PORT": port, "RELAY": me + "-relay", "ME": me + "-install", "WAIT_IDLE": 60, "WAIT_UP": 40, "STAY_UP": 9}.items():
        s, n = re.subn(rf"(?m)^{k} = .*$", lambda _: f"{k} = {v!r}" if isinstance(v, int) else f"{k} = {str(v)!r}", s)
        assert n == 1, k
    m.script = m.here / "install.py"
    m.script.write_text(s)

    def version(name, kind="good", extra=None):
        p = m.repo / "branch_monkey_mcp"
        (p / "computer_runtime").mkdir(parents=True, exist_ok=True)
        files = {p / "__init__.py": "", p / "_version.py": 'COMMIT_COUNT = "1"\nCOMMIT_SHA = "abc"\n', p / "relay_config.py": "from ._version import COMMIT_SHA as CURRENT_COMMIT_SHA\n",
                 p / "computer_runtime" / "__init__.py": "", p / "computer_runtime" / "project_scope.py": "", p / "relay_client.py": "import nothing_like_this\n" if kind == "import" else RELAY % (kind, name, str(m.busy), port),
                 m.repo / "pyproject.toml": '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n[project]\nname = "branch-monkey-mcp"\nversion = "0.4.0"\n[project.scripts]\ncerver-relay = "branch_monkey_mcp.relay_client:main"\n[tool.hatch.build.targets.wheel]\npackages = ["branch_monkey_mcp"]\n', **(extra or {})}
        for f, t in files.items():
            f.write_text(t)
        sh("git", "-C", m.repo, "add", "-A")
        sh("git", "-C", m.repo, "-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", name)
        sh("git", "-C", m.bare, "fetch", "-q", m.repo, "+HEAD:refs/heads/main")
        return sh("git", "-C", m.repo, "rev-parse", "HEAD").stdout.strip()
    m.version = version
    sh("git", "init", "-q", m.repo)
    sh("git", "init", "-q", "--bare", m.bare)
    version("old")
    assert sh(UV, "venv", "-q", m.venv).returncode == 0
    r = sh(UV, "pip", "install", "-q", "--python", m.venv / "bin/python", m.repo)
    assert r.returncode == 0, r.stderr
    shutil.rmtree(m.repo / "build", ignore_errors=True)

    def start_relay(program=m.venv / "bin/cerver-relay"):
        plist = home / "relay.plist"
        plist.write_bytes(plistlib.dumps({"Label": me + "-relay", "ProgramArguments": [str(program)], "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5}))
        sh("launchctl", "bootout", f"{DOMAIN}/{me}-relay")
        time.sleep(1)
        assert sh("launchctl", "bootstrap", DOMAIN, plist).returncode == 0
        m.wait(lambda: m.runs(), 20)

    def runs():
        """Which version answers now."""
        try:
            return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/", data=b"", timeout=2).read())["stdout"]
        except OSError:
            return None

    def wait(what, seconds=150):
        end = time.time() + seconds
        while time.time() < end:
            if what():
                return
            time.sleep(0.2)
        raise AssertionError("waited too long\n" + ((m.here / "log").read_text() if (m.here / "log").exists() else ""))

    def start(sha, **more):
        return sh("/usr/bin/python3", "-I", m.script, "start", input=json.dumps({"request_id": "pr_1", "ticket": "the-ticket", "sha": sha, "copy": str(m.bare), **more}))

    def install(sha):
        r = start(sha)
        assert r.returncode == 0, r.stdout + r.stderr
        wait(lambda: told)
        wait(lambda: sh("launchctl", "print", f"{DOMAIN}/{me}-install").returncode != 0, 10)
        return told[-1]
    m.start_relay, m.runs, m.wait, m.start, m.install, m.label = start_relay, runs, wait, start, install, me
    start_relay()
    assert runs() == "old"
    yield m
    for x in ("-install", "-relay"):
        sh("launchctl", "bootout", f"{DOMAIN}/{me}{x}")
    server.shutdown()


def clean(m):
    """Nothing is left that runs later, and no ticket."""
    assert not (m.here / "job.json").exists() and not list((m.home / "agents").iterdir()) and not (m.here / "work").exists()
    assert "the-ticket" not in (m.here / "log").read_text() and "ck_test" not in (m.here / "log").read_text()


def test_a_good_version_is_installed_when_no_job_runs_and_can_be_undone(mac):
    mac.busy.write_text("")
    mac.start_relay()  # with a job of 12 seconds
    began = time.time()
    path, body = mac.install(mac.version("new"))
    assert path == "/v2/push-requests/pr_1/result"
    assert (body["status"], body["pushed"], body["released"], body["ticket"]) == ("done", True, True, "the-ticket"), body
    assert mac.runs() == "new" and time.time() - began > 12
    clean(mac)
    mac.busy.unlink()
    mac.start_relay()
    assert "is back" in sh("/usr/bin/python3", "-I", mac.script, "back").stdout and mac.runs() == "old"


@pytest.mark.parametrize("kind", ["crash", "silent", "dies", "open", "deaf"])
def test_a_broken_version_goes_back_by_itself(mac, kind):
    _, body = mac.install(mac.version("new", kind))
    assert (body["status"], body["pushed"], body["released"]) == ("failed", True, False)
    assert "the old one is back and answers" in body["note"], body
    assert mac.runs() == "old"
    clean(mac)


def test_a_version_that_cant_load_never_touches_the_relay(mac):
    before = sh("lsof", "-tnP", "-sTCP:LISTEN", f"-iTCP:{mac.script.read_text().split('PORT = ')[1].split()[0]}").stdout
    for extra, why in (({}, "can't be loaded"), ({mac.repo / "pyproject.toml": "nonsense"}, "could not be built")):
        mac.told.clear()
        _, body = mac.install(mac.version("new", "import", extra))
        assert why in body["note"] and body["released"] is False, body
    assert mac.runs() == "old" and before == sh("lsof", "-tnP", "-sTCP:LISTEN", f"-iTCP:{mac.script.read_text().split('PORT = ')[1].split()[0]}").stdout
    clean(mac)


def test_an_open_lock_stays_as_it_is(mac):
    other = mac.home / "open-version"
    other.write_text(f"#!/bin/sh\nexec {mac.venv}/bin/cerver-relay\n")
    other.chmod(0o755)
    mac.start_relay(other)
    _, body = mac.install(mac.version("new"))
    assert "lock isn't on" in body["note"] and mac.runs() == "old"


def test_stopped_halfway_it_goes_back_and_still_reports(mac):
    assert mac.start(mac.version("new", "silent")).returncode == 0
    assert "Another install" in mac.start("0" * 40).stdout
    mac.wait(lambda: '"swap"' in (mac.here / "job.json").read_text() and "Restarting" in (mac.here / "log").read_text())
    sh("launchctl", "kill", "KILL", f"{DOMAIN}/{mac.label}-install")
    mac.wait(lambda: mac.told)
    assert "interrupted. The old relay is back" in mac.told[0][1]["note"] and mac.runs() == "old"
    mac.wait(lambda: not (mac.home / "agents" / f"{mac.label}-install.plist").exists(), 10)
    clean(mac)


def test_it_takes_nothing_but_an_approved_push(mac):
    for bad in ({"sha": "main"}, {"request_id": "../x"}, {"copy": str(mac.repo)}):
        assert sh("/usr/bin/python3", "-I", mac.script, "start", input=json.dumps({"request_id": "pr_1", "ticket": "t", "sha": "0" * 40, "copy": str(mac.bare), **bad})).returncode == 1
    assert not (mac.here / "job.json").exists()


def test_the_script_has_no_settings_from_outside():
    s = SCRIPT.read_text()
    assert "environ" not in s and "sys.argv[1]]()" in s and s.count("sys.argv") == 1
