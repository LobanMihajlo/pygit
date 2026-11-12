"""
Unit tests for Myers Diff Algorithm Core, Unified Diff Formatter, and Patch Applicator (DD Section 5.1 & 6.3).
"""

from pygit.algo.diff import (
    Edit,
    Hunk,
    apply_patch,
    compute_numstat,
    format_unified_diff,
    generate_unified_hunks,
    is_binary,
    myers_diff,
    split_lines,
)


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
    assert hunks[0].a_count == 0
    assert hunks[0].b_count == 2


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


def test_myers_diff_paper_example():
    """
    Classic example from Eugene Myers' 1986 paper:
    A = [A, B, C, A, B, B, A]
    B = [C, B, A, B, A, C]
    Shortest Edit Script length D = 5:
    - delete A, delete B
    - equal C, equal B
    - insert A
    - equal B
    - delete B
    - equal A
    - insert C
    """
    a = [f"{ch}\n".encode() for ch in "ABCABBA"]
    b = [f"{ch}\n".encode() for ch in "CBABAC"]

    edits = myers_diff(a, b)
    add, rm = compute_numstat(edits)

    # In Myers' paper, edit distance D = deletions + insertions = 5 (3 deletes, 2 inserts)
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
    # Modify line 10
    b = list(a)
    b[9] = b"modified line 10\n"

    edits = myers_diff(a, b)
    hunks = generate_unified_hunks(edits, context_lines=3)

    assert len(hunks) == 1
    h = hunks[0]
    # In A: lines 7, 8, 9, 10, 11, 12, 13 (7 lines total: 3 before + 1 del + 3 after)
    assert h.a_start == 7
    assert h.a_count == 7
    assert h.b_start == 7
    assert h.b_count == 7

    diff_text = format_unified_diff("file.txt", "file.txt", hunks)
    assert "--- a/file.txt\n" in diff_text
    assert "+++ b/file.txt\n" in diff_text
    assert "@@ -7,7 +7,7 @@\n" in diff_text
    assert "-line 10\n" in diff_text
    assert "+modified line 10\n" in diff_text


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
