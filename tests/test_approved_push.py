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
