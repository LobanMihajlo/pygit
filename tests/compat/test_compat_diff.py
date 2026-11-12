"""
Bilateral compatibility tests for Myers Diff against native Git (DD Section 3.5.2 & 6.2).
Verifies that pygit compute_numstat matches native 'git diff --no-index --numstat --minimal'.
"""

import subprocess
from pathlib import Path
import pytest

from pygit.algo.diff import (
    compute_numstat,
    myers_diff,
    split_lines,
)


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
