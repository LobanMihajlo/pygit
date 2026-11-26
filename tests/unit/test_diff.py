"""
Unit tests for Myers Diff Algorithm, Core Diff Engine, and 'pygit diff' command (DD Section 5.1 & 7 M4).
"""

import argparse
from dataclasses import replace
from pathlib import Path
import pytest

from pygit.cli import main
from pygit.algo.diff import (
    Edit,
    apply_patch,
    compute_numstat,
    format_hunk_header,
    format_unified_diff,
    generate_unified_hunks,
    is_binary,
    myers_diff,
    split_lines,
)
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.diff import FileDiff, Modified, UnreadableBlobError, diff_unstaged, format_file_diff
from pygit.core.index import Index
from pygit.storage.objects import write_object
from pygit.core.refs import get_head


# ---------------------------------------------------------------------------
# Myers Algorithm Core Tests (pygit.algo.diff)
# ---------------------------------------------------------------------------

def test_split_lines_preserving_terminators():
    """split_lines preserves \\n and \\r\\n, handles missing trailing newline."""
    data = b"line 1\nline 2\r\nline 3"
    lines = split_lines(data)
    assert lines == [b"line 1\n", b"line 2\r\n", b"line 3"]

    assert split_lines(b"") == []
    assert split_lines(b"single") == [b"single"]
    assert split_lines(b"single\n") == [b"single\n"]


def test_is_binary_detection():
    """is_binary scans first 8000 bytes for null byte."""
    assert not is_binary(b"hello world\nthis is text")
    assert is_binary(b"hello\x00world")
    # NUL byte beyond 8000 bytes is not considered binary (matching Git heuristic)
    text_8000 = b"a" * 8000 + b"\x00"
    assert not is_binary(text_8000)
    text_7999 = b"a" * 7999 + b"\x00"
    assert is_binary(text_7999)


def test_myers_diff_identical_sequences():
    """Diffing identical sequences returns all equal edits and 0 numstat."""
    lines = [b"apple\n", b"banana\n", b"cherry\n"]
    edits = myers_diff(lines, lines)

    assert len(edits) == 3
    assert all(e.op == "equal" for e in edits)
    add, rm = compute_numstat(edits)
    assert add == 0 and rm == 0

    assert generate_unified_hunks(edits) == []
    assert format_unified_diff("test.txt", "test.txt", []) == ""


def test_myers_diff_both_empty():
    """Diffing empty sequences returns empty edit list."""
    edits = myers_diff([], [])
    assert edits == []
    assert compute_numstat(edits) == (0, 0)
    assert generate_unified_hunks(edits) == []


def test_myers_diff_pure_insertion():
    """Diffing empty sequence against new content returns pure inserts."""
    a: list[bytes] = []
    b = [b"first\n", b"second\n"]
    edits = myers_diff(a, b)

    assert len(edits) == 2
    assert all(e.op == "insert" for e in edits)
    assert edits[0].line == b"first\n" and edits[0].b_idx == 0
    assert edits[1].line == b"second\n" and edits[1].b_idx == 1

    add, rm = compute_numstat(edits)
    assert add == 2 and rm == 0

    # Patch application
    assert apply_patch(b"", edits) == b"first\nsecond\n"

    hunks = generate_unified_hunks(edits)
    assert len(hunks) == 1
    assert hunks[0].a_start == 0
    assert hunks[0].a_count == 0
    assert hunks[0].b_start == 1
    assert hunks[0].b_count == 2
    assert format_hunk_header(hunks[0]) == "@@ -0,0 +1,2 @@\n"


def test_myers_diff_pure_deletion():
    """Diffing sequence against empty returns pure deletions."""
    a = [b"line 1\n", b"line 2\n"]
    b: list[bytes] = []
    edits = myers_diff(a, b)

    assert len(edits) == 2
    assert all(e.op == "delete" for e in edits)
    assert edits[0].line == b"line 1\n" and edits[0].a_idx == 0
    assert edits[1].line == b"line 2\n" and edits[1].a_idx == 1

    add, rm = compute_numstat(edits)
    assert add == 0 and rm == 2

    assert apply_patch(b"line 1\nline 2\n", edits) == b""

    hunks = generate_unified_hunks(edits)
    assert len(hunks) == 1
    assert hunks[0].a_start == 1
    assert hunks[0].a_count == 2
    assert hunks[0].b_start == 0
    assert hunks[0].b_count == 0
    assert format_hunk_header(hunks[0]) == "@@ -1,2 +0,0 @@\n"


def test_myers_diff_paper_example():
    """
    Classic example from Eugene Myers' 1986 paper:
    A = [A, B, C, A, B, B, A]
    B = [C, B, A, B, A, C]
    Shortest Edit Script length D = 5.
    """
    a = [f"{ch}\n".encode() for ch in "ABCABBA"]
    b = [f"{ch}\n".encode() for ch in "CBABAC"]

    edits = myers_diff(a, b)
    add, rm = compute_numstat(edits)

    assert add + rm == 5
    assert rm == 3
    assert add == 2

    # Invariant: apply_patch must produce B
    a_bytes = b"".join(a)
    b_bytes = b"".join(b)
    assert apply_patch(a_bytes, edits) == b_bytes


def test_myers_diff_walkthrough_example():
    """
    A = [A, B, C]
    B = [B, C, D]
    Edit script:
    - delete A
      equal B
      equal C
    + insert D
    """
    a = [b"A\n", b"B\n", b"C\n"]
    b = [b"B\n", b"C\n", b"D\n"]

    edits = myers_diff(a, b)
    assert [e.op for e in edits] == ["delete", "equal", "equal", "insert"]
    assert edits[0].line == b"A\n"
    assert edits[1].line == b"B\n"
    assert edits[2].line == b"C\n"
    assert edits[3].line == b"D\n"

    assert apply_patch(b"A\nB\nC\n", edits) == b"B\nC\nD\n"


def test_prefix_suffix_optimization():
    """
    Prefix and suffix optimization trims common header and footer lines,
    correctly maintaining absolute line indices.
    """
    prefix = [f"pref_{i}\n".encode() for i in range(100)]
    suffix = [f"suff_{i}\n".encode() for i in range(100)]

    a = prefix + [b"middle_old_1\n", b"middle_old_2\n"] + suffix
    b = prefix + [b"middle_new\n"] + suffix

    edits = myers_diff(a, b)

    add, rm = compute_numstat(edits)
    assert rm == 2
    assert add == 1

    # Invariant
    a_bytes = b"".join(a)
    b_bytes = b"".join(b)
    assert apply_patch(a_bytes, edits) == b_bytes

    # Check indices on changes
    delete_edits = [e for e in edits if e.op == "delete"]
    insert_edits = [e for e in edits if e.op == "insert"]

    assert delete_edits[0].a_idx == 100
    assert delete_edits[1].a_idx == 101
    assert insert_edits[0].b_idx == 100


def test_unified_diff_hunk_generation():
    """Unified diff groups changes and includes 3 context lines."""
    a = [f"line {i}\n".encode() for i in range(1, 20)]
    b = list(a)
    b[9] = b"modified line 10\n"

    edits = myers_diff(a, b)
    hunks = generate_unified_hunks(edits, context_lines=3)

    assert len(hunks) == 1
    h = hunks[0]
    assert h.a_start == 7
    assert h.a_count == 7
    assert h.b_start == 7
    assert h.b_count == 7

    diff_text = format_unified_diff("file.txt", "file.txt", hunks)
    expected_diff = (
        "--- a/file.txt\n"
        "+++ b/file.txt\n"
        "@@ -7,7 +7,7 @@\n"
        " line 7\n"
        " line 8\n"
        " line 9\n"
        "-line 10\n"
        "+modified line 10\n"
        " line 11\n"
        " line 12\n"
        " line 13\n"
    )
    assert diff_text == expected_diff


def test_myers_tie_breaking_deletions_before_insertions():
    """
    Myers diff canonical tie-breaking: on replaced lines, deletions (-)
    must strictly precede insertions (+) in the edit script and formatted diff.
    """
    a = [b"apple\n"]
    b = [b"orange\n"]

    edits = myers_diff(a, b)
    assert len(edits) == 2
    assert edits[0].op == "delete" and edits[0].line == b"apple\n"
    assert edits[1].op == "insert" and edits[1].line == b"orange\n"

    hunks = generate_unified_hunks(edits)
    diff_text = format_unified_diff("fruit.txt", "fruit.txt", hunks)
    expected = (
        "--- a/fruit.txt\n"
        "+++ b/fruit.txt\n"
        "@@ -1 +1 @@\n"
        "-apple\n"
        "+orange\n"
    )
    assert diff_text == expected


def test_apply_patch_detects_corrupt_script():
    """apply_patch raises ValueError on any script with inconsistent lines, indices, or unconsumed input."""
    a = b"line 1\nline 2\n"

    # 1. Mismatching equal line content
    bad_line_edits = [
        Edit(op="equal", line=b"wrong line\n", a_idx=0, b_idx=0),
        Edit(op="equal", line=b"line 2\n", a_idx=1, b_idx=1),
    ]
    with pytest.raises(ValueError, match="Equal line mismatch at index 0"):
        apply_patch(a, bad_line_edits)

    # 2. Corrupt a_idx
    bad_a_idx_edits = [
        Edit(op="equal", line=b"line 1\n", a_idx=99, b_idx=0),
        Edit(op="equal", line=b"line 2\n", a_idx=1, b_idx=1),
    ]
    with pytest.raises(ValueError, match="Equal edit a_idx mismatch"):
        apply_patch(a, bad_a_idx_edits)

    # 3. Corrupt b_idx
    bad_b_idx_edits = [
        Edit(op="equal", line=b"line 1\n", a_idx=0, b_idx=5),
        Edit(op="equal", line=b"line 2\n", a_idx=1, b_idx=1),
    ]
    with pytest.raises(ValueError, match="Equal edit b_idx mismatch"):
        apply_patch(a, bad_b_idx_edits)

    # 4. Insert with an a_idx
    bad_insert_edits = [
        Edit(op="insert", line=b"new\n", a_idx=0, b_idx=0),
    ]
    with pytest.raises(ValueError, match="Insert edit must have a_idx=None"):
        apply_patch(b"", bad_insert_edits)

    # 5. Delete with a b_idx
    bad_delete_edits = [
        Edit(op="delete", line=b"line 1\n", a_idx=0, b_idx=0),
    ]
    with pytest.raises(ValueError, match="Delete edit must have b_idx=None"):
        apply_patch(b"line 1\n", bad_delete_edits)

    # 6. Unconsumed input lines in sequence A
    incomplete_edits = [
        Edit(op="equal", line=b"line 1\n", a_idx=0, b_idx=0),
    ]
    with pytest.raises(ValueError, match="Edit script did not consume all lines"):
        apply_patch(a, incomplete_edits)


def test_unified_diff_two_distant_hunks():
    """Changes separated by more than 2 * context_lines produce two separate hunks."""
    a = [f"line {i}\n".encode() for i in range(1, 30)]
    b = list(a)
    b[2] = b"change early\n"     # line 3
    b[25] = b"change late\n"     # line 26

    edits = myers_diff(a, b)
    hunks = generate_unified_hunks(edits, context_lines=3)

    assert len(hunks) == 2
    assert hunks[0].a_start == 1
    assert hunks[1].a_start == 23


def test_no_newline_at_end_of_file():
    """Missing newline produces '\\ No newline at end of file' in unified diff."""
    a = [b"first line\n", b"old last line"]  # No trailing newline
    b = [b"first line\n", b"new last line\n"]

    edits = myers_diff(a, b)
    hunks = generate_unified_hunks(edits, context_lines=3)
    diff_text = format_unified_diff("app.py", "app.py", hunks)

    assert "\\ No newline at end of file\n" in diff_text
    assert "-old last line\n\\ No newline at end of file\n" in diff_text
    assert "+new last line\n" in diff_text


# ---------------------------------------------------------------------------
# CLI Command and Core Diff Engine Tests (pygit.core.diff & commands.diff)
# ---------------------------------------------------------------------------

def _commit(repo: Path, message: str) -> str:
    """Helper to commit staged changes with test author."""
    CommitCommand.run(
        argparse.Namespace(
            message=message,
            author="Tester <tester@example.com>",
            date=None,
        )
    )
    _, commit_sha = get_head(repo)
    assert commit_sha is not None
    return commit_sha


def test_diff_unstaged_modified_and_deleted(repo: Path, capsys: pytest.CaptureFixture):
    """Unstaged diff reports modified and deleted tracked files."""
    f1 = repo / "file1.txt"
    f2 = repo / "file2.txt"

    f1.write_text("line 1\nline 2\n")
    f2.write_text("to delete\n")
    AddCommand.run(argparse.Namespace(paths=["file1.txt", "file2.txt"]))
    _commit(repo, "initial commit")

    # Modify f1 on disk
    f1.write_text("line 1\nline 2 modified\n")
    # Delete f2 on disk
    f2.unlink()
    capsys.readouterr()

    exit_code = main(["diff"])
    assert exit_code == 0

    captured = capsys.readouterr()
    out = captured.out

    assert "diff --git a/file1.txt b/file1.txt" in out
    assert "-line 2" in out
    assert "+line 2 modified" in out
    assert "diff --git a/file2.txt b/file2.txt" in out
    assert "deleted file mode 100644" in out
    assert "-to delete" in out


def test_diff_unstaged_numstat(repo: Path, capsys: pytest.CaptureFixture):
    """Unstaged diff --numstat outputs decimal counts."""
    f1 = repo / "app.py"
    f1.write_text("def a(): pass\ndef b(): pass\n")
    AddCommand.run(argparse.Namespace(paths=["app.py"]))
    _commit(repo, "commit 1")

    f1.write_text("def a(): pass\ndef b(): pass\ndef c(): pass\n")
    capsys.readouterr()

    exit_code = main(["diff", "--numstat"])
    assert exit_code == 0

    captured = capsys.readouterr()
    assert captured.out.strip() == "1\t0\tapp.py"


def test_diff_staged_cached(repo: Path, capsys: pytest.CaptureFixture):
    """Staged diff (--cached) reports index vs HEAD changes."""
    f1 = repo / "new_file.txt"
    f1.write_text("staged line 1\nstaged line 2\n")
    AddCommand.run(argparse.Namespace(paths=["new_file.txt"]))

    # We are in an unborn branch with staged changes
    exit_code = main(["diff", "--cached"])
    assert exit_code == 0

    captured = capsys.readouterr()
    out = captured.out
    assert "diff --git a/new_file.txt b/new_file.txt" in out
    assert "new file mode 100644" in out
    assert "--- /dev/null" in out
    assert "+staged line 1" in out


def test_diff_staged_numstat(repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff --cached --numstat on staged changes."""
    (repo / "f.txt").write_text("hello\nworld\n")
    AddCommand.run(argparse.Namespace(paths=["f.txt"]))

    exit_code = main(["diff", "--cached", "--numstat"])
    assert exit_code == 0

    captured = capsys.readouterr()
    assert captured.out.strip() == "2\t0\tf.txt"


def test_diff_commits_revision_comparison(repo: Path, capsys: pytest.CaptureFixture):
    """pygit diff <rev1> <rev2> compares two commit trees."""
    f1 = repo / "code.py"
    f1.write_text("version 1\n")
    AddCommand.run(argparse.Namespace(paths=["code.py"]))
    c1 = _commit(repo, "v1")

    f1.write_text("version 2\n")
    AddCommand.run(argparse.Namespace(paths=["code.py"]))
    c2 = _commit(repo, "v2")
    capsys.readouterr()

    exit_code = main(["diff", c1, c2])
    assert exit_code == 0

    captured = capsys.readouterr()
    out = captured.out
    assert "diff --git a/code.py b/code.py" in out
    assert "-version 1" in out
    assert "+version 2" in out


def test_diff_pathspec_filtering(repo: Path, capsys: pytest.CaptureFixture):
    """Diff limits output to specified paths or directory prefixes."""
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("a\n")
    (repo / "b.txt").write_text("b\n")

    AddCommand.run(argparse.Namespace(paths=["src/a.py", "b.txt"]))
    _commit(repo, "c1")

    (repo / "src" / "a.py").write_text("a modified\n")
    (repo / "b.txt").write_text("b modified\n")
    capsys.readouterr()

    # Filter strictly to src/
    main(["diff", "--numstat", "src"])
    captured = capsys.readouterr()
    assert "src/a.py" in captured.out
    assert "b.txt" not in captured.out


def test_diff_binary_file_detection(repo: Path, capsys: pytest.CaptureFixture):
    """Diff correctly handles binary files without printing binary garble."""
    bin_file = repo / "image.png"
    bin_file.write_bytes(b"\x00\x01\x02\x03\x04")
    AddCommand.run(argparse.Namespace(paths=["image.png"]))
    _commit(repo, "commit binary")

    bin_file.write_bytes(b"\x00\x01\x09\x09\x04")
    capsys.readouterr()

    main(["diff"])
    captured = capsys.readouterr()
    assert "Binary files a/image.png and b/image.png differ" in captured.out

    main(["diff", "--numstat"])
    captured_num = capsys.readouterr()
    assert "-\t-\timage.png" in captured_num.out


def test_unified_diff_keeps_non_utf8_bytes():
    """Diff formatting must preserve non-UTF-8 bytes without replacing with U+FFFD."""
    a = [b"caf\xe9\n"]
    b = [b"caf\xe9 au lait\n"]
    out = format_unified_diff("f", "f", generate_unified_hunks(myers_diff(a, b)))
    out_bytes = out if isinstance(out, bytes) else out.encode("utf-8", "surrogateescape")
    assert out_bytes == b"--- a/f\n+++ b/f\n@@ -1 +1 @@\n-caf\xe9\n+caf\xe9 au lait\n"


def test_split_lines_preserves_bare_cr():
    """split_lines must split strictly on LF, leaving bare CR within line bytes."""
    data = b"one\rtwo\nthree\n"
    lines = split_lines(data)
    assert lines == [b"one\rtwo\n", b"three\n"]


def test_format_file_diff_mode_change_only():
    """Mode-only change produces 'old mode' / 'new mode' without index or hunks."""
    sha = "abcdef1234567890abcdef1234567890abcdef12"
    fd = FileDiff(path="script.sh", change=Modified(old_mode=0o100644, new_mode=0o100755, old_sha=sha, new_sha=sha))
    formatted = format_file_diff(fd)
    assert formatted == "diff --git a/script.sh b/script.sh\nold mode 100644\nnew mode 100755\n"


def test_diff_staged_added_binary_detection(repo: Path, capsys: pytest.CaptureFixture):
    """diff --cached of a newly added binary file emits /dev/null and b/path differ."""
    (repo / "new.bin").write_bytes(b"\x00\x01\x02\x03")
    AddCommand.run(argparse.Namespace(paths=["new.bin"]))
    capsys.readouterr()

    main(["diff", "--cached"])
    captured = capsys.readouterr().out
    assert "new file mode 100644\n" in captured
    assert "index 0000000.." in captured
    assert " 100644" not in captured.splitlines()[2]
    assert "Binary files /dev/null and b/new.bin differ\n" in captured

    main(["diff", "--cached", "--numstat"])
    captured_num = capsys.readouterr().out
    assert "-\t-\tnew.bin\n" in captured_num


def test_diff_refuses_an_index_entry_that_names_a_non_blob(repo: Path):
    """Content read for a diff must be a blob: a tree's bytes are not a file's content."""
    (repo / "f.txt").write_text("x\n")
    assert main(["add", "f.txt"]) == 0
    index_bytes = (repo / ".pygit" / "index").read_bytes()
    tree_sha = write_object(repo, "tree", b"")
    index = Index.read_from(repo)
    index.add(replace(index.entries["f.txt"], sha1=tree_sha))
    index.write_to(repo)
    (repo / "f.txt").unlink()  # deleted on disk: the diff reads the index entry's object
    try:
        with pytest.raises(UnreadableBlobError, match=f"^unable to read {tree_sha}$"):
            list(diff_unstaged(repo))
    finally:
        (repo / ".pygit" / "index").write_bytes(index_bytes)


@pytest.mark.parametrize(("args", "error"), [
    pytest.param(["nosuch"], "fatal: ambiguous argument 'nosuch': not a revision or a path in the "
                 "working tree (use '--' to separate them)", id="unknown_name"),
    pytest.param(["HEAD", "nosuch"], "fatal: ambiguous argument 'nosuch': not a revision or a path in the "
                 "working tree (use '--' to separate them)", id="missing_path_without_dashdash"),
    pytest.param(["nosuch", "--"], "fatal: bad revision 'nosuch'", id="bad_revision_before_dashdash"),
    pytest.param(["HEAD", "HEAD", "HEAD"], "fatal: more than two revisions are not supported", id="three_revisions"),
    pytest.param(["--cached", "HEAD", "HEAD"], "fatal: --cached takes at most one revision", id="cached_two_revisions"),
    pytest.param(["{blob}"], "fatal: '{blob}' is not a commit or a tree", id="blob"),
])
def test_diff_refuses_arguments_that_name_no_comparison(repo: Path, capsys: pytest.CaptureFixture, args, error):
    (repo / "f.txt").write_text("x\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c", "--author", "A <a@x>", "--date", "1700000000 +0000"]) == 0
    blob = Index.read_from(repo).entries["f.txt"].sha1
    capsys.readouterr()

    code = main(["diff", *[a.format(blob=blob) for a in args]])

    assert (code, *capsys.readouterr()) == (128, "", error.format(blob=blob) + "\n")


def test_diff_path_outside_the_repository_is_refused(repo: Path, capsys: pytest.CaptureFixture):
    outside = str(repo.parent)

    assert main(["diff", "--", outside]) == 128
    assert capsys.readouterr().err == f"fatal: {outside}: '{outside}' is outside repository at '{repo}'\n"
