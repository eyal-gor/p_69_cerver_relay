import pytest


@pytest.fixture(autouse=True)
def _no_folders_in_the_real_home(tmp_path, monkeypatch):
    """Sessions with no project get a folder; tests keep theirs out of ~/.cerver."""
    from branch_monkey_mcp.computer_runtime import agent_policy
    monkeypatch.setattr(agent_policy, "WORK_ROOT", str(tmp_path / "work"))
