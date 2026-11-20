"""
Property-based tests for Myers Diff Algorithm using Hypothesis (DD Section 6.3).
Mathematically proves reversibility, identity, and symmetry across pseudo-random text and byte sequences.
"""

import itertools
from hypothesis import example, given, settings
import hypothesis.strategies as st

from pygit.algo.diff import (
    apply_patch,
    compute_numstat,
    myers_diff,
    split_lines,
)

# Strategy for generating realistic lines of text
line_strategy = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters=("\n",)),  # avoid surrogate pairs and embedded newlines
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


def lcs_len(a: list[bytes], b: list[bytes]) -> int:
    """Textbook dynamic-programming Longest Common Subsequence length."""
    dp = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a)):
        for j in range(len(b)):
            if a[i] == b[j]:
                dp[i + 1][j + 1] = dp[i][j] + 1
            else:
                dp[i + 1][j + 1] = max(dp[i + 1][j], dp[i][j + 1])
    return dp[len(a)][len(b)]


small_alphabet_line = st.sampled_from([b"a\n", b"b\n", b"c\n"])
small_sequence_strategy = st.lists(small_alphabet_line, min_size=0, max_size=15)


@settings(max_examples=100)
@given(a_lines=small_sequence_strategy, b_lines=small_sequence_strategy)
@example(
    a_lines=[b"a\n", b"b\n", b"b\n", b"b\n", b"b\n"],
    b_lines=[b"b\n", b"b\n", b"a\n", b"b\n", b"b\n", b"a\n"],
)
def test_diff_lcs_minimality_property(a_lines, b_lines):
    """
    Myers diff produces the Shortest Edit Script (SES).
    The edit distance D = len(insertions) + len(deletions) must equal
    len(a) + len(b) - 2 * LCS(a, b).
    """
    edits = myers_diff(a_lines, b_lines)
    add, rm = compute_numstat(edits)
    d = add + rm
    expected_d = len(a_lines) + len(b_lines) - 2 * lcs_len(a_lines, b_lines)
    assert d == expected_d


def test_diff_small_scope_exhaustive_minimality():
    """
    Exhaustively tests all pairs of sequences over alphabet {a, b, c}
    up to length 4 (14,641 pairs) against the DP LCS minimality oracle.
    Guarantees that no sub-optimal path is chosen on small inputs.
    """
    chars = [b"a\n", b"b\n", b"c\n"]
    seqs: list[list[bytes]] = []
    for length in range(5):
        for p in itertools.product(chars, repeat=length):
            seqs.append(list(p))

    for a in seqs:
        for b in seqs:
            edits = myers_diff(a, b)
            add, rm = compute_numstat(edits)
            d = add + rm
            expected_d = len(a) + len(b) - 2 * lcs_len(a, b)
            assert d == expected_d


@settings(max_examples=100)
@given(a_lines=line_list_strategy, b_lines=line_list_strategy)
def test_diff_indices_monotonic_and_consecutive(a_lines, b_lines):
    """
    Verifies that a_idx and b_idx are strictly consecutive and monotonic:
    - a_idx spans 0..len(a)-1 exactly across equal and delete edits.
    - b_idx spans 0..len(b)-1 exactly across equal and insert edits.
    - insert edits have a_idx is None, and delete edits have b_idx is None.
    """
    edits = myers_diff(a_lines, b_lines)

    a_indices = [e.a_idx for e in edits if e.op in ("equal", "delete")]
    b_indices = [e.b_idx for e in edits if e.op in ("equal", "insert")]

    assert a_indices == list(range(len(a_lines)))
    assert b_indices == list(range(len(b_lines)))

    assert all(e.a_idx is None for e in edits if e.op == "insert")
    assert all(e.b_idx is None for e in edits if e.op == "delete")
