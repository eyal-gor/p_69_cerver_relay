"""
A shell sandbox: run a command in a directory, return what it printed.

Cerver's workflow engine runs a `shell` step by asking this relay for a
sandbox with ``engine: "shell"`` and then POSTing the command to ``/run``.
Every such request used to open a Claude Code session and hand it the
command as a prompt — the agent parked itself as "paused", the command never
ran, and the step hung on cerver until it was swept. One kompany system
failed every night for two months that way.

A shell sandbox here is a working directory and nothing else. ``run`` executes
the command with the shell, bounded by the timeout, and answers with stdout,
stderr and the exit code — the shape cerver already reads.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import time
import uuid
from typing import Any, Dict, List, Optional

from ..computer_runtime import guest_fence, project_scope

_SANDBOXES: Dict[str, Dict[str, Any]] = {}


def create_shell_sandbox(metadata: Dict[str, Any], timeout_ms: Optional[int]) -> Dict[str, Any]:
    """Register a shell sandbox and return the provider-shaped descriptor.

    Someone else's session (``pool_session``, set by the gateway when the
    caller isn't this machine's owner) never gets the folder it asks for: it
    gets a fresh workspace, and every command runs inside the guest fence.
    """
    sandbox_id = f"shell_{uuid.uuid4().hex[:12]}"
    guest = bool(metadata.get("pool_session"))
    folders = project = None
    if guest:
        ok, why = guest_fence.fence_status()
        if not ok:
            raise PermissionError(f"This machine can't run other people's sessions safely: {why}.")
        working_dir = guest_fence.new_workspace(sandbox_id)
    else:
        asked = metadata.get("working_dir") or metadata.get("cwd")
        working_dir, folders = project_scope.resolve(metadata, str(asked) if asked else None, shell=True)
        # An agent may take this session over (recover_agent): it stays in the
        # same folders. On an open computer (None) its rules reach the agent.
        project = folders or None
        project_scope.remember(metadata.get("cerver_session_id"), project)
        working_dir = working_dir or os.getcwd()
        if not os.path.isdir(working_dir):
            working_dir = os.getcwd()
    env = metadata.get("env") if isinstance(metadata.get("env"), dict) else {}
    record = {
        "sandbox_id": sandbox_id,
        "working_dir": working_dir,
        "env": {str(k): str(v) for k, v in env.items()},
        "created_at": time.time(),
        "timeout_ms": timeout_ms,
        "runs": 0,
        "guest": guest,
        "folders": folders,
        "project_folders": project,
        "owner": project_scope.is_owner(metadata),
    }
    _SANDBOXES[sandbox_id] = record
    return {
        "sandbox_id": sandbox_id,
        "remote_sandbox_id": sandbox_id,
        "provider": "cerver_local_provider",
        "engine": "shell",
        "status": "ready",
        "created_at": record["created_at"],
        "metadata": {**metadata, "cwd": working_dir, **({"folders": folders} if folders else {})},
        "capabilities": ["shell", "local-computer"],
    }


def _guest_path() -> str:
    """The PATH the relay probed at startup (finds node/claude/python), else the host's."""
    try:
        from ..computer_runtime import agent_environment
        return agent_environment.get_path_for_subprocess() or os.environ.get("PATH", "")
    except Exception:
        return os.environ.get("PATH", "")


def get_shell_sandbox(sandbox_id: str) -> Optional[Dict[str, Any]]:
    return _SANDBOXES.get(sandbox_id)


def delete_shell_sandbox(sandbox_id: str) -> bool:
    record = _SANDBOXES.pop(sandbox_id, None)
    if record and record.get("guest"):
        # A guest's workspace goes with its session.
        shutil.rmtree(record["working_dir"], ignore_errors=True)
    elif record:
        project_scope.drop_empty_folder(record["working_dir"])
    return record is not None


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _children(pids: List[int]) -> List[int]:
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    pairs = [line.split() for line in out.splitlines()]
    return [int(p[0]) for p in pairs if len(p) == 2 and int(p[1]) in pids]


def _kill_all(pid: int) -> None:
    """Stop a command and everything still under it.

    Killing the shell alone left its programs running, and the caller waiting
    for them past the limit. Each one is paused before its children are looked
    up, so it can't start another in between.

    Never awaits: on a Mac, newer Pythons take a paused child for a finished one
    and wait for it on the event loop, so the kill has to come first.
    """
    found, look = [], [pid]
    while look:
        for p in look:
            _signal(p, signal.SIGSTOP)
        found += look
        look = [p for p in _children(look) if p not in found]
    for p in found:
        _signal(p, signal.SIGKILL)


async def run_in_shell_sandbox(
    sandbox_id: str,
    command: str,
    timeout_seconds: int,
    envs: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run ``command`` in the sandbox's directory; never raise for a failing command."""
    record = _SANDBOXES[sandbox_id]
    extra = {**record["env"], **({str(k): str(v) for k, v in (envs or {}).items()})}
    started = time.time()
    step_folder = None
    if record.get("guest"):
        # Someone else's command: no inherited env, fenced to its workspace.
        path_value = _guest_path()
        env = guest_fence.guest_env(record["working_dir"], path_value, extra)
        argv = guest_fence.wrap(["/bin/sh", "-c", command], record["working_dir"], path_value)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=record["working_dir"],
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    elif record.get("folders") and project_scope.is_model_step(command):
        # One question to the owner's Claude: it may sign in, but starts in an
        # empty folder and takes nothing from the session. A project's settings
        # or a session's variables could send the sign-in somewhere else.
        path_value = _guest_path()
        cwd = project_scope._empty_folder()
        env = project_scope.scoped_env({**os.environ, "PATH": path_value}, {}, [cwd], agent=True)
        try:
            proc = await asyncio.create_subprocess_exec(
                *project_scope.wrap(["/bin/sh", "-c", command], cwd, [cwd], path_value, agent=True),
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except BaseException:
            shutil.rmtree(cwd, ignore_errors=True)
            raise
        step_folder = cwd
    elif record.get("folders") is not None:
        # Kept in its project (project_scope.py).
        path_value = _guest_path()
        env = {**os.environ, "PATH": path_value}
        env = project_scope.scoped_env(env, extra, record["folders"]) if record["folders"] else {**env, **extra}
        proc = await asyncio.create_subprocess_exec(
            *project_scope.wrap(["/bin/sh", "-c", command], record["working_dir"], record["folders"], path_value),
            cwd=record["working_dir"],
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    else:
        env = {**os.environ, **extra}
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=record["working_dir"],
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=max(1, timeout_seconds))
        exit_code = proc.returncode if proc.returncode is not None else 0
        timed_out = False
    except asyncio.TimeoutError:
        # Once the shell has ended, its number may belong to another program.
        if proc.returncode is None:
            _kill_all(proc.pid)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=5)
        except asyncio.TimeoutError:
            # Something that left the command's family still holds its output.
            out, err = b"", b""
        exit_code = 124
        timed_out = True
    finally:
        if step_folder:
            shutil.rmtree(step_folder, ignore_errors=True)
    # Said on its own field, and next to the error when the command failed.
    # Never in the output of one that worked: the next step reads that.
    note = None if record.get("guest") or step_folder else project_scope.no_project_note(record.get("folders"), bool(record.get("owner")))
    record["runs"] += 1
    stdout = out.decode("utf-8", errors="replace")
    stderr = err.decode("utf-8", errors="replace")
    if timed_out:
        stderr = (stderr + f"\n[shell sandbox] killed after {timeout_seconds}s").strip()
    if note and exit_code:
        stderr = f"{stderr.rstrip()}\n[cerver] {note}".lstrip()
    return {
        **({"note": note} if note else {}),
        "stdout": stdout[-200_000:],
        "stderr": stderr[-50_000:],
        "exit_code": exit_code,
        "duration_ms": int((time.time() - started) * 1000),
        "cwd": record["working_dir"],
        "sandbox_id": sandbox_id,
        "engine": "shell",
    }
