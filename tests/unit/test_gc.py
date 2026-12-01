"""
gc's mark phase (DD Section 4.3): what counts as a root, and refusing to mark on an
incomplete picture. Reachable sets themselves are compared with git in
tests/compat/test_compat_gc.py.

Each test that damages the repository repairs it before returning, so the conftest
`git fsck --strict` check still sees a valid repository.
"""

import os
from pathlib import Path

import pytest

from pygit.cli import main
from pygit.core.commit import parse_commit
from pygit.core.gc import find_reachable, gc_roots
from pygit.core.refs import BrokenRefError, get_head
from pygit.core.tree import parse_tree
from pygit.storage.objects import ObjectNotFoundError, get_object_path, read_object


def _one_commit(repo: Path) -> str:
    (repo / "dir").mkdir()
    (repo / "dir" / "a.txt").write_text("a\n")
    assert main(["add", "."]) == 0
    assert main(["commit", "-m", "c1", "--author", "T <t@example.com>", "--date", "1700000000 +0000"]) == 0
    _, sha = get_head(repo)
    return sha


def test_gc_roots_skip_lock_files(repo: Path):
    """A ref's lock file is an update in progress, not a ref: its content is not a root."""
    sha = _one_commit(repo)
    lock = repo / ".pygit" / "refs" / "heads" / "main.lock"
    lock.write_text("half-written")
    assert gc_roots(repo) == [sha]
    lock.unlink()


def test_gc_roots_include_refs_in_subdirectories(repo: Path):
    sha = _one_commit(repo)
    assert main(["branch", "feature/ui"]) == 0
    assert main(["checkout", "feature/ui"]) == 0
    (repo / "b.txt").write_text("b\n")
    assert main(["add", "b.txt"]) == 0
    assert main(["commit", "-m", "c2", "--author", "T <t@example.com>", "--date", "1700000001 +0000"]) == 0
    assert main(["checkout", "main"]) == 0
    feature = (repo / ".pygit" / "refs" / "heads" / "feature" / "ui").read_text().strip()
    assert gc_roots(repo) == sorted([sha, feature])


def test_gc_refuses_a_broken_ref(repo: Path):
    """gc cannot tell what a broken ref pointed to, so it must not decide what is garbage."""
    _one_commit(repo)
    broken = repo / ".pygit" / "refs" / "heads" / "broken"
    broken.write_text("not a sha\n")
    with pytest.raises(BrokenRefError):
        find_reachable(repo)
    broken.unlink()


def test_gc_refuses_when_a_reachable_object_is_missing(repo: Path):
    """Without the tree of dir/, gc cannot know which blobs it names."""
    commit_sha = _one_commit(repo)
    root_tree = parse_commit(read_object(repo, commit_sha)[1]).tree_sha
    dir_tree = next(e.sha1 for e in parse_tree(read_object(repo, root_tree)[1]) if e.name == "dir")
    path = get_object_path(repo, dir_tree)
    saved = path.read_bytes()
    path.unlink()
    with pytest.raises(ObjectNotFoundError):
        find_reachable(repo)
    path.write_bytes(saved)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any directory")
def test_gc_refuses_an_unreadable_refs_directory(repo: Path):
    """os.walk skips a directory it cannot list unless told otherwise; gc must not."""
    _one_commit(repo)
    assert main(["branch", "team/x"]) == 0
    team = repo / ".pygit" / "refs" / "heads" / "team"
    team.chmod(0o000)
    try:
        with pytest.raises(PermissionError):
            find_reachable(repo)
    finally:
        team.chmod(0o755)
