"""
gc (DD Section 4.3). Mark phase: what counts as a root, and refusing to mark on an
incomplete picture (reachable sets themselves are compared with git in
tests/compat/test_compat_gc.py). Sweep: the grace period, freshened objects,
temporary files, and dry run vs --prune.

Each test that damages the repository repairs it before returning, so the conftest
`git fsck --strict` check still sees a valid repository.
"""

import os
from pathlib import Path
import time

import pytest

from pygit.cli import main
from pygit.core.commit import parse_commit
from pygit.core.gc import find_reachable, gc_roots, plan_gc, prune
from pygit.core.refs import BrokenRefError, get_head
from pygit.core.tree import parse_tree
from pygit.storage.objects import ObjectNotFoundError, get_object_path, hash_object, read_object, write_object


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


@pytest.mark.parametrize("staged_only", [False, True], ids=["committed_blob", "staged_only_blob"])
def test_gc_refuses_when_a_reachable_blob_is_missing(repo: Path, staged_only: bool):
    """Blobs are not read during marking, but a missing one is still a damaged
    repository: gc stops instead of deciding what is garbage."""
    _one_commit(repo)
    content = b"a\n"
    if staged_only:
        content = b"only in the index\n"
        (repo / "new.txt").write_bytes(content)
        assert main(["add", "new.txt"]) == 0
    blob = hash_object("blob", content)[0]
    path = get_object_path(repo, blob)
    saved = path.read_bytes()
    path.unlink()
    try:
        with pytest.raises(ObjectNotFoundError) as exc_info:
            find_reachable(repo)
        assert str(exc_info.value) == f"Object {blob} not found at {path}"
    finally:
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


# --- sweep: grace period, temporary files, dry run vs --prune -------------------------

MONTH = 30 * 24 * 3600


def _age_all_objects(repo: Path, seconds: int) -> None:
    """Set every file under .pygit/objects to an mtime `seconds` in the past."""
    old = time.time() - seconds
    for path in (repo / ".pygit" / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))


def _replaced_blob(repo: Path) -> str:
    """A commit, plus a staged version of a.txt replaced before committing: that
    version's blob is the only unreachable object. Returns its SHA."""
    _one_commit(repo)
    (repo / "dir" / "a.txt").write_text("staged, then replaced\n")
    assert main(["add", "dir/a.txt"]) == 0
    (repo / "dir" / "a.txt").write_text("a2\n")
    assert main(["add", "dir/a.txt"]) == 0
    return hash_object("blob", b"staged, then replaced\n")[0]


def _all_objects(repo: Path) -> set[str]:
    objects = repo / ".pygit" / "objects"
    return {d.name + f.name for d in objects.iterdir() if len(d.name) == 2 for f in d.iterdir()}


def _object_file(sha: str) -> str:
    return f".pygit/objects/{sha[:2]}/{sha[2:]}"


def test_gc_dry_run_lists_expired_garbage_and_removes_nothing(repo: Path, capsys):
    garbage = _replaced_blob(repo)
    _age_all_objects(repo, MONTH)
    before = _all_objects(repo)
    capsys.readouterr()

    assert main(["gc"]) == 0

    assert capsys.readouterr().out == (
        f"Would remove {_object_file(garbage)}\n"
        "Run 'pygit gc --prune' to remove them.\n"
    )
    assert _all_objects(repo) == before


def test_gc_prune_removes_exactly_the_expired_garbage(repo: Path, capsys):
    garbage = _replaced_blob(repo)
    _age_all_objects(repo, MONTH)
    before = _all_objects(repo)
    capsys.readouterr()

    assert main(["gc", "--prune"]) == 0

    assert capsys.readouterr().out == f"Removed {_object_file(garbage)}\n"
    assert _all_objects(repo) == before - {garbage}


def test_gc_keeps_unreachable_objects_inside_the_grace_period(repo: Path, capsys):
    """Garbage younger than 2 weeks may be an object a running command is about to use."""
    garbage = _replaced_blob(repo)
    _age_all_objects(repo, 13 * 24 * 3600)
    capsys.readouterr()

    assert main(["gc", "--prune"]) == 0

    assert capsys.readouterr().out == "Kept 1 unreachable object(s) younger than 2 weeks.\n"
    assert garbage in _all_objects(repo)


def test_gc_keeps_an_old_object_that_was_just_written_again(repo: Path):
    """
    A command writing an object that already exists (a commit reusing an old tree or
    blob) freshens it: gc must not remove it in the window before the command's ref
    or index update makes it reachable.
    """
    garbage = _replaced_blob(repo)
    _age_all_objects(repo, MONTH)

    write_object(repo, "blob", b"staged, then replaced\n")  # e.g. a commit in progress
    assert main(["gc", "--prune"]) == 0

    assert garbage in _all_objects(repo)


def test_prune_skips_an_object_freshened_after_the_plan(repo: Path):
    """The mtime is checked again right before removing: the plan may be out of date."""
    garbage = _replaced_blob(repo)
    _age_all_objects(repo, MONTH)
    now = time.time()
    plan = plan_gc(repo, now)
    assert plan.expired == [garbage]

    os.utime(get_object_path(repo, garbage))  # written again after the plan was made
    assert prune(repo, plan, now) == []
    assert garbage in _all_objects(repo)


def test_gc_removes_stale_temporary_files_but_not_fresh_ones(repo: Path, capsys):
    """A tmp_obj_* file older than the grace period is left by an interrupted write; a
    newer one may belong to a write in progress."""
    _one_commit(repo)
    fanout = repo / ".pygit" / "objects" / "ab"
    fanout.mkdir(exist_ok=True)
    stale, fresh = fanout / "tmp_obj_stale", fanout / "tmp_obj_fresh"
    stale.write_bytes(b"half an object")
    fresh.write_bytes(b"being written")
    os.utime(stale, (time.time() - MONTH, time.time() - MONTH))
    capsys.readouterr()

    assert main(["gc"]) == 0
    assert capsys.readouterr().out == (
        "Would remove .pygit/objects/ab/tmp_obj_stale\n"
        "Run 'pygit gc --prune' to remove them.\n"
    )
    assert main(["gc", "--prune"]) == 0

    assert capsys.readouterr().out == "Removed .pygit/objects/ab/tmp_obj_stale\n"
    assert not stale.exists() and fresh.exists()
    fresh.unlink()


def test_gc_never_touches_files_that_are_not_loose_objects(repo: Path):
    _one_commit(repo)
    objects = repo / ".pygit" / "objects"
    (objects / "info").mkdir(exist_ok=True)
    foreign = [
        objects / "info" / "packs",
        objects / "info" / ("0" * 38),  # named like an object, but not in a fan-out directory
        objects / "ab" / "notes.txt",
        objects / "README",
    ]
    (objects / "ab").mkdir(exist_ok=True)
    for path in foreign:
        path.write_text("not an object\n")
    _age_all_objects(repo, MONTH)

    assert main(["gc", "--prune"]) == 0

    assert all(path.exists() for path in foreign)
    for path in foreign:
        path.unlink()


def test_gc_dry_run_and_prune_cannot_be_combined(repo: Path, capsys):
    """A usage error: git's exit code 129, and argparse names the clash."""
    assert main(["gc", "--dry-run", "--prune"]) == 129
    assert capsys.readouterr().err.splitlines()[-1] == (
        "pygit gc: error: argument --prune: not allowed with argument --dry-run")
