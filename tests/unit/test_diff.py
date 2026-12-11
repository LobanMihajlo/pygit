"""
Unit tests for Myers Diff Algorithm, Core Diff Engine, and 'pygit diff' command (DD Section 5.1 & 7 M4).
"""

import argparse
from dataclasses import replace
from pathlib import Path
import random
import tracemalloc

import pytest

from pygit.cli import main
import pygit.algo.diff as diff_module
from pygit.algo.diff import (
    Edit,
    _mark_changes,
    apply_patch,
    compute_numstat,
    format_hunk_header,
    format_unified_diff,
    function_line,
    generate_unified_hunks,
    is_binary,
    myers_diff,
    split_lines,
)
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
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
        "@@ -7,7 +7,7 @@ line 6\n"  # the line before the hunk is the function context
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


@pytest.mark.parametrize(("a", "b", "expected"), [
    pytest.param([1, 2], [1, 2], ([False, False], [False, False]), id="equal_sequences"),
    pytest.param([1, 2, 3], [1, 4, 3], ([False, True, False], [False, True, False]), id="equal_first_and_last"),
    pytest.param([], [1, 2], ([], [True, True]), id="all_insertions"),
    pytest.param([1, 2], [], ([True, True], []), id="all_deletions"),
    pytest.param([1, 2, 3, 4], [2, 3, 9, 4], ([True, False, False, False], [False, False, True, False]),
                 id="split_at_the_middle_snake"),
])
def test_mark_changes_on_sequences_with_equal_ends(a, b, expected):
    """
    myers_diff cuts the common prefix and suffix and the lines without a match before
    the search, so through it the search starts at a mismatch. _mark_changes itself
    handles any input: each box loses its equal first and last lines first.
    """
    assert _mark_changes(a, b) == expected


def test_apply_patch_accepts_a_as_lines():
    """A may be given already split into lines, as myers_diff takes it."""
    a, b = [b"one\n", b"two\n"], [b"one\n", b"three\n"]

    assert apply_patch(a, myers_diff(a, b)) == b"one\nthree\n"


@pytest.mark.parametrize(("edits", "error"), [
    pytest.param([Edit("equal", b"x\n", 0, 0), Edit("equal", b"y\n", 1, 1)],
                 "Edit script extends beyond sequence A", id="equal_past_the_end"),
    pytest.param([Edit("equal", b"x\n", 0, 0), Edit("delete", b"y\n", 1, None)],
                 "Delete edit extends beyond sequence A", id="delete_past_the_end"),
    pytest.param([Edit("delete", b"y\n", 0, None)], "Delete line mismatch at index 0", id="delete_wrong_line"),
    pytest.param([Edit("delete", b"x\n", 1, None)], "Delete edit a_idx mismatch", id="delete_wrong_a_idx"),
    pytest.param([Edit("insert", b"n\n", None, 1), Edit("equal", b"x\n", 0, 1)],
                 "Insert edit b_idx mismatch", id="insert_wrong_b_idx"),
    pytest.param([Edit("move", b"x\n", 0, 0)], "Unknown edit operation: move", id="unknown_operation"),  # type: ignore[arg-type]
])
def test_apply_patch_refuses_an_inconsistent_script(edits, error: str):
    """A = 'x\\n'. Each script breaks one rule and is refused with a message naming it
    (an edit past the end of A is refused too, not an IndexError)."""
    with pytest.raises(ValueError, match=f"^{error}"):
        apply_patch(b"x\n", edits)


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
        CommitOptions(
            message=message,
            author="Tester <tester@example.com>",
            date=None,
        )
    )
    commit_sha = get_head(repo).commit
    assert commit_sha is not None
    return commit_sha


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


def test_myers_diff_memory_does_not_grow_with_the_square_of_the_changes():
    """
    DD 5.1: linear space. 600 lines against 600, all of which match somewhere, so the
    search does all the work (about 170 changes each way). A search that keeps a copy
    of its frontier for every step needs over 5 MB here; the linear one, under 0.2 MB.
    The performance tests (-m performance) check the large files of Bug 30.
    """
    rng = random.Random(1)
    a = [rng.choice([b"x\n", b"y\n", b"z\n"]) for _ in range(600)]
    b = [rng.choice([b"x\n", b"y\n", b"z\n"]) for _ in range(600)]

    tracemalloc.start()
    try:
        edits = myers_diff(a, b)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert apply_patch(a, edits) == b"".join(b)
    assert peak < 1024 * 1024


@pytest.mark.parametrize(("a", "b", "searched"), [
    pytest.param([b"o1\n", b"o2\n", b"o3\n"], [b"n1\n", b"n2\n"], ([], []), id="rewritten_file_needs_no_search"),
    pytest.param([b"x\n", b"y\n", b"z\n"], [b"x\n", b"z\n", b"y\n", b"x\n"], ([b"y\n", b"z\n"], [b"z\n", b"y\n", b"x\n"]),
                 id="match_in_the_common_prefix_counts"),
    pytest.param([b"x\n", b"z\n", b"y\n", b"x\n"], [b"x\n", b"y\n", b"z\n"], ([b"z\n", b"y\n", b"x\n"], [b"y\n", b"z\n"]),
                 id="match_in_the_common_prefix_counts_either_way"),
    pytest.param([b"a\n", b"q\n", b"b\n"], [b"b\n", b"r\n", b"a\n"], ([b"a\n", b"b\n"], [b"b\n", b"a\n"]),
                 id="only_lines_with_a_match_are_searched"),
])
def test_lines_that_cannot_match_are_left_out_of_the_search(monkeypatch, a, b, searched):
    """
    A line of the middle part (after the common prefix and suffix) that occurs nowhere
    in the other file can match nothing: it is a change, and the search (the expensive
    step, O(ND)) never sees it. A file rewritten as a whole therefore needs no search
    at all. As in git's xdiff, a line counts as occurring when the other file has it
    anywhere, its common prefix or suffix included: which lines the search sees
    decides which of several equally short scripts it finds.
    """
    seen = []
    real = diff_module._mark_changes

    def recording(xs, ys):
        seen.append((xs, ys))
        return real(xs, ys)

    monkeypatch.setattr(diff_module, "_mark_changes", recording)
    edits = myers_diff(a, b)

    assert apply_patch(a, edits) == b"".join(b)
    numbers = {}  # the search sees each line as a number, the same for equal lines
    for line in a + b:
        numbers.setdefault(line, len(numbers))
    assert seen == [([numbers[x] for x in searched[0]], [numbers[y] for y in searched[1]])]



@pytest.mark.parametrize(("line", "expected"), [
    pytest.param(b"def f():\n", b"def f():", id="letter"),
    pytest.param(b"Abc\n", b"Abc", id="capital_a"), pytest.param(b"Zed\n", b"Zed", id="capital_z"),
    pytest.param(b"abc\n", b"abc", id="small_a"), pytest.param(b"zed\n", b"zed", id="small_z"),
    pytest.param(b"_init\n", b"_init", id="underscore"), pytest.param(b"$var\n", b"$var", id="dollar"),
    pytest.param(b"@x\n", None, id="before_capital_a"), pytest.param(b"[x\n", None, id="after_capital_z"),
    pytest.param(b"`x\n", None, id="before_small_a"), pytest.param(b"{x\n", None, id="after_small_z"),
    pytest.param(b"7 x\n", None, id="digit"), pytest.param(b"    x\n", None, id="indented"),
    pytest.param(b"\tx\n", None, id="tab"), pytest.param(b"\n", None, id="blank"), pytest.param(b"", None, id="empty"),
    pytest.param("été\n".encode(), None, id="non_ascii_letter"),
    pytest.param(b"x \t\r\n", b"x", id="trailing_blanks_trimmed"),
    pytest.param(b"maX\n", b"maX", id="only_blanks_trimmed"),
    pytest.param(b"x\x0b\x0c\n", b"x\x0b\x0c", id="vertical_tab_and_form_feed_stay"),
    pytest.param(b"x" * 79 + b"y" + b"z\n", b"x" * 79 + b"y", id="cut_to_80_bytes"),
    pytest.param(b"x" * 78 + b"  z\n", b"x" * 78, id="cut_then_trimmed"),
    pytest.param(b"h" + "é".encode() * 50 + b"\n", b"h" + "é".encode() * 39, id="split_character_dropped"),
    pytest.param(b"ab\xffcd\n", b"ab", id="ends_before_an_invalid_byte"),
    pytest.param(b"x  \xff\n", b"x  ", id="blanks_before_an_invalid_byte_stay"),
])
def test_function_line_follows_gits_default_rule(line, expected):
    """
    git's default function context (DD Section 5.1): a line whose first byte is an
    ASCII letter, '_' or '$', cut to 80 bytes, stripped of trailing space, tab, CR and
    LF, and ended before a byte that is not UTF-8. Expected values were checked
    against git diff.
    """
    assert function_line(line) == expected


def _function_of_each_hunk(a: list[bytes], b: list[bytes], context: int = 3) -> list[bytes]:
    return [h.function for h in generate_unified_hunks(myers_diff(a, b), context_lines=context)]


def test_hunk_function_is_the_nearest_line_before_the_hunk():
    """Of several candidates before a hunk, the nearest one names it."""
    a = [b"class A:\n", b"def f():\n", b"1\n", b"2\n", b"3\n", b"4\n", b"5\n"]
    b = a[:6] + [b"X\n"]

    assert _function_of_each_hunk(a, b) == [b"def f():"]


def test_hunk_function_carries_over_when_no_line_since_the_previous_hunk_gives_one():
    """
    A hunk whose earlier lines since the previous hunk hold no candidate keeps the
    previous hunk's function, the nearest one before it; a new candidate replaces it.
    """
    a = [b"def f():\n"] + [f"{i}\n".encode() for i in range(1, 30)] + [b"def g():\n"] + [f"{i}\n".encode() for i in range(30, 45)]
    b = list(a)
    b[5] = b"X\n"    # first hunk: after def f()
    b[20] = b"Y\n"   # second hunk: still after def f() only
    b[40] = b"Z\n"   # third hunk: after def g()

    assert _function_of_each_hunk(a, b) == [b"def f():", b"def f():", b"def g():"]


def test_hunk_function_ignores_lines_inside_the_hunk():
    """A candidate inside the hunk (its first context line included) names nothing."""
    a = [b"1\n", b"def f():\n", b"2\n", b"3\n", b"4\n", b"5\n"]
    b = a[:4] + [b"X\n"] + a[5:]

    assert _function_of_each_hunk(a, b) == [b""]  # the hunk's context starts at "def f():"


def test_hunk_function_of_a_pure_insertion_counts_the_line_it_follows():
    """
    Without context a pure insertion's hunk holds no line of the old file: the line it
    follows (its a_start) is the nearest line before it; a deletion's own first line is not.
    """
    a = [b"1\n", b"def f():\n", b"2\n"]

    assert _function_of_each_hunk(a, a[:2] + [b"new\n"] + a[2:], context=0) == [b"def f():"]
    assert _function_of_each_hunk(a, [a[0], a[2]], context=0) == [b""]
    assert _function_of_each_hunk(a, [b"new\n"] + a, context=0) == [b""]


def test_hunk_header_prints_the_function_after_a_space():
    a = [b"def f():\n", b"1\n", b"2\n", b"3\n", b"4\n", b"5\n"]
    b = a[:5] + [b"X\n"]
    (hunk,) = generate_unified_hunks(myers_diff(a, b))

    assert format_hunk_header(hunk) == "@@ -3,4 +3,4 @@ def f():\n"
