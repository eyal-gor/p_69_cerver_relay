"""A session kept in one project: what it can open, and what it can't."""

import asyncio
import json
import os
import platform
import shutil
import subprocess
import tempfile
import uuid

import pytest

from branch_monkey_mcp.bridge_and_local_actions.agent_manager import LocalAgentManager
from branch_monkey_mcp.cerver_compute import shell_sandbox
from branch_monkey_mcp.computer_runtime import agent_policy, guest_fence, project_scope

fenced = pytest.mark.skipif(not guest_fence.fence_status()[0], reason="no fence here")


@pytest.fixture
def home(monkeypatch):
    """Three folders in the real home (the fence is about /Users), and a list with one project of two."""
    root = os.path.join(os.path.expanduser("~"), f"cerver-scope-test-{uuid.uuid4().hex[:8]}")
    for d in ("app", "docs", "other"):
        os.makedirs(os.path.join(root, d))
        with open(os.path.join(root, d, "f"), "w") as f:
            f.write(f"text of {d}")
    monkeypatch.setattr(project_scope, "PROJECTS_FILE", os.path.join(root, "projects.json"))
    monkeypatch.setattr(project_scope, "SAVED_FILE", os.path.join(root, "saved.json"))
    monkeypatch.setattr(agent_policy, "RULES_FILE", os.path.join(root, "none"))
    monkeypatch.setattr(agent_policy, "POLICY_FILE", os.path.join(root, "rules.json"))
    monkeypatch.setattr(agent_policy, "WORK_ROOT", os.path.join(root, "work"))
    with open(project_scope.PROJECTS_FILE, "w") as f:
        json.dump({"shop": [root + "/app", root + "/docs"]}, f)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def rules(root, **r):
    with open(os.path.join(root, "rules.json"), "w") as f:
        json.dump(r, f)


def start(**metadata):
    sid = shell_sandbox.create_shell_sandbox(metadata, None)["sandbox_id"]

    def run(cmd):
        r = asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, cmd, 40))
        return r["stdout"] + r["stderr"]
    run.id = sid
    return run


@fenced
def test_a_project_is_all_of_its_folders_and_no_other(home):
    run = start(project="shop")
    assert run("pwd").strip() == home + "/app"
    assert run(f"cat f {home}/docs/f") == "text of apptext of docs"
    assert "ok" in run(f"echo x > {home}/docs/new && echo ok")
    assert "text of" not in run(f"cat {home}/other/f")
    run(f"echo x > {home}/other/new")
    assert not os.path.exists(home + "/other/new")
    run(f"ln -s {home}/other link")
    assert "text of" not in run("cat link/f")
    assert "shop" not in run(f"cat {home}/projects.json")


@fenced
def test_the_relays_keys_stay_out_and_the_sessions_own_come_in(home, monkeypatch):
    monkeypatch.setenv("OTHER_PROJECT_KEY", "secret-1")
    out = start(project="shop", env={"SHOP_KEY": "mine"})("env")
    assert "secret-1" not in out and "SSH_AUTH_SOCK" not in out and "SHOP_KEY=mine" in out


@fenced
def test_ordinary_work_still_works(home):
    subprocess.run("git init -q . && git add -A && git -c user.name=t -c user.email=t@t commit -qm one && git worktree add -q ../tree",
                   shell=True, cwd=home + "/app", check=True)
    run = start(project="shop")
    assert "one" in run("git log --oneline")
    assert "200" in run("curl -s -o /dev/null -w '%{http_code}' https://example.com")
    assert "hi" in run("python3 -c 'print(\"hi\")'")
    tree = start(access="own_folder", working_dir=home + "/tree")
    assert "one" in tree("git log --oneline")


def test_tool_settings_are_kept_per_project(home):
    a, b, a2 = (project_scope.scoped_env({}, {}, f)["XDG_CONFIG_HOME"] for f in (["/a"], ["/b"], ["/a"]))
    assert a == a2 != b
    if guest_fence.fence_status()[0]:
        other = os.path.join(project_scope.settings_folder([home + "/other"]), "login")
        with open(other, "w") as f:
            f.write("their login")
        run = start(project="shop")
        assert "their login" not in run(f"cat {other}")
        assert "ok" in run("mkdir -p $XDG_CONFIG_HOME && echo ok > $XDG_CONFIG_HOME/x && cat $XDG_CONFIG_HOME/x")


@fenced
def test_a_tool_installed_in_the_home_folder_works(home, monkeypatch):
    """npm under ~/.nvm: node looks up every folder on the way to the script."""
    os.makedirs(home + "/tools/v1/bin")
    with open(home + "/tools/v1/bin/say", "w") as f:
        f.write("#!/bin/sh\nstat " + home + "/tools >/dev/null && echo works\nls " + home + "\n")
    os.chmod(home + "/tools/v1/bin/say", 0o755)
    monkeypatch.setattr(shell_sandbox, "_guest_path", lambda: home + "/tools/v1/bin:/usr/bin:/bin")
    out = start(project="shop")("say")
    assert "works" in out and "other" not in out


def test_a_git_file_edited_to_point_elsewhere_opens_nothing(home):
    os.makedirs(home + "/other/.git/worktrees/x")
    with open(home + "/other/.git/worktrees/x/gitdir", "w") as f:
        f.write(home + "/somewhere/.git")
    with open(home + "/app/.git", "w") as f:
        f.write(f"gitdir: {home}/other/.git/worktrees/x")
    assert project_scope.git_dir(home + "/app") is None


def test_one_folder_works_as_before(home):
    for entry in (home + "/app", [home + "/app"]):
        with open(project_scope.PROJECTS_FILE, "w") as f:
            json.dump({"shop": entry}, f)
        d, folders = project_scope.resolve({"project": "shop"}, None)
        assert (d, folders) == (home + "/app", [home + "/app"])
        assert project_scope.folders_note(folders, d) is None


def test_a_session_starts_in_the_first_folder_or_the_one_it_asks_for(home):
    both = [home + "/app", home + "/docs"]
    assert project_scope.resolve({"project": "shop"}, None) == (home + "/app", both)
    assert project_scope.resolve({"project": "shop"}, home + "/docs") == (home + "/docs", both)


@fenced
def test_a_command_sees_the_list_of_folders(home):
    run = start(project="shop", working_dir=home + "/docs", env={"CERVER_PROJECT_FOLDERS": "/Users"})
    assert run("pwd; echo $CERVER_PROJECT_FOLDERS").split() == [home + "/docs", f"{home}/app:{home}/docs"]


@fenced
def test_an_agent_reaches_every_folder_and_nothing_outside(home):
    """The agent's fence is wider than a command's (sign-in, tools): same folders."""
    both = [home + "/app", home + "/docs"]
    os.symlink(home + "/other", home + "/docs/link")

    def agent(cmd):
        argv = project_scope.wrap(["/bin/sh", "-c", cmd], both[0], both, "/usr/bin:/bin", agent=True)
        r = subprocess.run(argv, cwd=both[0], capture_output=True, text=True, timeout=40)
        return r.stdout + r.stderr
    assert agent(f"cat f {home}/docs/f") == "text of apptext of docs"
    assert "ok" in agent(f"echo x > {home}/docs/new && echo ok")
    for way in (f"{home}/other/f", "../other/f", f"{home}/docs/../other/f", f"{home}/docs/link/f", f"{home}/projects.json"):
        out = agent(f"cat {way}")
        assert "text of" not in out and "shop" not in out, way
    agent(f"echo x > {home}/other/new; mv {home}/docs/f {home}/other/moved; ln {home}/other/f {home}/app/hard")
    assert sorted(os.listdir(home + "/other")) == ["f"] and not os.path.exists(home + "/app/hard")
    assert "other" not in agent(f"ls {home}")


def test_an_agent_is_told_its_folders_on_every_turn(home):
    m = LocalAgentManager()
    m.recover_agent(agent_id="a", cli_session_id="cli", cli_tool="claude", working_dir=home + "/docs", cerver_session_id=None)
    a = m._agents["a"]
    a.agents_md = "Be brief."
    for said in (m._instructions(a, "Hello."), m._instructions(a)):
        assert "Be brief." in said and f"starts in {home}/docs" in said
        assert f"- {home}/app\n- {home}/docs\n" in said and home + "/other" not in said


@fenced
def test_a_guest_gets_no_project_folders(home):
    """Naming a project, or one of its folders, opens nothing for someone else."""
    run = start(pool_session=True, project="shop", working_dir=home + "/app", cerver_session_id="g")
    ws = shell_sandbox.get_shell_sandbox(run.id)["working_dir"]
    out = run(f"pwd; env; cat {home}/app/f {home}/docs/f; ls {home}")
    assert "text of" not in out and "CERVER_PROJECT_FOLDERS" not in out and "docs\n" not in out
    run(f"echo x > {home}/docs/new")
    assert not os.path.exists(home + "/docs/new")
    m = LocalAgentManager()
    m.recover_agent(agent_id=run.id, cli_session_id=None, cli_tool="claude", working_dir=home + "/app", cerver_session_id="g")
    a = m._agents[run.id]
    assert a.pool_session and a.work_dir == ws and not a.folders and m._instructions(a) is None
    shell_sandbox.delete_shell_sandbox(run.id)


def test_unknown_or_blocked_is_refused(home):
    for bad in ({"project": "nope"}, {"project": "shop", "working_dir": home + "/other"}):
        with pytest.raises(PermissionError):
            project_scope.resolve(bad, bad.get("working_dir"))
    rules(home, agent_access="own_folder", blocked_folders=[home + "/docs"])
    with pytest.raises(PermissionError):
        project_scope.resolve({"project": "shop"}, None)


@pytest.mark.parametrize("asked", [None, "~", "/", "/Users", "/no/such/folder"])
def test_no_project_and_no_folder_is_an_empty_folder(home, asked):
    for shell in (True, False):
        d, folders = project_scope.resolve({"project_slug": "default"}, asked, shell=shell)
        assert folders == [d] and os.listdir(d) == [] and os.path.dirname(d) == os.path.realpath(home + "/work")


@fenced
def test_closed_by_default_for_real(home):
    run = start()
    for f in ("app", "docs", "other"):
        assert "text of" not in run(f"cat {home}/{f}/f")
    assert run("ls ~ 2>/dev/null; ls ~/Desktop 2>/dev/null; true") == ""
    assert "ok" in run("echo ok > mine && cat mine")
    assert "200" in run("curl -s -o /dev/null -w '%{http_code}' https://example.com")


def test_allowed_folders_come_only_with_a_named_folder(home):
    rules(home, agent_access="own_folder", allowed_folders=[home])
    d, folders = project_scope.resolve({}, None, shell=True)
    assert folders == [d] and os.listdir(d) == []
    assert project_scope.resolve({}, home + "/other")[1] == [home + "/other", home]
    assert project_scope.resolve({"project": "shop"}, None)[1] == [home + "/app", home + "/docs"]


def test_a_folder_brings_its_project(home):
    os.makedirs(home + "/app/src")
    assert project_scope.resolve({}, home + "/app/src") == (home + "/app/src", [home + "/app", home + "/docs"])
    assert project_scope.resolve({}, home + "/other") == (home + "/other", [home + "/other"])


def test_a_label_or_the_task_never_picks_a_project(home):
    """Kompany puts one label on every company's work: following it would open Kompany's own folders to all of them."""
    for md in ({"project_slug": "shop"}, {"source": "shop", "app_slug": "shop"},
               {"task": "work on the shop project", "title": "shop", "bootstrap_prompt": f"cd {home}/app"}):
        d, folders = project_scope.resolve(md, None)
        assert folders == [d] and os.listdir(d) == [] and project_scope.no_project_note(folders)


def test_the_folder_wins_over_the_label(home):
    with open(project_scope.PROJECTS_FILE, "w") as f:
        json.dump({"shop": [home + "/app"], "runs": [home + "/other"]}, f)
    assert project_scope.resolve({"project_slug": "shop"}, home + "/other") == (home + "/other", [home + "/other"])
    assert project_scope.resolve({"project_slug": "shop"}, home + "/app") == (home + "/app", [home + "/app"])
    # A project named outright is a limit, not a label.
    with pytest.raises(PermissionError):
        project_scope.resolve({"project": "shop"}, home + "/other")


def test_only_the_owner_opens_a_computer(home):
    rules(home, agent_access="as_you")
    assert project_scope.resolve({}, "/tmp", shell=True) == ("/tmp", None)
    # …and not for an app that was given no project.
    d, folders = project_scope.resolve({"access": "none", "project_slug": "shop", "working_dir": home}, home)
    assert folders == [d] and os.listdir(d) == []
    with open(home + "/rules.json", "w") as f:
        f.write("{broken")
    assert project_scope.resolve({}, None)[1] is not None


@fenced
def test_rules_for_the_whole_computer_hold_for_commands(home):
    rules(home, agent_access="as_you", blocked_folders=[home + "/other"])
    run = start(working_dir=home + "/app")
    assert "text of docs" in run(f"cat {home}/docs/f")
    assert "text of" not in run(f"cat {home}/other/f")
    rules(home, agent_access="own_folder", blocked_folders=[])
    run = start(working_dir=home + "/other")
    assert "text of other" in run("cat f") and "text of" not in run(f"cat {home}/docs/f")


def test_an_agent_that_takes_a_session_over_keeps_its_limits(home):
    m = LocalAgentManager()
    run = start(project="shop", cerver_session_id="s1")
    m.recover_agent(agent_id=run.id, cli_session_id=None, cli_tool="claude", working_dir=None, cerver_session_id="s1")
    assert m._agents[run.id].folders == [home + "/app", home + "/docs"]
    m.recover_agent(agent_id="later", cli_session_id="cli", cli_tool="claude", working_dir=home + "/app", cerver_session_id="s1")      # after a restart
    m.recover_agent(agent_id="lost", cli_session_id="cli", cli_tool="claude", working_dir=None, cerver_session_id="unknown")
    assert os.listdir(m._agents["lost"].folders[0]) == []
    assert m._agents["later"].folders == [home + "/app", home + "/docs"]


@fenced
def test_a_guest_that_becomes_an_agent_stays_a_guest(home):
    m = LocalAgentManager()
    run = start(pool_session=True, env={"TOKEN": "t"})
    ws = shell_sandbox.get_shell_sandbox(run.id)["working_dir"]
    m.recover_agent(agent_id=run.id, cli_session_id=None, cli_tool="claude", working_dir="/Users", cerver_session_id="s2")
    a = m._agents[run.id]
    assert a.pool_session and a.work_dir == ws and a.extra_env == {"TOKEN": "t"}
    m.recover_agent(agent_id="later", cli_session_id="cli", cli_tool="claude", working_dir=ws, cerver_session_id="s2")
    assert m._agents["later"].pool_session
    shell_sandbox.delete_shell_sandbox(run.id)


def test_the_owner_sees_project_names_never_folders(home):
    r = agent_policy.report()
    assert r["projects"] == ["shop"]
    os.remove(project_scope.PROJECTS_FILE)
    assert agent_policy.report()["projects"] == []


def test_language_toolchains_can_start(monkeypatch, home):
    os.makedirs(home + "/miniforge3/lib")
    monkeypatch.setattr(project_scope, "_real", lambda p: home if p == "~" else os.path.realpath(p))
    assert os.path.realpath(home + "/miniforge3") in project_scope._read_only("/usr/bin", False)


# ---- sessions that name no project ----

OWNER = {"caller": "owner"}
LIMITED = [{}, {"connected_app": "a1"}, {"caller": "owner", "connected_app": "a1"}, {"caller": "owner", "pool_session": True},
           {"caller": "owner", "external_user_id": "c1"}, {"caller": "owner", "access": "none"}, {"caller": "someone"}]


@pytest.mark.parametrize("nested", [False, True])
def test_a_folder_in_two_projects_is_not_guessed(home, nested):
    os.makedirs(home + "/app/src")
    second = home + "/app/src" if nested else home + "/app"
    with open(project_scope.PROJECTS_FILE, "w") as f:
        json.dump({"shop": [home + "/app"], "blog": [second], "third": [home + "/other"]}, f)
    with pytest.raises(PermissionError) as e:
        project_scope.resolve({}, home + "/app/src")
    assert "more than one project" in str(e.value) and "blog" not in str(e.value) and "shop" not in str(e.value)
    with pytest.raises(PermissionError) as e:
        project_scope.resolve(OWNER, home + "/app/src")
    assert "(blog, shop)" in str(e.value) and "third" not in str(e.value)
    # Named, it is clear.
    assert project_scope.resolve({"project": "blog"}, home + "/app/src") == (home + "/app/src", [second])
    assert project_scope.resolve({"project": "shop"}, home + "/app/src") == (home + "/app/src", [home + "/app"])
    if not nested:
        return
    # The part only one of them has stays that one's.
    assert project_scope.resolve({}, home + "/app") == (home + "/app", [home + "/app"])


def test_a_link_into_a_project_counts_as_its_folder(home):
    os.symlink(home + "/docs", home + "/other/link")
    assert project_scope.resolve({}, home + "/other/link") == (home + "/docs", [home + "/app", home + "/docs"])


@pytest.mark.parametrize("md", LIMITED)
def test_project_names_are_only_for_the_owner(home, md):
    assert not project_scope.is_owner(md)
    with pytest.raises(PermissionError) as e:
        if md.get("access") == "none":
            raise PermissionError("an empty folder, no names")
        project_scope.resolve({**md, "project": "nope"}, None)
    assert "shop" not in str(e.value)


def test_the_owner_hears_the_names(home):
    with pytest.raises(PermissionError, match="it has: shop"):
        project_scope.resolve({**OWNER, "project": "nope"}, None)
    _, folders = project_scope.resolve(OWNER, None)
    assert "Projects on this computer: shop." in project_scope.no_project_note(folders, owner=True)
    note = project_scope.no_project_note(folders)
    assert "No project was chosen" in note and "--project NAME" in note and "shop" not in note
    os.remove(project_scope.PROJECTS_FILE)
    assert "no projects yet" in project_scope.no_project_note(folders, owner=True)


def test_a_connected_app_never_opens_a_folder_by_its_path(home):
    """The gateway strips the folder; the computer doesn't rely on it."""
    for access in ("own_folder", "as_you"):
        rules(home, agent_access=access)
        d, folders = project_scope.resolve({"connected_app": "a1"}, home + "/app")
        assert folders == [d] and os.listdir(d) == []
    assert project_scope.resolve({"connected_app": "a1", "project": "shop"}, None)[1] == [home + "/app", home + "/docs"]


@fenced
def test_a_command_says_no_project_was_chosen_without_touching_its_output(home):
    sid = start(**OWNER).id
    ok = asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, "echo hi", 20))
    assert (ok["stdout"], ok["stderr"]) == ("hi\n", "") and "shop" in ok["note"]
    bad = asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, "node scripts/x.mjs >/dev/null 2>&1; echo oops >&2; exit 3", 20))
    assert bad["exit_code"] == 3 and bad["stderr"].startswith("oops\n[cerver] No project was chosen")
    sid = start().id
    assert "shop" not in asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, "exit 1", 20))["stderr"]
    # In a project, or for a guest, there is nothing to say.
    for md in ({**OWNER, "project": "shop"}, {"pool_session": True}, {"working_dir": home + "/other"}):
        sid = start(**md).id
        r = asyncio.run(shell_sandbox.run_in_shell_sandbox(sid, "exit 1", 20))
        assert "note" not in r and "project" not in r["stderr"], md
        shell_sandbox.delete_shell_sandbox(sid)


def test_an_agent_with_no_project_is_told_to_say_so(home):
    m = LocalAgentManager()
    for md, names in ((OWNER, True), ({}, False), ({"connected_app": "a1", "access": "none", "caller": "owner"}, False)):
        run = start(**md)
        m.recover_agent(agent_id=run.id, cli_session_id=None, cli_tool="claude", working_dir=None, cerver_session_id="n")
        said = m._instructions(m._agents[run.id], "Hello.")
        assert said.startswith("Hello.") and "No project was chosen" in said and "first answer" in said
        assert ("shop" in said) is names
    # Named: only its folders.
    run = start(project="shop", **OWNER)
    m.recover_agent(agent_id=run.id, cli_session_id=None, cli_tool="claude", working_dir=None, cerver_session_id="p")
    assert "No project" not in m._instructions(m._agents[run.id])


def test_an_agent_started_by_the_gateway_gets_the_same(home):
    from branch_monkey_mcp.cerver_compute import provider
    got = {}

    class Manager:
        async def create(self, **kw):
            got.update(kw)
            return {"id": "x"}

        def get(self, _):
            return {"work_dir": "x"}
    asyncio.run(provider.create_provider_session(Manager(), {**OWNER, "project_slug": "shop"}, "claude"))
    assert os.listdir(got["folders"][0]) == [] and got["owner"] is True
    asyncio.run(provider.create_provider_session(Manager(), {"working_dir": home + "/docs"}, "claude"))
    assert got["working_dir"] == home + "/docs" and got["folders"] == [home + "/app", home + "/docs"] and got["owner"] is False


def test_a_task_with_no_folder_does_not_get_the_relays_own(home, monkeypatch):
    """The folder the relay runs in may be a project: that says nothing about the task."""
    from branch_monkey_mcp.bridge_and_local_actions.routes import agents
    got = []

    async def create(**kw):
        got.append(kw)
        return {"id": "x", "work_dir": "/empty"}
    monkeypatch.setattr(agents.agent_manager, "create", create)
    monkeypatch.chdir(home + "/app")
    r = asyncio.run(agents.execute_task(agents.TaskExecuteRequest(task_id="t", task_number=1, title="shop")))
    asyncio.run(agents.run_agent(agents.RunAgentRequest(agent_name="a", system_prompt="", instructions="shop")))
    assert [g["working_dir"] for g in got] == [None, None] and r["working_dir"] == "/empty"


def test_a_lost_session_in_two_projects_is_an_answer_not_a_crash(home):
    from fastapi import HTTPException
    with open(project_scope.PROJECTS_FILE, "w") as f:
        json.dump({"shop": [home + "/app"], "blog": [home + "/app"]}, f)
    with pytest.raises(HTTPException) as e:
        LocalAgentManager().recover_agent(agent_id="z", cli_session_id="cli", cli_tool="claude", working_dir=home + "/app", cerver_session_id="gone")
    assert e.value.status_code == 409 and "more than one project" in e.value.detail


@pytest.mark.skipif(platform.system() != "Darwin", reason="launchd is a Mac thing")
@fenced
def test_a_session_cant_stop_the_owners_scheduled_jobs(home):
    label = f"ai.cerver.scope-test-{uuid.uuid4().hex[:8]}"
    target = f"gui/{os.getuid()}/{label}"

    def there():
        return subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0
    subprocess.run(["launchctl", "submit", "-l", label, "--", "/bin/sleep", "600"], check=True)
    try:
        assert there()
        run = start(project="shop")
        for tool in ("launchctl", "cp /bin/launchctl ./tool && ./tool", "ln -s /bin/launchctl ./link && ./link"):
            run(f"{tool} bootout {target}")
            run(f"{tool.split(' && ')[-1]} remove {label}")
            assert there(), tool
    finally:
        subprocess.run(["launchctl", "remove", label], capture_output=True)
