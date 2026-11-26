"""
Unit tests for CLI argument parsing, option extraction, and command dispatch.
Validates end-to-end command invocations through main(argv) for diff, checkout, and branch.
"""

from pathlib import Path
import pytest

from pygit.cli import build_parser, main
from pygit.core.commands.add import AddCommand, AddOptions
from pygit.core.commands.branch import BranchOptions
from pygit.core.commands.checkout import CheckoutOptions
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.commands.diff import DiffOptions
from pygit.core.commands.init import InitCommand, InitOptions
from pygit.core.commands.log import LogCommand, LogOptions
from pygit.core.commands.merge import MergeOptions
from pygit.core.refs import get_head


def test_cli_help_and_unknown_commands(capsys: pytest.CaptureFixture):
    """Empty argv or unknown command prints help and returns exit code 1 or 2."""
    assert main([]) == 1
    err = capsys.readouterr().err
    assert "usage: pygit" in err

    assert main(["nonexistent-command"]) == 2
    err = capsys.readouterr().err
    assert "usage: pygit" in err or "invalid choice" in err


def test_diff_options_from_cli_forms(repo: Path, capsys: pytest.CaptureFixture):
    """
    Every advertised command form of 'diff' is parsed and dispatched correctly through main(argv).
    Verifies that --staged alias sets cached=True, and arguments are correctly bound.
    """
    (repo / "file.txt").write_text("initial\n", encoding="utf-8")
    assert main(["add", "file.txt"]) == 0
    assert main(["commit", "-m", "c1", "--author", "A <a@ex.com>"]) == 0
    _, c1 = get_head(repo)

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
    _, c1 = get_head(repo)

    # 1. checkout -b <branch> (without start_point)
    capsys.readouterr()
    assert main(["checkout", "-b", "feat1"]) == 0
    assert "Switched to a new branch 'feat1'" in capsys.readouterr().err
    branch, _ = get_head(repo)
    assert branch == "feat1"

    # 2. checkout -b <branch> <start_point>
    capsys.readouterr()
    assert main(["checkout", "-b", "feat2", c1]) == 0
    assert "Switched to a new branch 'feat2'" in capsys.readouterr().err
    branch, head_sha = get_head(repo)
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
    branch, head_sha = get_head(repo)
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
    _, c1 = get_head(repo)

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


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["merge", "feat"], MergeOptions(branch="feat")),
        (["merge", "-m", "msg", "feat"], MergeOptions(branch="feat", message="msg")),
        (["merge", "--message", "msg", "feat"], MergeOptions(branch="feat", message="msg")),
        (["merge", "--abort"], MergeOptions(abort=True)),
        (["merge"], MergeOptions()),
    ],
    ids=["branch", "short_message", "long_message", "abort", "bare"],
)
def test_merge_options_from_cli_forms(argv: list, expected: MergeOptions):
    """Every advertised form of 'merge' parses into the typed options the command runs with."""
    assert MergeOptions.from_namespace(build_parser().parse_args(argv)) == expected


def test_merge_abort_with_a_branch_is_a_usage_error(repo: Path, capsys: pytest.CaptureFixture):
    """Like git: --abort takes no arguments (exit 129), and nothing is merged or aborted."""
    capsys.readouterr()
    assert main(["merge", "--abort", "feat"]) == 129
    assert capsys.readouterr().err == "fatal: --abort expects no arguments\n"


def test_typed_options_direct_construction():
    """Verify that typed options objects can be directly instantiated and used with run()."""
    diff_opts = DiffOptions(cached=True, numstat=True, paths=["a.txt"])
    assert diff_opts.cached is True
    assert diff_opts.numstat is True
    assert diff_opts.paths == ["a.txt"]

    checkout_opts = CheckoutOptions(target="main", start_point="HEAD", branch=True, force=True)
    assert checkout_opts.target == "main"
    assert checkout_opts.start_point == "HEAD"
    assert checkout_opts.branch is True
    assert checkout_opts.force is True

    branch_opts = BranchOptions(name="feat", delete=True, force=True)
    assert branch_opts.name == "feat"
    assert branch_opts.delete is True
    assert branch_opts.force is True

    init_opts = InitOptions(directory="/tmp/repo")
    assert init_opts.directory == "/tmp/repo"

    add_opts = AddOptions(paths=["file.txt", "dir/"])
    assert add_opts.paths == ["file.txt", "dir/"]

    commit_opts = CommitOptions(message="initial commit", author="A <a@b.com>", date="1234567890 +0000")
    assert commit_opts.message == "initial commit"
    assert commit_opts.author == "A <a@b.com>"
    assert commit_opts.date == "1234567890 +0000"

    log_opts = LogOptions(revision="HEAD", oneline=True, max_count=5, first_parent=True)
    assert log_opts.revision == "HEAD"
    assert log_opts.oneline is True
    assert log_opts.max_count == 5
    assert log_opts.first_parent is True

    merge_opts = MergeOptions(branch="dev")
    assert merge_opts.branch == "dev"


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
