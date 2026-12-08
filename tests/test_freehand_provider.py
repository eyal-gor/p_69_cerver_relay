"""Freehand's --json events come out in the shared transcript vocabulary."""
from branch_monkey_mcp.bridge_and_local_actions.cli_providers import FreehandProvider, _PROVIDERS


def run(events):
    p = FreehandProvider()
    return p, [e for e in (p.normalize_event(x) for x in events) if e]


def test_registered():
    # get_provider() falls back to Claude when the binary is missing, so check the registry itself
    assert _PROVIDERS["freehand"].name == "freehand"


def test_commands():
    p = FreehandProvider()
    assert p.build_run_command("fix it", model="gpt-6").args == ["freehand", "-p", "fix it", "--json", "--model", "gpt-6"]
    assert p.build_resume_command("and tests", "s1").args == ["freehand", "--resume", "s1", "-p", "and tests", "--json"]
    assert "--json" not in p.build_text_command("hi").args
    assert p.build_run_command("x", system_prompt="be brief").args[2].startswith("be brief")


def test_stream():
    p, out = run([
        {"type": "session", "schema": 1, "id": "abc", "path": "/x", "version": "0.1", "resumed": False},
        {"type": "model_call", "turn": 1},
        {"type": "text", "delta": "Let me "}, {"type": "text", "delta": "look."},
        {"type": "tool_start", "name": "bash", "args": {"command": "ls"}},
        {"type": "tool_end", "name": "bash", "result": "a.py"},
        {"type": "model_call", "turn": 2},
        {"type": "reasoning", "delta": "hmm"},
        {"type": "text", "delta": "Done."},
        {"type": "result", "status": "completed", "summary": "Done.", "session": "abc", "model": "gpt-6", "usage": {"input_tokens": 5}},
    ])
    assert out[0] == {"type": "system", "subtype": "init", "session_id": "abc", "provider": "freehand"}
    assert out[1]["message"]["content"][0] == {"type": "text", "text": "Let me look."}
    assert out[1]["message"]["content"][1]["name"] == "bash"
    assert out[2]["message"]["content"][0]["content"] == "a.py"
    assert out[2]["message"]["content"][0]["tool_use_id"] == out[1]["message"]["content"][1]["id"]
    assert out[-1] == {"type": "result", "result": "Done.", "usage": {"input_tokens": 5}, "model": "gpt-6"}
    assert p.extract_session_id({"type": "session", "id": "abc"}) == "abc"


def test_failed_turn():
    _, out = run([{"type": "result", "status": "usage_limit", "summary": ""}])
    assert out[0]["is_error"] and "usage_limit" in out[0]["result"]
