"""
Unit tests for worktree <-> blob conversion helpers in pygit.core.worktree.
"""

from dataclasses import replace
import os
from pathlib import Path
import stat
import subprocess

import pytest

from pygit.cli import main
from pygit.core import worktree
from pygit.core.diff import diff_unstaged
from pygit.core.index import MODE_EXECUTABLE, MODE_REGULAR, MODE_SYMLINK, Index, IndexEntry
from pygit.core.worktree import (
    WorktreeError,
    find_repo_root,
    is_gone,
    is_modified,
    materialize_entry,
    read_worktree_blob,
    remove_worktree_path,
    symlinked_parent,
)
from pygit.storage.objects import hash_object, read_object

NON_UTF8_TARGET = b"caf\xe9"  # Latin-1 'café': not valid UTF-8


def test_read_worktree_blob_regular_file(tmp_path: Path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"data\n")
    os.chmod(f, 0o644)
    assert read_worktree_blob(f) == (MODE_REGULAR, b"data\n")


def test_read_worktree_blob_executable_file(tmp_path: Path):
    f = tmp_path / "run.sh"
    f.write_bytes(b"#!/bin/sh\n")
    os.chmod(f, 0o755)
    assert read_worktree_blob(f) == (MODE_EXECUTABLE, b"#!/bin/sh\n")


def test_read_worktree_blob_symlink_returns_target_not_content(tmp_path: Path):
    (tmp_path / "target.txt").write_bytes(b"target content\n")
    link = tmp_path / "link"
    link.symlink_to("target.txt")
    assert read_worktree_blob(link) == (MODE_SYMLINK, b"target.txt")


def test_read_worktree_blob_dangling_symlink(tmp_path: Path):
    link = tmp_path / "dangling"
    link.symlink_to("does-not-exist")
    assert read_worktree_blob(link) == (MODE_SYMLINK, b"does-not-exist")


def test_read_worktree_blob_non_utf8_symlink_target(tmp_path: Path):
    link = tmp_path / "link"
    os.symlink(NON_UTF8_TARGET, os.fsencode(link))
    assert read_worktree_blob(link) == (MODE_SYMLINK, NON_UTF8_TARGET)


def test_materialize_symlink_round_trips_non_utf8_target(tmp_path: Path):
    materialize_entry(tmp_path, "link", MODE_SYMLINK, NON_UTF8_TARGET)
    assert os.readlink(os.fsencode(tmp_path / "link")) == NON_UTF8_TARGET
    assert read_worktree_blob(tmp_path / "link") == (MODE_SYMLINK, NON_UTF8_TARGET)


def test_add_and_diff_symlink_with_non_utf8_target(repo: Path):
    """
    'add' stores the raw link bytes as the blob, and 'diff' then reports the
    symlink as unchanged (the stat/hash comparison sees the same bytes).
    """
    os.symlink(NON_UTF8_TARGET, os.fsencode(repo / "link"))

    assert main(["add", "link"]) == 0

    entry = Index.read_from(repo).entries["link"]
    assert entry.mode == MODE_SYMLINK
    assert entry.sha1 == hash_object("blob", NON_UTF8_TARGET)[0]
    assert read_object(repo, entry.sha1) == ("blob", NON_UTF8_TARGET)
    assert list(diff_unstaged(repo)) == []


# --- materialize_entry: every "what is on disk" x "what must be written" pair ------

def _make_initial_state(root: Path, kind: str) -> None:
    path = root / "p"
    if kind == "absent":
        return
    if kind == "regular":
        path.write_bytes(b"old content\n")
        os.chmod(path, 0o644)
    elif kind == "executable":
        path.write_bytes(b"old script\n")
        os.chmod(path, 0o755)
    elif kind == "symlink":
        (root / "old_target.txt").write_bytes(b"old target\n")
        path.symlink_to("old_target.txt")
    elif kind == "dangling_symlink":
        path.symlink_to("nowhere")
    elif kind == "empty_dir":
        path.mkdir()
    elif kind == "dir_with_file":
        path.mkdir()
        (path / "inner.txt").write_bytes(b"inner\n")
    else:
        raise AssertionError(kind)


INITIAL_STATES = ["absent", "regular", "executable", "symlink", "dangling_symlink", "empty_dir", "dir_with_file"]
TARGETS = [
    (MODE_REGULAR, b"new content\n", 0o666),
    (MODE_EXECUTABLE, b"#!/bin/sh\necho new\n", 0o777),
    (MODE_SYMLINK, b"new_target.txt", None),
]


def _current_umask() -> int:
    """Read the process umask (os.umask can only be read by setting it, so set it back)."""
    mask = os.umask(0)
    os.umask(mask)
    return mask


@pytest.mark.parametrize("initial", INITIAL_STATES)
@pytest.mark.parametrize("mode, data, perms", TARGETS, ids=["regular", "executable", "symlink"])
def test_materialize_replaces_any_existing_type(tmp_path: Path, initial: str, mode: int, data: bytes, perms):
    """
    Whatever occupies the path (nothing, file, exec file, symlink, dangling symlink,
    directory), afterwards the path holds exactly the requested entry, with the
    permissions git would create (0o666/0o777 filtered by the umask). In particular
    the old file's permissions never leak into the new one.
    """
    _make_initial_state(tmp_path, initial)

    materialize_entry(tmp_path, "p", mode, data)

    assert read_worktree_blob(tmp_path / "p") == (mode, data)
    if perms is not None:
        assert stat.S_IMODE(os.lstat(tmp_path / "p").st_mode) == perms & ~_current_umask()
    if initial == "symlink":
        # The old link was replaced, not followed: its target file is untouched.
        assert (tmp_path / "old_target.txt").read_bytes() == b"old target\n"


def test_materialize_creates_missing_parent_directories(tmp_path: Path):
    materialize_entry(tmp_path, "a/b/c.txt", MODE_REGULAR, b"x\n")
    assert (tmp_path / "a" / "b" / "c.txt").read_bytes() == b"x\n"


@pytest.mark.parametrize("parent_kind", ["file", "symlink_to_dir"])
def test_materialize_replaces_a_file_or_symlink_where_a_parent_directory_must_be(
    tmp_path: Path, parent_kind: str
):
    """Writing a/b when 'a' is a file or a symlink: 'a' becomes a real directory, and
    nothing is ever written through the symlink into the directory it points to."""
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    if parent_kind == "file":
        (repo / "a").write_bytes(b"old file\n")
    else:
        os.symlink(outside, repo / "a")

    materialize_entry(repo, "a/b", MODE_REGULAR, b"new\n")

    assert not (repo / "a").is_symlink() and (repo / "a").is_dir()
    assert (repo / "a" / "b").read_bytes() == b"new\n"
    assert list(outside.iterdir()) == []


def test_materialize_does_not_modify_a_hard_linked_copy(tmp_path: Path):
    """Replacing (unlink + create) instead of overwriting in place keeps other links intact."""
    other = tmp_path / "other.txt"
    other.write_bytes(b"shared\n")
    os.link(other, tmp_path / "p")

    materialize_entry(tmp_path, "p", MODE_REGULAR, b"new\n")

    assert (tmp_path / "p").read_bytes() == b"new\n"
    assert other.read_bytes() == b"shared\n"


@pytest.mark.parametrize("bad_mode", [0o040000, 0o160000, 0o100664])
def test_materialize_rejects_modes_that_are_not_blob_modes(tmp_path: Path, bad_mode: int):
    with pytest.raises(ValueError) as exc_info:
        materialize_entry(tmp_path, "p", bad_mode, b"x")
    assert str(exc_info.value) == f"Cannot materialize 'p': unsupported mode {bad_mode:o}"
    assert not (tmp_path / "p").exists()


# --- remove_worktree_path ---------------------------------------------------------

def test_remove_worktree_path_deletes_file_and_prunes_empty_parents(tmp_path: Path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "f.txt").write_bytes(b"x")
    assert remove_worktree_path(tmp_path, "a/b/f.txt") is True
    assert not (tmp_path / "a").exists()
    assert tmp_path.is_dir()


def test_remove_worktree_path_keeps_non_empty_parent(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f.txt").write_bytes(b"x")
    (tmp_path / "a" / "other.txt").write_bytes(b"y")
    assert remove_worktree_path(tmp_path, "a/f.txt") is True
    assert (tmp_path / "a" / "other.txt").is_file()


def test_remove_worktree_path_removes_symlink_not_its_target(tmp_path: Path):
    (tmp_path / "target.txt").write_bytes(b"keep\n")
    (tmp_path / "link").symlink_to("target.txt")
    assert remove_worktree_path(tmp_path, "link") is True
    assert not (tmp_path / "link").is_symlink()
    assert (tmp_path / "target.txt").read_bytes() == b"keep\n"


def test_remove_worktree_path_missing_path_returns_false(tmp_path: Path):
    assert remove_worktree_path(tmp_path, "nope.txt") is False


def test_remove_worktree_path_never_deletes_a_directory_tree(tmp_path: Path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "untracked.txt").write_bytes(b"x")
    assert remove_worktree_path(tmp_path, "d") is False
    assert (tmp_path / "d" / "untracked.txt").is_file()


# --- is_modified: the decision table ------------------------------------------------

def _stage(root: Path, rel: str) -> IndexEntry:
    """Build the index entry `add` would record for the current disk state of `rel`."""
    _, data = read_worktree_blob(root / rel)
    return IndexEntry.from_stat(rel, hash_object("blob", data)[0], os.lstat(root / rel))


def _edit_under_the_same_stat(root: Path, rel: str, new_content: bytes) -> IndexEntry:
    """
    Change rel's content so that its stat is exactly what the returned entry recorded:
    the edit the stat check cannot see (one within a tick of the file system's clock).
    The size and mtime are kept; the ctime, which a real write moves and no call can set
    back, is taken into the entry as it is after the edit, with the old content's sha.
    """
    old_sha = _stage(root, rel).sha1
    path = root / rel
    st = os.lstat(path)
    assert len(new_content) == st.st_size
    path.write_bytes(new_content)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    return IndexEntry.from_stat(rel, old_sha, os.lstat(path))


def _index_written_after(path: Path) -> int:
    """An index mtime strictly newer than the file: the entry is NOT racy."""
    return os.lstat(path).st_mtime_ns + 1_000_000_000


def _index_written_same_tick(path: Path) -> int:
    """An index mtime equal to the file's mtime: the entry IS racy."""
    return os.lstat(path).st_mtime_ns


def test_is_modified_clean_file_uses_stat_fast_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    entry = _stage(tmp_path, "f.txt")

    def must_not_read(_path):
        raise AssertionError("fast path should not read the file")

    monkeypatch.setattr(worktree, "read_worktree_blob", must_not_read)
    assert is_modified(tmp_path, entry, index_mtime_ns=_index_written_after(f)) is False


def test_is_modified_missing_file(tmp_path: Path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    entry = _stage(tmp_path, "f.txt")
    f.unlink()
    assert is_modified(tmp_path, entry) is True


def test_is_modified_mode_only_change(tmp_path: Path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    os.chmod(f, 0o644)
    entry = _stage(tmp_path, "f.txt")
    os.chmod(f, 0o755)
    assert is_modified(tmp_path, entry, index_mtime_ns=_index_written_after(f)) is True


def test_is_modified_file_replaced_by_symlink_with_same_bytes(tmp_path: Path):
    """Type change is detected even though the blob bytes are identical."""
    f = tmp_path / "f.txt"
    f.write_bytes(b"target")
    entry = _stage(tmp_path, "f.txt")
    f.unlink()
    f.symlink_to("target")
    assert is_modified(tmp_path, entry) is True


def test_is_modified_content_change_with_different_size(tmp_path: Path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    entry = _stage(tmp_path, "f.txt")
    f.write_bytes(b"one more\n")
    assert is_modified(tmp_path, entry, index_mtime_ns=_index_written_after(f)) is True


def test_is_modified_same_stat_edit_is_trusted_when_not_racy(tmp_path: Path):
    """
    The accepted trade-off of the stat cache, as in git: when every field git compares
    is what the index recorded and the entry is not racy, the content is not read again.
    """
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    entry = _edit_under_the_same_stat(tmp_path, "f.txt", b"ONE\n")
    assert is_modified(tmp_path, entry, index_mtime_ns=_index_written_after(f)) is False


# git's stat fields (statinfo.c match_stat_data, default build). ctime_ns and dev are
# recorded but not compared, as git compares them only in builds with USE_NSEC/USE_STDEV.
COMPARED_STAT_FIELDS = ["file_size", "mtime_s", "mtime_ns", "ctime_s", "ino", "uid", "gid"]


@pytest.mark.parametrize("field", COMPARED_STAT_FIELDS + ["ctime_ns", "dev"])
def test_is_modified_reads_the_file_when_a_compared_stat_field_differs(tmp_path: Path, field: str):
    """
    A difference in any field git compares makes the stat untrustworthy and the file is
    read, so an edit that kept the size and the mtime is still found (a tool that restores
    the mtime still moves the ctime; a file renamed into place has another inode). A field
    git does not compare leaves the stat trusted, as in git, which reads the same index.
    """
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    entry = _edit_under_the_same_stat(tmp_path, "f.txt", b"ONE\n")
    recorded = replace(entry, **{field: getattr(entry, field) ^ 1})
    seen = is_modified(tmp_path, recorded, index_mtime_ns=_index_written_after(f))
    assert seen is (field in COMPARED_STAT_FIELDS)


def test_is_modified_same_stat_edit_is_detected_when_racy(tmp_path: Path):
    """Racy-git rule: file mtime >= index mtime means the stat cannot be trusted, so hash."""
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    index_mtime = _index_written_same_tick(f)
    entry = _edit_under_the_same_stat(tmp_path, "f.txt", b"ONE\n")
    assert is_modified(tmp_path, entry, index_mtime_ns=index_mtime) is True


def test_is_modified_same_stat_edit_is_detected_when_racy_within_the_second(tmp_path: Path):
    """
    The racy rule compares whole seconds, as git does: an index written 0.4 s after the
    file, in the same second, does not prove the file older, so the file is hashed.
    """
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    second = 1_700_000_000 * 10**9
    os.utime(f, ns=(second + 100_000_000, second + 100_000_000))
    entry = _edit_under_the_same_stat(tmp_path, "f.txt", b"ONE\n")
    assert is_modified(tmp_path, entry, index_mtime_ns=second + 500_000_000) is True


def test_is_modified_never_trusts_the_stat_of_a_smudged_entry(tmp_path: Path):
    """
    A smudged entry (size 0, content not empty) is always re-hashed: here the file was
    emptied, so its size now matches the 0 and its mtime the entry's, yet it changed.
    """
    f = tmp_path / "f.txt"
    f.write_bytes(b"staged\n")
    entry = _stage(tmp_path, "f.txt")
    entry.file_size = 0  # what smudge_racy_entries does
    st = os.lstat(f)
    f.write_bytes(b"")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert is_modified(tmp_path, entry, index_mtime_ns=_index_written_after(f)) is True


def test_is_modified_racy_but_unchanged_is_clean(tmp_path: Path):
    """Racy entries are re-hashed, not automatically reported as modified."""
    f = tmp_path / "f.txt"
    f.write_bytes(b"one\n")
    entry = _stage(tmp_path, "f.txt")
    assert is_modified(tmp_path, entry, index_mtime_ns=_index_written_same_tick(f)) is False


def test_is_modified_symlink_unchanged_and_retargeted(tmp_path: Path):
    link = tmp_path / "link"
    link.symlink_to("a.txt")
    entry = _stage(tmp_path, "link")
    assert is_modified(tmp_path, entry) is False

    link.unlink()
    link.symlink_to("b.txt")
    assert is_modified(tmp_path, entry) is True


def test_find_repo_root_from_nested_subdir(repo: Path, monkeypatch: pytest.MonkeyPatch):
    sub = repo / "deep" / "nested" / "dir"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)

    assert find_repo_root().resolve() == repo.resolve()


def test_find_repo_root_outside_repo_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    non_repo = tmp_path / "no_git_here"
    non_repo.mkdir()
    monkeypatch.chdir(non_repo)

    with pytest.raises(WorktreeError, match="not a pygit repository"):
        find_repo_root()


# A repository that git has packed (DD 3.5.3). pygit reads only loose refs and objects,
# so on a packed repository a branch whose ref is packed looks unborn (commit would
# start a new root commit on it) and a packed object looks missing. Repository
# discovery refuses it (128), so every command stops before it reads or writes. git
# packs the repository here, as it does in a user's repository (git gc runs on its own).

PACKED_DATE = "1700000000 +0000"


@pytest.fixture
def packable_history(repo: Path) -> Path:
    """main: c1 -> c2; other: c1; n.txt staged; u.txt untracked."""
    with open(repo / ".pygit" / "config", "a") as config:
        config.write("[user]\n\tname = A\n\temail = a@example.com\n")
    (repo / "a.txt").write_text("a1\n")
    assert main(["add", "a.txt"]) == 0
    assert main(["commit", "-m", "c1", "--date", PACKED_DATE]) == 0
    assert main(["branch", "other"]) == 0
    (repo / "a.txt").write_text("a2\n")
    assert main(["add", "a.txt"]) == 0
    assert main(["commit", "-m", "c2", "--date", PACKED_DATE]) == 0
    (repo / "n.txt").write_text("n\n")
    assert main(["add", "n.txt"]) == 0
    (repo / "u.txt").write_text("u\n")
    return repo


def _pack(repo: Path, *git_args: str) -> None:
    subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", *git_args], cwd=repo, check=True,
                   capture_output=True)


def _snapshot(repo: Path) -> dict[str, bytes]:
    """Every file of the worktree and of .pygit, with its bytes."""
    return {
        os.path.relpath(Path(d) / f, repo): (Path(d) / f).read_bytes()
        for d, _, files in os.walk(repo) for f in files
    }


def _refused_and_unchanged(repo: Path, capsys: pytest.CaptureFixture, args: list[str], message: str) -> None:
    before = _snapshot(repo)
    capsys.readouterr()
    assert main(args) == 128
    assert capsys.readouterr().err == f"fatal: {message}\n"
    assert _snapshot(repo) == before


@pytest.mark.parametrize("args", [
    pytest.param(["add", "u.txt"], id="add"),
    pytest.param(["commit", "-m", "x", "--date", PACKED_DATE], id="commit"),
    pytest.param(["log"], id="log"),
    pytest.param(["branch"], id="branch"),
    pytest.param(["branch", "new"], id="branch_create"),
    pytest.param(["branch", "-D", "other"], id="branch_delete"),
    pytest.param(["checkout", "other"], id="checkout"),
    pytest.param(["checkout", "-b", "new"], id="checkout_new_branch"),
    pytest.param(["diff"], id="diff"),
    pytest.param(["diff", "--cached"], id="diff_cached"),
    pytest.param(["merge", "other"], id="merge"),
    pytest.param(["merge", "--abort"], id="merge_abort"),
    pytest.param(["gc"], id="gc"),
    pytest.param(["gc", "--prune"], id="gc_prune"),
])
def test_every_command_refuses_a_repository_after_git_gc(packable_history: Path, capsys, args: list[str]):
    """git gc packs both refs and objects; packed-refs is checked first."""
    _pack(packable_history, "gc", "--quiet")
    packed_refs = packable_history / ".pygit" / "packed-refs"
    _refused_and_unchanged(packable_history, capsys, args,
                           f"pygit does not read packed refs: '{packed_refs}' lists refs (created by git gc or git pack-refs)")


def test_commit_refuses_packed_refs_alone(packable_history: Path, capsys):
    """Only the refs are packed: before the check, commit made a root commit on main."""
    _pack(packable_history, "pack-refs", "--all")
    assert not list((packable_history / ".pygit" / "objects" / "pack").glob("*.pack"))
    packed_refs = packable_history / ".pygit" / "packed-refs"
    _refused_and_unchanged(packable_history, capsys, ["commit", "-m", "x", "--date", PACKED_DATE],
                           f"pygit does not read packed refs: '{packed_refs}' lists refs (created by git gc or git pack-refs)")


def test_commit_refuses_a_packfile_alone(packable_history: Path, capsys):
    """Only the objects are packed; the refs stay loose."""
    _pack(packable_history, "repack", "-a", "-d")
    assert not (packable_history / ".pygit" / "packed-refs").exists()
    pack = next((packable_history / ".pygit" / "objects" / "pack").glob("*.pack"))
    _refused_and_unchanged(packable_history, capsys, ["commit", "-m", "x", "--date", PACKED_DATE],
                           f"pygit does not read packfiles: '{pack}' exists (created by git gc or git repack)")


def test_a_packed_refs_file_without_refs_is_accepted(packable_history: Path):
    """A packed-refs file with only its header line packs nothing: the repository is an
    ordinary one. Some git releases leave such a file after `git branch -D`, even when
    nothing was ever packed; the file here is the one they write."""
    _pack(packable_history, "branch", "-D", "other")
    (packable_history / ".pygit" / "packed-refs").write_bytes(b"# pack-refs with: peeled fully-peeled sorted \n")
    assert main(["commit", "-m", "x", "--date", PACKED_DATE]) == 0
    count = subprocess.run(["git", "--git-dir=.pygit", "rev-list", "--count", "main"], cwd=packable_history,
                           check=True, capture_output=True, text=True).stdout
    assert count == "3\n"  # c1, c2 and the new commit: the history is intact


def test_a_repository_git_created_without_packs_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """git init makes an empty objects/pack: only a *.pack file in it is refused."""
    subprocess.run(["git", "init", "-q", "--separate-git-dir", str(tmp_path / ".pygit"), str(tmp_path)], check=True)
    (tmp_path / ".git").unlink()  # the gitfile that points at .pygit
    assert (tmp_path / ".pygit" / "objects" / "pack").is_dir()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("a\n")
    assert main(["add", "a.txt"]) == 0
    assert main(["commit", "-m", "c", "--author", "A <a@example.com>", "--date", PACKED_DATE]) == 0


# ---------------------------------------------------------------------------
# Paths beyond a symlink: a parent directory of a tracked path is a symlink on disk.
# ---------------------------------------------------------------------------

def _outside_dir_with_x(tmp_path: Path, content: bytes) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").write_bytes(content)
    return outside


@pytest.mark.parametrize(
    "layout, path, expected",
    [
        ({"d": "link"}, "d/x", "d"),
        ({"a": "dir", "a/d": "link"}, "a/d/x", "a/d"),
        ({"d": "link"}, "d/e/x", "d"),
        ({"d": "dir"}, "d/x", None),
        ({"d": "link"}, "d", None),  # the link itself is a tracked path, not beyond one
        ({}, "d/x", None),  # nothing on disk
        ({"d": "file"}, "d/x", None),  # a file where a directory should be
    ],
    ids=["parent", "nested_parent", "grandparent", "real_dir", "the_link_itself", "missing", "file_parent"],
)
def test_symlinked_parent(tmp_path: Path, layout: dict, path: str, expected):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = _outside_dir_with_x(tmp_path, b"x\n")
    for name, kind in layout.items():
        if kind == "dir":
            (repo / name).mkdir()
        elif kind == "file":
            (repo / name).write_bytes(b"f\n")
        else:
            os.symlink(outside, repo / name)
    assert symlinked_parent(repo, path) == expected


def test_is_modified_path_beyond_a_symlink_is_deleted_even_with_the_same_content(tmp_path: Path):
    """d/x reached through the link has the staged content, but it is not in the worktree."""
    repo = tmp_path / "repo"
    (repo / "d").mkdir(parents=True)
    (repo / "d" / "x").write_bytes(b"same\n")
    entry = _stage(repo, "d/x")
    (repo / "d" / "x").unlink()
    (repo / "d").rmdir()
    os.symlink(_outside_dir_with_x(tmp_path, b"same\n"), repo / "d")

    assert is_modified(repo, entry) is True


def test_remove_worktree_path_never_deletes_through_a_symlink(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = _outside_dir_with_x(tmp_path, b"outside\n")
    os.symlink(outside, repo / "d")

    assert remove_worktree_path(repo, "d/x") is False
    assert (outside / "x").read_bytes() == b"outside\n"
    assert (repo / "d").is_symlink()


def test_to_repo_path_refuses_an_empty_path(tmp_path: Path):
    """'' would otherwise name the current directory: `add ""` would stage everything."""
    with pytest.raises(worktree.EmptyPathspecError, match="^empty string is not a valid pathspec"):
        worktree.to_repo_path(tmp_path, "", cwd=tmp_path)



@pytest.mark.parametrize(("make", "gone"), [
    pytest.param(lambda root: None, True, id="nothing_there"),
    pytest.param(lambda root: (root / "d").mkdir(), True, id="parent_directory_without_the_file"),
    pytest.param(lambda root: ((root / "d").mkdir(), (root / "d" / "x").write_text("x\n")), False, id="file_present"),
    pytest.param(lambda root: (root / "d").write_text("a file\n"), False, id="parent_is_a_file"),
    pytest.param(lambda root: ((root / "d").mkdir(), (root / "d" / "x").mkdir()), False, id="a_directory_in_its_place"),
    pytest.param(lambda root: ((root / "d").mkdir(), os.symlink("nowhere", root / "d" / "x")), False,
                 id="dangling_symlink_in_its_place"),
])
def test_is_gone_only_when_nothing_is_at_the_path(tmp_path: Path, make, gone: bool):
    """
    A path is gone only when nothing is there (lstat: no such entry), git's test for a
    file without edits to lose. A file, a directory or a symlink in its place, or a
    parent that became a file (not a directory), is something in the way.
    """
    make(tmp_path)

    assert is_gone(tmp_path, "d/x") is gone
