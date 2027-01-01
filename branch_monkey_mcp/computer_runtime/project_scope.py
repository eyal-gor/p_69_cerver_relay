"""One session, one project: what a session may open on this computer.

A project is a name and its folders, listed by the owner on the computer in
~/.cerver/projects.json:

    {"noknok": ["~/Code/noknok", "~/Documents/noknok"], "blog": "~/Code/blog"}

One folder or several. A session starts in the folder it asks for, when that
is in the project, or else in the first one listed. It is told all of them: in
CERVER_PROJECT_FOLDERS, and an agent also in its instructions (folders_note).

A session sees its project's folders and nothing else of the owner's: not
other projects, not ~/.ssh, not the keys in the relay's own environment. The
project is the one it names (metadata ``project``), or the one its working folder
belongs to. Nothing else counts: not a label such as ``project_slug`` (Kompany
puts "kompany" on every company's work), and never the text of the task.

Closed by default: a session with no project gets the folder it was started in,
and with no folder an empty one, and says that no project was chosen
(no_project_note). Only the owner opens a computer further, on the computer
itself (agent_policy.py: "everything you can open").

Two rules keep this honest:
  - A session can only narrow, and blocked folders always win.
  - Nothing is guessed. A project this computer doesn't know is refused, never
    opened wide, and so is a folder that belongs to two projects.

Project names are the owner's: only a session the gateway marks as started by
the owner (is_owner) is told them.

The folders are settled when the session is created, by the relay, outside the
session's reach: the file is hidden from every session that is in a project.

Enforced with the system sandbox (sandbox-exec, bubblewrap), like the guest
fence. It is not a virtual machine.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import uuid
from typing import Any, Dict, List, Optional, Tuple

from . import guest_fence

PROJECTS_FILE = os.path.expanduser("~/.cerver/projects.json")
SAVED_FILE = os.path.expanduser("~/.cerver/session-projects.json")
KEEP = 500

# What an agent CLI needs of the owner's home to start and stay signed in.
_AGENT_ITEMS = (".claude", ".claude.json", ".codex", ".config/claude", ".config/codex", ".gemini", ".grok", ".local/state")
# …but not what later, wider sessions run or obey.
_AGENT_READ_ONLY = (".claude/settings.json", ".claude/settings.local.json", ".claude/CLAUDE.md", ".claude/commands",
                    ".claude/skills", ".claude/agents", ".claude/hooks", ".claude/plugins",
                    ".codex/config.toml", ".codex/AGENTS.md")
_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "TZ",
             "CERVER_GUEST", "CODEX_HOME")
_ENV_MODEL = ("ANTHROPIC_", "CLAUDE_CODE_", "OPENAI_", "GEMINI_", "XAI_")


def _real(p: str) -> str:
    return os.path.realpath(os.path.expanduser(p))


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _too_wide(folder: str) -> bool:
    """The home folder, or anything above it, is not a project."""
    return _inside(_real("~"), folder)


def projects() -> Dict[str, List[str]]:
    try:
        with open(PROJECTS_FILE) as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise PermissionError(f"Can't read this computer's project list ({PROJECTS_FILE}): {exc}")
    if not isinstance(raw, dict):
        raise PermissionError(f"This computer's project list ({PROJECTS_FILE}) is not a list of names and folders.")
    return {str(k): [str(x) for x in ([v] if isinstance(v, str) else v or [])] for k, v in raw.items()}


def _check(folders: List[str], policy: Dict[str, Any]) -> List[str]:
    from . import agent_policy
    out: List[str] = []
    for f in folders:
        r = _real(f)
        if not os.path.isdir(r):
            raise PermissionError(f"{f} is not a folder on this computer.")
        if _too_wide(r):
            raise PermissionError(f"{f} is too wide for one project: it holds your whole home folder.")
        agent_policy.check_cwd(r, policy)
        if r not in out:
            out.append(r)
    return out


def is_owner(metadata: Dict[str, Any]) -> bool:
    """May this session hear the names of the owner's projects? Only when the
    gateway says the owner started it (``caller``, which it sets itself), and
    never for a guest, a connected app or a customer of the owner's."""
    limited = any(metadata.get(k) for k in ("pool_session", "guest", "connected_app", "external_user_id"))
    return metadata.get("caller") == "owner" and metadata.get("access") != "none" and not limited


def _projects_of(folder: str, listed: Dict[str, List[str]]) -> List[str]:
    """Every project a folder belongs to."""
    return sorted(k for k, folders in listed.items() if any(_inside(folder, _real(f)) for f in folders))


def _empty_folder() -> str:
    from . import agent_policy
    d = os.path.join(agent_policy.WORK_ROOT, uuid.uuid4().hex[:12])
    os.makedirs(d, mode=0o700)
    return os.path.realpath(d)


def drop_empty_folder(folder: Optional[str]) -> None:
    """A folder made for a session that left nothing in it goes with it."""
    from . import agent_policy
    if folder and os.path.dirname(folder) == os.path.realpath(agent_policy.WORK_ROOT):
        try:
            os.rmdir(folder)
        except OSError:
            pass


def resolve(metadata: Dict[str, Any], working_dir: Optional[str], shell: bool = False) -> Tuple[Optional[str], Optional[List[str]]]:
    """(where to work, folders it may open). Closed unless something opens it:

      project named      that project's folders
      folder named       the project it belongs to, or that one folder;
                         refused when it belongs to more than one
      neither            an empty folder of its own (see no_project_note)
      access "none"      an empty folder, whatever this computer's rules say
                         (the gateway sends it for apps given no project)

    Folders None = no limit from here. Only a computer whose owner chose
    "everything you can open" (agent_access as_you) gives that.
    Raises PermissionError."""
    from . import agent_policy
    policy = agent_policy.load()
    name = metadata.get("project")
    # A connected app never opens a folder by its path, only a project by name.
    if metadata.get("access") == "none" or (metadata.get("connected_app") and not name):
        d = _empty_folder()
        return d, [d]
    listed = projects()
    if name and str(name) not in listed:
        if is_owner(metadata):
            known = ", ".join(sorted(listed)) or "none yet"
            raise PermissionError(f"This computer has no project called {name} (it has: {known}). Add it to {PROJECTS_FILE}.")
        raise PermissionError(f"This computer has no project called {name}.")
    want = _real(working_dir) if working_dir else ""
    if want and (not os.path.isdir(want) or _too_wide(want)):
        want = ""
    key = str(name or "")
    if want and not key:
        found = _projects_of(want, listed)
        if len(found) > 1:
            which = f" ({', '.join(found)})" if is_owner(metadata) else ""
            raise PermissionError(f"{working_dir} belongs to more than one project{which}. Start again with the project's name.")
        key = found[0] if found else ""
    if key:
        folders = _check(listed[key], policy)
        if not folders:
            raise PermissionError(f"The project {key} has no folders on this computer.")
        if want and not any(_inside(want, f) for f in folders):
            if name:
                raise PermissionError(f"{working_dir} is not part of the project {key}.")
            want = ""
        return want or folders[0], folders
    if policy["agent_access"] == "as_you" and metadata.get("access") != "own_folder":
        # Blocked folders hold for plain commands too, not only for agents.
        return working_dir, ([] if shell and agent_policy.active(policy) else None)
    if not want and policy.get("start_folder"):
        want = _real(str(policy["start_folder"]))
        want = "" if _too_wide(want) else want
    if not want:
        # Nothing was named, so nothing is opened: not the owner's
        # allowed_folders either. Those come on top of a named folder.
        d = _empty_folder()
        return d, [d]
    d = _check([want], policy)[0]
    extra = [r for r in map(_real, policy.get("allowed_folders", [])) if os.path.isdir(r)]
    return d, [d, *(r for r in extra if r != d)]


# ---- a workflow's model step -------------------------------------------------
#
# Cerver sends "one question, one answer" to the owner's Claude as a shell
# command (subscriptionCommand in the gateway, claudeQuestion in Kompany). Ordinary commands can't see
# Claude's sign-in, so this one command, letter for letter, runs as an agent.
# The question and system text are base64, the CLI gets no tools but web search.
_MODEL_STEP = re.compile(
    r"""set -e
P=\$\(mktemp\); S=\$\(mktemp\); trap 'rm -f "\$P" "\$S"' EXIT
base64 -d > "\$P" <<'CERVER_PROMPT_B64'
[A-Za-z0-9+/=\n]*
CERVER_PROMPT_B64
(?P<system>base64 -d > "\$S" <<'CERVER_SYSTEM_B64'
[A-Za-z0-9+/=\n]*
CERVER_SYSTEM_B64
)?claude -p (?:--tools ""|--tools WebSearch --allowedTools WebSearch) --strict-mcp-config(?: --setting-sources "" --no-session-persistence)?(?: --model [A-Za-z0-9][A-Za-z0-9._-]{0,63})?(?(system) --system-prompt-file "\$S") --output-format text < "\$P"\n?"""
)


def is_model_step(command: str) -> bool:
    return _MODEL_STEP.fullmatch(command) is not None


# ---- a session keeps its project across a relay restart ---------------------

def _saved() -> Dict[str, List[str]]:
    try:
        with open(SAVED_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(session_id: Optional[str], folders: Optional[List[str]]) -> None:
    if not session_id or folders is None:
        return
    d = _saved()
    d.pop(session_id, None)
    d[session_id] = folders
    os.makedirs(os.path.dirname(SAVED_FILE), exist_ok=True)
    tmp = SAVED_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(dict(list(d.items())[-KEEP:]), f)
    os.replace(tmp, SAVED_FILE)


def recall(session_id: Optional[str]) -> Optional[List[str]]:
    return _saved().get(session_id) if session_id else None


# ---- the fence --------------------------------------------------------------

def git_dir(folder: str) -> Optional[str]:
    """A git worktree keeps its history in the main repo. That folder, when it
    really lists this worktree: the ``.git`` file alone is the session's to edit."""
    try:
        with open(os.path.join(folder, ".git")) as f:
            line = f.read(4096).strip()
        if not line.startswith("gitdir:"):
            return None
        mine = os.path.realpath(os.path.join(folder, line[7:].strip()))
        with open(os.path.join(mine, "gitdir")) as f:
            back = os.path.realpath(f.read(4096).strip())
        if back != os.path.realpath(os.path.join(folder, ".git")) or os.path.basename(os.path.dirname(mine)) != "worktrees":
            return None
        return os.path.dirname(os.path.dirname(mine))
    except (OSError, IndexError):
        return None


def _open_folders(folders: List[str]) -> List[str]:
    out = list(folders)
    for f in folders:
        g = git_dir(f)
        if g and g not in out:
            out.append(g)
    return out


# Where language tools keep the programs themselves. PATH (or a project's own
# .venv) points at a small file that needs the rest of the folder to start.
_TOOLCHAINS = (
    "miniforge3", "miniconda3", "anaconda3", "mambaforge",
    ".local/share/uv/python", ".pyenv/versions", ".rustup/toolchains",
)


def _read_only(path_value: str, agent: bool) -> List[str]:
    """Tools on PATH, language toolchains, git's settings, and for an agent the relay's own programs
    (its tools bridge runs from there)."""
    home = _real("~")
    out = guest_fence._tool_read_dirs(path_value, with_links=platform.system() == "Darwin")
    out += [p for p in (os.path.join(home, ".gitconfig"), os.path.join(home, ".config/git/config"), os.path.join(home, ".config/git/ignore")) if os.path.exists(p)]
    out += [p for p in (_real(os.path.join(home, t)) for t in _TOOLCHAINS) if os.path.isdir(p)]
    if agent:
        out += [os.path.realpath(sys.prefix), os.path.realpath(sys.base_prefix), os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))]
        out += guest_fence._links_on_the_way(sys.executable)
    return [p for i, p in enumerate(out) if p not in out[:i]]


def _own_history(cwd: str) -> str:
    """Where Claude Code keeps this folder's conversations."""
    name = "".join(c if c.isascii() and c.isalnum() else "-" for c in os.path.realpath(cwd))
    return os.path.join(_real("~"), ".claude/projects", name)


def seatbelt_profile(cwd: str, folders: List[str], path_value: str, agent: bool, policy: Dict[str, Any], sockets: str = "") -> str:
    from . import agent_policy
    q = guest_fence._sb_str
    home = _real("~")
    lines = ["(version 1)", "(allow default)"]
    if folders:
        lines += [
            '(deny file-read* file-write* network-outbound (subpath "/Users") (subpath "/Volumes"))',
            # Looked up on the way to a folder, never listed.
            f'(allow file-read-metadata (literal "/Users") (literal {q(home)}))',
            # Programs other sessions run, and other sessions' leftovers.
            '(deny file-write* (subpath "/opt") (subpath "/usr/local") (subpath "/Applications") (subpath "/Library"))',
            f"(deny file-read* file-write* network-outbound (subpath {q(guest_fence._pool_dir())}) (subpath {q(_settings_root())}) (subpath {q(_sockets_root())}))",
            f"(allow file-read* file-write* network-outbound (subpath {q(settings_folder(folders))}))",
            f"(allow file-read-metadata (literal {q(_settings_root())}) (literal {q(_sockets_root())}))",
        ]
        # A path is only reachable when the folders above it can be looked up.
        above = set()
        for f in _open_folders(folders) + [cwd] + _read_only(path_value, agent):
            while _inside(f, home) and f != home:
                f = os.path.dirname(f)
                above.add(f)
        for p in sorted(above):
            lines.append(f"(allow file-read-metadata (literal {q(p)}))")
        for f in _open_folders(folders):
            lines.append(f"(allow file-read* file-write* network-outbound (subpath {q(f)}))")
        if agent:
            for item in _AGENT_ITEMS:
                kind = "literal" if item.endswith(".json") else "subpath"
                lines.append(f"(allow file-read* file-write* ({kind} {q(os.path.join(home, item))}))")
            lines.append(f"(allow file-read* (subpath {q(os.path.join(home, 'Library/Keychains'))}))")
            for item in _AGENT_READ_ONLY:
                lines.append(f"(deny file-write* (subpath {q(os.path.join(home, item))}))")
            # Conversations from other projects.
            lines.append(f"(deny file-read* file-write* (subpath {q(os.path.join(home, '.claude/projects'))}) (literal {q(os.path.join(home, '.claude/history.jsonl'))}))")
            lines.append(f"(allow file-read-metadata (literal {q(os.path.join(home, '.claude/projects'))}))")
            lines.append(f"(allow file-read* file-write* (subpath {q(_own_history(cwd))}))")
        for d in _read_only(path_value, agent):
            lines.append(f"(allow file-read* (subpath {q(d)}))")
        if not agent:
            lines.append('(deny process-exec (literal "/usr/bin/security"))')
        lines += [
            # The login keys held by ssh-agent.
            '(deny network-outbound (regex #"^/private/tmp/com\\.apple\\.launchd"))',
            '(deny process-exec (literal "/usr/bin/osascript"))',
            "(deny signal)", "(allow signal (target same-sandbox))",
        ]
    # Ways to have something else do it outside the fence.
    # launchctl also stops the owner's scheduled jobs, and restarts them: also the relay.
    lines += ["(deny lsopen)", "(deny job-creation)", "(deny appleevent-send)", '(deny process-exec (literal "/bin/launchctl"))',
              f"(deny network-outbound (remote ip \"localhost:{guest_fence.RELAY_PORT}\"))"]
    if sockets:
        lines.append(f"(allow file-read* network-outbound (subpath {q(sockets)}))")
    for b in agent_policy.blocked_paths(policy) + [_real(a) for a in policy.get("ask_folders", [])]:
        lines.append(f"(deny file-read* file-write* network-outbound (subpath {q(b)}))")
    return "\n".join(lines) + "\n"


def bwrap_args(cwd: str, folders: List[str], path_value: str, agent: bool, policy: Dict[str, Any], sockets: str = "") -> List[str]:
    from . import agent_policy
    home = _real("~")
    args = ["bwrap", "--bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    if folders:
        args = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--bind", "/tmp", "/tmp"]
        for d in ("/home", "/root", "/run/user", guest_fence._pool_dir(), _settings_root(), _sockets_root()):
            if os.path.isdir(d):
                args += ["--tmpfs", d]
        args += ["--bind", settings_folder(folders), settings_folder(folders)]
        for d in _read_only(path_value, agent):
            if os.path.exists(d):
                args += ["--ro-bind", d, d]
        if agent:
            for item in _AGENT_ITEMS:
                p = os.path.join(home, item)
                if os.path.exists(p):
                    args += ["--bind", p, p]
            for item in _AGENT_READ_ONLY:
                p = os.path.join(home, item)
                if os.path.exists(p):
                    args += ["--ro-bind", p, p]
            if os.path.isdir(os.path.join(home, ".claude/projects")):
                own = _own_history(cwd)
                os.makedirs(own, exist_ok=True)
                args += ["--tmpfs", os.path.join(home, ".claude/projects"), "--bind", own, own]
            if os.path.exists(os.path.join(home, ".claude/history.jsonl")):
                args += ["--ro-bind", "/dev/null", os.path.join(home, ".claude/history.jsonl")]
        for f in _open_folders(folders):
            args += ["--bind", f, f]
        for s in ("/run/docker.sock", "/var/run/docker.sock"):
            if os.path.exists(s) and not os.path.islink(os.path.dirname(s)):
                args += ["--ro-bind", "/dev/null", s]
    if sockets:
        args += ["--bind", sockets, sockets]
    for b in agent_policy.blocked_paths(policy) + [_real(a) for a in policy.get("ask_folders", [])]:
        if os.path.isdir(b):
            args += ["--tmpfs", b]
        elif os.path.exists(b):
            args += ["--ro-bind", "/dev/null", b]
    # Its own process list: that is how the relay's server knows it (guest_caller.py).
    return args + ["--chdir", os.path.realpath(cwd), "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--"]


def wrap(argv: List[str], cwd: str, folders: List[str], path_value: str, agent: bool = False, sockets: str = "") -> List[str]:
    """argv kept inside ``folders``. [] = only this computer's blocked folders."""
    from . import agent_policy
    policy = agent_policy.load()
    agent_policy.check_cwd(cwd, policy)
    ok, why = guest_fence.fence_status()
    if not ok:
        raise PermissionError(f"This computer can't keep a session in its project: {why}.")
    if platform.system() == "Darwin":
        return [guest_fence.SANDBOX_EXEC, "-p", seatbelt_profile(cwd, folders, path_value, agent, policy, sockets), *argv]
    guest_fence.had_guest = True
    return [*bwrap_args(cwd, folders, path_value, agent, policy, sockets), *argv]


def _settings_root() -> str:
    return os.path.join(os.path.realpath(tempfile.gettempdir()), f"cerver-projects-{os.getuid()}")


def _sockets_root() -> str:
    return os.path.join("/private/tmp" if platform.system() == "Darwin" else tempfile.gettempdir(), f"cerver-tools-{os.getuid()}")


def settings_folder(folders: List[str]) -> str:
    key = hashlib.sha256("\n".join(sorted(folders)).encode()).hexdigest()[:12]
    d = os.path.join(_settings_root(), key)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def no_project_note(folders: Optional[List[str]], owner: bool = False) -> Optional[str]:
    """What a session in an empty folder of its own says about it. The names
    of the projects are for the owner only."""
    from . import agent_policy
    if not folders or len(folders) != 1 or os.path.dirname(folders[0]) != os.path.realpath(agent_policy.WORK_ROOT):
        return None
    note = ("No project was chosen for this session, or the folder it asked for can't be used on this computer, "
            "so it works in an empty folder and can't open the owner's files. To pick a project, start a new session "
            "with the project's name (for example: cerver run --project NAME \"...\").")
    if owner:
        try:
            names = sorted(projects())
        except PermissionError:
            names = []
        note += f" Projects on this computer: {', '.join(names)}." if names else f" This computer has no projects yet: list them in {PROJECTS_FILE}."
    return note


def agent_note(folders: Optional[List[str]], cwd: str, owner: bool = False) -> Optional[str]:
    """What an agent is told about where it works, on every turn."""
    none = no_project_note(folders, owner)
    if none:
        return (none + "\nSay this to the person in your first answer, in one or two short sentences, including how to pick a project"
                " (leave it out only when they asked for an exact output format). Don't guess which project they meant.")
    return folders_note(folders, cwd)


def folders_note(folders: Optional[List[str]], cwd: str) -> Optional[str]:
    """What an agent is told when it has more than the folder it starts in."""
    from . import agent_policy
    if not folders or len(folders) < 2 or agent_policy.load()["agent_access"] == "vm":  # a VM gets only cwd
        return None
    return "\n".join([
        f"This session starts in {os.path.realpath(cwd)}. It can open these folders, and no others of the computer's owner:",
        *(f"- {f}" for f in folders),
        "Use full paths for the other folders. When you work in one, read its own CLAUDE.md or AGENTS.md first, if it has one.",
    ])


def scoped_env(env: Dict[str, str], given: Dict[str, str], folders: List[str], agent: bool = False) -> Dict[str, str]:
    """The relay's environment holds every project's keys. Pass on the basics,
    for an agent its model login, and what was given to this session."""
    out = {k: v for k, v in env.items() if k in _ENV_KEEP or (agent and k.startswith(_ENV_MODEL))}
    # Tools keep settings, logins and downloads in the home folder. Each project
    # gets a place of its own for them, so nothing passes between projects.
    cache = settings_folder(folders)
    out.update(XDG_CONFIG_HOME=os.path.join(cache, "config"))
    if not agent:
        out.update(XDG_STATE_HOME=os.path.join(cache, "state"), XDG_DATA_HOME=os.path.join(cache, "data"))
    out.update(XDG_CACHE_HOME=cache, UV_CACHE_DIR=os.path.join(cache, "uv"), npm_config_cache=os.path.join(cache, "npm"))
    out.update({str(k): str(v) for k, v in given.items()})
    out["CERVER_PROJECT_FOLDERS"] = os.pathsep.join(folders)  # like PATH
    return out


def socket_folder(agent_id: str) -> str:
    """A private folder for an agent's tools socket, outside its project."""
    d = os.path.join(_sockets_root(), agent_id)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def close_socket_folder(agent_id: str) -> None:
    shutil.rmtree(socket_folder(agent_id), ignore_errors=True)
