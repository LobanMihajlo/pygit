"""
Helpers shared by the test modules: one way to make a commit, to read HEAD's commit and
to run git. Plain functions (not fixtures), so property tests can call them per example.

Every commit made here has a fixed author and date: the SHAs of a test are the same in
every run (a commit made by the clock could differ between two runs of one test).
"""

import contextlib
import os
import subprocess
from pathlib import Path
from typing import Mapping, Sequence

from pygit.cli import main
from pygit.core.commit import Commit, serialize_commit
from pygit.core.refs import get_head
from pygit.storage.objects import write_object

AUTHOR = "Tester <tester@example.com>"
DATE = "1700000000 +0000"


def head_commit(repo: Path) -> str:
    """The commit HEAD points to; fails the test if HEAD has none (an unborn branch)."""
    sha = get_head(repo).commit
    assert sha is not None, "HEAD has no commit"
    return sha


def pygit(repo: Path, *args: str) -> int:
    """`pygit <args>` run in this process from `repo` (as a user in that directory would);
    its exit code. The test's own working directory is restored afterwards."""
    with contextlib.chdir(repo):
        return main(list(args))


def commit_staged(repo: Path, message: str, date: str = DATE) -> str:
    """`pygit commit` of what the index holds, by AUTHOR at `date`; returns the new commit."""
    assert pygit(repo, "commit", "-m", message, "--author", AUTHOR, "--date", date) == 0
    return head_commit(repo)


def commit_all(repo: Path, message: str, date: str = DATE) -> str:
    """`pygit add .` (new, changed and deleted files), then commit_staged."""
    assert pygit(repo, "add", ".") == 0
    return commit_staged(repo, message, date)


def write_files(repo: Path, files: Mapping[str, str]) -> None:
    """Write each path's text into the worktree (parent directories made as needed)."""
    for path, content in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(content, encoding="utf-8")


def commit_file(repo: Path, path: str, content: str, message: str, date: str = DATE) -> str:
    """Write one file, stage it and commit; returns the new commit."""
    write_files(repo, {path: content})
    assert pygit(repo, "add", path) == 0
    return commit_staged(repo, message, date)


def fork(repo: Path, main_files: Mapping[str, str], feat_files: Mapping[str, str]) -> None:
    """
    Two branches: main commits main_files ("main"); feat starts there and commits
    feat_files on top ("feat", a later date). HEAD ends on main, with main's files.
    """
    write_files(repo, main_files)
    commit_all(repo, "main")
    assert pygit(repo, "checkout", "-b", "feat") == 0
    write_files(repo, feat_files)
    commit_all(repo, "feat", date="1700000100 +0000")
    assert pygit(repo, "checkout", "main") == 0


def empty_tree_commit(repo: Path, message: str = "test commit", parents: Sequence[str] = (),
                      time: int = 1700000000) -> str:
    """A commit object of the empty tree written straight to storage, without the index
    or any ref: for history tests that need only the graph."""
    tree_sha = write_object(repo, "tree", b"")
    commit = Commit(
        tree_sha=tree_sha,
        author_name="Tester",
        author_email="tester@example.com",
        author_time=time,
        author_tz="+0000",
        committer_name="Tester",
        committer_email="tester@example.com",
        committer_time=time,
        committer_tz="+0000",
        message=message,
        parent_shas=list(parents),
    )
    return write_object(repo, "commit", serialize_commit(commit))


def git(cwd: Path, *args: str, on_pygit: bool = False, stdin: bytes | str | None = None,
        env: Mapping[str, str] | None = None, check: bool = True,
        text: bool = True) -> subprocess.CompletedProcess:
    """
    Run git in `cwd`. on_pygit: on the pygit repository there (--git-dir=.pygit, with cwd
    as the worktree). `env` adds to the environment as it is now: tests/conftest.py has
    already cleared the machine's git settings from it. text=False: output as bytes (a
    str stdin is sent as UTF-8).
    """
    repo_args = [f"--git-dir={cwd / '.pygit'}", f"--work-tree={cwd}"] if on_pygit else []
    if isinstance(stdin, str) and not text:
        stdin = stdin.encode()
    return subprocess.run(
        ["git", *repo_args, *args], cwd=cwd, input=stdin, capture_output=True, check=check, text=text,
        env={**os.environ, **(env or {})},
    )


def git_out(cwd: Path, *args: str, on_pygit: bool = False, stdin: bytes | str | None = None,
            env: Mapping[str, str] | None = None, check: bool = True) -> str:
    """git's standard output as text. stdin may be bytes (a blob's content) or text;
    check=False keeps the output of a git that fails (e.g. `symbolic-ref -q` on a
    detached HEAD prints nothing and exits 1)."""
    return git(cwd, *args, on_pygit=on_pygit, stdin=stdin, env=env, check=check, text=False).stdout.decode()
