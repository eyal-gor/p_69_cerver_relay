"""The project list in Cerver and the one on this computer stay the same, and a
folder named from outside opens only when it may."""

import json
import os

import pytest

from branch_monkey_mcp.computer_runtime import agent_policy, cloud_projects as cp, project_scope


class Cloud:
    """One computer's record, as v2/projects/folders.ts keeps it."""

    def __init__(self, **projects):
        self.projects, self.refused, self.posts, self.during = projects, {}, [], None
        self.synced = True

    def __call__(self, body):
        self.posts.append(body)
        if not self.synced and not body.get("all"):
            return {"first": True, "projects": {}, "refused": {}}
        self.synced = True
        for k, v in body["changes"].items():
            self.projects.pop(k, None) if v is None else self.projects.__setitem__(k, v)
            self.refused.pop(k, None)
        if "refused" in body:
            self.refused = body["refused"]
        self.has = body["has"]
        if self.during:
            self.during()
        return {"projects": dict(self.projects), "refused": dict(self.refused)}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Code/shop", "Code/blog", "Code/new", ".ssh", "Library/Keys", ".cerver"):
        (h / d).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(project_scope, "PROJECTS_FILE", str(h / ".cerver/projects.json"))
    monkeypatch.setattr(cp, "SYNCED_FILE", str(h / ".cerver/projects-synced.json"))
    monkeypatch.setattr(agent_policy, "RULES_FILE", str(h / "none"))
    monkeypatch.setattr(agent_policy, "POLICY_FILE", str(h / "rules.json"))
    return h


def put(d):
    with open(project_scope.PROJECTS_FILE, "w") as f:
        f.write(d if isinstance(d, str) else json.dumps(d))


def have():
    with open(project_scope.PROJECTS_FILE) as f:
        return json.load(f)


def sync(cloud):
    return cp.sync(cloud, lambda listed: ({}, []))


def test_the_first_time_the_file_goes_up_and_stays_as_it_was(home):
    put({"shop": "~/Code/shop", "blog": [str(home / "Code/blog")]})
    c = Cloud()
    sync(c)
    assert c.projects == {"shop": ["~/Code/shop"], "blog": ["~/Code/blog"]}
    assert have() == {"shop": "~/Code/shop", "blog": [str(home / "Code/blog")]}


def test_a_change_on_the_page_reaches_the_file_and_the_other_way_round(home):
    put({"shop": "~/Code/shop"})
    c = Cloud()
    sync(c)
    c.projects["blog"] = ["~/Code/blog"]
    sync(c)
    assert have() == {"shop": "~/Code/shop", "blog": ["~/Code/blog"]}
    put({"blog": ["~/Code/blog"], "new": "~/Code/new"})
    sync(c)
    assert c.projects == {"blog": ["~/Code/blog"], "new": ["~/Code/new"]}
    del c.projects["blog"]
    sync(c)
    assert have() == {"new": "~/Code/new"}


def test_both_changed_the_same_project_the_computer_wins(home):
    put({"shop": "~/Code/shop"})
    c = Cloud()
    sync(c)
    c.projects["shop"] = ["~/Code/new"]
    put({"shop": "~/Code/blog"})
    sync(c)
    assert c.projects["shop"] == ["~/Code/blog"] and have() == {"shop": "~/Code/blog"}


def test_folders_that_may_never_open_from_outside(home):
    (home / "Code/link").symlink_to(home / ".ssh")
    (home / "Code/up").symlink_to(home)
    (home / "Code/away").symlink_to("/etc")
    with open(home / "rules.json", "w") as f:
        json.dump({"blocked_folders": ["~/Code/blog/taxes"]}, f)
    (home / "Code/blog/taxes").mkdir()
    bad = {"a": "~/.ssh", "b": "~", "c": "/", "d": "~/Library", "e": "~/library/Keys", "f": "~/Code/link", "g": "~/Code/up",
           "h": "~/Code/away", "i": "~/Code/../.ssh", "j": "/etc", "k": "~/Code/none", "l": "~/Code/blog", "m": "Code/shop",
           "n": "~/Code/blog/taxes", "o": "~/.cerver", "p": "~/", "q": ""}
    put({})
    c = Cloud(**{k: [v] for k, v in bad.items()}, mixed=["~/Code/shop", "~/.ssh"], none=[], fine=["~/Code/shop"])
    out = sync(c)
    assert have() == {"fine": ["~/Code/shop"]}
    assert set(out["refused"]) == set(bad) | {"mixed", "none"} == set(c.refused)


def test_a_refused_change_leaves_what_was_there_and_isnt_sent_back_as_the_owners(home):
    put({"shop": "~/Code/shop"})
    c = Cloud()
    sync(c)
    c.projects["shop"] = ["~/Code/later"]
    for _ in range(2):
        assert "shop" in sync(c)["refused"]
        assert have() == {"shop": "~/Code/shop"} and c.projects["shop"] == ["~/Code/later"]
    (home / "Code/later").mkdir()
    assert sync(c)["refused"] == {} and c.refused == {}
    assert have() == {"shop": ["~/Code/later"]}


def test_a_folder_the_owner_listed_by_hand_stays_though_the_page_couldnt_add_it(home):
    put({"keys": "~/.ssh"})
    c = Cloud()
    sync(c)
    c.projects["keys"] = ["~/.ssh", "~/Code/shop"]
    assert sync(c)["refused"] == {}
    assert have() == {"keys": ["~/.ssh", "~/Code/shop"]}


def test_a_lost_file_comes_back_and_a_broken_one_stops_everything(home):
    put({"shop": "~/Code/shop"})
    c = Cloud()
    sync(c)
    os.remove(project_scope.PROJECTS_FILE)
    sync(c)
    assert have() == {"shop": ["~/Code/shop"]}
    put("{ oops")
    n = len(c.posts)
    with pytest.raises(PermissionError):
        sync(c)
    assert len(c.posts) == n and c.projects == {"shop": ["~/Code/shop"]}


def test_an_edit_during_the_sync_isnt_lost(home):
    put({"shop": "~/Code/shop"})
    c = Cloud()

    def edit():
        c.during = None
        put({"shop": "~/Code/shop", "new": "~/Code/new"})
    c.during = edit
    sync(c)
    assert set(have()) == {"shop", "new"} == set(c.projects)


@pytest.mark.parametrize("answer", [{}, {"projects": None}, {"projects": {"a": "~/Code"}}, {"projects": {"a": [1]}}])
def test_a_strange_answer_changes_nothing(home, answer):
    put({"shop": "~/Code/shop"})
    with pytest.raises(ValueError):
        sync(lambda body: answer)
    assert have() == {"shop": "~/Code/shop"}


def test_a_repository_is_named_without_its_login():
    for url in ("https://me:ghp_secret@github.com/Me/Shop.git", "git@github.com:me/shop.git", "ssh://git@github.com:22/me/shop", "https://github.com/me/shop/"):
        assert cp.clean_remote(url) == "github.com/me/shop"
    for url in (None, "", "/Users/me/shop", "../shop", "https://tok@en@x/y"):
        assert "@" not in (cp.clean_remote(url) or "")


def test_the_files_are_only_the_owners(home):
    put({})
    sync(Cloud(shop=["~/Code/shop"]))
    for f in (project_scope.PROJECTS_FILE, cp.SYNCED_FILE):
        assert os.stat(f).st_mode & 0o077 == 0


def test_when_cerver_has_lost_the_list_it_gets_it_back(home):
    """A lost record, or a new computer id. It must never empty the file."""
    put({"shop": "~/Code/shop", "blog": "~/Code/blog"})
    sync(Cloud())
    new = Cloud(added=["~/Code/new"])  # the owner used the page before this computer was back
    new.synced = False
    sync(new)
    assert have() == {"shop": "~/Code/shop", "blog": "~/Code/blog", "added": ["~/Code/new"]}
    assert set(new.projects) == {"shop", "blog", "added"}
    new.projects.clear()  # the owner removed them on the page: that does count
    sync(new)
    assert have() == {}


def test_a_blocked_folder_in_other_letters_is_still_blocked(home):
    (home / "Code/blog/taxes").mkdir()
    for f in ("~/Code/blog/TAXES", "~/CODE/Blog/taxes"):
        assert cp.refuse(f, [str((home / "Code/blog/taxes").resolve())])


def test_a_folder_inside_another_is_refused_because_an_agent_could_swap_it(home):
    (home / "Code/shop/sub").mkdir()
    put({"shop": "~/Code/shop"})
    c = Cloud()
    sync(c)
    c.projects["inner"] = ["~/Code/shop/sub"]
    assert "inner" in sync(c)["refused"] and "inner" not in have()
    c.projects["inner"] = ["~/Code"]
    assert "inner" in sync(c)["refused"] and "inner" not in have()
    c.projects["inner"] = ["~/Code/shop"]  # the very same folder can be in two projects
    assert sync(c)["refused"] == {} and have()["inner"] == ["~/Code/shop"]
    del c.projects["inner"]
    c.projects["shop"] = ["~/Code/shop", "~/Code/shop/sub"]
    assert "shop" in sync(c)["refused"] and have() == {"shop": "~/Code/shop"}
    c.projects["shop"] = ["~/Code/shop/sub"]  # moved there: nothing is around it any more
    assert sync(c)["refused"] == {} and have() == {"shop": ["~/Code/shop/sub"]}


def test_a_cerver_that_keeps_nothing_changes_nothing(home):
    put({"shop": "~/Code/shop"})
    with pytest.raises(ValueError):
        sync(lambda body: {"first": True, "projects": {}})
    assert have() == {"shop": "~/Code/shop"}
