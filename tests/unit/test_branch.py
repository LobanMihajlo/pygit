"""
Unit tests for branch reference management and BranchCommand (DD Section 7, M4).
"""

import argparse
from pathlib import Path

import pytest

from pygit.cli import main
from pygit.storage.objects import get_object_path
import pygit.core.branch as branch_module
from pygit.core.branch import (
    BranchCreationError,
    create_branch,
    delete_branch,
    list_branches,
    validate_branch_name,
)
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.refs import (
    RefError,
    get_head,
    resolve_ref,
)


def test_validate_branch_name_valid():
    valid_names = [
        "main",
        "master",
        "dev",
        "feature/login",
        "bugfix/issue-123",
        "v1.0.0",
        "release/2026/q1",
        "user_work",
    ]
    for name in valid_names:
        validate_branch_name(name)


@pytest.mark.parametrize("name", [
    "",
    "HEAD",
    "/leading-slash",
    "trailing-slash/",
    ".leading-dot",
    "trailing-dot.",
    "two..dots",
    "two//slashes",
    "has space",
    "has\ttab",
    "has\nnewline",
    "has~tilde",
    "has^caret",
    "has:colon",
    "has?question",
    "has*asterisk",
    "has[bracket",
    "has\\backslash",
    "has@{brace",
    "feature/.hidden",
    "feature.lock",
])
def test_validate_branch_name_invalid(name: str):
    """Each invalid name is refused by the one name rule, with the name in the message."""
    with pytest.raises(BranchCreationError) as exc_info:
        validate_branch_name(name)
    assert str(exc_info.value) == f"'{name}' is not a valid branch name"


def test_list_branches_unborn_repo(repo: Path):
    # Unborn repo: HEAD points to ref: refs/heads/main, but file does not exist
    branches = list_branches(repo)
    assert branches == []


def test_list_branches_after_commit(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit
    branches = list_branches(repo)
    assert branches == [("main", True)]


def test_create_branch_success(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit
    created_sha = create_branch(repo, "feature")
    assert created_sha == sha

    ref_file = repo / ".pygit" / "refs" / "heads" / "feature"
    assert ref_file.is_file()
    assert ref_file.read_text().strip() == sha

    # Listing should show both, with main being current
    branches = list_branches(repo)
    assert branches == [("feature", False), ("main", True)]


def test_create_branch_hierarchical(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit
    create_branch(repo, "feature/ui/navbar")
    ref_file = repo / ".pygit" / "refs" / "heads" / "feature" / "ui" / "navbar"
    assert ref_file.is_file()
    assert ref_file.read_text().strip() == sha

    branches = list_branches(repo)
    assert ("feature/ui/navbar", False) in branches


def test_create_branch_already_exists_fails_without_force(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit
    create_branch(repo, "test-branch")

    with pytest.raises(RefError) as exc_info:
        create_branch(repo, "test-branch")
    assert "already exists" in str(exc_info.value)


def test_create_branch_overwrite_with_force(repo_with_commit: tuple[Path, str]):
    repo, parent_sha = repo_with_commit

    # Create second commit
    (repo / "file2.txt").write_text("v2\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Second commit",
            author="Author <author@example.com>",
            date="1700000001 +0000",
        )
    )
    second_sha = get_head(repo).commit

    # Branch initially at parent
    create_branch(repo, "my-branch", start_point=parent_sha)
    assert resolve_ref(repo, "my-branch") == parent_sha

    # Force update to second commit
    create_branch(repo, "my-branch", start_point=second_sha, force=True)
    assert resolve_ref(repo, "my-branch") == second_sha


def test_create_branch_force_refuses_the_current_branch(repo_with_commit: tuple[Path, str]):
    """Moving the branch HEAD is on would leave the index and worktree at its old commit."""
    repo, first_sha = repo_with_commit
    (repo / "file2.txt").write_text("v2\n")
    assert main(["add", "file2.txt"]) == 0
    assert main(["commit", "-m", "second", "--author", "A <a@example.com>", "--date", "1700000001 +0000"]) == 0
    second_sha = get_head(repo).commit

    with pytest.raises(BranchCreationError) as exc_info:
        create_branch(repo, "main", start_point=first_sha, force=True)

    assert exc_info.value.report() == f"fatal: cannot force update the branch 'main' used by worktree at '{repo}'"
    assert get_head(repo) == ("main", second_sha)


def test_create_branch_custom_start_point(repo_with_commit: tuple[Path, str]):
    repo, parent_sha = repo_with_commit

    # Create second commit
    (repo / "file2.txt").write_text("v2\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Second commit",
            author="Author <author@example.com>",
            date="1700000001 +0000",
        )
    )

    # Branch from parent SHA
    create_branch(repo, "old-root", start_point=parent_sha)
    assert resolve_ref(repo, "old-root") == parent_sha

    # Branch from existing branch name
    create_branch(repo, "copy-of-old", start_point="old-root")
    assert resolve_ref(repo, "copy-of-old") == parent_sha


def test_create_branch_in_unborn_repo_fails(repo: Path):
    with pytest.raises(RefError) as exc_info:
        create_branch(repo, "new-branch")
    assert "not a valid object name" in str(exc_info.value)


def test_delete_branch_success(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit
    create_branch(repo, "to-delete")
    assert (repo / ".pygit" / "refs" / "heads" / "to-delete").is_file()

    old_sha = delete_branch(repo, "to-delete")
    assert old_sha == sha
    assert not (repo / ".pygit" / "refs" / "heads" / "to-delete").exists()


def test_delete_branch_cleans_empty_parent_directories(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit
    create_branch(repo, "feature/sub/my-feature")
    dir_path = repo / ".pygit" / "refs" / "heads" / "feature" / "sub"
    assert dir_path.is_dir()

    delete_branch(repo, "feature/sub/my-feature")
    assert not (repo / ".pygit" / "refs" / "heads" / "feature").exists()


def test_delete_current_active_branch_fails(repo_with_commit: tuple[Path, str]):
    repo, _ = repo_with_commit
    with pytest.raises(RefError) as exc_info:
        delete_branch(repo, "main")
    assert exc_info.value.report() == f"error: cannot delete branch 'main' used by worktree at '{repo}'"


def test_delete_of_a_locked_branch_fails_and_keeps_it(repo_with_commit: tuple[Path, str], capsys):
    """
    The merged check and the removal run under the branch's lock. A lock held by another
    process (say a commit moving that branch) makes the delete fail: deleting anyway could
    remove a tip that commit has just written. The other process's lock file is not ours
    to remove.
    """
    repo, sha = repo_with_commit
    main(["branch", "side"])
    lock = repo / ".pygit" / "refs" / "heads" / "side.lock"
    lock.write_text("")
    capsys.readouterr()

    assert main(["branch", "-D", "side"]) == 1

    err = capsys.readouterr().err
    assert err.startswith("error: cannot lock ref 'refs/heads/side': ")
    assert (repo / ".pygit" / "refs" / "heads" / "side").read_text() == f"{sha}\n"
    assert lock.exists()
    lock.unlink()


def test_delete_nonexistent_branch_fails(repo_with_commit: tuple[Path, str]):
    repo, _ = repo_with_commit
    with pytest.raises(RefError) as exc_info:
        delete_branch(repo, "ghost-branch")
    assert "branch 'ghost-branch' not found" in str(exc_info.value)


def test_cli_branch_list_and_verbose(repo_with_commit: tuple[Path, str], capsys: pytest.CaptureFixture):
    repo, sha = repo_with_commit
    create_branch(repo, "dev")

    # Standard listing
    res = main(["branch"])
    assert res == 0
    captured = capsys.readouterr()
    lines = [line.strip() for line in captured.out.strip().split("\n")]
    assert "dev" in lines
    assert "* main" in captured.out

    # Verbose listing (-v)
    res_v = main(["branch", "-v"])
    assert res_v == 0
    captured_v = capsys.readouterr()
    assert sha[:7] in captured_v.out
    assert "Initial commit" in captured_v.out


def test_cli_branch_create_and_delete(repo_with_commit: tuple[Path, str], capsys: pytest.CaptureFixture):
    repo, sha = repo_with_commit

    # Create via CLI
    ret_create = main(["branch", "release-1.0"])
    assert ret_create == 0
    assert resolve_ref(repo, "release-1.0") == sha

    # Delete via CLI
    ret_del = main(["branch", "-d", "release-1.0"])
    assert ret_del == 0
    captured = capsys.readouterr()
    assert f"Deleted branch release-1.0 (was {sha[:7]})." in captured.out
    assert resolve_ref(repo, "release-1.0") is None


def test_create_branch_rejects_missing_object(repo_with_commit: tuple[Path, str]):
    """
    A 40-hex start point that is not an object in the repository must be rejected.
    """
    repo, _ = repo_with_commit
    with pytest.raises(RefError) as exc_info:
        create_branch(repo, "ghost", start_point="0123456789abcdef0123456789abcdef01234567")
    assert str(exc_info.value) == "not a valid branch point: '0123456789abcdef0123456789abcdef01234567'"
    assert not (repo / ".pygit" / "refs" / "heads" / "ghost").exists()


def test_create_branch_rejects_non_commit_object(repo_with_commit: tuple[Path, str]):
    """
    A start point pointing to a blob or tree object must be rejected as an invalid branch point.
    """
    from pygit.storage.objects import write_object
    repo, _ = repo_with_commit
    blob_sha = write_object(repo, "blob", b"raw file data")
    with pytest.raises(RefError, match="not a valid branch point"):
        create_branch(repo, "blob-branch", start_point=blob_sha)
    assert not (repo / ".pygit" / "refs" / "heads" / "blob-branch").exists()


INVALID_NAMES = ["../../HEAD", "../../index", "foo..bar", "/leading-slash", "trailing-slash/", "has space",
                 "has~tilde", "has^caret", "has:colon", "branch.lock", "HEAD", ""]


def _detached(repo: Path) -> None:
    (repo / ".pygit" / "HEAD").write_text(get_head(repo).commit + "\n")


@pytest.mark.parametrize("head", ["on_a_branch", "detached"])
@pytest.mark.parametrize("invalid_name", INVALID_NAMES)
def test_delete_branch_refuses_an_invalid_name_as_not_found(
    repo_with_commit: tuple[Path, str], repo_state, capsys: pytest.CaptureFixture, invalid_name: str, head: str
):
    """
    An invalid name names no branch (as in git): `branch -D` refuses it as not found
    (exit 1) and changes nothing, on a branch and on a detached HEAD. Read as a path
    under refs/heads, ../../HEAD or ../../index would be HEAD or the index themselves.
    """
    repo, _ = repo_with_commit
    if head == "detached":
        _detached(repo)
    before = repo_state(repo)
    capsys.readouterr()

    assert main(["branch", "-D", invalid_name]) == 1

    assert capsys.readouterr().err == f"error: branch '{invalid_name}' not found\n"
    assert repo_state(repo) == before


def test_branch_verbose_lists_a_branch_whose_commit_cannot_be_read(
        repo_with_commit: tuple[Path, str], capsys: pytest.CaptureFixture):
    """The tip commit is missing: the branch is still listed, without a subject."""
    repo, sha = repo_with_commit
    assert main(["branch", "-v"]) == 0
    listed = capsys.readouterr().out
    obj = get_object_path(repo, sha)
    saved = obj.read_bytes()
    obj.unlink()
    try:
        assert main(["branch", "-v"]) == 0
        assert capsys.readouterr().out == listed.replace(" Initial commit", "")
    finally:
        obj.write_bytes(saved)  # git fsck (run on every test repo) needs it back


def test_branch_verbose_does_not_hide_other_errors(
        repo_with_commit: tuple[Path, str], capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch):
    """Only an unreadable commit is expected there; a bug must not turn into an empty subject."""
    def broken(data):
        raise RuntimeError("bug in parse_commit")
    monkeypatch.setattr("pygit.core.commands.branch.parse_commit", broken)

    assert main(["branch", "-v"]) == 1
    assert capsys.readouterr().err == "pygit error: bug in parse_commit\n"


def test_create_branch_rechecks_the_name_under_the_lock(
    repo_with_commit: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
):
    """
    Another process creates the branch after every early check, just before our lock is
    taken: the check under the lock must refuse and keep the other process's branch.
    """
    repo, sha = repo_with_commit
    ref = repo / ".pygit" / "refs" / "heads" / "feat"
    other = "f" * 40
    real_lockfile = branch_module.LockFile

    def lock_after_another_process_creates_feat(path):
        ref.write_text(f"{other}\n")
        return real_lockfile(path)

    monkeypatch.setattr(branch_module, "LockFile", lock_after_another_process_creates_feat)
    with pytest.raises(BranchCreationError, match="^a branch named 'feat' already exists$"):
        create_branch(repo, "feat", start_point=sha)
    assert ref.read_text() == f"{other}\n"
    ref.unlink()  # git fsck (run at teardown) would reject a ref to a missing commit


@pytest.mark.parametrize("by_sha", [False, True], ids=["branch", "sha"])
def test_create_branch_from_a_corrupt_commit_reports_the_damage(
    two_branches: Path, corrupt_object, repo_state, capsys: pytest.CaptureFixture, by_sha: bool
):
    """A corrupt start point is a damaged repository, not an invalid branch point: like
    git, branch says what is wrong with the object, exits 128 and creates nothing."""
    repo = two_branches
    feat = resolve_ref(repo, "feat")
    before = repo_state(repo)
    capsys.readouterr()
    with corrupt_object(repo, feat) as message:
        assert main(["branch", "x", feat if by_sha else "feat"]) == 128
    assert capsys.readouterr().err == f"fatal: {message}\n"
    assert repo_state(repo) == before


def _history_with_a_branch_at_the_first_commit(repo: Path) -> tuple[str, str]:
    """c1 <- c2 on main; branch b at c1 and branch at_head at c2. Returns (c1, c2)."""
    author = ["--author", "A <a@example.com>"]
    (repo / "f.txt").write_text("1\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c1", *author, "--date", "1700000000 +0000"]) == 0
    c1 = get_head(repo).commit
    assert main(["branch", "b"]) == 0
    (repo / "f.txt").write_text("2\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c2", *author, "--date", "1700000100 +0000"]) == 0
    assert main(["branch", "at_head"]) == 0
    return c1, get_head(repo).commit


@pytest.mark.parametrize("name", ["b", "at_head"], ids=["tip_is_the_missing_commit", "tip_is_HEAD_s_commit"])
def test_delete_branch_refuses_when_it_cannot_read_the_history(
    repo: Path, removed_object, repo_state, capsys: pytest.CaptureFixture, name: str
):
    """
    branch -d deletes only a branch it has shown to be merged into HEAD; with a commit
    of HEAD's history unreadable it cannot show that, so it stops (fatal, 128) and the
    branch stays, even when the tip is HEAD's own commit. git reports the read error
    and then deletes the branch at HEAD's commit (and refuses the other with exit 1);
    pygit does not decide on a history it could not read.
    """
    c1, c2 = _history_with_a_branch_at_the_first_commit(repo)
    capsys.readouterr()
    with removed_object(repo, c1):
        before = repo_state(repo)
        code = main(["branch", "-d", name])
        after = repo_state(repo)

    assert code == 128
    assert capsys.readouterr().err == f"fatal: cannot read {c1}, a parent of commit {c2}\n"
    assert after == before


def test_delete_branch_with_force_needs_no_history(repo: Path, removed_object, capsys: pytest.CaptureFixture):
    """-D deletes without the merged check, so it does not read the history at all: a
    branch whose commit is missing is deleted (as git does)."""
    c1, _ = _history_with_a_branch_at_the_first_commit(repo)
    capsys.readouterr()
    with removed_object(repo, c1):
        code = main(["branch", "-D", "b"])

    assert code == 0
    assert capsys.readouterr().out == f"Deleted branch b (was {c1[:7]}).\n"
    assert not (repo / ".pygit" / "refs" / "heads" / "b").exists()
