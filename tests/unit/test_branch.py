"""
Unit tests for branch reference management and BranchCommand (M4 Step 4.1).
"""

import argparse
from pathlib import Path

import pytest

from pygit.core.branch import (
    create_branch,
    delete_branch,
    list_branches,
    validate_branch_name,
)
from pygit.core.commands.add import AddCommand
from pygit.core.commands.branch import BranchCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.init import InitCommand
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


def test_validate_branch_name_invalid():
    invalid_names = [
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
    ]
    for name in invalid_names:
        with pytest.raises(RefError):
            validate_branch_name(name)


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
        argparse.Namespace(
            message="Second commit",
            author="Author <author@example.com>",
            date="1700000001 +0000",
        )
    )
    _, second_sha = get_head(repo)

    # Branch initially at parent
    create_branch(repo, "my-branch", start_point=parent_sha)
    assert resolve_ref(repo, "my-branch") == parent_sha

    # Force update to second commit
    create_branch(repo, "my-branch", start_point=second_sha, force=True)
    assert resolve_ref(repo, "my-branch") == second_sha


def test_create_branch_custom_start_point(repo_with_commit: tuple[Path, str]):
    repo, parent_sha = repo_with_commit

    # Create second commit
    (repo / "file2.txt").write_text("v2\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        argparse.Namespace(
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
    assert "cannot delete branch 'main' checked out" in str(exc_info.value)


def test_delete_nonexistent_branch_fails(repo_with_commit: tuple[Path, str]):
    repo, _ = repo_with_commit
    with pytest.raises(RefError) as exc_info:
        delete_branch(repo, "ghost-branch")
    assert "branch 'ghost-branch' not found" in str(exc_info.value)


def test_cli_branch_list_and_verbose(repo_with_commit: tuple[Path, str], capsys: pytest.CaptureFixture):
    repo, sha = repo_with_commit
    create_branch(repo, "dev")

    # Standard listing
    res = BranchCommand.run(
        argparse.Namespace(
            name=None,
            start_point=None,
            delete=False,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )
    assert res == 0
    captured = capsys.readouterr()
    lines = [line.strip() for line in captured.out.strip().split("\n")]
    assert "dev" in lines
    assert "* main" in captured.out

    # Verbose listing (-v)
    res_v = BranchCommand.run(
        argparse.Namespace(
            name=None,
            start_point=None,
            delete=False,
            D=False,
            force=False,
            verbose=True,
            all=False,
        )
    )
    assert res_v == 0
    captured_v = capsys.readouterr()
    assert sha[:7] in captured_v.out
    assert "Initial commit" in captured_v.out


def test_cli_branch_create_and_delete(repo_with_commit: tuple[Path, str], capsys: pytest.CaptureFixture):
    repo, sha = repo_with_commit

    # Create via CLI
    ret_create = BranchCommand.run(
        argparse.Namespace(
            name="release-1.0",
            start_point=None,
            delete=False,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )
    assert ret_create == 0
    assert resolve_ref(repo, "release-1.0") == sha

    # Delete via CLI
    ret_del = BranchCommand.run(
        argparse.Namespace(
            name="release-1.0",
            start_point=None,
            delete=True,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )
    assert ret_del == 0
    captured = capsys.readouterr()
    assert f"Deleted branch release-1.0 (was {sha[:7]})." in captured.out
    assert resolve_ref(repo, "release-1.0") is None


def test_create_branch_rejects_missing_object(repo_with_commit: tuple[Path, str]):
    """
    A 40-hex start point that is not an object in the repository must be rejected.
    """
    repo, _ = repo_with_commit
    with pytest.raises(RefError):
        create_branch(repo, "ghost", start_point="0123456789abcdef0123456789abcdef01234567")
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


@pytest.mark.parametrize("invalid_name", [
    "../../HEAD",
    "foo..bar",
    "/leading-slash",
    "trailing-slash/",
    "has space",
    "has~tilde",
    "has^caret",
    "has:colon",
    "branch.lock",
    "HEAD",
    "",
])
def test_delete_branch_rejects_invalid_names(repo_with_commit: tuple[Path, str], invalid_name: str):
    """
    delete_branch must validate branch names and reject traversal attacks or malformed names.
    """
    repo, _ = repo_with_commit
    with pytest.raises(RefError):
        delete_branch(repo, invalid_name)


def test_delete_branch_cli_rejects_traversal(repo_with_commit: tuple[Path, str]):
    """
    CLI branch deletion with directory traversal path must fail and leave HEAD intact.
    """
    repo, _ = repo_with_commit
    ret = BranchCommand.run(
        argparse.Namespace(
            name="../../HEAD",
            start_point=None,
            delete=True,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )
    assert ret == 1
    assert (repo / ".pygit" / "HEAD").is_file()
