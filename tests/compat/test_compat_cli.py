"""
Rules of the command line shared by every command, compared with git: the exit code,
what is printed on stdout and the state left behind (HEAD, branches, staged entries).
Argument forms of one command are in that command's test file.

An empty argument is a value that was given, and invalid, never "not given":
`pygit add "$FILES"` with FILES empty must not stage the whole worktree.
"""

from pathlib import Path
import shutil

import pytest

from pygit.cli import main
from functools import partial
from helpers import commit_file, git

AUTHOR = ["--author", "A <a@example.com>"]
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_AUTHOR_DATE": "1700000500 +0000",
    "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": "1700000500 +0000",
}


_git = partial(git, on_pygit=True, check=False, text=False, env=GIT_IDENTITY)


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



@pytest.fixture
def diverged(repo_with_commit: tuple[Path, str]) -> Path:
    """main and side, each one commit past their fork, and a clean worktree: a merge
    then makes a commit, and 'side' names a branch and no file."""
    repo, _ = repo_with_commit
    _configure_identity(repo)
    assert main(["checkout", "-b", "side"]) == 0
    commit_file(repo, "on_side.txt", "side\n", "on side")
    assert main(["checkout", "main"]) == 0
    commit_file(repo, "on_main.txt", "main\n", "on main")
    return repo


def _decisions(repo: Path) -> tuple:
    """What a command line decided: HEAD, the branch names, the staged entries and the
    message of HEAD's commit (not the SHAs: pygit's merge commit and git's take the
    clock and the committer each their own way)."""
    heads = repo / ".pygit" / "refs" / "heads"
    return (
        (repo / ".pygit" / "HEAD").read_text(),
        sorted(p.relative_to(heads).as_posix() for p in heads.rglob("*") if p.is_file()),
        _git(repo, "ls-files", "--stage").stdout,
        _git(repo, "log", "-1", "--format=%B").stdout,
    )


_COMMIT = ["--author", "A <a@example.com>", "--date", "1700000500 +0000"]


@pytest.mark.parametrize("args", [
    # A value attached to a short option is everything after the letter, '=' included.
    pytest.param(["commit", "-m=x", *_COMMIT], id="commit_message_attached_with_equals"),
    pytest.param(["commit", "-mx", *_COMMIT], id="commit_message_attached"),
    pytest.param(["commit", "-m=", *_COMMIT], id="commit_message_attached_only_equals"),
    pytest.param(["commit", "--message=-x", *_COMMIT], id="commit_long_message_attached"),
    pytest.param(["merge", "-m=x", "side"], id="merge_message_attached_with_equals"),
    pytest.param(["merge", "-mx", "side"], id="merge_message_attached"),
    pytest.param(["checkout", "-b=x"], id="checkout_new_branch_attached_with_equals"),
    pytest.param(["checkout", "-bx", "side"], id="checkout_new_branch_attached"),
    pytest.param(["log", "--oneline", "-n=1"], id="log_count_attached_with_equals"),
    pytest.param(["log", "--oneline", "side", "-n=1"], id="log_late_count_attached_with_equals"),
    pytest.param(["log", "--oneline", "-n1"], id="log_count_attached"),
    # After '--' every word is a path, even one that names a branch.
    pytest.param(["checkout", "--", "side"], id="checkout_branch_name_after_dashdash"),
    pytest.param(["checkout", "-f", "--", "side"], id="checkout_forced_branch_name_after_dashdash"),
    pytest.param(["checkout", "-b", "n", "--", "side"], id="checkout_new_branch_with_a_path_after_dashdash"),
    pytest.param(["checkout", "side", "--"], id="checkout_branch_before_dashdash"),
    pytest.param(["checkout", "-b", "n", "--"], id="checkout_new_branch_before_dashdash"),
    pytest.param(["checkout", "--"], id="checkout_only_dashdash"),
    pytest.param(["checkout", "--", ""], id="checkout_empty_path_after_dashdash"),
    pytest.param(["checkout", "side", "--", "--"], id="checkout_second_dashdash_is_a_path"),
    pytest.param(["checkout", "file1.txt", "", "on_main.txt"], id="checkout_empty_path_among_paths"),
    # git's checkout has -b only
    pytest.param(["checkout", "--branch", "x"], id="checkout_long_branch_option"),
    pytest.param(["checkout", "--branch=x"], id="checkout_long_branch_option_attached"),
    # git deletes the branches in one ref update, which may not name a ref twice
    pytest.param(["branch", "-D", "side", "side"], id="branch_delete_a_name_twice"),
    pytest.param(["branch", "-D", "side", "nosuch", "side"], id="branch_delete_a_name_twice_among_others"),
    # Options after a revision: no abbreviations, no values for flags, no lone '-'.
    pytest.param(["diff", "side", "--numstat"], id="diff_option_after_a_revision"),
    pytest.param(["diff", "side", "--numstat", "--cached"], id="diff_two_options_after_a_revision"),
    pytest.param(["diff", "side", "--nums"], id="diff_abbreviation_after_a_revision"),
    pytest.param(["diff", "side", "--stag"], id="diff_alias_abbreviation_after_a_revision"),
    pytest.param(["diff", "side", "--numstat=1"], id="diff_flag_with_a_value_after_a_revision"),
    pytest.param(["diff", "side", "--cached=yes"], id="diff_cached_with_a_value_after_a_revision"),
    pytest.param(["diff", "side", "-"], id="diff_lone_dash_after_a_revision"),
    pytest.param(["diff", "-", "on_main.txt"], id="diff_lone_dash_first"),
])
def test_option_values_and_dashdash_are_read_like_git(tmp_path: Path, diverged: Path, capsysbinary, args):
    """
    git's grammar, not argparse's: argparse splits '-m=x' at the '=' (git's message is
    '=x'), drops a '--' that comes before positional arguments (so `checkout -- side`
    would switch to the branch where git reads a path), and takes a unique prefix of an
    option. The exit code, what each command line decided and, for log and diff, the
    data printed must be git's. commit gets something to record, and diff an unstaged
    edit (so that a lost --cached shows); everything else runs on a clean worktree.
    """
    repo = diverged
    if args[0] == "commit":
        (repo / "new.txt").write_text("new\n")
        assert main(["add", "new.txt"]) == 0
    if args[0] == "diff":
        (repo / "file1.txt").write_text("edited\n")
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    capsysbinary.readouterr()

    code = main(args)
    git = _git(git_copy, *args)

    printed = capsysbinary.readouterr().out if args[0] in ("log", "diff") else git.stdout
    assert (code, printed, _decisions(repo)) == (git.returncode, git.stdout, _decisions(git_copy))
