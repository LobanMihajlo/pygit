"""
Bilateral compatibility tests for Myers Diff and 'pygit diff' against native Git (DD Section 3.5.2 & 6.2).
"""

import argparse
import os
from pathlib import Path
import subprocess
import pytest

from pygit.algo.diff import (
    compute_numstat,
    myers_diff,
    split_lines,
)
from pygit.cli import main
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.diff import DiffCommand


def _commit(repo: Path, message: str) -> str:
    """Helper to commit staged files."""
    CommitCommand.run(
        argparse.Namespace(
            message=message,
            author="Compat Tester <tester@compat.com>",
            date=None,
        )
    )
    from pygit.core.refs import get_head
    _, commit_sha = get_head(repo)
    assert commit_sha is not None
    return commit_sha


def _run_git_numstat(path_a: Path, path_b: Path) -> tuple[int, int]:
    """Run native git diff --no-index --numstat --minimal and parse additions/deletions."""
    proc = subprocess.run(
        ["git", "diff", "--no-index", "--numstat", "--minimal", str(path_a), str(path_b)],
        capture_output=True,
        text=True,
    )
    # git diff --no-index returns 1 when differences are found, 0 when identical
    assert proc.returncode in (0, 1), f"git diff failed: {proc.stderr}"

    stdout = proc.stdout.strip()
    if not stdout:
        return 0, 0

    parts = stdout.split()
    assert len(parts) >= 2, f"Unexpected numstat output: {stdout}"
    return int(parts[0]), int(parts[1])


def _run_native_git_diff(repo: Path, args: list[str]) -> str:
    """Run native git diff in the repo directory."""
    proc = subprocess.run(
        ["git", "diff"] + args,
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert proc.returncode in (0, 1), f"git diff failed: {proc.stderr}"
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# File-Level Algorithm Parity (git diff --no-index)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "content_a, content_b",
    [
        (b"", b""),
        (b"hello\nworld\n", b"hello\nworld\n"),
        (b"", b"new line 1\nnew line 2\n"),
        (b"old line 1\nold line 2\n", b""),
        (b"A\nB\nC\nA\nB\nB\nA\n", b"C\nB\nA\nB\nA\nC\n"),  # Myers paper example
        (b"def foo():\n    return 42\n", b"def foo():\n    # docstring\n    return 42\n"),
        (b"one\ntwo\nthree\nfour\n", b"one\ntwo changed\nthree\nfour changed\nfive\n"),
        (b"prefix\n" * 50 + b"mid_old\n" + b"suffix\n" * 50, b"prefix\n" * 50 + b"mid_new\n" + b"suffix\n" * 50),
    ],
)
def test_compat_numstat_parity(tmp_path: Path, content_a: bytes, content_b: bytes):
    """PyGit compute_numstat must strictly match native git diff --numstat."""
    file_a = tmp_path / "file_a.txt"
    file_b = tmp_path / "file_b.txt"

    file_a.write_bytes(content_a)
    file_b.write_bytes(content_b)

    git_add, git_del = _run_git_numstat(file_a, file_b)

    lines_a = split_lines(content_a)
    lines_b = split_lines(content_b)
    edits = myers_diff(lines_a, lines_b)
    pygit_add, pygit_del = compute_numstat(edits)

    assert (pygit_add, pygit_del) == (git_add, git_del)


# ---------------------------------------------------------------------------
# Repository CLI Parity (pygit diff vs git diff)
# ---------------------------------------------------------------------------

def test_compat_unstaged_diff_numstat(compat_repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff --numstat strictly matches native git diff --numstat."""
    repo = compat_repo

    f1 = repo / "file1.txt"
    f2 = repo / "file2.txt"

    f1.write_text("line 1\nline 2\nline 3\n")
    f2.write_text("alpha\nbeta\ngamma\n")
    AddCommand.run(argparse.Namespace(paths=["file1.txt", "file2.txt"]))
    _commit(repo, "commit 1")

    # Modify f1, modify f2
    f1.write_text("line 1\nline 2 modified\nline 3\nline 4\n")
    f2.write_text("alpha\ngamma\n")

    capsys.readouterr()

    DiffCommand.run(argparse.Namespace(cached=False, numstat=True, paths=[]))
    pygit_out = capsys.readouterr().out.strip()

    git_out = _run_native_git_diff(repo, ["--numstat"])
    assert pygit_out == git_out


def test_compat_staged_diff_numstat(compat_repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff --cached --numstat matches native git diff --cached --numstat."""
    repo = compat_repo

    f1 = repo / "init.py"
    f1.write_text("# Initial\n")
    AddCommand.run(argparse.Namespace(paths=["init.py"]))
    _commit(repo, "commit 1")

    # Stage modifications
    f1.write_text("# Initial\n# Added staged comment\ndef main(): pass\n")
    f2 = repo / "new.txt"
    f2.write_text("added file\n")
    AddCommand.run(argparse.Namespace(paths=["init.py", "new.txt"]))

    capsys.readouterr()

    DiffCommand.run(argparse.Namespace(cached=True, numstat=True, paths=[]))
    pygit_out = capsys.readouterr().out.strip()

    git_out = _run_native_git_diff(repo, ["--cached", "--numstat"])
    assert pygit_out == git_out


def test_compat_revision_diff_numstat(compat_repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff <c1> <c2> --numstat matches native git diff <c1> <c2> --numstat."""
    repo = compat_repo

    f = repo / "source.txt"
    f.write_text("v1 line 1\nv1 line 2\n")
    AddCommand.run(argparse.Namespace(paths=["source.txt"]))
    c1 = _commit(repo, "c1")

    f.write_text("v1 line 1\nv2 line 2 modified\nv2 line 3 added\n")
    AddCommand.run(argparse.Namespace(paths=["source.txt"]))
    c2 = _commit(repo, "c2")

    capsys.readouterr()

    DiffCommand.run(argparse.Namespace(cached=False, numstat=True, paths=[c1, c2]))
    pygit_out = capsys.readouterr().out.strip()

    git_out = _run_native_git_diff(repo, [c1, c2, "--numstat"])
    assert pygit_out == git_out


GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _pygit_and_git_diff(repo: Path, capsysbinary, cached: bool = False) -> tuple[bytes, bytes]:
    """Run pygit diff and native git diff on the same state; return both outputs as raw bytes."""
    args = ["diff"] + (["--cached"] if cached else [])
    capsysbinary.readouterr()
    assert main(args) == 0
    pygit_out = capsysbinary.readouterr().out
    git = subprocess.run(["git"] + args, cwd=repo, env=GIT_ENV, capture_output=True, check=True)
    return pygit_out, git.stdout


def test_unified_diff_lone_cr_is_not_a_line_break(compat_repo: Path, capsysbinary):
    """git splits lines on LF only; a bare CR inside a line must not create a new line."""
    f = compat_repo / "f.txt"
    f.write_bytes(b"one\rtwo\nthree\n")
    AddCommand.run(argparse.Namespace(paths=["f.txt"]))
    _commit(compat_repo, "c1")
    f.write_bytes(b"one\rtwo\nTHREE\n")
    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=False)
    assert pygit_out == git_out


def test_unified_diff_reports_mode_change(compat_repo: Path, capsysbinary):
    """chmod +x on a tracked file: git diff prints 'old mode'/'new mode'; pygit diff must match."""
    f = compat_repo / "run.sh"
    f.write_text("echo hi\n")
    f.chmod(0o644)
    AddCommand.run(argparse.Namespace(paths=["run.sh"]))
    _commit(compat_repo, "c1")
    f.chmod(0o755)
    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=False)
    assert pygit_out == git_out


def test_unified_diff_new_and_deleted_file_headers(compat_repo: Path, capsysbinary):
    """Header lines for added, deleted and added-binary files must match git byte for byte."""
    (compat_repo / "base.txt").write_text("base\n")
    AddCommand.run(argparse.Namespace(paths=["base.txt"]))
    _commit(compat_repo, "c1")
    (compat_repo / "added.txt").write_text("hello\n")
    (compat_repo / "added.bin").write_bytes(b"\x00\x01bin")
    (compat_repo / "base.txt").unlink()
    AddCommand.run(argparse.Namespace(paths=["added.txt", "added.bin", "base.txt"]))
    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=True)
    assert pygit_out == git_out


def test_diff_single_revision_compares_with_worktree(compat_repo: Path, capsys):
    """diff HEAD (one revision) compares HEAD with the working tree."""
    f = compat_repo / "f.txt"
    f.write_text("one\n")
    assert main(["add", "f.txt"]) == 0
    _commit(compat_repo, "c1")
    f.write_text("two\n")
    assert main(["add", "f.txt"]) == 0
    capsys.readouterr()

    assert main(["diff", "--numstat", "HEAD"]) == 0
    assert capsys.readouterr().out == "1\t1\tf.txt\n"


def test_diff_single_revision_full_output_matches_git(compat_repo: Path, capsysbinary):
    """diff HEAD matches native git byte for byte against the worktree."""
    f = compat_repo / "f.txt"
    f.write_text("one\n")
    assert main(["add", "f.txt"]) == 0
    _commit(compat_repo, "c1")
    f.write_text("two\n")
    assert main(["add", "f.txt"]) == 0
    f.write_text("three\n")

    capsysbinary.readouterr()
    assert main(["diff", "HEAD"]) == 0
    pygit_out = capsysbinary.readouterr().out
    git = subprocess.run(["git", "diff", "HEAD"], cwd=compat_repo, env=GIT_ENV, capture_output=True, check=True)
    assert pygit_out == git.stdout


def test_diff_rejects_ambiguous_or_bad_revision(compat_repo: Path, capsys):
    """An unknown revision name must be rejected with fatal ambiguous argument error."""
    f = compat_repo / "f.txt"
    f.write_text("one\n")
    assert main(["add", "f.txt"]) == 0
    _commit(compat_repo, "c1")

    assert main(["diff", "badrev", "HEAD"]) == 128
    assert "fatal: ambiguous argument 'badrev'" in capsys.readouterr().err

    assert main(["diff", "nonexistent_file"]) == 128
    assert "fatal: ambiguous argument 'nonexistent_file'" in capsys.readouterr().err


def test_compat_unified_diff_pure_insertion_and_deletion_hunk_headers(compat_repo: Path, capsysbinary):
    """diff --cached matches git byte for byte on pure insertion (@@ -0,0 +1,2 @@) and deletion (@@ -1,2 +0,0 @@)."""
    # 1. Pure insertion
    f_new = compat_repo / "new.txt"
    f_new.write_text("line 1\nline 2\n")
    assert main(["add", "new.txt"]) == 0

    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=True)
    assert pygit_out == git_out
    assert b"@@ -0,0 +1,2 @@\n" in pygit_out

    _commit(compat_repo, "commit new file")

    # 2. Pure deletion
    f_new.unlink()
    assert main(["add", "new.txt"]) == 0

    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=True)
    assert pygit_out == git_out
    assert b"@@ -1,2 +0,0 @@\n" in pygit_out
