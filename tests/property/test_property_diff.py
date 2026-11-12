"""
Property-based tests for Myers Diff Algorithm using Hypothesis (DD Section 6.3).
Mathematically proves reversibility, identity, and symmetry across pseudo-random text and byte sequences.
"""

from hypothesis import given, settings
import hypothesis.strategies as st

from pygit.algo.diff import (
    apply_patch,
    compute_numstat,
    myers_diff,
    split_lines,
)

# Strategy for generating realistic lines of text
line_strategy = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)),  # avoid surrogate pairs
    min_size=0,
    max_size=40,
).map(lambda s: (s + "\n").encode("utf-8"))

# Strategy for sequences of lines
line_list_strategy = st.lists(line_strategy, min_size=0, max_size=35)


@settings(max_examples=100)
@given(a_lines=line_list_strategy, b_lines=line_list_strategy)
def test_diff_reversibility_property(a_lines, b_lines):
    """
    DD Section 6.3 Core Invariant:
    apply_patch(A, myers_diff(A, B)) == B for all sequences.
    """
    a_bytes = b"".join(a_lines)
    b_bytes = b"".join(b_lines)

    edits = myers_diff(a_lines, b_lines)
    reconstructed_b = apply_patch(a_bytes, edits)

    assert reconstructed_b == b_bytes


@settings(max_examples=100)
@given(lines=line_list_strategy)
def test_diff_identity_property(lines):
    """
    DD Section 6.3 Invariant:
    myers_diff(A, A) produces zero insertions and zero deletions.
    """
    edits = myers_diff(lines, lines)

    assert len(edits) == len(lines)
    assert all(e.op == "equal" for e in edits)

    additions, deletions = compute_numstat(edits)
    assert additions == 0
    assert deletions == 0


@settings(max_examples=100)
@given(a_lines=line_list_strategy, b_lines=line_list_strategy)
def test_diff_symmetry_property(a_lines, b_lines):
    """
    DD Section 6.3 Invariant:
    Additions in diff(A, B) == Deletions in diff(B, A),
    and total edit distance D(A, B) == D(B, A).
    """
    edits_ab = myers_diff(a_lines, b_lines)
    edits_ba = myers_diff(b_lines, a_lines)

    add_ab, del_ab = compute_numstat(edits_ab)
    add_ba, del_ba = compute_numstat(edits_ba)

    assert add_ab == del_ba
    assert del_ab == add_ba
    assert (add_ab + del_ab) == (add_ba + del_ba)


@settings(max_examples=50)
@given(raw_bytes_a=st.binary(min_size=0, max_size=1000), raw_bytes_b=st.binary(min_size=0, max_size=1000))
def test_diff_arbitrary_binary_stream_reversibility(raw_bytes_a, raw_bytes_b):
    """
    Verifies that split_lines + myers_diff + apply_patch perfectly reconstructs
    arbitrary binary data even with mixed newlines or missing trailing newlines.
    """
    a_lines = split_lines(raw_bytes_a)
    b_lines = split_lines(raw_bytes_b)

    edits = myers_diff(a_lines, b_lines)
    reconstructed = apply_patch(raw_bytes_a, edits)

    assert reconstructed == raw_bytes_b
