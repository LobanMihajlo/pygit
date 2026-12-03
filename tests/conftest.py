"""
Shared pytest fixtures for PyGit test suites.
Automatically discovered across tests/unit/, tests/compat/, and tests/fault/.
"""

import argparse
import os
from pathlib import Path
import resource
import shutil
import subprocess
import pytest

from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.init import InitCommand
from pygit.core.refs import get_head

# Memory cap for each test process under mutmut. A mutant that breaks a loop condition
# (an index that never moves, a list that keeps growing) can allocate gigabytes within
# seconds, before mutmut's CPU-time limit stops it; with one test process per CPU, a
# few of them fill the machine's RAM. Past the cap such a mutant gets a MemoryError,
# which fails its tests, so it counts as killed. A normal test run stays well below it.
MUTMUT_MEMORY_LIMIT = 2 * 1024**3


def pytest_configure(config: pytest.Config) -> None:
    """
    Apply MUTMUT_MEMORY_LIMIT when running under mutmut, which sets MUTANT_UNDER_TEST in
    every phase (an empty value in its clean run); a plain pytest run is not limited.
    mutmut starts each mutant's test process as a fork of its own, so all of them
    inherit the limit. RLIMIT_AS caps address space; Linux enforces it, macOS does not.
    """
    if "MUTANT_UNDER_TEST" not in os.environ:
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = MUTMUT_MEMORY_LIMIT if hard == resource.RLIM_INFINITY else min(MUTMUT_MEMORY_LIMIT, hard)
    if soft == resource.RLIM_INFINITY or soft > limit:
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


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


class GitListing:
    """Index and tree listings as native git reads them: sorted '<mode> <sha>\t<path>' lines."""

    @staticmethod
    def _git(repo: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "--git-dir", str(repo / ".pygit"), *args], capture_output=True, text=True, check=True
        ).stdout

    def staged(self, repo: Path) -> list[str]:
        """Stage 0 entries of the index (`git ls-files --stage`)."""
        lines = []
        for line in self._git(repo, "ls-files", "--stage").splitlines():
            info, path = line.split("\t", 1)
            mode, sha, stage = info.split()
            assert stage == "0", line
            lines.append(f"{mode} {sha}\t{path}")
        return lines

    def tree(self, repo: Path, rev: str) -> list[str]:
        """Files of a commit's tree (`git ls-tree -r`)."""
        lines = []
        for line in self._git(repo, "ls-tree", "-r", rev).splitlines():
            info, path = line.split("\t", 1)
            mode, _, sha = info.split()
            lines.append(f"{mode} {sha}\t{path}")
        return lines

    def status(self, repo: Path) -> str:
        """`git status --porcelain` with the repo dir as worktree ('' means clean).
        .pygit/ itself shows up as untracked unless it is listed in .pygit/info/exclude."""
        return self._git(repo, f"--work-tree={repo}", "status", "--porcelain")

    def worktree_file(self, repo: Path, path: str) -> str:
        """The line staging the current contents of a regular file would produce."""
        sha = self._git(repo, "hash-object", str(repo / path)).strip()
        return f"100644 {sha}\t{path}"


@pytest.fixture
def git_listing() -> GitListing:
    return GitListing()


@pytest.fixture
def two_branches(repo_with_commit: tuple[Path, str]) -> Path:
    """
    On 'main' with a clean tree; branch 'feat' changes file1.txt and adds feat.txt.
    An untracked new.txt is in the worktree (something for a concurrent 'add' to stage).
    """
    from pygit.core.checkout import checkout

    repo, _ = repo_with_commit
    checkout(repo, "feat", create_branch_flag=True)
    (repo / "file1.txt").write_text("feat version\n", encoding="utf-8")
    (repo / "feat.txt").write_text("only on feat\n", encoding="utf-8")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        argparse.Namespace(message="feat", author="Author <author@example.com>", date="1700000100 +0000")
    )
    checkout(repo, "main")
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    return repo


@pytest.fixture
def corrupt_object():
    """
    A context manager that replaces an object's file with a well-formed zlib stream
    whose content does not hash to the object's SHA (the empty blob), then puts the
    original back, so the repository passes the fsck at teardown.
    Yields the read error's exact message.
    """
    from contextlib import contextmanager
    import zlib
    from pygit.storage.objects import get_object_path

    @contextmanager
    def _corrupt(repo: Path, sha: str):
        path = get_object_path(repo, sha)
        saved = path.read_bytes()
        path.unlink()  # objects are written read-only
        path.write_bytes(zlib.compress(b"blob 0\x00"))
        try:
            yield f"Object SHA-1 mismatch for {sha}: computed e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
        finally:
            path.unlink()
            path.write_bytes(saved)

    return _corrupt


@pytest.fixture
def repo_state(git_listing: GitListing):
    """
    A snapshot function: every file under .pygit except objects/ (HEAD, refs, index,
    merge state) with its bytes, plus `git status --porcelain`. Two equal snapshots
    mean a command changed nothing a user could see.
    """
    def _state(repo: Path) -> tuple[dict[str, bytes], str]:
        git_dir = repo / ".pygit"
        files = {
            str(p.relative_to(git_dir)): p.read_bytes()
            for p in sorted(git_dir.rglob("*"))
            if p.is_file() and p.relative_to(git_dir).parts[0] != "objects"
        }
        return files, git_listing.status(repo)

    return _state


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
