"""One approved push, done for an agent that has no keys.

An agent in a locked session can write and commit, but it can't push: the lock
keeps the owner's GitHub login away from it. This is the way out that stays
closed: the agent names a branch, the owner sees the exact commits on a Cerver
page, and after a yes the relay pushes that one commit with the owner's login.
The agent never sees the login, and a yes is good for one commit, once.

What may be pushed, and where to, is written by the owner in ~/.cerver/push.json
(no agent can open it). No entry, no push:

    {
      "kompany": {
        "folder": "~/Code/p_63_branch_monkey",
        "remote": "https://github.com/me/p_63_branch_monkey.git",
        "branch": "main",
        "release": {"folder": "~/Releases/kompany", "run": "cd frontend && npm ci && npm run deploy"}
      }
    }

`release` is optional: after the push, this command runs in a clean copy of the
approved commit. It runs that commit's code as the owner, outside the lock, so
the page says so when it asks.

A project with more than one repository has an entry for each, under a name of
its own. `project` says whose it is: who may ask for that project may ask for
this, and its folder must be one of that project's folders.

      "cerver-relay": {
        "project": "cerver",
        "folder": "~/Code/p_69_cerver_relay",
        "remote": "https://github.com/me/p_69_cerver_relay.git",
        "branch": "pull-queue",
        "release": {"install": "~/.cerver/relay-install/install.py"}
      }

`install` is for the relay itself, which can't wait for its own restart. After
the push the owner's script gets the commit and the request's ticket, and the
rest is its work: it runs apart from the relay and reports how it went.

The repository belongs to the agent, so nothing in it is trusted:
  - its hooks and its config never run. Git works in a copy of our own.
  - its objects are not believed. Git shows an object without checking that it
    is what its name says, so an agent could show one thing and push another.
    _take brings them into our copy, which names each one by its contents. What
    the page shows and what is pushed are both read from there.
  - the address comes from push.json, never from the repository.
  - only forward: the new commit must stand on what the remote has now. Never
    forced.
When the remote is ahead, the agent can't fetch it: that needs the login too. So
_give puts that one branch into the repository as origin/<branch>, and the agent
can merge it and ask again. It is the only thing we ever write there, and git
doesn't run there for it: two files and a ref, written past any link.
A release folder must be outside every project, or an agent could prepare it.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import agent_policy, project_scope

HOME = Path.home()
SETTINGS = HOME / ".cerver" / "push.json"
COPIES = HOME / ".cerver" / "push"
MAX_COMMITS = 50
MAX_FILES = 200
PUSH_TIMEOUT = 180
RELEASE_TIMEOUT = 20 * 60
# The approval page knows a new relay by these words (apps.html).
NEW_RELAY = "Install this commit as the Cerver relay with "

_SHA = re.compile(r"^[0-9a-f]{40}$")
_BRANCH = re.compile(r"^(?!.*(?:\.\.|//|@\{|\.lock(?:/|$)))[A-Za-z0-9_][A-Za-z0-9._/-]{0,120}(?<![./])$")
_REMOTE = re.compile(r"^(?:https://[A-Za-z0-9.-]+/|git@[A-Za-z0-9.-]+:)[A-Za-z0-9._/-]+$")
_busy = threading.Lock()


class PushRefused(Exception):
    """A reason the person and the agent may both read."""


def _under(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _agent_folders() -> List[Path]:
    """Every folder a locked session may write in."""
    try:
        listed = [f for folders in project_scope.projects().values() for f in folders]
    except PermissionError as e:
        raise PushRefused("The project list on this computer can't be read.") from e
    return [Path(f).expanduser().resolve() for f in [*listed, agent_policy.WORK_ROOT]]


def _everything() -> Dict[str, Any]:
    try:
        d = json.loads(SETTINGS.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise PushRefused("push.json on this computer can't be read.")
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def names() -> Dict[str, str]:
    """The entries that belong to a project with another name: {"cerver-relay": "cerver"}. For Cerver, which decides who may ask."""
    try:
        return {k: v["project"] for k, v in _everything().items() if isinstance(v.get("project"), str) and v["project"] not in ("", k)}
    except PushRefused:
        return {}


def _install_script(path: str, folders: List[Path]) -> Dict[str, Any]:
    """The owner's own script, where no agent can prepare it."""
    place = Path(path).expanduser()
    try:
        ours = all(q.stat().st_uid == os.getuid() and not q.stat().st_mode & 0o022 for q in (place, place.parent))
        if place != place.resolve() or not stat.S_ISREG(place.stat().st_mode) or not ours or any(_under(place, f) for f in folders):
            raise PushRefused("The install script must be the owner's own file, outside the folders agents work in.")
        seal = hashlib.sha256(place.read_bytes()).hexdigest()[:12]
    except OSError:
        raise PushRefused("The install script in push.json can't be read.")
    # With its seal: a script that changed after the yes is another release.
    return {"install": place, "run": f"{NEW_RELAY}{place} ({seal})"}


def settings(project: str) -> Dict[str, Any]:
    """The owner's entry for a project, checked. Anything odd is a no."""
    everything = _everything()
    raw = everything.get(project)
    if not isinstance(raw, dict):
        more = sorted(k for k, of in names().items() if of == project)
        if more:
            raise PushRefused(f'"{project}" has more than one repository here. Ask again with the name of the one you mean: {", ".join(more)}.')
        raise PushRefused(f'The owner has not turned on pushing for "{project}" on this computer.')
    remote, branch = str(raw.get("remote") or ""), str(raw.get("branch") or "main")
    if not _REMOTE.match(remote) or ".." in remote:
        raise PushRefused("The remote in push.json must be an https or git@ address.")
    if not _BRANCH.match(branch):
        raise PushRefused("The branch in push.json isn't a branch name.")
    if not raw.get("folder"):
        raise PushRefused("push.json names no folder for this project.")
    folder = Path(str(raw["folder"])).expanduser().resolve()
    of = raw.get("project", project)
    if of != project:
        try:
            his = project_scope.projects().get(of) if isinstance(of, str) else None
        except PermissionError as e:
            raise PushRefused("The project list on this computer can't be read.") from e
        if folder not in [Path(f).expanduser().resolve() for f in his or []]:
            raise PushRefused("The folder in push.json isn't one of the project's own.")
    out: Dict[str, Any] = {"folder": folder, "remote": remote, "branch": branch, "release": None}
    release = raw.get("release")
    if isinstance(release, dict) and "install" in release:
        out["release"] = _install_script(str(release["install"]), [folder, *_agent_folders()])
    elif release is not None:
        if not isinstance(release, dict) or not release.get("folder") or not str(release.get("run") or "").strip():
            raise PushRefused("A release in push.json needs a folder and a command.")
        place = Path(str(release["folder"])).expanduser().resolve()
        if any(_under(place, f) or _under(f, place) for f in [folder, *_agent_folders()]):
            raise PushRefused("The release folder must be outside the folders agents work in.")
        out["release"] = {"folder": place, "run": str(release["run"]).strip()}
    return out


def _git_dir(folder: Path) -> Path:
    git = folder / ".git"
    if not git.is_dir():
        raise PushRefused("The project's folder isn't a git repository.")
    return git


def _ref(git: Path, name: str) -> str:
    """What a ref says, or nothing."""
    try:
        return (git / name).read_text()[:64].strip()
    except (OSError, UnicodeDecodeError):
        pass
    try:
        for line in (git / "packed-refs").read_text().splitlines():
            sha, _, ref = line.partition(" ")
            if ref == name:
                return sha
    except (OSError, UnicodeDecodeError):
        pass
    return ""


def commit_of(folder: Path, branch: str) -> str:
    """The commit a local branch points to, read as plain files: no git runs in the agent's repository."""
    if not _BRANCH.match(branch or ""):
        raise PushRefused("That isn't a branch name.")
    found = _ref(_git_dir(folder), f"refs/heads/{branch}")
    if not _SHA.match(found):
        raise PushRefused(f'There is no branch "{branch}" in this project.')
    return found


def _login() -> List[str]:
    """Git options that use the GitHub CLI's login, for one command and for GitHub only.

    From the background git has no login of its own here. Nothing is saved in
    git's settings, and git asks gh for the token itself: it is never in the
    command, the environment or our output. The empty one first keeps other
    helpers from storing it.
    """
    gh = shutil.which("gh")
    if not gh:
        return []
    key = "credential.https://github.com.helper"
    return ["-c", f"{key}=", "-c", f"{key}=!{shlex.quote(os.path.abspath(gh))} auth git-credential"]


def _git(copy: Path, *args: str, objects: Optional[Path] = None, timeout: int = 60) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL=os.environ.get("CERVER_PUSH_PROTOCOLS", "https:ssh"))
    if objects:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects)
    try:
        r = subprocess.run(["git", "-C", str(copy), "-c", "core.hooksPath=/dev/null", "-c", "core.quotePath=false", *args], env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PushRefused("Git took too long to answer.")
    if r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, args, r.stdout, r.stderr)
    return r.stdout


def _copy_for(project: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9_-]", "_", project)[:80]
    copy = COPIES / f"{name}.git"
    if not (copy / "HEAD").exists():
        copy.mkdir(parents=True, exist_ok=True)
        os.chmod(COPIES, 0o700)
        subprocess.run(["git", "init", "-q", "--bare", "--template=", str(copy)], check=True, capture_output=True, timeout=30)
    return copy


def _whole(copy: Path, base: str, sha: str) -> bool:
    """Does our copy hold everything between the remote and this commit?"""
    try:
        _git(copy, "rev-list", "--objects", "--quiet", sha, f"^{base}", timeout=PUSH_TIMEOUT)
        return True
    except subprocess.CalledProcessError:
        return False


def _take(copy: Path, objects: Path, base: str, sha: str) -> None:
    """Bring the commit into our copy. index-pack names every object by its contents,
    so one that isn't what it claims to be is missing afterwards, and refused."""
    if _whole(copy, base, sha):
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    with tempfile.TemporaryFile() as pack:
        try:
            subprocess.run(["git", "-C", str(copy), "pack-objects", "-q", "--revs", "--stdout"], env={**env, "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects)}, input=f"{sha}\n^{base}\n".encode(), stdout=pack, stderr=subprocess.DEVNULL, check=True, timeout=PUSH_TIMEOUT)
            pack.seek(0)
            subprocess.run(["git", "-C", str(copy), "index-pack", "--stdin"], env=env, stdin=pack, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=PUSH_TIMEOUT)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
    if not _whole(copy, base, sha):
        raise PushRefused("This commit can't be read whole. Something in the project's repository is missing or damaged.")


def _step_in(at: int, name: str, make: bool = False) -> int:
    """Open a folder inside an open folder. Never through a link: that could lead anywhere."""
    if make:
        try:
            os.mkdir(name, dir_fd=at)
        except FileExistsError:
            pass
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=at)


def _put(at: int, name: str, temp: str, data: bytes, mode: int) -> None:
    """Write a file under another name, then give it its own. A link with that name is replaced, not followed."""
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=at)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.rename(temp, name, src_dir_fd=at, dst_dir_fd=at)
    except BaseException:
        os.unlink(temp, dir_fd=at)
        raise


def _give(copy: Path, folder: Path, branch: str, base: str, sha: str) -> bool:
    """Put the remote's branch into the project's repository as origin/<branch>. False when that can't be done."""
    opened: List[int] = []

    def go(at: int, *names: str, make: bool = False) -> int:
        for n in names:
            at = _step_in(at, n, make)
            opened.append(at)
        return at

    try:
        opened.append(os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        git = go(opened[0], ".git")
        packs = go(git, "objects", "pack")
        # What both have needn't be sent. Only a hint: a wrong one harms nobody but that repository.
        have = {_ref(folder / ".git", f"refs/remotes/origin/{branch}")}
        if base in have:
            return True
        try:
            have.add(_git(copy, "merge-base", base, sha, objects=folder / ".git" / "objects").strip())
        except subprocess.CalledProcessError:
            pass
        known = []
        for h in have:
            try:
                _git(copy, "cat-file", "-e", f"{h}^{{commit}}")
                known.append(f"^{h}")
            except subprocess.CalledProcessError:
                pass
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        with tempfile.TemporaryDirectory(dir=COPIES) as place:
            subprocess.run(["git", "-C", str(copy), "pack-objects", "-q", "--revs", str(Path(place) / "pack")], env=env, input="\n".join([base, *known, ""]).encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=PUSH_TIMEOUT)
            # The .idx last: with it, git starts to use the pack.
            for f in sorted(Path(place).glob("pack-*.pack")) + sorted(Path(place).glob("pack-*.idx")):
                _put(packs, f.name, f"tmp_cerver_{os.urandom(8).hex()}", f.read_bytes(), 0o444)
        *above, name = branch.split("/")
        refs = go(git, "refs", "remotes", "origin", *above, make=True)
        # <ref>.lock is how git itself keeps two writers apart.
        _put(refs, name, f"{name}.lock", f"{base}\n".encode(), 0o644)
        return True
    except (OSError, PushRefused, subprocess.SubprocessError):
        return False
    finally:
        for fd in opened:
            os.close(fd)


def _behind(s: Dict[str, Any], copy: Path, base: str, sha: str) -> PushRefused:
    to = s["branch"]
    if _give(copy, s["folder"], to, base, sha):
        return PushRefused(f"{to} has newer commits. They are in this project now, as origin/{to}: merge origin/{to} into the branch and ask again.")
    return PushRefused(f"{to} has newer commits. Merge them into the branch first.")


def look(project: str, branch: str, sha: Optional[str] = None) -> Dict[str, Any]:
    """What a push would do: the commits and files between the remote and this commit. Pushes nothing."""
    s = settings(project)
    sha = sha or commit_of(s["folder"], branch)
    if not _SHA.match(sha):
        raise PushRefused("That isn't a commit.")
    copy, objects = _copy_for(project), _git_dir(s["folder"]) / "objects"
    try:
        _git(copy, *_login(), "fetch", "-q", "--no-tags", s["remote"], f"+refs/heads/{s['branch']}:refs/cerver/base", timeout=PUSH_TIMEOUT)
        base = _git(copy, "rev-parse", "refs/cerver/base").strip()
    except subprocess.CalledProcessError:
        raise PushRefused("This computer can't read the remote. Is its owner signed in to GitHub here?")
    try:
        _git(copy, "cat-file", "-e", f"{sha}^{{commit}}", objects=objects)
    except subprocess.CalledProcessError:
        raise PushRefused("That commit isn't in this project.")
    if base == sha:
        raise PushRefused(f"{s['branch']} already has this commit.")
    try:
        _git(copy, "merge-base", "--is-ancestor", base, sha, objects=objects)
    except subprocess.CalledProcessError:
        raise _behind(s, copy, base, sha)
    _take(copy, objects, base, sha)
    # A faked history could have passed the check above.
    try:
        _git(copy, "merge-base", "--is-ancestor", base, sha)
    except subprocess.CalledProcessError:
        raise _behind(s, copy, base, sha)
    count = int(_git(copy, "rev-list", "--count", f"{base}..{sha}"))
    # NUL is the one character a title can't hold.
    log = _git(copy, "log", "--no-show-signature", f"-{MAX_COMMITS}", "--format=%h%x00%s%x00", f"{base}..{sha}").split("\0")
    commits = [{"id": i.strip(), "title": t} for i, t in zip(log[::2], log[1::2])]
    files = [f for f in _git(copy, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", base, sha).split("\0") if f]
    return {
        "sha": sha, "base": base, "branch": branch, "to": s["branch"], "remote": s["remote"],
        "commits": commits, "commit_count": count, "files": files[:MAX_FILES], "file_count": len(files),
        "release": s["release"]["run"] if s["release"] else None,
    }


def push(project: str, sha: str, expect: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Push exactly this commit. `expect`: what the owner saw; push.json must still say the same."""
    now = look(project, "approved", sha)
    for k in ("remote", "to", "release"):
        if expect is not None and expect.get(k) != now[k]:
            raise PushRefused("push.json changed after the owner said yes. Ask again.")
    s = settings(project)
    try:
        _git(_copy_for(project), *_login(), "push", "-q", "--no-verify", s["remote"], f"{sha}:refs/heads/{s['branch']}", timeout=PUSH_TIMEOUT)
    except subprocess.CalledProcessError:
        raise PushRefused("GitHub refused the push.")
    return now


def release(project: str, sha: str) -> Dict[str, Any]:
    """Run the owner's command in a clean copy of the pushed commit. The output is for the owner only."""
    s = settings(project)
    r = s["release"]
    if not r or "folder" not in r:
        raise PushRefused("push.json has no release for this project.")
    place: Path = r["folder"]
    try:
        if not (place / ".git").exists():
            place.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", *_login(), "clone", "-q", s["remote"], str(place)], check=True, capture_output=True, timeout=PUSH_TIMEOUT * 2)
        _git(place, *_login(), "fetch", "-q", "--no-tags", s["remote"], s["branch"], timeout=PUSH_TIMEOUT)
        _git(place, "checkout", "-q", "--force", "--detach", sha)
        # Ignored files stay: the owner's .env lives there.
        _git(place, "clean", "-qfd")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise PushRefused("The release folder could not be brought to this commit.")
    shell = os.environ.get("SHELL") or "/bin/sh"
    try:
        p = subprocess.run([shell, "-lc", r["run"]], cwd=place, capture_output=True, text=True, errors="replace", timeout=RELEASE_TIMEOUT)
        return {"ok": p.returncode == 0, "exit_code": p.returncode, "output": (p.stdout + p.stderr)[-4000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": None, "output": "It took more than 20 minutes and was stopped."}


def _hand_over(project: str, sha: str, request_id: str, ticket: str, run: str) -> None:
    """Give the commit to the owner's install script. It goes on by itself, in launchd, and reports with the ticket."""
    r = settings(project)["release"]
    if not r or "install" not in r or r["run"] != run:
        raise PushRefused("It was pushed, but push.json or the install script changed after the owner said yes. Nothing was installed.")
    job = {"request_id": request_id, "ticket": ticket, "sha": sha, "copy": str(_copy_for(project))}
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR")}
    try:
        p = subprocess.run(["/usr/bin/python3", "-I", str(r["install"]), "start"], input=json.dumps(job), env=env, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise PushRefused("It was pushed, but the install could not be started. The old relay still runs.")
    if p.returncode != 0:
        why = (p.stdout.strip().splitlines() or ["The install could not be started."])[-1]
        raise PushRefused(f"It was pushed, but not installed. {why[:200]}")


def carry_out(request_id: str, claim: Callable[[str], Dict[str, Any]], tell: Callable[[str, Dict[str, Any]], None], ticket: str = "") -> None:
    """Do one approved request. What to push comes from the gateway, which gives it once and only after a yes."""
    with _busy:
        try:
            job = claim(request_id)
        except Exception:
            return  # not approved, already done, or not for this computer
        pushed = False
        try:
            push(job["project"], job["sha"], job)
            pushed = True
            if not job.get("release"):
                tell(request_id, {"status": "done", "pushed": True})
                return
            tell(request_id, {"status": "releasing", "pushed": True})
            if str(job["release"]).startswith(NEW_RELAY):
                _hand_over(job["project"], job["sha"], request_id, ticket, job["release"])
                return  # the last word is the script's
            r = release(job["project"], job["sha"])
            tell(request_id, {"status": "done" if r["ok"] else "failed", "pushed": True, "released": r["ok"], "note": "" if r["ok"] else "It was pushed, but the release failed. The owner can see the output.", "output": r["output"]})
        except PushRefused as e:
            tell(request_id, {"status": "failed", "pushed": pushed, **({"released": False} if pushed else {}), "note": str(e)})
        except Exception as e:  # never leave a request hanging
            tell(request_id, {"status": "failed", "pushed": pushed, "note": f"Something broke on the computer ({type(e).__name__})."})
