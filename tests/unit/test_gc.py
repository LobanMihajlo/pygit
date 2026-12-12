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
import pygit.core.gc as gc_module
from pygit.core.gc import SET_ASIDE_PREFIX, find_reachable, gc_roots, plan_gc, prune
from pygit.core.refs import BrokenRefError
from pygit.core.tree import parse_tree
from pygit.storage.objects import ObjectNotFoundError, get_object_path, hash_object, read_object, write_object
from helpers import commit_all, head_commit


def _commit_dir_a_txt(repo: Path) -> str:
    """The commit 'c1' of one file, dir/a.txt ("a\\n"); returns its SHA."""
    (repo / "dir").mkdir()
    (repo / "dir" / "a.txt").write_text("a\n")
    return commit_all(repo, "c1")


def test_gc_roots_skip_lock_files(repo: Path):
    """A ref's lock file is an update in progress, not a ref: its content is not a root."""
    sha = _commit_dir_a_txt(repo)
    lock = repo / ".pygit" / "refs" / "heads" / "main.lock"
    lock.write_text("half-written")
    assert gc_roots(repo) == [sha]
    lock.unlink()


def test_gc_roots_include_refs_in_subdirectories(repo: Path):
    sha = _commit_dir_a_txt(repo)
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
    _commit_dir_a_txt(repo)
    broken = repo / ".pygit" / "refs" / "heads" / "broken"
    broken.write_text("not a sha\n")
    with pytest.raises(BrokenRefError):
        find_reachable(repo)
    broken.unlink()


def test_gc_refuses_when_a_reachable_object_is_missing(repo: Path):
    """Without the tree of dir/, gc cannot know which blobs it names."""
    commit_sha = _commit_dir_a_txt(repo)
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
    _commit_dir_a_txt(repo)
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
    _commit_dir_a_txt(repo)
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
    _commit_dir_a_txt(repo)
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


def test_prune_keeps_an_object_written_again_while_it_is_being_removed(repo: Path, monkeypatch):
    """
    A command writes an expired object again (write_object) after prune checked its
    age, right before the file is removed. The command must find the object afterwards:
    prune sets the file aside first, so the write finds no file and stores a new copy,
    and only the set-aside copy is removed (DD Section 4.3).
    """
    garbage = _replaced_blob(repo)
    _age_all_objects(repo, MONTH)
    real_unlink = os.unlink
    written = []

    def write_then_unlink(path, *args, **kwargs):
        if not written:
            written.append(write_object(repo, "blob", b"staged, then replaced\n"))
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(gc_module.os, "unlink", write_then_unlink)

    assert main(["gc", "--prune"]) == 0

    monkeypatch.undo()
    assert written == [garbage]
    assert read_object(repo, garbage) == ("blob", b"staged, then replaced\n")
    assert get_object_path(repo, garbage).stat().st_mtime > time.time() - 60
    assert not list((repo / ".pygit" / "objects").rglob(SET_ASIDE_PREFIX + "*"))


def _recent_commit(repo: Path, tree_sha: str, parent_sha: str) -> str:
    """A commit object no ref names, written now (as a command about to move a ref has)."""
    data = (f"tree {tree_sha}\nparent {parent_sha}\n"
            "author T <t@example.com> 1700000000 +0000\ncommitter T <t@example.com> 1700000000 +0000\n\nrecent\n")
    return write_object(repo, "commit", data.encode())


def test_gc_keeps_old_objects_a_recent_object_refers_to(repo: Path, capsys):
    """
    Recent unreachable objects are roots too (DD Section 4.3): a command that wrote a
    new commit on top of old garbage (and is about to point a ref at it) needs that
    garbage. The old commit, its tree and blob stay; only unrelated old garbage goes.
    """
    unrelated = _replaced_blob(repo)
    old_commit = head_commit(repo)
    old_tree = parse_commit(read_object(repo, old_commit)[1]).tree_sha
    _age_all_objects(repo, MONTH)
    _recent_commit(repo, old_tree, old_commit)
    before = _all_objects(repo)
    (repo / ".pygit" / "refs" / "heads" / "main").unlink()  # now only the recent commit leads to c1
    (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/other\n")
    capsys.readouterr()

    assert main(["gc", "--prune"]) == 0

    assert capsys.readouterr().out == (
        f"Removed {_object_file(unrelated)}\n"
        "Kept 1 unreachable object(s) younger than 2 weeks.\n"
        "Kept 4 older unreachable object(s) they refer to.\n"  # c1, its tree, dir's tree, a.txt's blob
    )
    assert _all_objects(repo) == before - {unrelated}
    (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/main\n")
    (repo / ".pygit" / "refs" / "heads" / "main").write_text(old_commit + "\n")


@pytest.mark.parametrize("missing", ["commit_parent", "blob_in_tree"])
def test_gc_skips_a_missing_object_a_recent_object_refers_to(repo: Path, capsys, missing: str):
    """
    A recent unreachable commit whose parent is gone, or tree whose blob is gone
    (removed earlier as garbage), does not stop gc: only reachable objects must all be
    there, as in git's prune.
    """
    head = _commit_dir_a_txt(repo)
    tree = parse_commit(read_object(repo, head)[1]).tree_sha
    if missing == "commit_parent":
        recent = _recent_commit(repo, tree, "1" * 40)
    else:
        recent = write_object(repo, "tree", b"100644 gone.txt\x00" + bytes.fromhex("2" * 40))
    capsys.readouterr()

    assert main(["gc", "--prune"]) == 0

    assert capsys.readouterr().out == "Kept 1 unreachable object(s) younger than 2 weeks.\n"
    get_object_path(repo, recent).unlink()  # git fsck would report the missing object


def test_gc_puts_back_an_object_an_interrupted_prune_set_aside(repo: Path, capsys):
    """
    A prune killed between setting an object aside and removing it leaves the object
    missing from its place. The next gc (a dry run too) puts it back before marking:
    an object that was set aside, then found fresh, may be reachable by now.
    """
    head = _commit_dir_a_txt(repo)
    path = get_object_path(repo, head)
    path.rename(path.with_name(SET_ASIDE_PREFIX + path.name))
    capsys.readouterr()

    assert main(["gc"]) == 0

    assert capsys.readouterr().out == ""
    assert read_object(repo, head)[0] == "commit"
    assert not path.with_name(SET_ASIDE_PREFIX + path.name).exists()


@pytest.mark.parametrize("leftover_age", [MONTH, 0], ids=["old_leftover", "fresh_leftover"])
def test_gc_removes_a_set_aside_copy_whose_object_was_written_again(repo: Path, capsys, leftover_age: int):
    """
    When the object was written anew after it was set aside, the new copy stays (it
    is fresh, and putting an old one back would make it old again); the leftover is a
    duplicate, listed by the dry run and removed by --prune, however recent its mtime
    (it is the mtime of the object it copies, which may have been freshened).
    """
    head = _commit_dir_a_txt(repo)
    path = get_object_path(repo, head)
    aside = path.with_name(SET_ASIDE_PREFIX + path.name)
    aside.write_bytes(path.read_bytes())
    os.utime(aside, (time.time() - leftover_age, time.time() - leftover_age))
    fresh_mtime = path.stat().st_mtime
    shown = f".pygit/objects/{head[:2]}/{aside.name}"
    capsys.readouterr()

    assert main(["gc"]) == 0
    assert capsys.readouterr().out == f"Would remove {shown}\nRun 'pygit gc --prune' to remove them.\n"
    assert main(["gc", "--prune"]) == 0

    assert capsys.readouterr().out == f"Removed {shown}\n"
    assert not aside.exists()
    assert path.stat().st_mtime == fresh_mtime


def test_gc_removes_stale_temporary_files_but_not_fresh_ones(repo: Path, capsys):
    """A tmp_obj_* file older than the grace period is left by an interrupted write; a
    newer one may belong to a write in progress."""
    _commit_dir_a_txt(repo)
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
    _commit_dir_a_txt(repo)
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
