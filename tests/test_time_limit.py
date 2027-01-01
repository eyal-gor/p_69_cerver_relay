"""A command stops at its time limit, with everything it started."""

import asyncio
import time

import pytest

from branch_monkey_mcp.cerver_compute import shell_sandbox as sh


@pytest.mark.parametrize("command", [
    "echo begun; sleep 20; echo end",
    "echo begun; (sleep 20; echo end) & (sh -c 'sleep 20; echo end'); wait",
])
def test_a_command_stops_at_its_limit(tmp_path, command):
    sh._SANDBOXES["t"] = {"working_dir": str(tmp_path), "env": {}, "runs": 0, "folders": None}
    late = tmp_path / "late"
    try:
        t = time.time()
        out = asyncio.run(sh.run_in_shell_sandbox("t", f"(sleep 3; touch {late}) & {command}", 1))
        assert time.time() - t < 2.5
        assert out["exit_code"] == 124 and "killed after 1s" in out["stderr"]
        assert "end" not in out["stdout"]
        time.sleep(2.5)
        assert not late.exists()
    finally:
        sh._SANDBOXES.pop("t")


def test_a_quick_command_is_left_alone(tmp_path):
    sh._SANDBOXES["t"] = {"working_dir": str(tmp_path), "env": {}, "runs": 0, "folders": None}
    try:
        assert asyncio.run(sh.run_in_shell_sandbox("t", "echo hi", 5))["stdout"] == "hi\n"
    finally:
        sh._SANDBOXES.pop("t")
