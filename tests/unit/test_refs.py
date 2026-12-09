"""
Unit tests for reference management (DD Section 2.4).
"""

from pathlib import Path
import pytest

from pygit.cli import main
from pygit.core.refs import (
    BrokenRefError,
    ConcurrencyError,
    RefError,
    clear_merge_state,
    get_head,
    head_branch,
    resolve_commit,
    resolve_ref,
    update_head,
)


def test_get_head_unborn_branch(repo: Path):
    branch_name, commit_sha = get_head(repo)
    assert branch_name == "main"
    assert commit_sha is None


def test_get_head_existing_branch(repo: Path, make_commit):
    target_ref = repo / ".pygit" / "refs" / "heads" / "main"
    commit_sha = make_commit(repo, "existing branch")
    target_ref.write_text(f"{commit_sha}\n")

    branch_name, actual_commit_sha = get_head(repo)
    assert branch_name == "main"
    assert actual_commit_sha == commit_sha


def test_get_head_detached(repo: Path, make_commit):
    head_file = repo / ".pygit" / "HEAD"
    commit_sha = make_commit(repo, "detached head")
    head_file.write_text(f"{commit_sha}\n")

    branch_name, actual_commit_sha = get_head(repo)
    assert branch_name is None
    assert actual_commit_sha == commit_sha


def test_update_head_initial_commit(repo: Path, make_commit):
    commit_sha = make_commit(repo, "initial commit")
    update_head(repo, commit_sha, expected_old_sha=None)

    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    assert ref_file.is_file()
    assert ref_file.read_text().strip() == commit_sha


def test_update_head_advance_branch(repo: Path, make_commit):
    sha1 = make_commit(repo, "commit 1")
    sha2 = make_commit(repo, "commit 2", parents=[sha1])

    update_head(repo, sha1, expected_old_sha=None)
    update_head(repo, sha2, expected_old_sha=sha1)

    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    assert ref_file.read_text().strip() == sha2


def test_update_head_concurrency_conflict(repo: Path, make_commit):
    sha1 = make_commit(repo, "commit 1")
    sha2 = make_commit(repo, "commit 2", parents=[sha1])
    wrong_old = make_commit(repo, "wrong old")

    update_head(repo, sha1, expected_old_sha=None)

    with pytest.raises(ConcurrencyError, match="concurrently modified"):
        update_head(repo, sha2, expected_old_sha=wrong_old)


def test_update_head_unborn_branch_concurrency(repo: Path, make_commit):
    """
    On an unborn branch, if a commit ref already exists, update_head must raise ConcurrencyError.
    """
    sha1 = make_commit(repo, "commit 1")
    sha2 = make_commit(repo, "commit 2")

    # Pre-create the ref file to simulate another process creating the initial commit
    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    ref_file.parent.mkdir(parents=True, exist_ok=True)
    ref_file.write_text(f"{sha1}\n")

    with pytest.raises(ConcurrencyError, match="Expected unborn branch"):
        update_head(repo, sha2, expected_old_sha=None)


def test_commit_fails_if_ref_moves_between_check_and_lock(
    repo: Path, monkeypatch: pytest.MonkeyPatch, make_commit
):
    """
    If the branch moves after our commit read HEAD, before it takes the branch's lock,
    the commit must fail and not silently replace the other commit. Another pygit commit
    cannot do this (it waits for index.lock); a writer that does not take index.lock
    can, e.g. another tool moving the branch.
    """
    (repo / "f.txt").write_text("0\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "P", "--author", "A <a@example.com>", "--date", "1700000000 +0000"])
    (repo / "f.txt").write_text("1\n")
    main(["add", "f.txt"])
    other_commit = []

    import pygit.core.refs as refs_module
    from pygit.storage.lockfile import LockFile

    class OtherCommitLandsFirst(LockFile):
        def __enter__(self):
            monkeypatch.setattr(refs_module, "LockFile", LockFile)  # interleave only once
            other = make_commit(repo, "B", parents=[get_head(repo)[1]])
            (repo / ".pygit" / "refs" / "heads" / "main").write_text(f"{other}\n")
            other_commit.append(other)
            return super().__enter__()

    monkeypatch.setattr(refs_module, "LockFile", OtherCommitLandsFirst)

    ret = main(["commit", "-m", "A", "--author", "A <a@example.com>", "--date", "1700000200 +0000"])

    assert ret == 128  # git dies: "cannot lock ref 'HEAD': is at <other> but expected <old>"
    assert get_head(repo)[1] == other_commit[0]


def test_commit_detached_head_fails_when_head_locked(repo: Path, make_commit):
    """
    When HEAD is detached and HEAD.lock exists, commit must fail and not bypass the lock.
    """
    sha1 = make_commit(repo, "base commit")
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    (repo / "f.txt").write_text("detached edit\n")
    main(["add", "f.txt"])

    # Inject stale HEAD.lock
    head_lock = repo / ".pygit" / "HEAD.lock"
    head_lock.write_text("stale lock\n")

    ret = main(["commit", "-m", "detached commit", "--author", "A <a@example.com>"])
    assert ret == 128  # git: "cannot lock ref 'HEAD': ... File exists", fatal
    assert (repo / ".pygit" / "HEAD").read_text().strip() == sha1


def test_update_head_detached(repo: Path, make_commit):
    sha1 = make_commit(repo, "commit 1")
    sha2 = make_commit(repo, "commit 2", parents=[sha1])

    # Set detached HEAD
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    update_head(repo, sha2, expected_old_sha=sha1)
    assert (repo / ".pygit" / "HEAD").read_text().strip() == sha2


def test_resolve_ref(repo: Path, make_commit):
    commit_sha = make_commit(repo, "resolve commit")
    (repo / ".pygit" / "refs" / "heads" / "main").write_text(f"{commit_sha}\n")

    assert resolve_ref(repo, "HEAD") == commit_sha
    assert resolve_ref(repo, "main") == commit_sha
    assert resolve_ref(repo, "refs/heads/main") == commit_sha
    assert resolve_ref(repo, commit_sha) == commit_sha
    assert resolve_ref(repo, "nonexistent") is None


@pytest.mark.parametrize("expected", [
    pytest.param(None, id="none_means_no_value"),
    pytest.param("0" * 40, id="another_sha"),
])
def test_update_head_detached_checks_the_expected_value(repo: Path, make_commit, expected):
    """None means "expect no value" on a detached HEAD too, not "don't check": a detached
    HEAD always has a value, so a caller passing None is working from a stale view."""
    sha1 = make_commit(repo, "commit 1")
    sha2 = make_commit(repo, "commit 2", parents=[sha1])
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    with pytest.raises(ConcurrencyError):
        update_head(repo, sha2, expected_old_sha=expected)

    assert (repo / ".pygit" / "HEAD").read_text() == f"{sha1}\n"


def test_update_head_never_overwrites_a_broken_ref(repo: Path, make_commit):
    """A branch holding no SHA is broken, not unborn: moving it would start a new history over it."""
    sha = make_commit(repo, "commit")
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    ref.write_text("garbage\n")

    with pytest.raises(BrokenRefError):
        update_head(repo, sha, expected_old_sha=None)

    assert ref.read_text() == "garbage\n"
    ref.write_text(f"{sha}\n")  # a valid repository for the fsck at teardown


LOOKUP_ORDER = [".pygit/x", "refs/x", "refs/tags/x", "refs/heads/x", "refs/remotes/x", "refs/remotes/x/HEAD"]


@pytest.mark.parametrize("first", [
    pytest.param(i, id=f"{LOOKUP_ORDER[i]}_before_{LOOKUP_ORDER[i + 1]}") for i in range(4)
] + [pytest.param(5, id="refs/remotes/x/HEAD_alone")])
def test_resolve_ref_looks_a_name_up_in_git_order(repo: Path, make_commit, first: int):
    """
    gitrevisions(7): <name> is the first of $GIT_DIR/<name>, refs/<name>, refs/tags/<name>,
    refs/heads/<name>, refs/remotes/<name>, refs/remotes/<name>/HEAD that exists. Checked
    pairwise: of two neighbours in that list, the earlier one wins. (refs/remotes/x and
    refs/remotes/x/HEAD cannot both exist: one is a file, the other needs a directory.)
    """
    winner = make_commit(repo, "winner")
    loser = make_commit(repo, "loser", parents=[winner])
    places = [(LOOKUP_ORDER[first], winner)] + ([(LOOKUP_ORDER[first + 1], loser)] if first < 4 else [])
    for place, sha in places:
        path = repo / ".pygit" / place.removeprefix(".pygit/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{sha}\n")

    assert resolve_ref(repo, "x") == winner


@pytest.mark.parametrize("name", [
    pytest.param("../outside", id="relative_path_out_of_git_dir"),
    pytest.param("refs/../../outside", id="dotdot_inside_a_ref_name"),
    pytest.param("ABSOLUTE", id="absolute_path"),
])
def test_resolve_ref_never_reads_outside_the_git_dir(repo: Path, make_commit, name: str):
    """A file outside .pygit holding a SHA is still not a ref (git: ref name rules)."""
    sha = make_commit(repo, "commit")
    outside = repo / ".pygit" / ".." / "outside"
    outside.write_text(f"{sha}\n")
    name = str(outside.resolve()) if name == "ABSOLUTE" else name

    assert resolve_ref(repo, name) is None


@pytest.mark.parametrize("content", [
    pytest.param(b"garbage\n", id="neither_ref_nor_sha"),
    pytest.param(b"ref: ../../outside\n", id="symbolic_ref_outside_refs"),
    pytest.param(b"", id="empty"),
])
def test_get_head_rejects_a_corrupt_head(repo: Path, content: bytes):
    head = repo / ".pygit" / "HEAD"
    head.write_bytes(content)
    try:
        with pytest.raises(RefError, match="HEAD is corrupt"):
            get_head(repo)
    finally:
        head.write_text("ref: refs/heads/main\n")


def test_get_head_reads_a_branch_name_that_is_not_utf8(repo: Path):
    """git allows any bytes in a branch name but a few (git checkout writes this HEAD
    for the branch b\\xff); pygit holds the byte as its stand-in character."""
    head = repo / ".pygit" / "HEAD"
    head.write_bytes(b"ref: refs/heads/b\xff\n")
    try:
        assert get_head(repo) == ("b\udcff", None)
    finally:
        head.write_text("ref: refs/heads/main\n")


def test_get_head_reports_a_broken_current_branch(repo: Path):
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    ref.write_text("garbage\n")
    try:
        with pytest.raises(BrokenRefError):
            get_head(repo)
    finally:
        ref.unlink()


@pytest.mark.parametrize(("head", "ref", "expected"), [
    pytest.param("ref: refs/heads/main\n", None, "main", id="unborn_branch"),
    pytest.param("ref: refs/heads/feature/x\n", "0" * 40 + "\n", "feature/x", id="hierarchical_branch"),
    pytest.param("ref: refs/heads/main\n", "garbage\n", "main", id="broken_ref_is_not_read"),
    pytest.param("0" * 40 + "\n", None, None, id="detached"),
])
def test_head_branch_names_the_branch_without_reading_its_ref(repo: Path, head: str, ref, expected):
    (repo / ".pygit" / "HEAD").write_text(head)
    ref_path = repo / ".pygit" / head.removeprefix("ref: ").strip()
    if ref is not None:
        ref_path.parent.mkdir(parents=True, exist_ok=True)
        ref_path.write_text(ref)
    try:
        assert head_branch(repo) == expected
    finally:  # leave a repository git fsck accepts
        (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/main\n")
        if ref is not None:
            ref_path.unlink()


def test_resolve_commit(repo_with_commit: tuple[Path, str]):
    from pygit.core.refs import resolve_commit
    from pygit.storage.objects import write_object
    repo, sha = repo_with_commit

    # HEAD resolves to commit
    assert resolve_commit(repo, "HEAD") == sha

    # Branch resolves to commit
    assert resolve_commit(repo, "main") == sha

    # Direct 40-hex SHA of existing commit
    assert resolve_commit(repo, sha) == sha

    # Nonexistent 40-hex SHA raises RefError
    with pytest.raises(RefError, match="not a valid branch point"):
        resolve_commit(repo, "0123456789abcdef0123456789abcdef01234567")

    # Nonexistent ref name raises RefError
    with pytest.raises(RefError, match="not a valid object name"):
        resolve_commit(repo, "nonexistent-branch")

    # Non-commit object (e.g. blob) raises RefError
    blob_sha = write_object(repo, "blob", b"hello")
    with pytest.raises(RefError, match="not a valid branch point"):
        resolve_commit(repo, blob_sha)


def test_clear_merge_state_removes_merge_head_and_msg_and_accepts_missing_files(repo: Path):
    (repo / ".pygit" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
    (repo / ".pygit" / "MERGE_MSG").write_text("Merge branch 'x'\n", encoding="utf-8")

    clear_merge_state(repo)
    clear_merge_state(repo)  # nothing left to remove: still fine

    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()


def test_clear_merge_state_raises_when_merge_head_cannot_be_removed(repo: Path):
    """A MERGE_HEAD that silently survives would make the next commit a merge commit."""
    (repo / ".pygit" / "MERGE_HEAD").mkdir()  # unlink() of a directory fails

    with pytest.raises(OSError):
        clear_merge_state(repo)
    (repo / ".pygit" / "MERGE_HEAD").rmdir()  # leave a valid repo for the fsck fixture


@pytest.mark.parametrize("rev", ["HEAD", "main"])
def test_resolve_commit_names_the_missing_object_behind_a_valid_name(repo_with_commit, removed_object, rev: str):
    """The name is valid; the repository is damaged: the message names the object."""
    repo, sha = repo_with_commit
    with removed_object(repo, sha), pytest.raises(RefError) as exc_info:
        resolve_commit(repo, rev)
    assert exc_info.value.report() == f"fatal: not a valid branch point: '{rev}' (object {sha} is missing)"


def test_resolve_commit_of_a_typed_sha_that_is_missing_names_only_the_sha(repo_with_commit):
    """A SHA the user typed is the object: there is nothing more to name."""
    repo, _ = repo_with_commit
    missing = "0123456789abcdef0123456789abcdef01234567"
    with pytest.raises(RefError) as exc_info:
        resolve_commit(repo, missing)
    assert exc_info.value.report() == f"fatal: not a valid branch point: '{missing}'"
