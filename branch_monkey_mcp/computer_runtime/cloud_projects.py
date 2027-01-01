"""
The owner's project list, kept in Cerver as well as on this computer.

Cerver keeps one list per computer: which folders each project has there. The
owner sees all computers on one page, and a change there reaches the computer.
This computer's own file (project_scope.PROJECTS_FILE) stays what sessions are
checked against, so everything works the same when Cerver can't be reached.

Both sides can change the list. What the owner changed in the file since the
last sync goes up first, and wins. Then Cerver's list comes down.

A folder that comes from Cerver is checked here before it counts:
  - it exists, and is inside the owner's home folder, also after following links
  - it isn't the home folder itself, the Library, or anything hidden (keys,
    logins and Cerver's own settings live in hidden folders)
  - it isn't a folder the owner blocked on this computer
  - it isn't inside another listed folder, or around one: an agent working in
    the outer one could swap the inner one for a link to somewhere else
One that fails is not opened; the page says why. The owner can still list such
a folder by hand, in the file on this computer.
"""

from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import agent_policy, project_scope

SYNCED_FILE = os.path.expanduser("~/.cerver/projects-synced.json")
MAX_FOUND = 300

Listed = Dict[str, List[str]]
Post = Callable[[Dict[str, Any]], Dict[str, Any]]

_lock = threading.Lock()


def short(path: str) -> str:
    """~/Code/shop: the same words on every computer."""
    p = os.path.normpath(os.path.expanduser(path))
    home = os.path.normpath(os.path.expanduser("~"))
    return "~" + p[len(home):] if p == home or p.startswith(home + os.sep) else p


def _read(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _write(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def _synced() -> Listed:
    try:
        d = json.loads(_read(SYNCED_FILE) or b"{}")
        return {str(k): [str(x) for x in v] for k, v in d.items()} if isinstance(d, dict) else {}
    except (ValueError, TypeError, AttributeError):
        return {}


def changes(now: Listed, before: Listed) -> Dict[str, Optional[List[str]]]:
    """What the owner changed in the file. None = removed."""
    out: Dict[str, Optional[List[str]]] = {k: v for k, v in now.items() if before.get(k) != v}
    out.update({k: None for k in before if k not in now})
    return out


def refuse(folder: str, blocked: Optional[List[str]] = None) -> Optional[str]:
    """Why a folder named from outside this computer may not be opened."""
    home = os.path.realpath(os.path.expanduser("~"))
    if not (folder.startswith("~/") or folder.startswith("/")):
        return "It isn't a full path."
    real = os.path.realpath(os.path.expanduser(folder))
    if not os.path.isdir(real):
        return "There is no such folder on this computer."
    for p in (os.path.normpath(os.path.expanduser(folder)), real):
        base = home if p.startswith(home + os.sep) else os.path.normpath(os.path.expanduser("~"))
        if not p.startswith(base + os.sep):
            return "It isn't inside your home folder."
        parts = p[len(base) + 1:].split(os.sep)
        if any(x.startswith(".") for x in parts) or parts[0].lower() == "library":
            return "It is a hidden or system folder."
    for b in agent_policy.blocked_paths() if blocked is None else blocked:
        if _touch(real, b):
            return "You blocked this folder, or one inside it, on this computer."
    return None


def _touch(a: str, b: str) -> bool:
    """The same folder, or one inside the other. A Mac reads Taxes and taxes as one name."""
    a, b = a.casefold(), b.casefold()
    return project_scope._inside(a, b) or project_scope._inside(b, a)


def _nested(folder: str, listed: List[str]) -> Optional[str]:
    real = project_scope._real(folder)
    for other in listed:
        o = project_scope._real(other)
        if o.casefold() != real.casefold() and _touch(real, o):
            return f"It is inside {short(other)}, or around it. Two listed folders can't hold each other."
    return None


def merge(raw: Dict[str, Any], cloud: Listed) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """The file's new content, and the projects that were not taken over, with why."""
    out, refused = {}, {}
    # A project that isn't taken over keeps its old folders, so those count too.
    here = {short(f) for v in raw.values() for f in ([v] if isinstance(v, str) else v or [])}
    every = [f for v in cloud.values() for f in v if f in here or not refuse(f)]
    every += [f for k, v in raw.items() if k in cloud for f in ([v] if isinstance(v, str) else v or []) if short(f) not in cloud[k]]
    for name, v in raw.items():
        if name in cloud:
            out[name] = v
    for name, folders in cloud.items():
        mine = [short(x) for x in ([raw[name]] if isinstance(raw.get(name), str) else raw.get(name) or [])]
        if name in raw and mine == folders:
            continue  # as the owner wrote it
        others = [f for f in every if short(f) not in mine or short(f) in folders]
        why = next((f"{f}: {w}" for f in folders if f not in mine for w in [refuse(f) or _nested(f, others)] if w), None)
        if why or not folders:
            refused[name] = why or "It has no folders."
        else:
            out[name] = folders
    return out, refused


def clean_remote(url: Optional[str]) -> Optional[str]:
    """github.com/me/shop: which repository a folder holds. Never a login or a key."""
    m = re.fullmatch(r"(?:[a-z+]+://)?(?:[^@/\s]*@)?([A-Za-z0-9.-]+\.[A-Za-z]+)(?::\d+)?[:/]([\w./~-]+?)(?:\.git)?/?", (url or "").strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def look_around(listed: Listed) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """(repository of each listed folder, git folders that are in no project yet)."""
    from ..project_discovery import discover_git_projects, get_git_remote_url
    mine = {project_scope._real(f): f for v in listed.values() for f in v}
    git: Dict[str, str] = {}
    for real, f in mine.items():
        r = clean_remote(get_git_remote_url(real)) if os.path.isdir(real) else None
        if r:
            git[f] = r
    found = []
    for p in discover_git_projects():
        real = os.path.realpath(p["path"])
        if any(project_scope._inside(real, m) for m in mine) or refuse(short(p["path"])):
            continue
        found.append({"folder": short(p["path"]), "git": clean_remote(p.get("remote_url"))})
    return git, found[:MAX_FOUND]


def sync(post: Post, look: Callable[[Listed], Tuple[Dict[str, str], List[Dict[str, Any]]]] = look_around) -> Dict[str, Any]:
    """One round. ``post`` sends to Cerver and returns its answer, or raises."""
    with _lock:
        for _ in range(3):
            before = _read(project_scope.PROJECTS_FILE)
            project_scope.projects()  # raises when the file is broken: then nothing is sent or changed
            raw: Dict[str, Any] = json.loads(before) if before else {}
            now = {k: [short(f) for f in v] for k, v in project_scope.projects().items()}
            base = _synced()
            # A missing file is a lost file, not "remove everything".
            send = changes(now, base if before is not None else {})
            git, found = look(now)
            got = post({"changes": send, "git": git, "found": found, "has": now})
            if got.get("first"):
                # Cerver never heard this computer's list: a new id, or a lost
                # record. What it has is not the whole list, also when the owner
                # already added something on the page. Ours goes up whole first.
                got = post({"all": True, "changes": dict(now), "git": git, "found": found, "has": now})
                if got.get("first"):
                    raise ValueError("Cerver didn't keep the project list")
            cloud = got.get("projects")
            if not isinstance(cloud, dict) or not all(isinstance(v, list) and all(isinstance(f, str) for f in v) for v in cloud.values()):
                raise ValueError("Cerver sent no project list")
            if _read(project_scope.PROJECTS_FILE) != before:
                continue  # the owner is editing it right now: look again
            new, refused = merge(raw, cloud)
            if new != raw or before is None and new:
                _write(project_scope.PROJECTS_FILE, new)
            has = {k: [short(f) for f in ([v] if isinstance(v, str) else v)] for k, v in new.items()}
            _write(SYNCED_FILE, has)
            if refused != (got.get("refused") or {}) or has != now:
                post({"changes": {}, "git": git, "found": found, "has": has, "refused": refused})
            return {"projects": len(has), "refused": refused}
        raise RuntimeError("The project list keeps changing on this computer")


# ---- who calls it: the relay's loop, and Cerver when the owner changed the page

_post: Optional[Post] = None


def connect(post: Optional[Post]) -> None:
    global _post
    _post = post


def sync_now() -> Dict[str, Any]:
    if _post is None:
        raise RuntimeError("This computer isn't connected to Cerver yet")
    return sync(_post)


def stamp() -> Optional[Tuple[int, int]]:
    """Changes when the file does."""
    try:
        s = os.stat(project_scope.PROJECTS_FILE)
        return s.st_mtime_ns, s.st_size
    except OSError:
        return None
