"""
Unit tests for CLI argument parsing, option extraction, and command dispatch.
Validates end-to-end command invocations through main(argv) for diff, checkout, and branch.
"""

from pathlib import Path
import time

import pytest

from pygit.cli import build_parser, main, parse_command_line
from pygit.core.commands.add import AddCommand, AddOptions
from pygit.core.commands.base import CommandLineError
from pygit.core.commands.branch import CreateBranch, DeleteBranches, ListBranches, branch_options
from pygit.core.commands.checkout import CreateAndSwitch, SwitchTo, checkout_options
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.commands.diff import DiffOptions
from pygit.core.commands.init import InitCommand, InitOptions
from pygit.core.commands.log import LogCommand, LogOptions
from pygit.core.commands.merge import AbortMerge, MergeTarget, merge_options
from pygit.core.commit import parse_commit
from pygit.core.refs import get_head
from pygit.storage.objects import read_object
from helpers import head_commit


def test_no_command_prints_the_usage_with_exit_1(capsys: pytest.CaptureFixture):
    """As git: a bare `pygit` prints how to use it and exits 1."""
    assert main([]) == 1
    assert capsys.readouterr().err.startswith("usage: pygit")


def test_unknown_command_exits_1(capsys: pytest.CaptureFixture):
    """As git: an unknown command is an error (exit 1), not a usage error."""
    assert main(["nonexistent-command"]) == 1
    assert capsys.readouterr().err == "pygit: 'nonexistent-command' is not a pygit command. See 'pygit --help'.\n"


@pytest.mark.parametrize("argv", [
    pytest.param(["branch", "--bogus"], id="unknown_option"),
    pytest.param(["checkout"], id="missing_argument"),
    pytest.param(["checkout", "-b"], id="option_without_its_value"),
    pytest.param(["branch", "--a"], id="abbreviated_option"),  # git: ambiguous (--all, --abbrev, ...)
    pytest.param(["branch", "--forc", "x"], id="abbreviation_unique_in_pygit"),
    pytest.param(["log", "-n", "x"], id="not_a_number"),
    pytest.param(["init", "a", "b"], id="extra_argument"),
])
def test_a_command_line_argparse_cannot_parse_exits_129(argv: list, capsys: pytest.CaptureFixture):
    """git's code for a usage error is 129; argparse's own is 2."""
    assert main(argv) == 129
    assert "usage: pygit" in capsys.readouterr().err


def test_help_exits_0(capsys: pytest.CaptureFixture):
    assert main(["branch", "--help"]) == 0
    assert capsys.readouterr().out.startswith("usage: pygit branch")


def _selected(options_of, argv: list):
    """The options record a command line selects, or the (message, exit code) of its refusal."""
    try:
        return options_of(parse_command_line(build_parser(), argv))
    except CommandLineError as e:
        return str(e), e.exit_code


@pytest.mark.parametrize(("argv", "expected"), [
    pytest.param(["branch"], ListBranches(), id="list"),
    pytest.param(["branch", "-v"], ListBranches(verbose=True), id="list_verbose"),
    pytest.param(["branch", "--verbose"], ListBranches(verbose=True), id="list_verbose_long"),
    pytest.param(["branch", "-a"], ListBranches(), id="list_all"),
    pytest.param(["branch", "--all"], ListBranches(), id="list_all_long"),
    pytest.param(["branch", "-f"], ListBranches(), id="force_alone_lists"),
    pytest.param(["branch", "x"], CreateBranch("x"), id="create"),
    pytest.param(["branch", "x", "main"], CreateBranch("x", "main"), id="create_at_start_point"),
    pytest.param(["branch", "-f", "x", "main"], CreateBranch("x", "main", force=True), id="create_forced"),
    pytest.param(["branch", "--force", "x"], CreateBranch("x", force=True), id="create_forced_long"),
    pytest.param(["branch", "-v", "x"], CreateBranch("x"), id="verbose_with_a_name_creates"),
    pytest.param(["branch", "--", "-x"], CreateBranch("-x"), id="name_after_double_dash"),
    pytest.param(["branch", "-d", "x"], DeleteBranches(("x",)), id="delete"),
    pytest.param(["branch", "--delete", "x", "y"], DeleteBranches(("x", "y")), id="delete_several"),
    pytest.param(["branch", "-D", "x"], DeleteBranches(("x",), force=True), id="delete_forced"),
    pytest.param(["branch", "-d", "-f", "x"], DeleteBranches(("x",), force=True), id="delete_with_force_flag"),
    pytest.param(["branch", "-d"], ("fatal: branch name required", 128), id="delete_without_a_name"),
    pytest.param(["branch", "-D"], ("fatal: branch name required", 128), id="force_delete_without_a_name"),
    pytest.param(["branch", "-d", "-a", "x"], ("fatal: options '-d' and '-a' cannot be used together", 128),
                 id="delete_with_all"),
    pytest.param(["branch", "-a", "x"], ("fatal: the -a option does not take a branch name", 128),
                 id="all_with_a_name"),
    pytest.param(["branch", "x", "y", "z"], ("usage: pygit branch [-f] <branch-name> [<start-point>]", 129),
                 id="three_names"),
])
def test_branch_command_line_selects_one_mode(argv: list, expected):
    assert _selected(branch_options, argv) == expected


@pytest.mark.parametrize(("argv", "expected"), [
    pytest.param(["checkout", "main"], SwitchTo("main"), id="switch"),
    pytest.param(["checkout", "-f", "main"], SwitchTo("main", force=True), id="switch_forced"),
    pytest.param(["checkout", "--force", "main"], SwitchTo("main", force=True), id="switch_forced_long"),
    pytest.param(["checkout", "-b", "n"], CreateAndSwitch("n"), id="create"),
    pytest.param(["checkout", "--branch", "n"], CreateAndSwitch("n"), id="create_long"),
    pytest.param(["checkout", "-b", "n", "main"], CreateAndSwitch("n", "main"), id="create_at_start_point"),
    pytest.param(["checkout", "-f", "-b", "n", "main"], CreateAndSwitch("n", "main", force=True),
                 id="create_forced"),
    pytest.param(["checkout", "-b", "n", "main", "x"],
                 ("fatal: Cannot update paths and switch to branch 'n' at the same time.", 128),
                 id="create_with_a_path"),
    pytest.param(["checkout", "-b", "-x"], CreateAndSwitch("-x"), id="create_name_like_an_option"),
    pytest.param(["checkout", "-bn"], CreateAndSwitch("n"), id="create_value_attached"),
    pytest.param(["checkout", "-b", "n", "--", "main"], CreateAndSwitch("n", "main"), id="create_start_after_dashes"),
    pytest.param(["checkout"], ("usage: pygit checkout [-f] <branch|commit>\n"
                                "   or: pygit checkout [-f] -b <new-branch> [<start-point>]", 129), id="no_target"),
    pytest.param(["checkout", "main", "a.txt", "b.txt"],
                 ("error: pygit checkout does not restore paths: 'a.txt' 'b.txt'", 1), id="switch_with_paths"),
])
def test_checkout_command_line_selects_one_mode(argv: list, expected):
    assert _selected(checkout_options, argv) == expected


@pytest.mark.parametrize(("argv", "expected"), [
    pytest.param(["merge", "feat"], MergeTarget("feat"), id="target"),
    pytest.param(["merge", "-m", "msg", "feat"], MergeTarget("feat", "msg"), id="short_message"),
    pytest.param(["merge", "--message", "msg", "feat"], MergeTarget("feat", "msg"), id="long_message"),
    pytest.param(["merge", "-m", "-x", "feat"], MergeTarget("feat", "-x"), id="message_like_an_option"),
    pytest.param(["merge", "--message", "--", "feat"], MergeTarget("feat", "--"), id="message_is_dashes"),
    pytest.param(["merge", "--abort"], AbortMerge(), id="abort"),
    pytest.param(["merge"], ("fatal: No commit specified to merge.", 128), id="no_target"),
    pytest.param(["merge", "--abort", "feat"], ("fatal: --abort expects no arguments", 129),
                 id="abort_with_a_target"),
    pytest.param(["merge", "--abort", "-m", "x"], ("fatal: --abort expects no arguments", 129),
                 id="abort_with_a_message"),
])
def test_merge_command_line_selects_one_mode(argv: list, expected):
    assert _selected(merge_options, argv) == expected


@pytest.mark.parametrize(("argv", "max_count"), [
    pytest.param(["log"], None, id="no_limit"),
    pytest.param(["log", "-n", "2"], 2, id="two"),
    pytest.param(["log", "-n", "0"], 0, id="zero"),
    pytest.param(["log", "-n", "-1"], None, id="negative_means_no_limit"),
    pytest.param(["log", "--max-count=-3"], None, id="negative_long_form"),
])
def test_log_max_count_like_git(argv: list, max_count):
    assert LogOptions.from_namespace(build_parser().parse_args(argv)).max_count == max_count


@pytest.mark.parametrize(("argv", "refusal"), [
    pytest.param(["branch", "-d"], (128, "fatal: branch name required\n"), id="branch"),
    pytest.param(["checkout", "main", "x"], (1, "error: pygit checkout does not restore paths: 'x'\n"), id="checkout"),
    pytest.param(["merge"], (128, "fatal: No commit specified to merge.\n"), id="merge"),
])
def test_a_refused_command_line_changes_nothing(repo_with_commit, repo_state, capsys, argv: list, refusal):
    """The refusal comes from the command line alone, before anything is read or written."""
    repo, _ = repo_with_commit
    before = repo_state(repo)
    capsys.readouterr()
    code = main(argv)
    assert (code, capsys.readouterr().err) == refusal
    assert repo_state(repo) == before


def test_diff_options_from_cli_forms(repo: Path, capsys: pytest.CaptureFixture):
    """
    Every advertised command form of 'diff' is parsed and dispatched correctly through main(argv).
    Verifies that --staged alias sets cached=True, and arguments are correctly bound.
    """
    (repo / "file.txt").write_text("initial\n", encoding="utf-8")
    assert main(["add", "file.txt"]) == 0
    assert main(["commit", "-m", "c1", "--author", "A <a@ex.com>"]) == 0

    (repo / "file.txt").write_text("modified\n", encoding="utf-8")
    (repo / "file2.txt").write_text("new\n", encoding="utf-8")
    assert main(["add", "file2.txt"]) == 0

    # 1. pygit diff (unstaged)
    capsys.readouterr()
    assert main(["diff"]) == 0
    out = capsys.readouterr().out
    assert "diff --git a/file.txt b/file.txt" in out

    # 2. pygit diff --cached (staged)
    capsys.readouterr()
    assert main(["diff", "--cached"]) == 0
    out = capsys.readouterr().out
    assert "diff --git a/file2.txt b/file2.txt" in out

    # 3. pygit diff --staged (alias for --cached)
    capsys.readouterr()
    assert main(["diff", "--staged"]) == 0
    out = capsys.readouterr().out
    assert "diff --git a/file2.txt b/file2.txt" in out

    # 4. pygit diff --numstat
    capsys.readouterr()
    assert main(["diff", "--numstat"]) == 0
    out = capsys.readouterr().out
    assert "1\t1\tfile.txt" in out

    # 5. pygit diff --cached --numstat
    capsys.readouterr()
    assert main(["diff", "--cached", "--numstat"]) == 0
    out = capsys.readouterr().out
    assert "1\t0\tfile2.txt" in out

    # 6. pygit diff HEAD (single revision)
    capsys.readouterr()
    assert main(["diff", "HEAD"]) == 0
    out = capsys.readouterr().out
    assert "diff --git a/file.txt b/file.txt" in out
    assert "diff --git a/file2.txt b/file2.txt" in out

    # 7. pygit diff -- pathspec
    capsys.readouterr()
    assert main(["diff", "--", "file.txt"]) == 0
    out = capsys.readouterr().out
    assert "file.txt" in out
    assert "file2.txt" not in out


def test_checkout_options_from_cli_forms(repo: Path, capsys: pytest.CaptureFixture):
    """
    Every advertised command form of 'checkout' is parsed and dispatched correctly through main(argv).
    Verifies that start_point is optional (nargs='?') and flags bind properly.
    """
    (repo / "f.txt").write_text("v1\n", encoding="utf-8")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c1", "--author", "A <a@ex.com>"]) == 0
    c1 = head_commit(repo)

    # 1. checkout -b <branch> (without start_point)
    capsys.readouterr()
    assert main(["checkout", "-b", "feat1"]) == 0
    assert "Switched to a new branch 'feat1'" in capsys.readouterr().err
    branch = get_head(repo).branch
    assert branch == "feat1"

    # 2. checkout -b <branch> <start_point>
    capsys.readouterr()
    assert main(["checkout", "-b", "feat2", c1]) == 0
    assert "Switched to a new branch 'feat2'" in capsys.readouterr().err
    head = get_head(repo)
    branch, head_sha = head.branch, head.commit
    assert branch == "feat2"
    assert head_sha == c1

    # 3. checkout --branch long option
    capsys.readouterr()
    assert main(["checkout", "--branch", "feat3"]) == 0
    assert "Switched to a new branch 'feat3'" in capsys.readouterr().err

    # 4. checkout <branch> (switch back)
    capsys.readouterr()
    assert main(["checkout", "main"]) == 0
    assert "Switched to branch 'main'" in capsys.readouterr().err

    # 5. checkout <branch> already on branch
    capsys.readouterr()
    assert main(["checkout", "main"]) == 0
    assert "Already on 'main'" in capsys.readouterr().err

    # 6. checkout <commit_sha> (detached HEAD)
    capsys.readouterr()
    assert main(["checkout", c1]) == 0
    assert f"HEAD is now at {c1[:7]}" in capsys.readouterr().err
    head = get_head(repo)
    branch, head_sha = head.branch, head.commit
    assert branch is None
    assert head_sha == c1

    # 7. checkout -f / --force
    capsys.readouterr()
    assert main(["checkout", "-f", "main"]) == 0


def test_branch_options_from_cli_forms(repo: Path, capsys: pytest.CaptureFixture):
    """
    Every advertised command form of 'branch' is parsed and dispatched correctly through main(argv).
    Verifies listing, creation, start points, and delete shortcuts.
    """
    (repo / "f.txt").write_text("v1\n", encoding="utf-8")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "first commit", "--author", "A <a@ex.com>"]) == 0
    c1 = head_commit(repo)

    # 1. pygit branch (list)
    capsys.readouterr()
    assert main(["branch"]) == 0
    out = capsys.readouterr().out
    assert "* main" in out

    # 2. pygit branch -v / --verbose
    capsys.readouterr()
    assert main(["branch", "-v"]) == 0
    out = capsys.readouterr().out
    assert "* main" in out
    assert c1[:7] in out
    assert "first commit" in out

    capsys.readouterr()
    assert main(["branch", "--verbose"]) == 0
    assert c1[:7] in capsys.readouterr().out

    # 3. pygit branch -a / --all
    capsys.readouterr()
    assert main(["branch", "-a"]) == 0
    assert "* main" in capsys.readouterr().out

    # 4. pygit branch <name> (create)
    assert main(["branch", "topic1"]) == 0
    capsys.readouterr()
    assert main(["branch"]) == 0
    out = capsys.readouterr().out
    assert "topic1" in out

    # 5. pygit branch <name> <start_point>
    assert main(["branch", "topic2", "HEAD"]) == 0

    # 6. pygit branch -f <name> <start_point> (force recreate)
    assert main(["branch", "-f", "topic1", "HEAD"]) == 0
    assert main(["branch", "--force", "topic2", "HEAD"]) == 0

    # 7. pygit branch -d <name> (delete)
    capsys.readouterr()
    assert main(["branch", "-d", "topic1"]) == 0
    assert "Deleted branch topic1" in capsys.readouterr().out

    # 8. pygit branch --delete <name>
    capsys.readouterr()
    assert main(["branch", "--delete", "topic2"]) == 0
    assert "Deleted branch topic2" in capsys.readouterr().out

    # 9. pygit branch -D <name> (force delete shortcut)
    assert main(["branch", "topic3"]) == 0
    capsys.readouterr()
    assert main(["branch", "-D", "topic3"]) == 0
    assert "Deleted branch topic3" in capsys.readouterr().out


def test_programmatic_typed_options_execution(tmp_path: Path):
    """Verify programmatic execution of commands with typed Options instances."""
    repo = tmp_path / "test_repo"
    assert InitCommand.run(InitOptions(directory=str(repo))) == 0
    assert (repo / ".pygit" / "HEAD").is_file()

    import os
    orig_cwd = os.getcwd()
    os.chdir(repo)
    try:
        (repo / "f.txt").write_text("content\n", encoding="utf-8")
        assert AddCommand.run(AddOptions(paths=["f.txt"])) == 0
        assert CommitCommand.run(CommitOptions(message="init msg", author="Author <a@b.com>")) == 0
        assert LogCommand.run(LogOptions(oneline=True)) == 0
    finally:
        os.chdir(orig_cwd)


@pytest.mark.parametrize("argv", [
    pytest.param(["add", "f.txt"], id="add"),
    pytest.param(["commit", "-m", "x"], id="commit"),
    pytest.param(["checkout", "main"], id="checkout"),
    pytest.param(["branch"], id="branch"),
    pytest.param(["log"], id="log"),
    pytest.param(["merge", "feature"], id="merge"),
    pytest.param(["diff"], id="diff"),
])
def test_command_outside_a_repository_fails_with_exit_128(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, argv: list[str]):
    """One message and git's exit code (128) for every command that needs a repository."""
    monkeypatch.chdir(tmp_path)

    assert (main(argv), capsys.readouterr().err) == (
        128, "fatal: not a pygit repository (or any of the parent directories): .pygit\n")


@pytest.mark.parametrize(("argv", "message"), [
    pytest.param(["commit"], None, id="none"),
    pytest.param(["commit", "-m", "a"], "a", id="one"),
    pytest.param(["commit", "-m", "a", "--message", "b", "-m", "c"], "a\n\nb\n\nc", id="repeated_as_paragraphs"),
    pytest.param(["commit", "-m", ""], "", id="empty_is_given"),
])
def test_commit_message_options(argv: list, message):
    assert CommitOptions.from_namespace(build_parser().parse_args(argv)).message == message


@pytest.mark.parametrize(("argv", "expected"), [
    pytest.param(["diff"], DiffOptions(), id="none"),
    pytest.param(["diff", "--staged", "HEAD"], DiffOptions(cached=True, paths=["HEAD"]), id="before"),
    pytest.param(["diff", "HEAD", "--numstat"],
                 DiffOptions(numstat=True, paths=["HEAD"], late_options=((1, "--numstat"),)), id="after_a_revision"),
    pytest.param(["diff", "HEAD", "--cached", "a.txt"],
                 DiffOptions(cached=True, paths=["HEAD", "a.txt"], late_options=((1, "--cached"),)), id="between"),
    pytest.param(["diff", "HEAD", "--", "--numstat", "-"], DiffOptions(paths=["HEAD", "--", "--numstat", "-"]),
                 id="after_dashdash_every_word_is_a_path"),
    pytest.param(["diff", "HEAD", "--bogus"], DiffOptions(paths=["HEAD"], late_options=((1, "--bogus"),)),
                 id="unknown_is_kept_for_the_check"),
])
def test_diff_options_anywhere_before_dashdash(argv: list, expected: DiffOptions):
    assert DiffOptions.from_namespace(build_parser().parse_args(argv)) == expected


def test_add_without_a_path_stages_nothing_like_git(repo_with_commit, repo_state, capsys: pytest.CaptureFixture):
    repo, _ = repo_with_commit
    (repo / "new.txt").write_text("new\n")
    before = repo_state(repo)
    capsys.readouterr()

    assert main(["add"]) == 0

    assert capsys.readouterr().err == "Nothing specified, nothing added.\nhint: Maybe you wanted to say 'pygit add .'?\n"
    assert repo_state(repo) == before


def test_commit_without_a_date_is_dated_now(repo: Path):
    """The default of --date is the clock, for the author and the committer."""
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    before = int(time.time())
    assert main(["commit", "-m", "x", "--author", "A <a@example.com>"]) == 0
    after = int(time.time())

    commit = parse_commit(read_object(repo, head_commit(repo))[1])
    assert before <= commit.author_time <= after
    assert commit.committer_time == commit.author_time
