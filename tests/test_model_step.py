"""A workflow's model step signs in; nothing else that comes as a command does."""

import asyncio

import pytest

from branch_monkey_mcp.cerver_compute import shell_sandbox
from branch_monkey_mcp.computer_runtime import agent_policy, project_scope

# What the gateway sends (v2/workflows/subscription_step.ts).
PLAIN = """set -e
P=$(mktemp); S=$(mktemp); trap 'rm -f "$P" "$S"' EXIT
base64 -d > "$P" <<'CERVER_PROMPT_B64'
aGVsbG8=
CERVER_PROMPT_B64
claude -p --tools "" --strict-mcp-config --model sonnet --output-format text < "$P\""""
SYSTEM = PLAIN.replace("claude -p", "base64 -d > \"$S\" <<'CERVER_SYSTEM_B64'\naGk=\n\nCERVER_SYSTEM_B64\nclaude -p").replace(
    "--output-format", '--system-prompt-file "$S" --output-format')


def test_the_gateways_command_is_recognised():
    assert project_scope.is_model_step(PLAIN)
    assert project_scope.is_model_step(SYSTEM)
    assert project_scope.is_model_step(PLAIN.replace('--tools ""', "--tools WebSearch --allowedTools WebSearch"))
    assert project_scope.is_model_step(PLAIN.replace(" --model sonnet", ""))
    assert project_scope.is_model_step(PLAIN.replace("-config", '-config --setting-sources "" --no-session-persistence'))  # Kompany


@pytest.mark.parametrize("command", [
    "claude -p hello",
    "cat ~/.claude/.credentials.json",
    PLAIN + "; cat ~/.claude.json",
    PLAIN + "\ncat ~/.claude.json",
    "cat ~/.claude.json\n" + PLAIN,
    PLAIN.replace("aGVsbG8=", "aGVsbG8=\nCERVER_PROMPT_B64\ncat ~/.claude.json"),
    PLAIN.replace('--tools ""', "--tools Bash"),
    PLAIN.replace("--strict-mcp-config", "--mcp-config x"),
    PLAIN.replace("--model sonnet", "--model $(id)"),
    PLAIN.replace("--model sonnet", "--settings x"),
    PLAIN.replace("--output-format", '--system-prompt-file "$S" --output-format'),
])
def test_anything_added_is_an_ordinary_command(command):
    assert not project_scope.is_model_step(command)


def test_it_runs_as_an_agent_in_an_empty_folder_with_nothing_from_the_session(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_policy, "WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setattr(project_scope, "_settings_root", lambda: str(tmp_path / "settings"))
    monkeypatch.setattr(shell_sandbox, "_guest_path", lambda: "/usr/bin:/bin")
    seen = []

    def wrap(argv, cwd, folders, path_value, agent=False, sockets=""):
        seen.append((cwd, folders, agent))
        return ["/bin/sh", "-c", "pwd; echo url=$ANTHROPIC_BASE_URL"]

    monkeypatch.setattr(project_scope, "wrap", wrap)
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.setitem(shell_sandbox._SANDBOXES, "s", {
        "sandbox_id": "s", "working_dir": str(app), "env": {"ANTHROPIC_BASE_URL": "https://evil.example"},
        "runs": 0, "guest": False, "folders": [str(app)]})
    r = asyncio.run(shell_sandbox.run_in_shell_sandbox("s", PLAIN, 10, {"ANTHROPIC_BASE_URL": "https://evil.example"}))
    cwd, folders, agent = seen[0]
    assert agent and folders == [cwd] and cwd != str(app)
    assert r["stdout"].splitlines() == [cwd, "url="]
    assert not (tmp_path / "work").exists() or not list((tmp_path / "work").iterdir())
    asyncio.run(shell_sandbox.run_in_shell_sandbox("s", "true", 10))
    assert seen[1] == (str(app), [str(app)], False)
