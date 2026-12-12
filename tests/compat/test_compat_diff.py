"""
Bilateral compatibility tests for Myers Diff and 'pygit diff' against native Git (DD Section 3.5.2 & 6.2).
"""

import argparse
import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess

from hypothesis import assume, example, given, settings, strategies as st
import pytest

from pygit.algo.diff import (
    Delete,
    Insert,
    compute_numstat,
    format_unified_diff,
    generate_unified_hunks,
    myers_diff,
    split_lines,
)
from pygit.cli import main
from generators import draws, share
from pygit.core.commands.add import AddCommand
from helpers import commit_all, commit_staged, write_files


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
    commit_staged(repo, "commit 1")

    # Modify f1, modify f2
    f1.write_text("line 1\nline 2 modified\nline 3\nline 4\n")
    f2.write_text("alpha\ngamma\n")

    capsys.readouterr()

    assert main(["diff", "--numstat"]) == 0
    pygit_out = capsys.readouterr().out.strip()

    git_out = _run_native_git_diff(repo, ["--numstat"])
    assert pygit_out == git_out


def test_compat_staged_diff_numstat(compat_repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff --cached --numstat matches native git diff --cached --numstat."""
    repo = compat_repo

    f1 = repo / "init.py"
    f1.write_text("# Initial\n")
    AddCommand.run(argparse.Namespace(paths=["init.py"]))
    commit_staged(repo, "commit 1")

    # Stage modifications
    f1.write_text("# Initial\n# Added staged comment\ndef main(): pass\n")
    f2 = repo / "new.txt"
    f2.write_text("added file\n")
    AddCommand.run(argparse.Namespace(paths=["init.py", "new.txt"]))

    capsys.readouterr()

    assert main(["diff", "--cached", "--numstat"]) == 0
    pygit_out = capsys.readouterr().out.strip()

    git_out = _run_native_git_diff(repo, ["--cached", "--numstat"])
    assert pygit_out == git_out


def test_compat_revision_diff_numstat(compat_repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff <c1> <c2> --numstat matches native git diff <c1> <c2> --numstat."""
    repo = compat_repo

    f = repo / "source.txt"
    f.write_text("v1 line 1\nv1 line 2\n")
    AddCommand.run(argparse.Namespace(paths=["source.txt"]))
    c1 = commit_staged(repo, "c1")

    f.write_text("v1 line 1\nv2 line 2 modified\nv2 line 3 added\n")
    AddCommand.run(argparse.Namespace(paths=["source.txt"]))
    c2 = commit_staged(repo, "c2")

    capsys.readouterr()

    assert main(["diff", "--numstat", c1, c2]) == 0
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


def _hunks_of_pygit_and_git(tmp_path: Path, a: bytes, b: bytes, context: int | None,
                            minimal: bool = False) -> tuple[str, str]:
    """
    The hunks (from the first '@@' on) of pygit's unified diff of a and b and of
    `git diff --no-index`. context=None is pygit's default context (what `pygit diff`
    uses) against git's default; a number is passed as context_lines and as -U.
    No line repeats within a file, so git cannot slide a change along equal lines (which
    pygit does not do); where several diffs are equally short, both choose the same one
    as they search alike (myers_diff follows git's xdiff).
    """
    hunks = generate_unified_hunks(myers_diff(split_lines(a), split_lines(b)),
                                   **({} if context is None else {"context_lines": context}))
    ours = format_unified_diff("f", "f", hunks)
    (tmp_path / "a").write_bytes(a)
    (tmp_path / "b").write_bytes(b)
    git = subprocess.run(
        ["git", "diff", "--no-index", "--no-color", *(["--minimal"] if minimal else []),
         *([] if context is None else [f"-U{context}"]), "a", "b"],
        cwd=tmp_path, env=GIT_ENV, capture_output=True, text=True,
    )
    assert git.returncode == 1  # the files differ
    return ours[ours.index("@@"):], git.stdout[git.stdout.index("@@"):]


# Files without a repeated line, from a few tokens: two files share many lines in
# another order, so many diffs have several shortest edit scripts to choose from.
TOKENS = [f"{c}\n".encode() for c in "01234abcde"]  # a letter line is also a function context


@settings(max_examples=150, deadline=None)
@given(a=st.permutations(TOKENS).flatmap(lambda p: st.integers(0, 10).map(lambda n: p[:n])),
       b=st.permutations(TOKENS).flatmap(lambda p: st.integers(0, 10).map(lambda n: p[:n])))
@example(a=[b"1\n", b"2\n"], b=[b"2\n", b"1\n"])
def test_generated_diff_chooses_the_edit_script_git_chooses(tmp_path_factory, a: list[bytes], b: list[bytes]):
    """Equally short edit scripts: pygit prints the hunks `git diff` prints, so it
    picks git's script among them (DD Section 5.1; files where git would slide a
    change are a known limitation, so no line repeats here)."""
    assume(a != b)
    ours, git = _hunks_of_pygit_and_git(tmp_path_factory.mktemp("diff"), b"".join(a), b"".join(b), None)

    assert ours == git


def _git_could_slide(lines: list[bytes], changed: list[bool]) -> bool:
    """Whether a run of changed lines could move one line along equal lines (its last
    line equals the line before it, or its first the line after it). git's xdiff moves
    such a run after its search (pygit does not); a run that cannot move stays put."""
    start = None
    for i, flag in enumerate(changed + [False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if (start > 0 and lines[start - 1] == lines[i - 1]) or (i < len(lines) and lines[start] == lines[i]):
                return True
            start = None
    return False


@settings(max_examples=200, deadline=None)
@given(a=st.lists(st.sampled_from([b"0\n", b"1\n", b"2\n"]), max_size=22),
       b=st.lists(st.sampled_from([b"0\n", b"1\n", b"2\n"]), max_size=22))
@example(a=[b"0\n", b"0\n", b"0\n", b"0\n", b"0\n", b"1\n", b"0\n", b"1\n", b"1\n", b"0\n", b"0\n",
            b"0\n", b"1\n", b"1\n", b"0\n", b"1\n", b"0\n", b"0\n", b"0\n", b"1\n", b"1\n"],
         b=[b"1\n", b"0\n"])
@example(a=[b"0\n", b"1\n", b"1\n", b"0\n", b"0\n"], b=[b"1\n", b"0\n"])  # a 0 of a matches only b's suffix
@example(a=[b"1\n", b"0\n", b"0\n", b"0\n", b"2\n"], b=[b"0\n", b"1\n"])  # the backward search's tie decides
@example(a=[b"1\n", b"0\n"], b=[b"0\n", b"0\n", b"1\n", b"1\n", b"0\n", b"0\n"])  # the forward search's range shrinks at b's end
def test_generated_diff_of_repeated_lines_chooses_like_git(tmp_path_factory, a: list[bytes], b: list[bytes]):
    """
    Files of repeated lines have many equally short edit scripts. Where none of pygit's
    changes could slide (git would move it, a known limitation), git's search is the
    whole answer, and `git diff --minimal` must print pygit's hunks: the same search
    (DD Section 5.1) makes the same choice. Without --minimal, git leaves frequent lines
    out of its search, which can change its choice; pygit's diff is always minimal.
    """
    edits = myers_diff(a, b)
    changed_a = [False] * len(a)
    changed_b = [False] * len(b)
    for edit in edits:
        if isinstance(edit, Delete):
            changed_a[edit.a_idx] = True
        elif isinstance(edit, Insert):
            changed_b[edit.b_idx] = True
    assume(a != b and not _git_could_slide(a, changed_a) and not _git_could_slide(b, changed_b))

    ours, git = _hunks_of_pygit_and_git(tmp_path_factory.mktemp("diff"), b"".join(a), b"".join(b), None, minimal=True)

    assert ours == git


def _numbered(lines: range) -> bytes:
    """Lines that start with a letter: each one is a function context (DD Section 5.1),
    so every hunk header also names the line just before the hunk ('@@ -4,2 +3,0 @@ line 3')."""
    return b"".join(f"line {i}\n".encode() for i in lines)


@pytest.mark.parametrize("gap", [5, 6, 7], ids=lambda g: f"{g}_lines_between")
def test_hunk_context_and_joining_match_git(tmp_path: Path, gap: int):
    """
    Default context: 3 lines around a change, cut at the file's ends. Two changes are one
    hunk when at most 6 (2 x 3) unchanged lines lie between them, and two hunks when 7.
    """
    a = _numbered(range(1, 41))
    b = a.replace(b"\nline 10\n", b"\nchanged 10\n").replace(
        f"\nline {11 + gap}\n".encode(), f"\nchanged {11 + gap}\n".encode())

    ours, git = _hunks_of_pygit_and_git(tmp_path, a, b, context=None)

    assert ours == git
    assert ours.count("@@ -") == (1 if gap <= 6 else 2)


@pytest.mark.parametrize(("a", "b"), [
    pytest.param(_numbered(range(1, 9)), _numbered(range(1, 5)) + b"new\n" + _numbered(range(5, 9)),
                 id="insertion_inside"),
    pytest.param(_numbered(range(1, 9)), b"new\n" + _numbered(range(1, 9)), id="insertion_at_the_start"),
    pytest.param(_numbered(range(1, 9)), _numbered(range(1, 9)) + b"new\n", id="insertion_at_the_end"),
    pytest.param(_numbered(range(1, 9)), _numbered(range(1, 4)) + _numbered(range(6, 9)), id="deletion_inside"),
    pytest.param(_numbered(range(1, 9)), _numbered(range(3, 9)), id="deletion_at_the_start"),
])
def test_hunks_without_context_match_git(tmp_path: Path, a: bytes, b: bytes):
    """
    With no context lines a hunk can hold only added or only deleted lines; its header
    then names the line before the change on the side that has none (git diff -U0).
    """
    ours, git = _hunks_of_pygit_and_git(tmp_path, a, b, context=0)

    assert ours == git


# Lines of every kind the function-context rule (DD Section 5.1) tells apart; each
# line is unique (a number is appended), so git has no change to slide.
LINE_KINDS = [b"def f", b"    body", b"\tindented", b"_private", b"$var", b"7 digit", b"\xc3\xa9t\xc3\xa9",
              b"Long" + b"x" * 74 + b"\xc3\xa9", b"", b"}", b"Trailing \t"]


@st.composite
def _file_and_edit(draw):
    kinds = draw(st.lists(st.sampled_from(LINE_KINDS), min_size=1, max_size=40))
    # a blank line is i spaces: blank or all spaces, still unique (only one is empty)
    a = [kind + f" {i}  \n".encode() if kind else b" " * i + b"\n" for i, kind in enumerate(kinds)]
    b = list(a)
    for _ in range(draw(st.integers(1, 4))):  # a few changes, so a diff may have several hunks
        at = draw(st.integers(0, len(b)))
        what = draw(st.sampled_from(["insert", "delete", "replace"]))
        new = draw(st.sampled_from(LINE_KINDS)) + f" new{at}{what}\n".encode()
        if what == "insert" or not b[at:]:
            b.insert(at, new)
        elif what == "delete":
            del b[at]
        else:
            b[at] = new
    return b"".join(a), b"".join(b)


@settings(max_examples=150, deadline=None)
@given(files=_file_and_edit(), context=st.sampled_from([None, 0, 1, 2]))
def test_generated_hunk_headers_name_the_function_like_git(tmp_path_factory, files, context):
    """
    Each hunk header names the nearest line before the hunk that starts with an ASCII
    letter, '_' or '$', cut to 80 bytes and stripped of trailing blanks (DD Section 5.1),
    with git's default rule: the whole hunks, headers included, equal git's for any
    context width.
    """
    a, b = files
    assume(a != b)

    ours, git = _hunks_of_pygit_and_git(tmp_path_factory.mktemp("diff"), a, b, context)

    assert ours == git


@pytest.mark.parametrize(("before", "header"), [
    pytest.param(b"f" + b"x" * 78 + b"  \n", b"f" + b"x" * 78, id="cut_to_80_bytes_then_trimmed"),
    pytest.param(b"def f():\t \x0b\x0c\r\n", b"def f():\t \x0b\x0c", id="vertical_tab_and_form_feed_stay"),
    pytest.param(b"h" + "é".encode() * 50 + b"\n", b"h" + "é".encode() * 39, id="split_character_dropped"),
    pytest.param(b"hab\xffcd\n", b"hab", id="ends_before_an_invalid_byte"),
    pytest.param(b"x  \xff\n", b"x  ", id="blanks_before_an_invalid_byte_stay"),
    pytest.param("x\uffffy\n".encode(), b"x", id="ends_before_u_ffff"),
    pytest.param("x\U0001fffey\n".encode(), "x\U0001fffey".encode(), id="u_1fffe_is_utf8_here"),
    pytest.param("été\n".encode(), b"", id="non_ascii_letter_is_no_function"),
])
def test_diff_hunk_header_function_context_like_git(compat_repo: Path, capsysbinary, before: bytes, header: bytes):
    """
    `pygit diff` prints the function context git prints (DD Section 5.1), down to git's
    byte-level edges: the 80-byte cut comes before the trim, only space, tab, CR and LF
    are trimmed, and the context ends before a byte git does not read as UTF-8 (one a
    cut split, an invalid byte, U+FFFE/U+FFFF), with the blanks before it kept.
    """
    f = compat_repo / "f.txt"
    f.write_bytes(before + b"1\n2\n3\n4\n5\n")
    AddCommand.run(argparse.Namespace(paths=["f.txt"]))
    f.write_bytes(before + b"1\n2\n3\n4\nX\n")

    ours, git = _pygit_and_git_diff(compat_repo, capsysbinary, cached=False)

    assert ours == git
    assert ours[ours.index(b"@@"):].split(b"\n", 1)[0] == b"@@ -3,4 +3,4 @@" + (b" " + header if header else b"")


def test_unified_diff_lone_cr_is_not_a_line_break(compat_repo: Path, capsysbinary):
    """git splits lines on LF only; a bare CR inside a line must not create a new line."""
    f = compat_repo / "f.txt"
    f.write_bytes(b"one\rtwo\nthree\n")
    AddCommand.run(argparse.Namespace(paths=["f.txt"]))
    commit_staged(compat_repo, "c1")
    f.write_bytes(b"one\rtwo\nTHREE\n")
    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=False)
    assert pygit_out == git_out


def _nul_at(at: int, first: bytes = b"1") -> bytes:
    """Lines of text, the first one `first`, with a NUL byte at offset `at` and a line after it."""
    head = first + b"\n"
    data = head + b"a\n" * ((at - len(head)) // 2) + b"a" * ((at - len(head)) % 2) + b"\0\nend\n"
    assert data.index(b"\0") == at
    return data


# git's one rule for binary: a NUL byte in the first 8,000 bytes. Text in any other
# encoding (Latin-1, CP1251, bytes that are not UTF-8) is text: it gets a patch.
TEXT_OR_BINARY_CASES = [
    pytest.param(b"caf\xe9\nna\xefve\n", b"caf\xe9\nna\xefve!\n", id="latin1"),
    pytest.param("привіт\nсвіт\n".encode("cp1251"), "привіт\nмир\n".encode("cp1251"), id="cp1251"),
    pytest.param(b"\xff\xfe\n", b"\xff\n", id="bytes_that_are_not_utf8"),
    pytest.param(_nul_at(7999), _nul_at(7999, b"X"), id="nul_at_7999_is_binary"),
    pytest.param(_nul_at(8000), _nul_at(8000, b"X"), id="nul_at_8000_is_text"),
    pytest.param(_nul_at(8000), _nul_at(7999), id="text_becomes_binary"),
    pytest.param(_nul_at(7999), _nul_at(8000), id="binary_becomes_text"),
]


@pytest.mark.parametrize("args", [[], ["--numstat"]], ids=["patch", "numstat"])
@pytest.mark.parametrize(("old", "new"), TEXT_OR_BINARY_CASES)
def test_diff_tells_text_from_binary_like_git(compat_repo: Path, capsysbinary, old: bytes, new: bytes,
                                               args: list[str]):
    (compat_repo / "f").write_bytes(old)
    assert main(["add", "f"]) == 0
    commit_staged(compat_repo, "old")
    (compat_repo / "f").write_bytes(new)

    capsysbinary.readouterr()
    assert main(["diff", *args]) == 0
    pygit_out = capsysbinary.readouterr().out
    git = subprocess.run(["git", "diff", *args], cwd=compat_repo, env=GIT_ENV, capture_output=True, check=True)

    assert pygit_out == git.stdout


def test_unified_diff_reports_mode_change(compat_repo: Path, capsysbinary):
    """chmod +x on a tracked file: git diff prints 'old mode'/'new mode'; pygit diff must match."""
    f = compat_repo / "run.sh"
    f.write_text("echo hi\n")
    f.chmod(0o644)
    AddCommand.run(argparse.Namespace(paths=["run.sh"]))
    commit_staged(compat_repo, "c1")
    f.chmod(0o755)
    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=False)
    assert pygit_out == git_out


def test_unified_diff_new_and_deleted_file_headers(compat_repo: Path, capsysbinary):
    """Header lines for added, deleted and added-binary files must match git byte for byte."""
    (compat_repo / "base.txt").write_text("base\n")
    AddCommand.run(argparse.Namespace(paths=["base.txt"]))
    commit_staged(compat_repo, "c1")
    (compat_repo / "added.txt").write_text("hello\n")
    (compat_repo / "added.bin").write_bytes(b"\x00\x01bin")
    (compat_repo / "base.txt").unlink()
    AddCommand.run(argparse.Namespace(paths=["added.txt", "added.bin", "base.txt"]))
    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=True)
    assert pygit_out == git_out


def test_diff_single_revision_full_output_matches_git(compat_repo: Path, capsysbinary):
    """diff HEAD matches native git byte for byte against the worktree."""
    f = compat_repo / "f.txt"
    f.write_text("one\n")
    assert main(["add", "f.txt"]) == 0
    commit_staged(compat_repo, "c1")
    f.write_text("two\n")
    assert main(["add", "f.txt"]) == 0
    f.write_text("three\n")

    capsysbinary.readouterr()
    assert main(["diff", "HEAD"]) == 0
    pygit_out = capsysbinary.readouterr().out
    git = subprocess.run(["git", "diff", "HEAD"], cwd=compat_repo, env=GIT_ENV, capture_output=True, check=True)
    assert pygit_out == git.stdout


def test_compat_unified_diff_pure_insertion_and_deletion_hunk_headers(compat_repo: Path, capsysbinary):
    """diff --cached matches git byte for byte on pure insertion (@@ -0,0 +1,2 @@) and deletion (@@ -1,2 +0,0 @@)."""
    # 1. Pure insertion
    f_new = compat_repo / "new.txt"
    f_new.write_text("line 1\nline 2\n")
    assert main(["add", "new.txt"]) == 0

    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=True)
    assert pygit_out == git_out
    assert b"@@ -0,0 +1,2 @@\n" in pygit_out

    commit_staged(compat_repo, "commit new file")

    # 2. Pure deletion
    f_new.unlink()
    assert main(["add", "new.txt"]) == 0

    pygit_out, git_out = _pygit_and_git_diff(compat_repo, capsysbinary, cached=True)
    assert pygit_out == git_out
    assert b"@@ -1,2 +0,0 @@\n" in pygit_out


# ---------------------------------------------------------------------------
# Worktree states x diff forms, compared with git: exit code and output in full
# ---------------------------------------------------------------------------

def _base(repo: Path) -> None:
    """a.txt, b.txt, bin (binary) and link (symlink to 'a.txt') committed; then a.txt is
    edited, so a file before the case's path always has a patch of its own (git prints it
    even when a later path fails)."""
    (repo / "a.txt").write_text("1\n")
    (repo / "b.txt").write_text("2\n")
    (repo / "bin").write_bytes(b"\x00\x01\x02")
    os.symlink("a.txt", repo / "link")
    assert main(["add", "."]) == 0
    commit_staged(repo, "base")
    (repo / "a.txt").write_text("A\n")


def _dir_replaces_file(repo: Path):
    (repo / "b.txt").unlink()
    (repo / "b.txt").mkdir()
    (repo / "b.txt" / "inner").write_text("x\n")


def _file_becomes_symlink(repo: Path):
    (repo / "b.txt").unlink()
    os.symlink("target", repo / "b.txt")


def _symlink_becomes_file_same_content(repo: Path):
    """The file holds the old link target: same blob, only the type changes."""
    (repo / "link").unlink()
    (repo / "link").write_text("a.txt")  # no newline, as a link target


def _binary_becomes_symlink(repo: Path):
    (repo / "bin").unlink()
    os.symlink("target", repo / "bin")


def _dir_becomes_symlink_to_the_same_files(repo: Path):
    """Tracked d/x; d is replaced by a symlink to a directory outside the repository
    that holds the same x. git never follows the link: d/x is deleted."""
    (repo / "d").mkdir()
    (repo / "d" / "x").write_text("x\n")
    assert main(["add", "d"]) == 0
    commit_staged(repo, "d")
    outside = repo.parent / "outside"
    outside.mkdir()
    (outside / "x").write_text("x\n")
    (repo / "d" / "x").unlink()
    (repo / "d").rmdir()
    os.symlink(outside, repo / "d")


def _staged(prepare):
    def run(repo: Path):
        prepare(repo)
        assert main(["add", "."]) == 0
    return run


def _unreadable_file(repo: Path):
    path = repo / "b.txt"
    path.write_text("changed\n")
    path.chmod(0)
    return lambda: path.chmod(0o644)


def _blob_missing(repo: Path):
    """b.txt deleted on disk and its blob gone from the object store."""
    (repo / "b.txt").unlink()
    obj = repo / ".pygit" / "objects" / "0c" / "fbf08886fca9a91cb753ec8734c84fcbe52c9f"  # blob "2\n"
    saved = obj.read_bytes()
    obj.unlink()
    return lambda: obj.write_bytes(saved)  # git fsck (run on every test repo) needs it back


def _broken_branch(repo: Path):
    """HEAD's branch holds no SHA: git's diff --cached compares the index with the empty tree."""
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    saved = ref.read_bytes()
    ref.write_text("garbage\n")
    return lambda: ref.write_bytes(saved)  # git fsck (run on every test repo) refuses a broken ref


def _conflict(repo: Path):
    """b.txt in conflict after a merge: the index has stages 1-3 for it and no stage 0.
    `diff HEAD` still reads it from the disk (the index tracks it), conflict markers too."""
    assert main(["checkout", "-b", "side"]) == 0
    (repo / "b.txt").write_text("side\n")
    assert main(["add", "b.txt"]) == 0
    commit_staged(repo, "side")
    assert main(["checkout", "main"]) == 0
    (repo / "b.txt").write_text("main\n")
    assert main(["add", "b.txt"]) == 0
    commit_staged(repo, "main")
    assert main(["merge", "side"]) == 1


def _deletion_staged_then_recreated(content: str):
    """Bug 37: b.txt deleted and the deletion staged, then a new b.txt (untracked)."""
    def run(repo: Path):
        (repo / "b.txt").unlink()
        assert main(["add", "b.txt"]) == 0
        (repo / "b.txt").write_text(content)
    return run


DIFF_CASES = [
    pytest.param(_deletion_staged_then_recreated("2\n"), ["HEAD"], id="staged_deletion_same_content-head"),
    pytest.param(_deletion_staged_then_recreated("2\n"), ["--numstat", "HEAD"],
                 id="staged_deletion_same_content-numstat"),
    pytest.param(_deletion_staged_then_recreated("other\n"), ["HEAD"], id="staged_deletion_other_content-head"),
    pytest.param(_deletion_staged_then_recreated("other\n"), ["--numstat", "HEAD"],
                 id="staged_deletion_other_content-numstat"),
    pytest.param(_conflict, ["HEAD"], id="conflict-head"),
    pytest.param(_conflict, ["--numstat", "HEAD"], id="conflict-numstat"),
    pytest.param(_dir_replaces_file, [], id="dir_replaces_file-worktree"),
    pytest.param(_dir_replaces_file, ["HEAD"], id="dir_replaces_file-head"),
    pytest.param(_file_becomes_symlink, [], id="file_becomes_symlink-worktree"),
    pytest.param(_file_becomes_symlink, ["HEAD"], id="file_becomes_symlink-head"),
    pytest.param(_file_becomes_symlink, ["--numstat"], id="file_becomes_symlink-numstat"),
    pytest.param(_staged(_file_becomes_symlink), ["--cached"], id="file_becomes_symlink-cached"),
    pytest.param(_staged(_file_becomes_symlink), ["HEAD", "HEAD"], id="no_change_between_same_commit"),
    pytest.param(_symlink_becomes_file_same_content, [], id="symlink_becomes_file-worktree"),
    pytest.param(_symlink_becomes_file_same_content, ["--numstat"], id="symlink_becomes_file-numstat"),
    pytest.param(_staged(_binary_becomes_symlink), ["--cached"], id="binary_becomes_symlink-cached"),
    pytest.param(_staged(_binary_becomes_symlink), ["--cached", "--numstat"], id="binary_becomes_symlink-numstat"),
    pytest.param(_dir_becomes_symlink_to_the_same_files, [], id="path_beyond_symlink-worktree"),
    pytest.param(_dir_becomes_symlink_to_the_same_files, ["HEAD"], id="path_beyond_symlink-head"),
    pytest.param(_dir_becomes_symlink_to_the_same_files, ["--numstat"], id="path_beyond_symlink-numstat"),
    pytest.param(_unreadable_file, [], id="unreadable_file-worktree",
                 marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")),
    pytest.param(_unreadable_file, ["HEAD"], id="unreadable_file-head",
                 marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")),
    pytest.param(_blob_missing, [], id="blob_missing-worktree"),
    pytest.param(_blob_missing, ["HEAD"], id="blob_missing-head"),
    pytest.param(_blob_missing, ["--numstat"], id="blob_missing-numstat"),
    pytest.param(_broken_branch, ["--cached"], id="broken_branch-cached"),
]


@pytest.mark.parametrize(("prepare", "args"), DIFF_CASES)
def test_diff_of_a_worktree_state_matches_git(compat_repo: Path, capsysbinary, prepare, args: list[str]):
    _base(compat_repo)
    restore = prepare(compat_repo)
    try:
        capsysbinary.readouterr()
        code = main(["diff", *args])
        out = capsysbinary.readouterr().out

        git = subprocess.run(["git", "diff", *args], cwd=compat_repo, env=GIT_ENV, capture_output=True)
        assert (code, out) == (git.returncode, git.stdout)
    finally:
        if restore:
            restore()


# ---------------------------------------------------------------------------
# Argument forms: which comparison an argument list selects
# ---------------------------------------------------------------------------

def _args_repo(repo: Path) -> dict[str, str]:
    """c1 -> c2 on main, then a.txt and sub/f.txt edited and deleted.txt removed in the
    worktree; a branch 'both' at c1 has the name of the file sub/both, which no
    comparison changes. subx, edited too, begins with the name of the directory sub:
    the pathspec 'sub' names the directory, not every path that starts with it.
    Returns the names the argument lists use."""
    (repo / "sub").mkdir()
    (repo / "a.txt").write_text("1\n")
    (repo / "sub" / "f.txt").write_text("f\n")
    (repo / "sub" / "both").write_text("b\n")
    (repo / "subx").write_text("x\n")
    (repo / "deleted.txt").write_text("d\n")
    assert main(["add", "."]) == 0
    c1 = commit_staged(repo, "c1")
    assert main(["branch", "both"]) == 0
    (repo / "a.txt").write_text("2\n")
    assert main(["add", "a.txt"]) == 0
    c2 = commit_staged(repo, "c2")
    (repo / "a.txt").write_text("3\n")
    (repo / "sub" / "f.txt").write_text("g\n")
    (repo / "subx").write_text("y\n")
    (repo / "deleted.txt").unlink()
    tree = subprocess.run(["git", "rev-parse", f"{c1}^{{tree}}"], cwd=repo, env=GIT_ENV,
                          capture_output=True, text=True, check=True).stdout.strip()
    return {"c1": c1, "c2": c2, "t1": tree}


ARG_FORMS = [
    # (directory, arguments)
    pytest.param(".", [], id="worktree"),
    pytest.param(".", ["--cached"], id="cached"),
    pytest.param(".", ["HEAD"], id="revision"),
    pytest.param(".", ["--cached", "{c1}"], id="cached_against_revision"),
    pytest.param(".", ["{c1}", "{c2}"], id="two_revisions"),
    pytest.param(".", ["{t1}"], id="tree"),
    pytest.param(".", ["a.txt"], id="path"),
    pytest.param(".", ["sub"], id="directory"),
    pytest.param(".", ["."], id="dot"),
    pytest.param(".", ["HEAD", "a.txt"], id="revision_then_path"),
    pytest.param(".", ["--", "HEAD"], id="revision_name_as_path"),
    pytest.param(".", ["--", "deleted.txt"], id="missing_path_after_dashdash"),
    pytest.param(".", ["{c1}", "--", "deleted.txt"], id="revision_dashdash_path"),
    pytest.param("sub", ["f.txt"], id="subdir-path"),
    pytest.param("sub", ["."], id="subdir-dot"),
    pytest.param("sub", ["../a.txt"], id="subdir-parent_path"),
    pytest.param("sub", ["--numstat", "HEAD", "--", "."], id="subdir-numstat"),
    # a word that is a revision and names a file in the current directory: git refuses
    # to guess (128) unless '--' says which it is
    pytest.param(".", ["both"], id="revision_named_like_a_file_elsewhere"),
    pytest.param("sub", ["both"], id="subdir-revision_and_file"),
    pytest.param("sub", ["HEAD", "both"], id="subdir-second_word_revision_and_file"),
    pytest.param("sub", ["both", "--"], id="subdir-revision_and_file_before_dashdash"),
    pytest.param("sub", ["--", "both"], id="subdir-revision_and_file_after_dashdash"),
    # git reads an option anywhere before '--', but not after a path; after '--' every
    # word is a path
    pytest.param(".", ["HEAD", "--numstat"], id="option_after_a_revision"),
    pytest.param(".", ["{c1}", "--cached", "--numstat"], id="two_options_after_a_revision"),
    pytest.param(".", ["HEAD", "--staged"], id="alias_after_a_revision"),
    pytest.param(".", ["HEAD", "--bogus"], id="unknown_option_after_a_revision"),
    pytest.param(".", ["a.txt", "--numstat"], id="option_after_a_path"),
    pytest.param(".", ["HEAD", "a.txt", "--bogus"], id="unknown_option_after_a_path"),
    pytest.param(".", ["HEAD", "--", "--numstat"], id="option_name_as_a_path_after_dashdash"),
]


@pytest.mark.parametrize(("where", "args"), ARG_FORMS)
def test_diff_arguments_select_the_same_comparison_as_git(
        compat_repo: Path, capsysbinary, monkeypatch: pytest.MonkeyPatch, where: str, args: list[str]):
    """Argument paths are relative to the current directory; output paths stay relative
    to the repository root."""
    names = _args_repo(compat_repo)
    args = [a.format(**names) for a in args]
    cwd = compat_repo / where
    monkeypatch.chdir(cwd)
    capsysbinary.readouterr()

    code = main(["diff", *args])

    git = subprocess.run(["git", "diff", *args], cwd=cwd, env=GIT_ENV, capture_output=True)
    assert (code, capsysbinary.readouterr().out) == (git.returncode, git.stdout)


@pytest.mark.parametrize("path", ["notes~", "a^b", "x:y"], ids=["tilde", "caret", "colon"])
def test_a_path_that_looks_like_revision_syntax_is_a_path_like_git(repo: Path, capsysbinary, path: str):
    """'notes~' is revision syntax to git only if 'notes' names a revision; it does not,
    so both tools read it as the path of a tracked file and print its diff."""
    (repo / path).write_text("old\n")
    assert main(["add", path]) == 0
    assert main(["commit", "-m", "c", "--author", "A <a@example.com>", "--date", "1700000000 +0000"]) == 0
    (repo / path).write_text("new\n")
    capsysbinary.readouterr()
    assert main(["diff", path]) == 0
    git = subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", "diff", path], cwd=repo, capture_output=True)
    assert capsysbinary.readouterr().out == git.stdout
    assert git.stdout  # a real diff, not two empty outputs


# ---------------------------------------------------------------------------
# Generated states: HEAD, index and worktree drawn per path, every form of diff
# ---------------------------------------------------------------------------

STATE_PATHS = ["a", "b", "c/d", "é"]  # é: git quotes it in diff headers ("a/\303\251")
# A path's version in HEAD, in the index or on the disk: absent, two contents, executable, symlink.
VERSIONS = [None, ("file", b"one\n"), ("file", b"one\ntwo\nthree\n"), ("exec", b"one\n"), ("link", b"one"),
            # a change after more than 3 lines: its hunk header names the function context
            ("file", b"def f():\n1\n2\n3\n4\nold\n"), ("file", b"def f():\n1\n2\n3\n4\nnew\n")]
DIFF_FORMS = [[], ["--cached"], ["HEAD"], ["--numstat"], ["--cached", "--numstat"], ["--numstat", "HEAD"]]


def _put(repo: Path, path: str, version) -> None:
    """Make the worktree hold version at path (None: nothing there)."""
    target = repo / path
    if target.is_symlink() or target.exists():
        target.unlink()
    if version is None:
        return
    kind, data = version
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "link":
        os.symlink(data.decode(), target)
    else:
        target.write_bytes(data)
        target.chmod(0o755 if kind == "exec" else 0o644)


def _pygit_run(repo: Path, args: list[str]) -> tuple[int, bytes]:
    """pygit in this process, in repo: its exit code and stdout as bytes."""
    out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="surrogateescape", newline="\n")
    cwd = os.getcwd()
    os.chdir(repo)
    try:
        with contextlib.redirect_stdout(out):
            code = main(args)
        out.flush()
        return code, out.buffer.getvalue()
    finally:
        os.chdir(cwd)


@st.composite
def worktree_states(draw) -> dict[str, tuple]:
    """For each path, its (HEAD, index, worktree) versions."""
    return {path: (draw(st.sampled_from(VERSIONS)), draw(st.sampled_from(VERSIONS)), draw(st.sampled_from(VERSIONS)))
            for path in STATE_PATHS}


# What worktree_states must draw (path -> HEAD, index, worktree), with the least share.
WORKTREE_STATE_REACH = {
    "non_ascii_path_changed": (lambda s: len(set(s["é"])) > 1, 0.05),
    "head_index_worktree_all_differ": (lambda s: any(len(set(t)) == 3 for t in s.values()), 0.05),
    "symlink": (lambda s: any(v and v[0] == "link" for t in s.values() for v in t), 0.05),
    "executable": (lambda s: any(v and v[0] == "exec" for t in s.values() for v in t), 0.05),
    "function_context": (lambda s: any(v and v[1].startswith(b"def") for t in s.values() for v in t), 0.05),
}


@pytest.mark.parametrize("feature", WORKTREE_STATE_REACH)
def test_worktree_states_reach(feature: str):
    has, least = WORKTREE_STATE_REACH[feature]
    assert share(draws(worktree_states()), has) >= least


def _build_state(repo: Path, state: dict[str, tuple]) -> None:
    """HEAD committed and the index staged with pygit (a deletion is staged with `add` of
    the missing path, as Bug 37 needs); then the worktree written."""
    for path, (head, _, _) in state.items():
        _put(repo, path, head)
    if any(head is not None for head, _, _ in state.values()):
        assert _pygit_run(repo, ["add", "."])[0] == 0
        assert _pygit_run(repo, ["commit", "-m", "head", "--author", "A <a@x>", "--date", "1700000000 +0000"])[0] == 0
    for path, (head, index, _) in state.items():
        _put(repo, path, index)
        if index is not None or head is not None:
            assert _pygit_run(repo, ["add", path])[0] == 0
    for path, (_, _, worktree) in state.items():
        _put(repo, path, worktree)


@settings(max_examples=60, deadline=None)
@given(state=worktree_states())
def test_generated_state_diffs_like_git(tmp_path_factory, state):
    """Every form of diff on one HEAD/index/worktree state: the exit code and the bytes
    of stdout, against git on a copy (git may refresh the index it reads). pygit detects
    no renames (DD Section 1.1), so the oracle is `git diff --no-renames`."""
    repo = tmp_path_factory.mktemp("state")
    assert _pygit_run(repo, ["init"])[0] == 0
    _build_state(repo, state)
    git_copy = tmp_path_factory.mktemp("git_copy") / "repo"
    shutil.copytree(repo, git_copy, symlinks=True)

    for args in DIFF_FORMS:
        git = subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", "diff", "--no-renames", *args],
                             cwd=git_copy, env=GIT_ENV, capture_output=True)
        assert _pygit_run(repo, ["diff", *args]) == (git.returncode, git.stdout), args


# ---------------------------------------------------------------------------
# A path is no pattern (DD 3.5.4): '*', '?' and '[' stand for themselves, as in git's
# ':(literal)' pathspecs, which are the oracle here (plain git reads 'a*' as a glob)
# ---------------------------------------------------------------------------

def test_a_path_with_a_star_names_only_the_file_of_that_name(compat_repo: Path, capsysbinary):
    """ax and a file named 'a*' are both edited: the path 'a*' names the second only.
    A glob would show both; a pattern that matched nothing would show neither."""
    write_files(compat_repo, {"ax": "1\n", "a*": "1\n"})
    commit_all(compat_repo, "c1")
    write_files(compat_repo, {"ax": "2\n", "a*": "2\n"})
    capsysbinary.readouterr()

    assert main(["diff", "--", "a*"]) == 0

    git = subprocess.run(["git", "diff", "--", ":(literal)a*"], cwd=compat_repo, env=GIT_ENV, capture_output=True)
    assert capsysbinary.readouterr().out == git.stdout
    assert git.stdout.startswith(b"diff --git a/a* b/a*\n")
