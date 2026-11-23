"""
Compatibility tests for PyGit checkout against native Git (DD Section 3.5.2 & 7 M4).
Cross-validates that PyGit checkout generates states 100% compliant with native Git.
"""

import argparse
import os
from pathlib import Path
import subprocess
import pytest

from pygit.core.checkout import CheckoutConflictError, checkout
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.refs import get_head


def _commit_pygit(repo: Path, message: str) -> str:
    """Stage and commit all modified files using PyGit."""
    files = []
    for root, _, filenames in os.walk(repo):
        if ".pygit" in root or ".git" in root:
            continue
        for f in filenames:
            rel = Path(root, f).relative_to(repo).as_posix()
            files.append(rel)
    if files:
        AddCommand.run(argparse.Namespace(paths=files))
    CommitCommand.run(argparse.Namespace(message=message, author=None, date=None))
    _, sha = get_head(repo)
    assert sha is not None
    return sha


def test_compat_pygit_checkout_git_fsck(compat_repo: Path):
    """git fsck --strict returns 0 after pygit checkout operations."""
    (compat_repo / "app.py").write_text("print('v1')", encoding="utf-8")
    _commit_pygit(compat_repo, "commit 1 on main")

    # Checkout new branch via PyGit
    checkout(compat_repo, "develop", create_branch_flag=True)
    (compat_repo / "feature.py").write_text("print('feat')", encoding="utf-8")
    _commit_pygit(compat_repo, "commit 2 on develop")

    # Switch back to main via PyGit
    checkout(compat_repo, "main")

    # Run git fsck --strict
    res = subprocess.run(["git", "fsck", "--strict"], cwd=compat_repo, capture_output=True, text=True)
    assert res.returncode == 0, f"git fsck failed: {res.stderr}"

    # Native git status must report clean working tree
    status_res = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status_res.stdout.strip() == ""


def test_compat_git_interoperability_bidirectional(compat_repo: Path):
    """Native git and PyGit can alternate checkouts seamlessly."""
    # Commit with PyGit on main
    (compat_repo / "readme.md").write_text("# PyGit", encoding="utf-8")
    _commit_pygit(compat_repo, "init readme")

    # Create branch using native git
    subprocess.run(["git", "checkout", "-b", "git-branch"], cwd=compat_repo, check=True)
    (compat_repo / "git_file.txt").write_text("created by git", encoding="utf-8")
    subprocess.run(["git", "add", "git_file.txt"], cwd=compat_repo, check=True)
    subprocess.run(["git", "commit", "-m", "commit by git"], cwd=compat_repo, check=True)

    # Switch to main using PyGit
    checkout(compat_repo, "main")
    assert not (compat_repo / "git_file.txt").exists()
    assert (compat_repo / "readme.md").is_file()

    # Switch back to git-branch using PyGit
    checkout(compat_repo, "git-branch")
    assert (compat_repo / "git_file.txt").read_text(encoding="utf-8") == "created by git"

    # Native git status should be clean
    status = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status.stdout.strip() == ""


def test_compat_checkout_conflict_parity_untracked(compat_repo: Path):
    """PyGit and Git have parity in rejecting checkouts over untracked files."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    _commit_pygit(compat_repo, "c1 on main")

    checkout(compat_repo, "feat", create_branch_flag=True)
    (compat_repo / "conflict.txt").write_text("from feat", encoding="utf-8")
    _commit_pygit(compat_repo, "c2 on feat")

    checkout(compat_repo, "main")

    # Add untracked conflict.txt
    (compat_repo / "conflict.txt").write_text("untracked in worktree", encoding="utf-8")

    # 1. PyGit checkout aborts
    with pytest.raises(CheckoutConflictError) as exc_info:
        checkout(compat_repo, "feat", force=False)
    assert "The following untracked working tree files would be overwritten" in str(exc_info.value)

    # 2. Native git checkout also aborts with exit code 1
    git_res = subprocess.run(["git", "checkout", "feat"], cwd=compat_repo, capture_output=True, text=True)
    assert git_res.returncode != 0
    assert "error: The following untracked working tree files would be overwritten by checkout:" in git_res.stderr


def test_compat_checkout_force_parity(compat_repo: Path):
    """PyGit checkout --force leaves the repository in a clean state matching Git."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    _commit_pygit(compat_repo, "c1 on main")

    checkout(compat_repo, "feat", create_branch_flag=True)
    (compat_repo / "f.txt").write_text("v2", encoding="utf-8")
    _commit_pygit(compat_repo, "c2 on feat")

    checkout(compat_repo, "main")

    # Dirty local change
    (compat_repo / "f.txt").write_text("dirty local change", encoding="utf-8")

    # Force checkout with PyGit
    res = checkout(compat_repo, "feat", force=True)
    assert res.branch_name == "feat"
    assert (compat_repo / "f.txt").read_text(encoding="utf-8") == "v2"

    # Native git confirms clean status
    status = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status.stdout.strip() == ""

    # Native git fsck confirms strict validity
    fsck = subprocess.run(["git", "fsck", "--strict"], cwd=compat_repo, capture_output=True, text=True)
    assert fsck.returncode == 0


def test_compat_detached_head_parity(compat_repo: Path):
    """PyGit detached HEAD is fully recognized by native git."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    c1 = _commit_pygit(compat_repo, "c1")

    (compat_repo / "f.txt").write_text("v2", encoding="utf-8")
    _commit_pygit(compat_repo, "c2")

    # Detached checkout via PyGit
    checkout(compat_repo, c1)

    # Native git status must report detached HEAD
    res = subprocess.run(["git", "status"], cwd=compat_repo, capture_output=True, text=True)
    assert (
        "HEAD detached at" in res.stdout
        or "HEAD detached from" in res.stdout
        or "Not currently on any branch" in res.stdout
    )

    fsck = subprocess.run(["git", "fsck", "--strict"], cwd=compat_repo, capture_output=True, text=True)
    assert fsck.returncode == 0


@pytest.mark.parametrize("umask", [0o022, 0o077, 0o002], ids=lambda m: f"umask{m:03o}")
def test_checkout_file_permissions_match_native_git_under_umask(repo: Path, tmp_path: Path, umask: int):
    """
    pygit and git both create worktree files as 0o666/0o777 filtered by the umask.
    Oracle: `git clone` (which checks the branch out) of the same repository,
    run under the same umask.
    """
    from pygit.cli import main

    date = ["--author", "A <a@example.com>", "--date", "1700000000 +0000"]
    (repo / "a.txt").write_bytes(b"data\n")
    (repo / "run.sh").write_bytes(b"#!/bin/sh\n")
    os.chmod(repo / "run.sh", 0o755)
    assert main(["add", "a.txt", "run.sh"]) == 0
    assert main(["commit", "-m", "files", *date]) == 0
    assert main(["checkout", "-b", "empty"]) == 0
    (repo / "a.txt").unlink()
    (repo / "run.sh").unlink()
    assert main(["add", "a.txt", "run.sh"]) == 0  # stages both deletions
    assert main(["commit", "-m", "empty", *date]) == 0

    old_umask = os.umask(umask)
    try:
        assert main(["checkout", "main"]) == 0  # pygit creates both files
    finally:
        os.umask(old_umask)

    native = tmp_path / "native"
    subprocess.run(
        ["git", "clone", "-q", "--branch", "main", str(repo / ".pygit"), str(native)],
        check=True, umask=umask,
    )

    for name in ("a.txt", "run.sh"):
        pygit_perms = oct(os.lstat(repo / name).st_mode & 0o777)
        git_perms = oct(os.lstat(native / name).st_mode & 0o777)
        assert pygit_perms == git_perms, name
