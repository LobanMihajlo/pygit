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
from helpers import commit_all, commit_file, head_commit, pygit, write_files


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
    pytest.param(["checkout", "-b"], id="option_without_its_value"),
    pytest.param(["branch", "--a"], id="abbreviated_option"),  # git: ambiguous (--all, --abbrev, ...)
    pytest.param(["branch", "--forc", "x"], id="abbreviation_unique_in_pygit"),
    pytest.param(["merge", "-m"], id="missing_value"),
    pytest.param(["init", "a", "b"], id="extra_argument"),
    pytest.param(["checkout", "--branch", "x"], id="long_form_git_has_not"),  # git: -b only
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
    pytest.param(["branch", "-D", "x", "y", "x"], ("error: branch 'x' is named twice: no branch deleted", 1),
                 id="delete_a_name_given_twice"),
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
    pytest.param(["checkout", "-b", "n", "main"], CreateAndSwitch("n", "main"), id="create_at_start_point"),
    pytest.param(["checkout", "-f", "-b", "n", "main"], CreateAndSwitch("n", "main", force=True),
                 id="create_forced"),
    pytest.param(["checkout", "-b", "n", "main", "x"],
                 ("fatal: Cannot update paths and switch to branch 'n' at the same time.", 128),
                 id="create_with_a_path"),
    pytest.param(["checkout", "-b", "-x"], CreateAndSwitch("-x"), id="create_name_like_an_option"),
    pytest.param(["checkout", "-bn"], CreateAndSwitch("n"), id="create_value_attached"),
    # after '--' a word is a path, even one that names a branch: git refuses -b with paths
    pytest.param(["checkout", "-b", "n", "--", "main"],
                 ("fatal: Cannot update paths and switch to branch 'n' at the same time.", 128),
                 id="create_with_a_path_after_dashes"),
    pytest.param(["checkout", "-b", "n", "main", "--"], CreateAndSwitch("n", "main"), id="create_start_before_dashes"),
    pytest.param(["checkout", "--", "main"], ("error: pygit checkout does not restore paths: 'main'", 1),
                 id="branch_name_after_dashes_is_a_path"),
    pytest.param(["checkout", "main", "--"], SwitchTo("main"), id="switch_before_dashes"),
    pytest.param(["checkout", "-bn=x"], CreateAndSwitch("n=x"), id="create_value_attached_keeps_its_equals"),
    pytest.param(["checkout"], SwitchTo(None), id="no_target_is_head_as_it_is"),
    pytest.param(["checkout", "-f"], SwitchTo(None, force=True), id="forced_without_a_target"),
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
    pytest.param(["log", "-3"], 3, id="dash_count"),
    pytest.param(["log", "main", "-n", "-1"], None, id="negative_after_the_revision"),
    pytest.param(["log", "-n", "1", "main", "-4"], 4, id="later_count_wins"),
])
def test_log_max_count_like_git(argv: list, max_count):
    assert LogOptions.from_namespace(parse_command_line(build_parser(), argv)).max_count == max_count


@pytest.mark.parametrize(("argv", "error"), [
    pytest.param(["log", "main", "--bogus"], "fatal: unrecognized argument: --bogus\n", id="unknown_option"),
    # -<n> takes ASCII digits, as git's isdigit: another script's digit is no count
    pytest.param(["log", "main", "-\u0663"], "fatal: unrecognized argument: -\u0663\n", id="dash_other_digit"),
    pytest.param(["log", "main", "-3x"], "fatal: '3x': not an integer\n", id="dash_count_not_a_number"),
    # git's value is everything after the letter: '=1_0' (argparse alone would read '1_0')
    pytest.param(["log", "main", "-n=1_0"], "fatal: argument -n/--max-count: '=1_0': not an integer\n",
                 id="count_not_a_number"),
])
def test_log_names_the_option_it_cannot_read(repo_with_commit, capsys, argv: list, error: str):
    """Options after the revision are read by pygit, not argparse: the refusal is git's
    (128) and names the word."""
    capsys.readouterr()
    assert (main(argv), *capsys.readouterr()) == (128, "", error)


@pytest.mark.parametrize(("argv", "expected"), [
    pytest.param(["log"], LogOptions(), id="nothing"),
    pytest.param(["log", "--oneline", "main", "--first-parent", "--", "-n"],
                 LogOptions(("main", "--", "-n"), oneline=True, first_parent=True), id="options_read_words_kept"),
    pytest.param(["log", "--", "--oneline"], LogOptions(("--", "--oneline")), id="after_dashdash_every_word_is_a_path"),
])
def test_log_options_are_read_anywhere_before_dashdash(argv: list, expected: LogOptions):
    """The revision and path words reach log_start as given, '--' included; the
    options among them are read, and no word after '--' is an option."""
    assert LogOptions.from_namespace(parse_command_line(build_parser(), argv)) == expected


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


def _diff_setup(repo: Path) -> None:
    """c1 holds file.txt and other.txt; both are modified in the worktree, file2.txt is
    staged. other.txt is there for the pathspec form: an unstaged diff that ignored
    `-- file.txt` would list it."""
    write_files(repo, {"file.txt": "initial\n", "other.txt": "one\n"})
    commit_all(repo, "c1")
    write_files(repo, {"file.txt": "modified\n", "other.txt": "two\n", "file2.txt": "new\n"})
    assert pygit(repo, "add", "file2.txt") == 0


FILE_TXT_DIFF = (
    "diff --git a/file.txt b/file.txt\nindex e79c5e8..2e09960 100644\n--- a/file.txt\n+++ b/file.txt\n"
    "@@ -1 +1 @@\n-initial\n+modified\n")
OTHER_TXT_DIFF = (
    "diff --git a/other.txt b/other.txt\nindex 5626abf..f719efd 100644\n--- a/other.txt\n+++ b/other.txt\n"
    "@@ -1 +1 @@\n-one\n+two\n")
FILE2_TXT_DIFF = (
    "diff --git a/file2.txt b/file2.txt\nnew file mode 100644\nindex 0000000..3e75765\n--- /dev/null\n"
    "+++ b/file2.txt\n@@ -0,0 +1 @@\n+new\n")


# The expected outputs are git's for the same repository (`git diff <args>`).
@pytest.mark.parametrize(("args", "expected"), [
    pytest.param([], FILE_TXT_DIFF + OTHER_TXT_DIFF, id="unstaged"),
    pytest.param(["--cached"], FILE2_TXT_DIFF, id="cached"),
    pytest.param(["--staged"], FILE2_TXT_DIFF, id="staged_is_cached"),
    pytest.param(["--numstat"], "1\t1\tfile.txt\n1\t1\tother.txt\n", id="numstat"),
    pytest.param(["--cached", "--numstat"], "1\t0\tfile2.txt\n", id="cached_numstat"),
    pytest.param(["HEAD"], FILE_TXT_DIFF + FILE2_TXT_DIFF + OTHER_TXT_DIFF, id="against_a_commit"),
    pytest.param(["--", "file.txt"], FILE_TXT_DIFF, id="pathspec"),
])
def test_diff_form(repo: Path, capsys: pytest.CaptureFixture, args: list[str], expected: str):
    _diff_setup(repo)
    capsys.readouterr()

    assert main(["diff", *args]) == 0

    assert capsys.readouterr().out == expected


def _two_commits(repo: Path) -> tuple[str, str]:
    """main: c1 (f.txt "v1\n") -> c2 (f.txt "v2\n"); branch other at c1. On main."""
    c1 = commit_file(repo, "f.txt", "v1\n", "c1")
    assert pygit(repo, "branch", "other") == 0
    c2 = commit_file(repo, "f.txt", "v2\n", "c2", date="1700000100 +0000")
    return c1, c2


# HEAD afterwards: (branch or None when detached, "c1"/"c2"); f.txt as that commit has it.
@pytest.mark.parametrize(("args", "edit", "message", "head"), [
    pytest.param(["-b", "feat1"], False, "Switched to a new branch 'feat1'\n", ("feat1", "c2"), id="new_branch"),
    pytest.param(["-b", "feat2", "{c1}"], False, "Switched to a new branch 'feat2'\n", ("feat2", "c1"),
                 id="new_branch_at_a_start_point"),
    pytest.param(["other"], False, "Switched to branch 'other'\n", ("other", "c1"), id="switch"),
    pytest.param(["main"], False, "Already on 'main'\n", ("main", "c2"), id="already_on"),
    pytest.param(["{c1}"], False, "Note: switching to '{c1}'.\n\nYou are in 'detached HEAD' state.\n\nHEAD is now at {c1_short}\n",
                 (None, "c1"), id="detach"),
    pytest.param(["-f", "main"], True, "Already on 'main'\n", ("main", "c2"), id="force_restores_a_local_edit"),
    pytest.param(["--force", "other"], True, "Switched to branch 'other'\n", ("other", "c1"), id="long_force_drops_a_local_edit"),
])
def test_checkout_form(repo: Path, capsys: pytest.CaptureFixture, args: list[str], edit: bool, message: str, head):
    c1, c2 = _two_commits(repo)
    if edit:
        (repo / "f.txt").write_text("local\n")  # only a forced checkout may overwrite it
    capsys.readouterr()

    assert main(["checkout", *[a.format(c1=c1) for a in args]]) == 0

    out = capsys.readouterr()
    assert (out.out, out.err) == ("", message.format(c1=c1, c1_short=c1[:7]))
    commits = {"c1": c1, "c2": c2}
    assert (get_head(repo).branch, get_head(repo).commit) == (head[0], commits[head[1]])
    assert (repo / "f.txt").read_text() == {"c1": "v1\n", "c2": "v2\n"}[head[1]]


def _three_branches(repo: Path) -> tuple[str, str, str]:
    """_two_commits, plus branch unmerged: c1 -> c3 (adds u.txt), which main does not contain."""
    c1, c2 = _two_commits(repo)
    assert pygit(repo, "checkout", "-b", "unmerged", c1) == 0
    c3 = commit_file(repo, "u.txt", "u\n", "c3", date="1700000200 +0000")
    assert pygit(repo, "checkout", "main") == 0
    return c1, c2, c3


LISTING = "* main\n  other\n  unmerged\n"
VERBOSE = "* main     {c2} c2\n  other    {c1} c1\n  unmerged {c3} c3\n"
ALL_THREE = {"main": "c2", "other": "c1", "unmerged": "c3"}


# The branches afterwards, by the commit each points to.
@pytest.mark.parametrize(("args", "out", "branches"), [
    pytest.param([], LISTING, ALL_THREE, id="list"),
    pytest.param(["-v"], VERBOSE, ALL_THREE, id="verbose"),
    pytest.param(["--verbose"], VERBOSE, ALL_THREE, id="long_verbose"),
    pytest.param(["-a"], LISTING, ALL_THREE, id="all"),
    pytest.param(["--all"], LISTING, ALL_THREE, id="long_all"),
    pytest.param(["topic"], "", {**ALL_THREE, "topic": "c2"}, id="create_at_head"),
    pytest.param(["topic", "{c1}"], "", {**ALL_THREE, "topic": "c1"}, id="create_at_a_start_point"),
    pytest.param(["-f", "other", "HEAD"], "", {**ALL_THREE, "other": "c2"}, id="force_moves_a_branch"),
    pytest.param(["--force", "other", "HEAD"], "", {**ALL_THREE, "other": "c2"}, id="long_force"),
    pytest.param(["-d", "other"], "Deleted branch other (was {c1}).\n", {"main": "c2", "unmerged": "c3"}, id="delete_merged"),
    pytest.param(["--delete", "other"], "Deleted branch other (was {c1}).\n", {"main": "c2", "unmerged": "c3"},
                 id="long_delete"),
    pytest.param(["-D", "unmerged"], "Deleted branch unmerged (was {c3}).\n", {"main": "c2", "other": "c1"},
                 id="force_delete_unmerged"),
])
def test_branch_form(repo: Path, capsys: pytest.CaptureFixture, args: list[str], out: str, branches: dict[str, str]):
    c1, c2, c3 = _three_branches(repo)
    commits = {"c1": c1, "c2": c2, "c3": c3}
    capsys.readouterr()

    assert main(["branch", *[a.format(c1=c1) for a in args]]) == 0

    assert capsys.readouterr().out == out.format(c1=c1[:7], c2=c2[:7], c3=c3[:7])
    heads = repo / ".pygit" / "refs" / "heads"
    assert {p.name: p.read_text().strip() for p in heads.iterdir()} == {b: commits[c] for b, c in branches.items()}


def test_branch_delete_refuses_an_unmerged_branch(repo: Path, capsys: pytest.CaptureFixture, repo_state):
    """-d of a branch whose commits main does not contain: refused (exit 1), nothing changes."""
    _three_branches(repo)
    before = repo_state(repo)
    capsys.readouterr()

    assert main(["branch", "-d", "unmerged"]) == 1

    assert capsys.readouterr().err == (
        "error: the branch 'unmerged' is not fully merged.\n"
        "If you are sure you want to delete it, run 'git branch -D unmerged'\n")
    assert repo_state(repo) == before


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
