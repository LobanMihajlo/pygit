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


@pytest.fixture(autouse=True)
def isolate_git_environment(monkeypatch: pytest.MonkeyPatch):
    """
    Ensure hermetic Git test execution by isolating tests from personal (~/.gitconfig)
    and system (/etc/gitconfig) Git configurations.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def make_commit():
    """
    Factory fixture to create and write a minimal valid commit with an empty tree to storage.
    Ensures that native Git 'fsck --strict' recognizes the repository as valid.
    """
    def _factory(repo: Path, message: str = "test commit", parents: list[str] | None = None) -> str:
        from pygit.core.commit import Commit, serialize_commit
        from pygit.storage.objects import write_object

        tree_sha = write_object(repo, "tree", b"")
        commit = Commit(
            tree_sha=tree_sha,
            author_name="Tester",
            author_email="tester@example.com",
            author_time=1700000000,
            author_tz="+0000",
            committer_name="Tester",
            committer_email="tester@example.com",
            committer_time=1700000000,
            committer_tz="+0000",
            message=message,
            parent_shas=parents or [],
        )
        return write_object(repo, "commit", serialize_commit(commit))

    return _factory


@pytest.fixture(autouse=True)
def verify_git_fsck_integrity(tmp_path: Path):
    """
    Global integrity invariant: assert that native Git's 'fsck --strict' passes
    cleanly on any repository created or modified by a test upon completion.
    """
    yield

    candidates = [
        Path.cwd() / ".pygit",
        tmp_path / ".pygit",
        tmp_path / "repo" / ".pygit",
        tmp_path / "native_repo" / ".pygit",
    ]
    checked = set()

    for p in candidates:
        try:
            abs_p = str(p.resolve())
        except Exception:
            continue
        if abs_p in checked:
            continue
        checked.add(abs_p)

        # Only audit initialized repositories containing HEAD and objects directory
        if p.is_dir() and (p / "HEAD").is_file() and (p / "objects").is_dir():
            res = subprocess.run(
                ["git", f"--git-dir={p}", "fsck", "--strict"],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                pytest.fail(
                    f"Global invariant violation: 'git fsck --strict' failed on {p}:\n"
                    f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
                )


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
