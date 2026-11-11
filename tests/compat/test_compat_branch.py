"""
Cross-compatibility tests for branch management against native Git (M4 Step 4.1).
"""

import argparse
from pathlib import Path
import subprocess

import pytest

from pygit.core.branch import list_branches
from pygit.core.commands.add import AddCommand
from pygit.core.commands.branch import BranchCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.init import InitCommand
from pygit.core.refs import get_head, resolve_ref


def run_git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess:
    """Run native Git with .pygit as git-dir."""
    return subprocess.run(
        ["git", f"--git-dir={repo_dir / '.pygit'}", f"--work-tree={repo_dir}", *args],
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo_with_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    repo_dir = tmp_path / "compat_repo"
    repo_dir.mkdir()
    monkeypatch.chdir(repo_dir)

    InitCommand.run(argparse.Namespace(directory="."))
    (repo_dir / "file.txt").write_text("v1\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        argparse.Namespace(
            message="Commit 1",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )
    _, sha = get_head(repo_dir)
    assert sha is not None
    return repo_dir, sha


def test_native_git_recognizes_pygit_branch(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Create branch using pygit
    ret = BranchCommand.run(
        argparse.Namespace(
            name="pygit-feature",
            start_point=None,
            delete=False,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )
    assert ret == 0

    # 1. Native git rev-parse resolves pygit branch to exact SHA
    res_rev = run_git(repo, "rev-parse", "pygit-feature")
    assert res_rev.returncode == 0
    assert res_rev.stdout.strip() == sha

    # 2. Native git branch lists the branch
    res_branch = run_git(repo, "branch")
    assert res_branch.returncode == 0
    lines = [l.strip() for l in res_branch.stdout.strip().split("\n")]
    assert "pygit-feature" in lines


def test_pygit_recognizes_native_git_branch(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Create branch using native git
    res_create = run_git(repo, "branch", "git-feature")
    assert res_create.returncode == 0

    # PyGit resolves branch and lists it
    assert resolve_ref(repo, "git-feature") == sha
    branches = list_branches(repo)
    branch_names = [b[0] for b in branches]
    assert "git-feature" in branch_names


def test_pygit_deletes_native_git_branch(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Native git creates branch
    run_git(repo, "branch", "to-remove")
    assert (repo / ".pygit" / "refs" / "heads" / "to-remove").is_file()

    # PyGit deletes branch
    ret = BranchCommand.run(
        argparse.Namespace(
            name="to-remove",
            start_point=None,
            delete=True,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )
    assert ret == 0

    # Native git verifies deletion
    res_branch = run_git(repo, "branch")
    assert "to-remove" not in res_branch.stdout


def test_hierarchical_branch_native_git_parity(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Create hierarchical branch feature/sub/system in pygit
    BranchCommand.run(
        argparse.Namespace(
            name="feature/sub/system",
            start_point=None,
            delete=False,
            D=False,
            force=False,
            verbose=False,
            all=False,
        )
    )

    # Native git resolves it
    res_rev = run_git(repo, "rev-parse", "feature/sub/system")
    assert res_rev.returncode == 0
    assert res_rev.stdout.strip() == sha


def test_git_fsck_strict_passes_after_branch_operations(repo_with_commit: tuple[Path, str]):
    repo, _ = repo_with_commit

    # Perform multiple branch creations and deletions
    BranchCommand.run(argparse.Namespace(name="b1", start_point=None, delete=False, D=False, force=False, verbose=False, all=False))
    BranchCommand.run(argparse.Namespace(name="b2", start_point=None, delete=False, D=False, force=False, verbose=False, all=False))
    BranchCommand.run(argparse.Namespace(name="b2", start_point=None, delete=True, D=False, force=False, verbose=False, all=False))

    # Verify internal integrity with git fsck --strict
    res_fsck = run_git(repo, "fsck", "--strict")
    assert res_fsck.returncode == 0, f"git fsck failed:\n{res_fsck.stderr}"
