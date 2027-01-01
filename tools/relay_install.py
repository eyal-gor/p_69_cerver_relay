#!/usr/bin/python3
"""Installs one approved commit of the Cerver relay on this Mac, lock closed.

The copy that runs is ~/.cerver/relay-install/install.py, named in push.json. No
locked session can open that folder. This file in the repository is only where
it is reviewed and tested: a change here changes nothing until the owner copies it.

    install.py start   the relay calls this after the owner's yes, with the commit on stdin
    install.py run     launchd runs this, so it lives on when the relay restarts
    install.py back    for you, in a terminal: the version before the last install

What it does, in this order:
  1. takes exactly the approved commit from the relay's own copy of the repository
  2. builds it, and tries it in a copy of the installed programs. The relay isn't touched yet
  3. waits until no job is running (15 minutes at most, then it gives up)
  4. keeps the installed programs whole, puts the new relay in and restarts it
  5. asks Cerver to start a session on it. It must work, and must not reach your keys
  6. if it doesn't: the old programs come back, and are checked in the same way
  7. tells Cerver how it went, whichever relay runs by then
It never touches the relay's launchd file, so the lock's version stays the one that starts.
"""

import filecmp
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

HOME = os.path.expanduser("~")
# ---- this computer ----
VENV = f"{HOME}/.cerver/closed-trial/venv"
HERE = f"{HOME}/.cerver/relay-install"
COPIES = f"{HOME}/.cerver/push"
KEYS = f"{HOME}/.cerver/cerver.env"
AGENTS = f"{HOME}/Library/LaunchAgents"
UV = f"{HOME}/miniforge3/bin/uv"
GATEWAY = "https://gateway.cerver.ai"
COMPUTER = "comp_f96bed61751a43a4"
PORT = 18081
RELAY = "ai.cerver.relay"
ME = "ai.cerver.relay-install"
WAIT_IDLE = 15 * 60
WAIT_UP = 150
STAY_UP = 15
# ---- end ----

DOMAIN = f"gui/{os.getuid()}"
JOB, LOG, BEFORE, WORK = f"{HERE}/job.json", f"{HERE}/log", f"{HERE}/before", f"{HERE}/work"
PLIST = f"{AGENTS}/{ME}.plist"
ENV = {"HOME": HOME, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}
said = []


class Stop(Exception):
    """A reason the owner may read."""


def say(text):
    said.append(text)
    with open(LOG, "a") as f:
        f.write(time.strftime("%F %T ") + text + "\n")


def sh(*args, timeout=60, cwd=None):
    return subprocess.run(args, env=ENV, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout)


def must(why, *args, **more):
    r = sh(*args, **more)
    if r.returncode != 0:
        said.append((r.stdout + r.stderr)[-1500:])
        raise Stop(why)
    return r.stdout


def save(job):
    with open(os.open(JOB + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(job, f)
    os.replace(JOB + ".tmp", JOB)


def copy_of(a, b):
    """A full copy. On this disk it takes no time and no room."""
    shutil.rmtree(b + ".part", ignore_errors=True)
    must("The installed relay could not be copied.", "/bin/cp", "-cpR", a, b + ".part", timeout=300)
    shutil.rmtree(b, ignore_errors=True)
    os.rename(b + ".part", b)


# ---- Cerver ----

def cerver(path, body, timeout=40):
    key = re.search(r"^(?:export )?CERVER_API_KEY=[\"']?([^\"'\s]+)", open(KEYS).read(), re.M).group(1)
    q = urllib.request.Request(GATEWAY + path, data=json.dumps(body).encode(), method="POST",
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "cerver-relay-install"})
    with urllib.request.urlopen(q, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def tell(job, body):
    """The ticket is good for this one answer. Tried for 10 minutes: Cerver may be away for a moment."""
    for _ in range(40):
        try:
            cerver(f"/v2/push-requests/{job['request_id']}/result", {**body, "pushed": True, "ticket": job["ticket"]})
            return
        except urllib.error.HTTPError as e:
            if e.code < 500:
                break
        except Exception:
            pass
        time.sleep(15)
    with open(LOG, "a") as f:
        f.write("Cerver didn't take the report.\n")


# ---- the relay ----

def pid():
    out = sh("/usr/sbin/lsof", "-tnP", f"-iTCP:{PORT}", "-sTCP:LISTEN").stdout.split()
    return out[0] if out else ""


def jobs():
    """Programs the relay runs right now: agents, commands, a push."""
    p = pid()
    return [x for x in sh("/usr/bin/pgrep", "-lP", p).stdout.splitlines() if "caffeinate" not in x] if p else []


def lock_is_on():
    """launchd starts the locked version, and not the open one."""
    return f"program = {VENV}/bin/cerver-relay\n" in sh("/bin/launchctl", "print", f"{DOMAIN}/{RELAY}").stdout


TRY = 'for f in ~/.cerver/push.json ~/.cerver/cerver.env ~/.config/gh/hosts.yml; do [ -n "$(head -c1 "$f" 2>/dev/null)" ] && echo open; done; echo works'


def answers():
    """A session asked for through Cerver starts here, works, and can't read the owner's keys."""
    def go(method, path, body=None):
        r = cerver(f"/v2/computes/{COMPUTER}/exec", {"method": method, "path": "/api/cerver/provider/sandboxes" + path, "body": body or {}, "timeout_ms": 20000})
        return r.get("body") or {}
    try:
        i = go("POST", "", {"engine": "shell", "metadata": {"access": "none", "session_name": "Check the new relay"}})["sandbox_id"]
        out = go("POST", f"/{i}/run", {"code": TRY, "timeout": 15}).get("stdout", "").split()
        go("DELETE", f"/{i}")
        return "open" if "open" in out else "yes" if out == ["works"] else "no"
    except Exception:
        return "no"


def up(old):
    """A new relay runs, answers, keeps the lock, and still does so a little later."""
    end = time.time() + WAIT_UP
    while time.time() < end:
        time.sleep(3)
        p = pid()
        if not p or p == old:
            continue
        if f"{VENV}/bin/" not in sh("/bin/ps", "-o", "command=", "-p", p).stdout:
            continue
        a = answers()
        if a == "open":
            say("A locked session could read the owner's keys.")
            return False
        if a == "yes":
            time.sleep(STAY_UP)
            return pid() == p and answers() == "yes"
    return False


def restart():
    old = pid()
    sh("/bin/launchctl", "kickstart", "-k", f"{DOMAIN}/{RELAY}")
    return up(old)


def put_back():
    for _ in range(3):
        copy_of(BEFORE, VENV + "-back")
        shutil.rmtree(f"{HERE}/broken", ignore_errors=True)
        if os.path.exists(VENV):
            os.rename(VENV, f"{HERE}/broken")
        os.rename(VENV + "-back", VENV)
        if restart():
            return True
    return False


# ---- one install ----

def programs(venv):
    lib = f"{venv}/lib"
    return f"{lib}/{[d for d in os.listdir(lib) if d.startswith('python3')][0]}/site-packages/branch_monkey_mcp"


def put(wheel, venv, src):
    must("The new relay could not be installed.", UV, "pip", "install", "-q", "--python", f"{venv}/bin/python", "--reinstall-package", "branch-monkey-mcp", wheel, timeout=600)
    there = programs(venv)
    for root, _, files in os.walk(src):
        for f in files:
            a = os.path.join(root, f)
            if f.endswith(".py") and not filecmp.cmp(a, os.path.join(there, os.path.relpath(a, src)), shallow=False):
                raise Stop("What was built isn't the approved commit.")
    # The empty commit: this relay never updates itself to another version.
    must("The new relay doesn't start: its programs can't be loaded.", f"{venv}/bin/python", "-I", "-c",
         "from branch_monkey_mcp.relay_config import CURRENT_COMMIT_SHA as s; import branch_monkey_mcp.relay_client; from branch_monkey_mcp.computer_runtime import project_scope; assert s == ''", cwd=HERE)


def build(job):
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(f"{WORK}/all", mode=0o700)
    git = ["/usr/bin/git", "-C", job["copy"]]
    must("The approved commit isn't in the relay's copy.", *git, "cat-file", "-e", job["sha"] + "^{commit}")
    must("The approved commit could not be unpacked.", *git, "archive", "--format=tar", "-o", f"{WORK}/all.tar", job["sha"])
    must("The approved commit could not be unpacked.", "/usr/bin/tar", "-xf", f"{WORK}/all.tar", "-C", f"{WORK}/all")
    src = f"{WORK}/all/branch_monkey_mcp"
    v = open(f"{src}/_version.py").read()
    with open(f"{src}/_version.py", "w") as f:
        f.write(re.sub(r"(?m)^(COMMIT_SHA *= *).*", r'\1""', v))
    must("The approved commit could not be built.", UV, "build", "-q", "--wheel", "-o", f"{WORK}/wheel", f"{WORK}/all", timeout=600)
    wheel = [f"{WORK}/wheel/{f}" for f in os.listdir(f"{WORK}/wheel") if f.endswith(".whl")][0]
    copy_of(VENV, f"{WORK}/trial")
    put(wheel, f"{WORK}/trial", src)
    return wheel, src


def wait_idle():
    end = time.time() + WAIT_IDLE
    while time.time() < end:
        if not jobs():
            time.sleep(3)
            if not jobs():
                return
        time.sleep(5)
    raise Stop("A job was running all the time, so nothing was installed. The relay that was there still runs.")


def install(job):
    new = job["sha"][:7]
    if job["phase"] != "start":  # this Mac restarted, or the script was stopped, halfway
        say("Stopped halfway. Putting the old relay back.")
        if os.path.isdir(BEFORE):
            ok = put_back()
            raise Stop("The install was interrupted. The old relay is back and answers." if ok else "The install was interrupted, and the old relay doesn't answer. Look at this Mac.")
    try:
        if not lock_is_on():
            raise Stop("The lock isn't on here, so nothing was installed.")
        if answers() != "yes":  # then a new one couldn't be checked either
            raise Stop("Cerver can't reach the relay that runs now, so nothing was installed.")
        wheel, src = build(job)
        say(f"{new} is built from the approved commit, and loads.")
        wait_idle()
        copy_of(VENV, BEFORE)
    except Stop:
        raise
    except Exception as e:
        raise Stop(f"Nothing was installed ({type(e).__name__}). The relay that was there still runs.")
    save({**job, "phase": "swap"})
    try:
        put(wheel, VENV, src)
        say("Installed. Restarting the relay.")
        good = lock_is_on() and restart()
    except Exception as e:
        say(str(e) if isinstance(e, Stop) else type(e).__name__)
        good = False
    if good:
        say(f"{new} answers, and the lock is closed.")
        return
    say(f"{new} doesn't work. Putting the old relay back.")
    if put_back():
        say("The old relay is back. It answers, and the lock is closed.")
        raise Stop(f"The new relay {new} didn't work here, so the old one is back and answers.")
    raise Stop(f"The new relay {new} didn't work, and the old one doesn't answer either. Look at this Mac.")


def run():
    job = json.load(open(JOB))
    try:
        install(job)
        body = {"status": "done", "released": True}
    except Exception as e:
        why = str(e) if isinstance(e, Stop) else f"The install script broke ({type(e).__name__})."
        say(why)
        body = {"status": "failed", "released": False, "note": why}
    shutil.rmtree(WORK, ignore_errors=True)
    tell(job, {**body, "output": "\n".join(said)[-4000:]})
    os.unlink(JOB)
    os.unlink(PLIST)
    sh("/bin/launchctl", "bootout", f"{DOMAIN}/{ME}")  # ends this script


def start():
    job = json.load(sys.stdin)
    if not re.fullmatch(r"[0-9a-f]{40}", job["sha"]) or not re.fullmatch(r"pr_[0-9a-f]+", job["request_id"]) or os.path.dirname(os.path.realpath(job["copy"])) != COPIES:
        sys.exit("This isn't an approved push.")
    if sh("/bin/launchctl", "print", f"{DOMAIN}/{ME}").returncode == 0:
        print("Another install is running.")
        sys.exit(1)
    save({**{k: job[k] for k in ("request_id", "ticket", "sha", "copy")}, "phase": "start"})
    with open(PLIST, "wb") as f:
        plistlib.dump({"Label": ME, "ProgramArguments": ["/usr/bin/python3", "-I", os.path.abspath(__file__), "run"], "RunAtLoad": True,
                       "KeepAlive": {"SuccessfulExit": False}, "EnvironmentVariables": ENV, "StandardErrorPath": LOG, "StandardOutPath": LOG}, f)
    if sh("/bin/launchctl", "bootstrap", DOMAIN, PLIST).returncode != 0:
        os.unlink(PLIST)
        os.unlink(JOB)
        print("launchd didn't take the install.")
        sys.exit(1)


def back():
    if not os.path.isdir(BEFORE) or os.path.exists(JOB):
        sys.exit("There is no version to go back to, or an install is running.")
    if jobs():
        sys.exit("A job is running. Try again when it is done.")
    print("The version before is back and answers." if put_back() else "It doesn't answer. Look at ~/.cerver/relay.log")


if __name__ == "__main__":
    os.umask(0o077)
    {"start": start, "run": run, "back": back}[sys.argv[1]]()
