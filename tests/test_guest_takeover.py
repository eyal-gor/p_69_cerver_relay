"""A guest's session that an agent takes over must stay behind the guest fence."""

import pytest

from branch_monkey_mcp.bridge_and_local_actions.agent_manager import LocalAgentManager
from branch_monkey_mcp.cerver_compute import shell_sandbox
from branch_monkey_mcp.computer_runtime import guest_fence


@pytest.mark.skipif(not guest_fence.fence_status()[0], reason="no guest fence here")
def test_a_guest_that_becomes_an_agent_stays_a_guest():
    m = LocalAgentManager()
    sid = shell_sandbox.create_shell_sandbox({"pool_session": True, "env": {"TOKEN": "t"}}, None)["sandbox_id"]
    ws = shell_sandbox.get_shell_sandbox(sid)["working_dir"]
    m.recover_agent(agent_id=sid, cli_session_id=None, cli_tool="claude", working_dir="/Users", cerver_session_id="s")
    a = m._agents[sid]
    assert a.pool_session and a.work_dir == ws and a.extra_env == {"TOKEN": "t"}
    m.recover_agent(agent_id="later", cli_session_id="cli", cli_tool="claude", working_dir=ws, cerver_session_id="s")
    assert m._agents["later"].pool_session
    m.recover_agent(agent_id="mine", cli_session_id="cli", cli_tool="claude", working_dir="/tmp", cerver_session_id="s")
    assert not m._agents["mine"].pool_session
    shell_sandbox.delete_shell_sandbox(sid)
