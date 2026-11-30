"""A tool reached through a link in the middle of its path must start inside
the macOS sandbox. uv's python is  bin/python → …/cpython-3.12-…/bin/python3.12
where "cpython-3.12-…" is itself a link. The sandbox allowed only the end
folder, so the Kompany tools bridge could not start (EPERM), and the chat said
"the Kompany connection failed" (2026-11-30)."""

import os

from branch_monkey_mcp.computer_runtime import guest_fence


def test_every_link_on_the_way_is_listed(tmp_path):
    real = tmp_path / "py-3.12.13" / "bin"
    real.mkdir(parents=True)
    (real / "python3.12").write_text("")
    os.symlink(tmp_path / "py-3.12.13", tmp_path / "py-3.12")           # the link in the middle
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    os.symlink(tmp_path / "py-3.12" / "bin" / "python3.12", venv / "python")

    links = guest_fence._links_on_the_way(str(venv / "python"))

    assert str(venv / "python") in links
    assert str(tmp_path / "py-3.12") in links


def test_a_plain_file_has_no_links(tmp_path):
    f = tmp_path / "tool"
    f.write_text("")
    assert guest_fence._links_on_the_way(str(f)) == []


def test_a_link_loop_ends(tmp_path):
    os.symlink(tmp_path / "b", tmp_path / "a")
    os.symlink(tmp_path / "a", tmp_path / "b")
    assert len(guest_fence._links_on_the_way(str(tmp_path / "a"))) <= 2
