"""
Shared pytest fixtures for PyGit test suites.
Automatically discovered across tests/unit/, tests/compat/, and tests/fault/.
"""

import argparse
import atexit
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
from typing import Callable

from hypothesis import settings
import pytest

from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.commands.init import InitCommand
from pygit.core.index import Index
from pygit.core.refs import get_head


# A failing Hypothesis test prints, besides its example, the @reproduce_failure line that
# replays that exact input: .hypothesis/ is not in the repository, so the line (or an
# @example made from the example) is how a failure found once is kept. Loaded here,
# before any test module, so every @settings of a test inherits it.
settings.register_profile("pygit", print_blob=True)
settings.load_profile("pygit")


def _isolate_from_the_machine() -> None:
    """
    Make git, the oracle, and pygit read no settings of the developer's machine.

    This runs when pytest loads this file, before any test module is imported, because
    test modules copy os.environ into their own git environments at import time (an
    autouse fixture would come too late for those copies). Three sources are removed:
    - every GIT_* variable: GIT_AUTHOR_DATE, GIT_DIR, GIT_CONFIG_COUNT/KEY/VALUE and the
      like change what git writes or reads, and GIT_CONFIG_GLOBAL does not block them;
    - the user and system config files of git (core.autocrlf, commit.gpgsign,
      diff.algorithm, ...): GIT_CONFIG_GLOBAL=/dev/null and GIT_CONFIG_NOSYSTEM=1;
    - the home directory: pygit reads its global identity from ~/.pygitconfig, so HOME
      points at an empty directory.
    """
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        del os.environ[name]
    os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    home = tempfile.mkdtemp(prefix="pygit-test-home-")
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    os.environ["HOME"] = home


_isolate_from_the_machine()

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


def check_repository(git_dir: Path) -> None:
    """
    Fail unless the repository in git_dir is valid as git and pygit read it:
    - `git fsck --strict`: every object well formed and present, every ref valid;
    - the index (if any) is one pygit accepts: checksum, order by (path, stage), no
      duplicate, no stage 0 next to conflict stages, safe paths (Index.from_bytes
      checks all of these);
    - no file/directory clash in the index: a path 'd' and a path 'd/x' at once.
    """
    res = subprocess.run(["git", f"--git-dir={git_dir}", "fsck", "--strict"], capture_output=True, text=True)
    if res.returncode != 0:
        pytest.fail(f"'git fsck --strict' failed on {git_dir}:\n{res.stdout}{res.stderr}")

    index_path = git_dir / "index"
    if not index_path.is_file():
        return
    paths = {e.path for e in Index.from_bytes(index_path.read_bytes()).all_entries()}
    for path in paths:
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if parent in paths:
                pytest.fail(f"index of {git_dir} holds both the file {parent!r} and the path {path!r}")


def _repositories_under(root: Path) -> list[Path]:
    """Every .pygit directory below root that holds a repository (HEAD and objects/)."""
    found = []
    for dirpath, dirnames, _ in os.walk(root):  # does not follow symlinks, so each repo is seen once
        if ".pygit" in dirnames:
            git_dir = Path(dirpath) / ".pygit"
            if (git_dir / "HEAD").is_file() and (git_dir / "objects").is_dir():
                found.append(git_dir)
        dirnames[:] = [d for d in dirnames if d not in (".pygit", ".git")]  # never search inside a repo
    return found


@pytest.fixture(scope="session")
def repository_check() -> Callable[[Path], None]:
    """check_repository, for tests that build repositories outside tmp_path (in a
    tempfile.TemporaryDirectory, which a Hypothesis example needs), where the autouse
    check below cannot find them."""
    return check_repository


@pytest.fixture(autouse=True)
def verify_repositories_at_teardown(request: pytest.FixtureRequest, tmp_path: Path):
    """
    Global invariant: every repository a test leaves behind is valid (check_repository).
    It looks at every .pygit directory under the test's tmp_path and in the current
    directory. A test that leaves a repository broken on purpose (a forged ref or index)
    is marked `leaves_a_broken_repository` and is not checked.
    """
    yield
    if request.node.get_closest_marker("leaves_a_broken_repository"):
        return
    git_dirs = _repositories_under(tmp_path)
    cwd_repo = Path.cwd() / ".pygit"
    if (cwd_repo / "HEAD").is_file() and cwd_repo.resolve() not in {d.resolve() for d in git_dirs}:
        git_dirs.append(cwd_repo)
    for git_dir in git_dirs:
        check_repository(git_dir)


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
        CommitOptions(
            message="Initial commit",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )
    sha = get_head(repo).commit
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
        CommitOptions(message="feat", author="Author <author@example.com>", date="1700000100 +0000")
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
def removed_object():
    """A context manager that deletes an object's file, then puts it back, so the
    repository passes the fsck at teardown."""
    from contextlib import contextmanager
    from pygit.storage.objects import get_object_path

    @contextmanager
    def _remove(repo: Path, sha: str):
        path = get_object_path(repo, sha)
        saved = path.read_bytes()
        path.unlink()
        try:
            yield
        finally:
            path.write_bytes(saved)

    return _remove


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
