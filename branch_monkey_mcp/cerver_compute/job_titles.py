"""A plain title for each job on the Agents page: what it was for, not the
command that ran. The raw text stays in `task` for whoever wants it.
"""

import base64
import json
import re
from typing import Optional

_PROMPT = re.compile(r"_PROMPT_B64'?\s+([A-Za-z0-9+/=\s]+)")
_SHELL = re.compile(r"^(set -|cd |export |for |if |\w+=|[\w./~-]+ .*(\||&&|;|\s--?\w)|(node|python3?|bash|sh|git|npm|npx|bun|curl|ls|cat|echo) )")
_SCRIPT = re.compile(r"([\w-]+)\.(?:mjs|cjs|js|ts|py|sh|rb)\b")
MAX = 90


def _sentence(text: str, whole: bool = True) -> str:
    """First sentence of a request, as a title."""
    line = next((x.strip(" #*-\t") for x in text.splitlines() if x.strip(" #*-\t")), "")
    line = re.sub(r"\s*\([^)]*(?:_id|=)[^)]*\)?", "", line)  # (machine_id="…")
    first = re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0]
    cut = len(first) > MAX or (first == line and not whole)
    if len(first) > MAX:
        first = first[:MAX]
    if cut and " " in first:
        first = first.rsplit(" ", 1)[0]  # the last word may be half a word
    first = first.rstrip(" .:,;(")
    return first[:1].upper() + first[1:] + ("…" if cut and first else "")


def _prompt(text: str, whole: bool) -> str:
    t = text.strip()
    goal = re.search(r'"goal"\s*:\s*"((?:[^"\\]|\\.)*)', t[:2000])
    paused = goal and re.match(r"(.{3,60}?) paused at\b", goal.group(1))
    if paused:
        return paused.group(1) + " (paused)"
    if re.match(r"reply with (exactly|only)\b", t, re.I):
        return "Quick test"
    if goal:
        return _sentence(goal.group(1).replace('\\"', '"'), whole or len(goal.group(0)) < len(t[goal.start():]))
    if re.match(r"the previous step returned", t, re.I):
        return "Continue from the previous step"
    head = re.match(r"([A-Z][A-Z' ]{3,60}?)\s*(?:\(|:|$)", t)
    if head:  # data first, request later: a heading doesn't say what the job was
        return "AI step (no name given)"
    return _sentence(t, whole)


def _command(task: str) -> str:
    if re.search(r"\bgit\b.*\blog\b", task):
        return "Check recent code changes"
    script = _SCRIPT.search(task)
    if script:
        words = re.sub(r"[-_]+", " ", script.group(1)).strip()
        return f"Run “{words}”"
    return "Run a command"


def _name(name: Optional[str]) -> str:
    """The session's own name, when a person or a workflow gave it one."""
    n = " ".join((name or "").split())
    n = re.sub(r"^(workflow|job|cron)\s*:\s*", "", n, flags=re.I)
    parts = n.split(" · ")
    if re.match(r"[\w-]+:[0-9a-f-]{20,}$", parts[0]):  # kompany-cron:<id>: only the step says anything
        n = " · ".join(parts[1:])
    if n.lower() in ("workflow shell step", "workflow", "step", "run", "load", "chat", "shell"):
        return ""
    if " · " in n and not _PROMPT.search(n):  # "Company · System", as the workflow's owner named it
        return n if len(n) <= MAX else n[:MAX].rsplit(" ", 1)[0] + "…"
    if not n or _PROMPT.search(n) or _SHELL.match(n) or re.match(r"(cerver|session|untitled|sandbox)\b", n, re.I) or re.fullmatch(r"[0-9a-f-]{8,}", n):
        return ""
    if re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)+", n):  # find-customers
        n = n.replace("-", " ")
    return _sentence(n)


def kind(task: str) -> str:
    """'AI step' for a prompt handed to an agent through a command, 'command' for a plain one."""
    if _PROMPT.search(task):
        return "AI step"
    return "command"


def title(task: str, name: Optional[str] = None, shell: bool = True, whole: bool = True) -> str:
    """whole=False: `task` is only the first words of the job."""
    task = (task or "").strip()
    named = _name(name)
    if named:
        return named
    m = _PROMPT.search(task)
    if m:
        # The encoded text ends at a line of its own; joined into one line it ends at a space.
        raw = m.group(1).split("CERVER")[0]
        b64 = "".join(raw.split()) if "\n" in m.group(0) else raw.split()[0]
        try:
            text = base64.b64decode(b64[: len(b64) // 4 * 4]).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            text = ""
        return (_prompt(text, whole) if text.strip() else "") or "AI step"
    if shell:
        return _command(task) if task else "Run a command"
    return _prompt(task, whole) or "No text"
