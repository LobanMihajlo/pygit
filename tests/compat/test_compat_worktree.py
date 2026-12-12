"""
The stat check of the worktree against git (DD Section 3.4): when may a command trust an
index entry's recorded stat instead of reading the file? git compares the size, the
mtime, the ctime (whole seconds), the inode, the owner and the group. An edit that keeps
the size and the mtime (a tool that restores the old mtime: rsync -a, cp -p, tar, touch
-r) still changes the ctime, and a file replaced by another (rsync writes a temporary
file and renames it) has a new inode, so git sees the edit and refuses to overwrite it.

Each case builds the same state twice with pygit, hides one edit the same way in both,
then runs the command with git (on the pygit repository, so git also checks the stat
pygit recorded) in one and with pygit in the other: exit code, output and the resulting
state must be the same. Every command that decides by is_modified is one entry point.
"""

import os
from pathlib import Path
import time
from typing import Callable, Dict, List

import pytest

from helpers import commit_all, git, git_out, pygit, write_files

# Before the add, every file gets this old mtime: the entry is then older than the index,
# so it is not racy, and only the recorded stat decides whether pygit reads the file.
_OLD_NS = 1_000_000_000 * 10**9


def _add_with_old_mtime(repo: Path, path: str) -> None:
    os.utime(repo / path, ns=(_OLD_NS, _OLD_NS))
    assert pygit(repo, "add", path) == 0


def _rewrite_keeping_size_and_mtime(repo: Path, path: str, content: bytes) -> None:
    """Write content over path and put the old mtime back (touch -r, cp -p). The kernel
    sets the ctime on the write and nothing can set it back; it is written again until
    the ctime is in a later second than the recorded one (git compares whole seconds)."""
    f = repo / path
    before = f.stat()
    assert len(content) == before.st_size
    while True:
        f.write_bytes(content)
        os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = f.stat()
        if int(after.st_ctime) > int(before.st_ctime):
            break
        time.sleep(0.05)
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (before.st_size, before.st_mtime_ns, before.st_ino)


def _replace_keeping_size_and_mtime(repo: Path, path: str, content: bytes) -> None:
    """Replace path by another file of the same size and mtime (rsync -a: a temporary
    file, its mtime set, renamed over the old one): only the inode tells them apart."""
    f, tmp = repo / path, repo / (path + ".tmp")
    before = f.stat()
    assert len(content) == before.st_size
    tmp.write_bytes(content)
    os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(tmp, f)
    after = f.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert after.st_ino != before.st_ino


HIDE_EDIT = {"mtime_restored": _rewrite_keeping_size_and_mtime, "file_replaced": _replace_keeping_size_and_mtime}


def _diff(repo: Path) -> List[str]:
    """A committed f.txt, its entry not racy; the edit is unstaged."""
    write_files(repo, {"f.txt": "aaaa\n"})
    _add_with_old_mtime(repo, "f.txt")
    commit_all(repo, "c1")
    return ["diff"]


def _checkout(repo: Path) -> List[str]:
    """f.txt differs between main and t, so checkout t must write it."""
    write_files(repo, {"f.txt": "tttt\n"})
    commit_all(repo, "c1")
    assert pygit(repo, "branch", "t") == 0
    write_files(repo, {"f.txt": "aaaa\n"})
    _add_with_old_mtime(repo, "f.txt")
    commit_all(repo, "c2", date="1700000100 +0000")
    return ["checkout", "t"]


def _merge_fast_forward(repo: Path) -> List[str]:
    """t changes f.txt; main is behind it, so merge t is a fast-forward that writes f.txt."""
    write_files(repo, {"f.txt": "base\n"})
    commit_all(repo, "c1")
    assert pygit(repo, "checkout", "-b", "t") == 0
    write_files(repo, {"f.txt": "tttt\n"})
    commit_all(repo, "c2", date="1700000100 +0000")
    assert pygit(repo, "checkout", "main") == 0
    _add_with_old_mtime(repo, "f.txt")
    return ["merge", "t"]


def _merge_three_way(repo: Path) -> List[str]:
    """t changes f.txt, main changes g.txt: a real merge that takes t's f.txt."""
    write_files(repo, {"f.txt": "base\n", "g.txt": "g\n"})
    commit_all(repo, "c1")
    assert pygit(repo, "checkout", "-b", "t") == 0
    write_files(repo, {"f.txt": "tttt\n"})
    commit_all(repo, "c2", date="1700000100 +0000")
    assert pygit(repo, "checkout", "main") == 0
    write_files(repo, {"g.txt": "gm\n"})
    commit_all(repo, "c3", date="1700000200 +0000")
    _add_with_old_mtime(repo, "f.txt")
    return ["merge", "t"]


def _merge_abort(repo: Path) -> List[str]:
    """The merge takes t's f.txt cleanly and stops at a conflict in g.txt; abort must
    then reset f.txt, which the user has edited since."""
    write_files(repo, {"f.txt": "base\n", "g.txt": "g\n"})
    commit_all(repo, "c1")
    assert pygit(repo, "checkout", "-b", "t") == 0
    write_files(repo, {"f.txt": "tttt\n", "g.txt": "gt\n"})
    commit_all(repo, "c2", date="1700000100 +0000")
    assert pygit(repo, "checkout", "main") == 0
    write_files(repo, {"g.txt": "gm\n"})
    commit_all(repo, "c3", date="1700000200 +0000")
    assert pygit(repo, "merge", "t") == 1
    _add_with_old_mtime(repo, "f.txt")
    return ["merge", "--abort"]


SCENARIOS: Dict[str, Callable[[Path], List[str]]] = {
    "diff": _diff,
    "checkout": _checkout,
    "merge_fast_forward": _merge_fast_forward,
    "merge_three_way": _merge_three_way,
    "merge_abort": _merge_abort,
}


def _state(repo: Path) -> dict:
    """What the commands can change: HEAD, the branches, the index as git reads it, the
    merge state and every worktree file."""
    worktree = {
        p.relative_to(repo).as_posix(): p.read_bytes()
        for p in sorted(repo.rglob("*"))
        if p.is_file() and ".pygit" not in p.relative_to(repo).parts
    }
    return {
        "HEAD": (repo / ".pygit" / "HEAD").read_text(),
        "branches": git_out(repo, "for-each-ref", "refs/heads", on_pygit=True),
        "index": git_out(repo, "ls-files", "--stage", on_pygit=True),
        "MERGE_HEAD": (repo / ".pygit" / "MERGE_HEAD").exists(),
        "worktree": worktree,
    }


@pytest.mark.parametrize("hide", sorted(HIDE_EDIT))
@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_an_edit_that_keeps_size_and_mtime_is_seen_like_git(tmp_path: Path, capsysbinary, scenario: str, hide: str):
    """git sees the edit by its ctime or inode: diff shows it, and checkout, merge and
    merge --abort refuse to overwrite it. pygit must do the same: trusting size and mtime
    alone, it would overwrite the user's edit without a word."""
    with_git, with_pygit = tmp_path / "git", tmp_path / "pygit"
    for repo in (with_git, with_pygit):
        repo.mkdir()
        assert pygit(repo, "init") == 0
        # An identity for both tools (git reads .pygit/config as the repository's own):
        # without one, a real merge stops at the missing identity, not at the edit.
        (repo / ".pygit" / "config").write_text("[user]\n\tname = T\n\temail = t@example.com\n")
        args = SCENARIOS[scenario](repo)
        HIDE_EDIT[hide](repo, "f.txt", b"USER\n")
    capsysbinary.readouterr()

    expected = git(with_git, *args, on_pygit=True, check=False, text=False)
    code = pygit(with_pygit, *args)
    out = capsysbinary.readouterr().out

    assert code == expected.returncode
    if scenario == "diff":
        assert out == expected.stdout
    assert _state(with_pygit) == _state(with_git)
    assert (with_pygit / "f.txt").read_bytes() == b"USER\n"  # the edit is never lost
