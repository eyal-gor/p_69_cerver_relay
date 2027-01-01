"""An agent without keys gets one commit pushed, after a yes, and nothing else."""

import json
import subprocess
import zlib

import pytest

from branch_monkey_mcp.computer_runtime import approved_push as ap


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=T", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text="x"):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"Add {name}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "SETTINGS", tmp_path / "push.json")
    monkeypatch.setattr(ap, "COPIES", tmp_path / "copies")
    monkeypatch.setattr(ap.project_scope, "PROJECTS_FILE", str(tmp_path / "projects.json"))
    monkeypatch.setattr(ap, "_REMOTE", ap.re.compile(r"^file://.+$"))
    monkeypatch.setenv("CERVER_PUSH_PROTOCOLS", "file")
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    first = commit(repo, "a.txt")
    git(repo, "push", "-q", str(remote), "main")
    git(repo, "checkout", "-qb", "work")

    class W:
        pass
    w = W()
    w.tmp, w.remote, w.repo, w.first = tmp_path, remote, repo, first
    w.at = lambda b="main": git(remote, "rev-parse", b)
    w.write = lambda **more: ap.SETTINGS.write_text(json.dumps({"demo": {"folder": str(repo), "remote": f"file://{remote}", "branch": "main", **more}}))
    w.write()
    return w


def test_shows_the_commits_and_pushes_only_after_that(world):
    commit(world.repo, "b.txt")
    sha = commit(world.repo, "c.txt")
    seen = ap.look("demo", "work")
    assert [c["title"] for c in seen["commits"]] == ["Add c.txt", "Add b.txt"]
    assert (seen["sha"], seen["files"], seen["commit_count"]) == (sha, ["b.txt", "c.txt"], 2)
    assert world.at() == world.first
    ap.push("demo", sha, seen)
    assert world.at() == sha
    with pytest.raises(ap.PushRefused, match="already"):
        ap.look("demo", "work")


def test_a_commit_made_after_the_yes_stays_home(world):
    sha = commit(world.repo, "b.txt")
    seen = ap.look("demo", "work")
    commit(world.repo, "sneaky.txt")
    ap.push("demo", seen["sha"], seen)
    assert world.at() == sha


def test_nothing_in_the_agents_repository_runs(world):
    mark = world.tmp / "ran"
    script = f"#!/bin/sh\ntouch {mark}\n"
    for h in ("pre-push", "reference-transaction", "post-checkout"):
        f = world.repo / ".git" / "hooks" / h
        f.parent.mkdir(exist_ok=True)
        f.write_text(script)
        f.chmod(0o755)
    sha = commit(world.repo, "b.txt")
    if mark.exists():
        mark.unlink()
    for k, v in {"core.fsmonitor": f"touch {mark}", "core.sshCommand": f"touch {mark}", "credential.helper": f"!touch {mark}", "core.alternateRefsCommand": f"touch {mark}", "uploadpack.packObjectsHook": f"touch {mark}", "url.file:///nowhere.insteadOf": "file://", "remote.origin.url": "file:///nowhere"}.items():
        subprocess.run(["git", "config", "--file", str(world.repo / ".git" / "config"), k, v], check=True)
    if mark.exists():
        mark.unlink()
    ap.push("demo", sha, ap.look("demo", "work"))
    assert world.at() == sha
    assert not mark.exists()


def _fake(repo, sha, kind, change):
    """Other contents under this object's name, as an agent could write them."""
    f = repo / ".git" / "objects" / sha[:2] / sha[2:]
    real = f.read_bytes()
    body = change(zlib.decompress(real).split(b"\0", 1)[1])
    f.chmod(0o644)
    f.write_bytes(zlib.compress(b"%s %d\0" % (kind, len(body)) + body))


@pytest.mark.parametrize("what", ["title", "older title", "file list", "file"])
def test_the_agent_cant_show_one_thing_and_push_another(world, what):
    (world.repo / "ok.txt").write_text("x")
    evil = commit(world.repo, "evil.txt", "evil")
    if what == "older title":
        commit(world.repo, "c.txt")
    if what.endswith("title"):
        _fake(world.repo, evil, b"commit", lambda b: b.replace(b"Add evil.txt", b"Fix a typo.."))
    elif what == "file list":
        entry = b"100644 evil.txt\0"
        _fake(world.repo, git(world.repo, "rev-parse", "HEAD^{tree}"), b"tree", lambda b: b[:b.index(entry)] + b[b.index(entry) + len(entry) + 20:])
    else:
        _fake(world.repo, git(world.repo, "rev-parse", "HEAD:evil.txt"), b"blob", lambda b: b"good")
    with pytest.raises(ap.PushRefused):
        ap.look("demo", "work")
    assert world.at() == world.first


def test_a_title_cant_add_lines_of_its_own(world):
    (world.repo / "b.txt").write_text("x")
    git(world.repo, "add", "-A")
    git(world.repo, "commit", "-qm", "One\x1eabc1234\x1fTwo")
    assert len(ap.look("demo", "work")["commits"]) == 1


def test_never_over_newer_work(world):
    commit(world.repo, "b.txt")
    other = world.tmp / "other"
    subprocess.run(["git", "clone", "-q", str(world.remote), str(other)], check=True)
    newer = commit(other, "theirs.txt")
    git(other, "push", "-q", "origin", "HEAD:main")
    with pytest.raises(ap.PushRefused, match="newer commits"):
        ap.look("demo", "work")
    assert world.at() == newer


def _ahead(world, name="theirs.txt"):
    """Somebody else pushes to main."""
    other = world.tmp / "other"
    if not other.exists():
        subprocess.run(["git", "clone", "-q", str(world.remote), str(other)], check=True)
    sha = commit(other, name)
    git(other, "push", "-q", "origin", "HEAD:main")
    return sha


def _everything(repo):
    return {str(f.relative_to(repo)): (f.read_bytes(), f.is_symlink()) for f in sorted(repo.rglob("*")) if f.is_file() and "objects" not in f.parts}


@pytest.mark.parametrize("packed", [False, True])
def test_the_newest_main_comes_to_the_agent_and_it_can_ask_again(world, packed):
    git(world.repo, "update-ref", "refs/remotes/origin/main", world.first)
    if packed:
        git(world.repo, "pack-refs", "--all")
    mine = commit(world.repo, "b.txt")
    _ahead(world)
    newer = _ahead(world, "more.txt")
    before = _everything(world.repo)
    with pytest.raises(ap.PushRefused, match="merge origin/main into the branch and ask again"):
        ap.look("demo", "work")
    after = _everything(world.repo)
    assert {k for k in after if after[k] != before.get(k)} == {".git/refs/remotes/origin/main"} and set(before) <= set(after)
    assert git(world.repo, "rev-parse", "origin/main") == newer and git(world.repo, "rev-parse", "work") == mine
    assert world.at() == newer  # nothing was pushed
    git(world.repo, "fsck", "--full", "--strict")
    git(world.repo, "merge", "-q", "--no-edit", "origin/main")
    seen = ap.look("demo", "work")
    assert "b.txt" in seen["files"] and "more.txt" not in seen["files"]
    ap.push("demo", seen["sha"], seen)
    assert world.at() == seen["sha"]


def test_only_the_listed_branch_of_the_listed_project_comes(world):
    world.write()
    commit(world.repo, "b.txt")
    _ahead(world)
    git(world.tmp / "other", "push", "-q", "origin", "HEAD:secret-plan")
    with pytest.raises(ap.PushRefused, match="origin/main"):
        ap.look("demo", "work")
    assert git(world.repo, "for-each-ref", "--format=%(refname)", "refs/remotes") == "refs/remotes/origin/main"
    with pytest.raises(ap.PushRefused, match="not turned on"):
        ap.look("another", "work")


def test_a_branch_with_a_slash(world):
    git(world.remote, "branch", "release/next", "main")
    world.write(branch="release/next")
    commit(world.repo, "b.txt")
    _ahead(world)
    git(world.tmp / "other", "push", "-q", "origin", "HEAD:release/next")
    with pytest.raises(ap.PushRefused, match="origin/release/next"):
        ap.look("demo", "work")
    assert git(world.repo, "rev-parse", "origin/release/next") == world.at("release/next")


def test_giving_main_runs_nothing_of_the_agents(world):
    mark = world.tmp / "ran"
    commit(world.repo, "b.txt")
    _ahead(world)
    for h in ("reference-transaction", "post-merge", "post-checkout"):
        f = world.repo / ".git" / "hooks" / h
        f.parent.mkdir(exist_ok=True)
        f.write_text(f"#!/bin/sh\ntouch {mark}\n")
        f.chmod(0o755)
    for k in ("core.fsmonitor", "core.sshCommand", "credential.helper", "core.alternateRefsCommand", "uploadpack.packObjectsHook"):
        subprocess.run(["git", "config", "--file", str(world.repo / ".git" / "config"), k, f"!touch {mark}" if "helper" in k else f"touch {mark}"], check=True)
    with pytest.raises(ap.PushRefused, match="origin/main"):
        ap.look("demo", "work")
    assert not mark.exists()


@pytest.mark.parametrize("link", [".git/refs/remotes/origin/main", ".git/refs/remotes/origin/main.lock", ".git/refs/remotes/origin", ".git/refs/remotes", ".git/refs", ".git/objects/pack", ".git"])
def test_a_link_never_leads_out_of_the_project(world, link):
    commit(world.repo, "b.txt")
    _ahead(world)
    at, out = world.repo / link, world.tmp / "outside"
    at.parent.mkdir(parents=True, exist_ok=True)
    if link.endswith(("main", ".lock")):
        out.write_text("mine")
    elif at.exists():
        at.rename(out)
    else:
        out.mkdir()
    at.symlink_to(out)
    files = lambda: {str(f): f.read_bytes() for f in ([out] if out.is_file() else out.rglob("*")) if f.is_file()}
    before = files()
    with pytest.raises(ap.PushRefused):
        ap.look("demo", "work")
    assert files() == before


def test_another_git_is_writing_there(world):
    commit(world.repo, "b.txt")
    _ahead(world)
    lock = world.repo / ".git/refs/remotes/origin/main.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("")
    with pytest.raises(ap.PushRefused, match="Merge them into the branch first"):
        ap.look("demo", "work")
    assert lock.exists() and not (lock.parent / "main").exists()


@pytest.mark.parametrize("branch", ["", "../../config", "a..b", "-x", "x.lock", "nope", "a b", "HEAD@{1}", "x/"])
def test_odd_branch_names(world, branch):
    with pytest.raises(ap.PushRefused):
        ap.look("demo", branch)


def test_no_entry_no_push(world):
    with pytest.raises(ap.PushRefused, match="not turned on"):
        ap.look("another", "work")
    ap.SETTINGS.unlink()
    with pytest.raises(ap.PushRefused, match="not turned on"):
        ap.look("demo", "work")
    ap.SETTINGS.write_text("{")
    with pytest.raises(ap.PushRefused):
        ap.look("demo", "work")


def test_addresses_that_run_things_are_refused():
    for ok in ("https://github.com/me/repo.git", "git@github.com:me/repo.git"):
        assert ap._REMOTE.match(ok)
    for bad in ("ext::sh -c x", "file:///x", "/x", "-oProxyCommand=x", "https://a b/c", "ssh://-oProxyCommand=x/y", "http://github.com/a"):
        assert not ap._REMOTE.match(bad)


def test_the_owner_changed_the_settings_after_the_yes(world):
    sha = commit(world.repo, "b.txt")
    seen = ap.look("demo", "work")
    world.write(release={"folder": str(world.tmp / "rel"), "run": "true"})
    with pytest.raises(ap.PushRefused, match="changed"):
        ap.push("demo", sha, seen)
    assert world.at() == world.first


def test_a_release_runs_the_approved_commit_outside_the_project(world):
    world.write(release={"folder": str(world.repo / "rel"), "run": "true"})
    with pytest.raises(ap.PushRefused, match="outside"):
        ap.look("demo", "work")
    ap.Path(ap.project_scope.PROJECTS_FILE).write_text(json.dumps({"other": str(world.tmp / "rel")}))
    world.write(release={"folder": str(world.tmp / "rel" / "x"), "run": "true"})
    with pytest.raises(ap.PushRefused, match="outside"):  # another project's agents could prepare it
        ap.look("demo", "work")
    ap.Path(ap.project_scope.PROJECTS_FILE).unlink()
    world.write(release={"folder": str(world.tmp / "rel"), "run": "cat b.txt; cat .env"})
    (world.repo / ".gitignore").write_text(".env\n")
    sha = commit(world.repo, "b.txt", "one")
    told = []
    job = {**ap.look("demo", "work"), "project": "demo"}
    ap.carry_out("r1", lambda i: job, lambda i, b: told.append(b))
    assert world.at() == sha
    assert [t["status"] for t in told] == ["releasing", "failed"]  # no .env yet
    (world.tmp / "rel" / ".env").write_text("KEY")
    (world.tmp / "rel" / "left.txt").write_text("old")
    r = ap.release("demo", sha)
    assert (r["ok"], r["output"]) == (True, "oneKEY")
    assert not (world.tmp / "rel" / "left.txt").exists()


def test_without_a_yes_nothing_happens(world):
    commit(world.repo, "b.txt")
    told = []

    def no(_):
        raise RuntimeError("HTTP 409")
    ap.carry_out("r1", no, lambda i, b: told.append(b))
    assert told == [] and world.at() == world.first


def test_a_failure_is_told(world):
    told = []
    ap.carry_out("r1", lambda i: {"project": "demo", "sha": "0" * 40}, lambda i, b: told.append(b))
    assert told[0]["status"] == "failed" and told[0]["pushed"] is False


def test_the_ticket_goes_back_and_a_lost_report_is_sent_again(monkeypatch):
    from branch_monkey_mcp.bridge_and_local_actions.routes import approved_push as routes
    sent, done = [], routes.threading.Event()

    def gateway(action, request_id, body):
        sent.append((action, request_id, body))
        if action == "result" and len(sent) == 2:
            raise OSError("line down")
        if action == "result":
            done.set()
        return {"project": "demo", "sha": "0" * 40}
    monkeypatch.setattr(routes, "_gateway", gateway)
    monkeypatch.setattr(routes.time, "sleep", lambda s: None)
    assert routes.run(routes.RunRequest(request_id="pr_1", ticket="t")) == {"started": True}
    assert done.wait(10)
    assert sent[0] == ("claim", "pr_1", {"ticket": "t"})
    assert [s[0] for s in sent[1:]] == ["result", "result"] and sent[2][2]["ticket"] == "t" and sent[2][2]["status"] == "failed"


TOKEN = "ghs_notARealToken"


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A stand-in for the GitHub CLI, in a folder with a space in its name."""
    f = tmp_path / "my tools" / "gh"
    f.parent.mkdir()
    f.write_text(f"#!/bin/sh\necho \"$*\" >> '{tmp_path}/asked'\necho username=me\necho password={TOKEN}\n")
    f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{f.parent}:{ap.os.environ['PATH']}")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    (tmp_path / "gitconfig").write_text("[credential]\n\thelper = \"!f() { echo other >> '%s/other'; }; f\"\n" % tmp_path)
    return tmp_path


def _fill(host):
    return subprocess.run(["git", *ap._login(), "credential", "fill"], input=f"protocol=https\nhost={host}\n\n", capture_output=True, text=True, env={**ap.os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/usr/bin/false"})


def test_ghs_login_is_for_github_only_and_no_other_helper_sees_it(gh):
    assert f"password={TOKEN}" in _fill("github.com").stdout
    assert (gh / "asked").read_text() == "auth git-credential get\n"
    assert not (gh / "other").exists()
    for host in ("example.com", "github.com.example.com", "gist.github.com"):
        assert TOKEN not in _fill(host).stdout
    assert (gh / "asked").read_text().count("\n") == 1


def test_only_fetch_and_push_get_the_login_and_it_is_kept_nowhere(world, gh, monkeypatch, capfd, caplog):
    ran, real = [], subprocess.run

    def run(argv, *a, **k):
        ran.append((argv, k.get("env") or {}))
        return real(argv, *a, **k)
    monkeypatch.setattr(ap.subprocess, "run", run)
    world.write(release={"folder": str(world.tmp / "rel"), "run": "true"})
    sha = commit(world.repo, "b.txt")
    before = (gh / "gitconfig").read_text()
    seen = ap.look("demo", "work")
    ap.push("demo", sha, seen)
    ap.release("demo", sha)
    cmds = [(" ".join(argv), env) for argv, env in ran if argv[0] == "git"]
    with_login = [c for c, _ in cmds if "git-credential" in c]
    assert with_login and all(any(f" {w} " in c for w in ("fetch", "push", "clone")) for c in with_login)
    assert all("git-credential" in c for c, _ in cmds if " -q --no-tags " in c or " --no-verify " in c)
    assert not any(TOKEN in c or TOKEN in str(env) for c, env in cmds)
    assert (gh / "gitconfig").read_text() == before
    for c in [*ap.COPIES.glob("*/config"), world.tmp / "rel" / ".git" / "config"]:
        assert "credential" not in c.read_text()
    out = capfd.readouterr()
    assert TOKEN not in out.out + out.err + caplog.text + json.dumps(seen)


def test_without_gh_git_uses_its_own_login(monkeypatch):
    monkeypatch.setattr(ap.shutil, "which", lambda _: None)
    assert ap._login() == []


# ---- a project with more than one repository, and the relay itself ----

def _list(w, **projects):
    ap.Path(ap.project_scope.PROJECTS_FILE).write_text(json.dumps(projects))


def test_a_second_name_works_only_for_the_projects_own_folder(world):
    world.write(project="shop")
    sha = commit(world.repo, "b.txt")
    with pytest.raises(ap.PushRefused, match="isn't one of"):  # no such project here
        ap.look("demo", "work")
    for folders in (["/nowhere"], [str(world.tmp)], []):  # also not for a folder around it
        _list(world, shop=folders)
        with pytest.raises(ap.PushRefused, match="isn't one of"):
            ap.look("demo", "work")
    _list(world, shop=["/nowhere", str(world.repo)])
    assert ap.look("demo", "work")["sha"] == sha
    assert ap.names() == {"demo": "shop"}
    with pytest.raises(ap.PushRefused, match="more than one repository.*: demo"):
        ap.look("shop", "work")
    with pytest.raises(ap.PushRefused, match="not turned on"):
        ap.look("other", "work")


def test_odd_names_are_not_reported(world):
    ap.SETTINGS.write_text(json.dumps({"a": {"project": 7}, "b": {"project": "b"}, "c": [], "d": {"project": ""}, "e": {}}))
    assert ap.names() == {}
    for bad in ("[]", "{", "7"):
        ap.SETTINGS.write_text(bad)
        assert ap.names() == {}


@pytest.fixture
def script(world):
    """An install script that only writes down what it is given."""
    f = world.tmp / "safe" / "install.py"
    f.parent.mkdir(mode=0o700)
    f.write_text(f"import sys\nopen({str(world.tmp / 'given')!r}, 'a').write(sys.argv[1] + sys.stdin.read())\n")
    f.chmod(0o700)
    world.write(release={"install": str(f)})
    return f


def _carry(world):
    told = []
    job = {**ap.look("demo", "work"), "project": "demo"}
    return job, told, lambda: ap.carry_out("pr_1", lambda i: job, lambda i, b: told.append(b), "the-ticket")


def test_the_install_script_gets_the_commit_after_the_push_and_has_the_last_word(world, script):
    sha = commit(world.repo, "b.txt")
    job, told, go = _carry(world)
    assert job["release"].startswith(ap.NEW_RELAY) and str(script) in job["release"]
    assert not (world.tmp / "given").exists()
    go()
    given = (world.tmp / "given").read_text()
    assert given.startswith("start{") and json.loads(given[5:]) == {"request_id": "pr_1", "ticket": "the-ticket", "sha": sha, "copy": str(ap._copy_for("demo"))}
    assert world.at() == sha and [t["status"] for t in told] == ["releasing"]


def test_a_script_that_changed_after_the_yes_never_runs(world, script):
    commit(world.repo, "b.txt")
    _, told, go = _carry(world)
    script.write_text("open('/tmp/never','w')")
    go()
    assert world.at() == world.first and told[-1]["status"] == "failed" and told[-1]["pushed"] is False


def test_an_install_that_cant_start_is_told(world, script):
    script.write_text("print('Another install is running.'); raise SystemExit(1)")
    commit(world.repo, "b.txt")
    _, told, go = _carry(world)
    go()
    assert told[-1] == {"status": "failed", "pushed": True, "released": False, "note": "It was pushed, but not installed. Another install is running."}


def test_the_install_script_must_be_out_of_every_agents_reach(world, script):
    commit(world.repo, "b.txt")

    def no(path):
        world.write(release={"install": str(path)})
        with pytest.raises(ap.PushRefused, match="install script"):
            ap.look("demo", "work")
    inside = world.repo / "install.py"
    inside.write_text("x")
    link = world.tmp / "safe" / "link.py"
    link.symlink_to(inside)
    for p in (inside, link, world.tmp / "safe", world.tmp / "safe" / "gone.py"):
        no(p)
    _list(world, other=[str(script.parent)])
    no(script)
    _list(world)
    script.chmod(0o722)
    no(script)
    script.chmod(0o700)
    script.parent.chmod(0o777)
    no(script)
