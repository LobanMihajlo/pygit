"""
Shared pytest fixtures for PyGit test suites.
Automatically discovered across tests/unit/, tests/compat/, and tests/fault/.
"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import pytest

from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.init import InitCommand
from pygit.core.refs import get_head


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """
    Standard isolated PyGit repository.
    Creates tmp_path/repo, switches working directory, and initializes .pygit.
    """
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(repo_dir)
    InitCommand.run(argparse.Namespace(directory="."))
    return repo_dir


@pytest.fixture
def repo_with_commit(repo: Path) -> tuple[Path, str]:
    """
    Pre-populated repository containing an initial tracked file and commit.
    Returns (repo_path, initial_commit_sha).
    """
    (repo / "file1.txt").write_text("initial version\n", encoding="utf-8")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        argparse.Namespace(
            message="Initial commit",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )
    _, sha = get_head(repo)
    assert sha is not None
    return repo, sha


@pytest.fixture
def compat_repo(repo: Path) -> Path:
    """
    Repository configured for bidirectional native Git compatibility.
    Sets up native git user config, creates .git symlink to .pygit,
    and ignores .pygit from native git status via .pygit/info/exclude.
    """
    git_dir = repo / ".git"
    if git_dir.is_symlink() or git_dir.is_file():
        git_dir.unlink()
    elif git_dir.is_dir():
        shutil.rmtree(git_dir)

    os.symlink(".pygit", str(git_dir))

    subprocess.run(["git", "config", "user.name", "PyGit Tester"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@pygit.local"], cwd=repo, check=True)

    info_dir = repo / ".pygit" / "info"
    info_dir.mkdir(exist_ok=True)
    (info_dir / "exclude").write_text(".pygit\n.pygit/\n", encoding="utf-8")

    return repo
