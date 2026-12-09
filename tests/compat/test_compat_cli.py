"""
Rules of the command line shared by every command, compared with git: the exit code,
what is printed on stdout and the state left behind (HEAD, branches, staged entries).
Argument forms of one command are in that command's test file.

An empty argument is a value that was given, and invalid, never "not given":
`pygit add "$FILES"` with FILES empty must not stage the whole worktree.
"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from pygit.cli import main

AUTHOR = ["--author", "A <a@example.com>"]
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_AUTHOR_DATE": "1700000500 +0000",
    "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": "1700000500 +0000",
}


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "--git-dir=.pygit", "--work-tree=.", *args],
        cwd=repo, capture_output=True, env={**os.environ, **GIT_IDENTITY},
    )


def _configure_identity(repo: Path) -> None:
    """A configured identity: an empty --author or --date that counted as "not given"
    would then commit with it instead of failing."""
    with open(repo / ".pygit" / "config", "a") as config:
        config.write("[user]\n\tname = C\n\temail = c@example.com\n")


def _state(repo: Path) -> tuple:
    """HEAD, every branch with its SHA, and the staged entries."""
    heads = repo / ".pygit" / "refs" / "heads"
    return (
        (repo / ".pygit" / "HEAD").read_text(),
        {p.relative_to(heads).as_posix(): p.read_text() for p in heads.rglob("*") if p.is_file()},
        _git(repo, "ls-files", "--stage").stdout,
    )


def _same_as_git(tmp_path: Path, repo: Path, capsysbinary, args: list[str]) -> None:
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    capsysbinary.readouterr()

    code = main(args)
    git = _git(git_copy, *args)

    assert (code, capsysbinary.readouterr().out, _state(repo)) == (git.returncode, git.stdout, _state(git_copy))


@pytest.fixture
def staged_and_untracked(repo_with_commit: tuple[Path, str]) -> Path:
    """A commit, a staged new file (so commit has something to record) and an untracked
    one (so an add that stages everything would show)."""
    repo, _ = repo_with_commit
    _configure_identity(repo)
    (repo / "staged.txt").write_text("staged\n")
    assert main(["add", "staged.txt"]) == 0
    (repo / "untracked.txt").write_text("untracked\n")
    return repo


@pytest.mark.parametrize("args", [
    pytest.param(["add", ""], id="add"),
    pytest.param(["add", ".", ""], id="add_with_another_path"),
    pytest.param(["add"], id="add_without_a_path"),
    pytest.param(["commit", "-m", "x", *AUTHOR, "--date", ""], id="commit_date"),
    pytest.param(["commit", "-m", "x", "--date", ""], id="commit_date_before_the_identity"),
    pytest.param(["log", ""], id="log"),
    pytest.param(["log", "--oneline", ""], id="log_oneline"),
    pytest.param(["branch", ""], id="branch"),
    pytest.param(["branch", "x", ""], id="branch_start_point"),
    pytest.param(["branch", "-d", ""], id="branch_delete"),
    pytest.param(["checkout", ""], id="checkout"),
    pytest.param(["checkout", "-b", ""], id="checkout_new_branch"),
    pytest.param(["checkout", "-b", "n", ""], id="checkout_start_point"),
    pytest.param(["merge", ""], id="merge"),
    pytest.param(["diff", ""], id="diff"),
    pytest.param(["diff", "HEAD", ""], id="diff_path_after_a_revision"),
    pytest.param(["diff", "--", ""], id="diff_path_after_dashdash"),
])
def test_an_empty_argument_is_refused_like_git(tmp_path: Path, staged_and_untracked: Path, capsysbinary, args):
    _same_as_git(tmp_path, staged_and_untracked, capsysbinary, args)


def test_a_bad_date_is_refused_even_with_nothing_to_commit_like_git(
        tmp_path: Path, repo_with_commit: tuple[Path, str], capsysbinary):
    """git reads --date as an option, before it looks at the index."""
    repo, _ = repo_with_commit
    _same_as_git(tmp_path, repo, capsysbinary, ["commit", "-m", "x", *AUTHOR, "--date", ""])


def test_an_empty_author_is_refused_on_the_first_commit_like_git(tmp_path: Path, repo: Path, capsysbinary):
    """
    On a first commit git refuses `--author ''` as pygit does. After it, git reads an
    author that is not 'Name <email>' as a pattern and takes a matching author of an
    earlier commit, which pygit does not do (DD 3.4: --author is 'Name <email>').
    """
    _configure_identity(repo)
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    _same_as_git(tmp_path, repo, capsysbinary, ["commit", "-m", "x", "--author", ""])
