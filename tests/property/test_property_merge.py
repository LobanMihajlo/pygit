"""
Property-based tests (DD Section 6.3) for the merge base (LCA) of two commits and for
the 3-way line merge.

The LCA oracle is the definition, computed naively and independently of pygit.algo.graph:
the ancestors of a commit are the commit itself plus its parents' ancestors; the merge
bases of u and v are the common ancestors no other common ancestor descends from.
"""

from typing import Dict, List, Set, Tuple

from hypothesis import given, settings, strategies as st
import pytest

from generators import draws, files, share

from pygit.algo.graph import MultipleMergeBasesError, NoMergeBaseError, find_merge_base, find_merge_bases, is_ancestor
from pygit.algo.merge import merge3

Graph = Dict[str, List[str]]


@st.composite
def dags(draw) -> Graph:
    """
    100+ commits (DD 6.3). The parents of commit i are among the 8 commits before it, so
    the graph is acyclic by construction and its branches stay close enough to merge
    into each other often (criss-cross: several merge bases). Now and then a commit has
    no parent: a separate history with no common ancestor.
    """
    n = draw(st.integers(min_value=100, max_value=150))
    names = [f"c{i:03d}" for i in range(n)]
    graph: Graph = {names[0]: []}
    for i in range(1, n):
        k = min(draw(st.sampled_from([0] + [1] * 9 + [2] * 10)), i)
        offsets = draw(st.lists(st.integers(min_value=1, max_value=min(i, 8)), min_size=k, max_size=k, unique=True))
        graph[names[i]] = sorted(names[i - o] for o in offsets)
    return graph


def _all_ancestors(graph: Graph) -> Dict[str, Set[str]]:
    """Every commit's ancestors, itself included. dags() lists parents before children."""
    ancestors: Dict[str, Set[str]] = {}
    for commit, parents in graph.items():
        ancestors[commit] = {commit}.union(*(ancestors[p] for p in parents))
    return ancestors


def _lowest_common_ancestors(ancestors: Dict[str, Set[str]], u: str, v: str) -> Set[str]:
    common = ancestors[u] & ancestors[v]
    return {c for c in common if not any(d != c and c in ancestors[d] for d in common)}


@st.composite
def dag_and_pair(draw) -> Tuple[Graph, str, str]:
    """A DAG and two commits among its last ten (where long histories meet); one time
    in ten the same commit twice."""
    graph = draw(dags())
    tips = list(graph)[-10:]
    u = draw(st.sampled_from(tips))
    if draw(st.sampled_from([False] * 9 + [True])):
        return graph, u, u
    return graph, u, draw(st.sampled_from([t for t in tips if t != u]))


@settings(max_examples=200, deadline=None)
@given(case=dag_and_pair())
def test_merge_bases_are_the_lowest_common_ancestors(case):
    graph, u, v = case
    expected = _lowest_common_ancestors(_all_ancestors(graph), u, v)

    assert find_merge_bases(graph, u, v) == sorted(expected)


@settings(max_examples=100, deadline=None)
@given(case=dag_and_pair())
def test_find_merge_base_returns_the_only_merge_base_or_raises(case):
    graph, u, v = case
    expected = _lowest_common_ancestors(_all_ancestors(graph), u, v)

    if not expected:
        with pytest.raises(NoMergeBaseError):
            find_merge_base(graph, u, v)
    elif len(expected) > 1:
        with pytest.raises(MultipleMergeBasesError) as e:
            find_merge_base(graph, u, v)
        assert e.value.candidates == sorted(expected)
    else:
        assert find_merge_base(graph, u, v) == expected.pop()


@settings(max_examples=100, deadline=None)
@given(case=dag_and_pair())
def test_is_ancestor_follows_the_definition(case):
    graph, u, v = case
    ancestors = _all_ancestors(graph)

    assert (is_ancestor(graph, u, v), is_ancestor(graph, v, u)) == (u in ancestors[v], v in ancestors[u])


# Strategy for generating arbitrary text lines with valid newlines
_line_st = st.text(
    alphabet=st.characters(min_codepoint=32, max_codepoint=126),
    min_size=0,
    max_size=30,
).map(lambda s: (s + "\n").encode("utf-8"))

# Files of printable lines, or files of FILE_PIECES: repeated lines, CR, NUL (binary),
# bytes that are not UTF-8, no final line break.
_file_bytes_st = st.one_of(st.lists(_line_st, min_size=0, max_size=20).map(lambda lines: b"".join(lines)), files)

MERGE_INPUT_FEATURES = {
    "repeated_line": lambda f: len(set(f.splitlines())) < len(f.splitlines()),
    "crlf": lambda f: b"\r\n" in f,
    "lone_cr": lambda f: b"\r" in f.replace(b"\r\n", b""),
    "nul": lambda f: b"\x00" in f,
    "not_utf8": lambda f: b"\xff" in f,
    "no_final_line_break": lambda f: bool(f) and not f.endswith(b"\n"),
}


@pytest.mark.parametrize("feature", MERGE_INPUT_FEATURES)
def test_merge3_inputs_reach(feature: str):
    """At least one file in 20 has each input that the line merge treats specially."""
    assert share(draws(_file_bytes_st), MERGE_INPUT_FEATURES[feature]) >= 0.05


@settings(max_examples=100)
@given(base=_file_bytes_st, x=_file_bytes_st)
def test_property_merge3_identical_changes(base: bytes, x: bytes):
    """
    Formal algebraic invariant (DD Section 6.3):
    merge3(base, x, x) == x
    When both sides make identical changes, the result is x with zero conflicts.
    """
    res = merge3(base, x, x, "HEAD", "feature")
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == x


@settings(max_examples=100)
@given(base=_file_bytes_st, x=_file_bytes_st)
def test_property_merge3_unilateral_theirs(base: bytes, x: bytes):
    """
    Formal algebraic invariant (DD Section 6.3):
    merge3(base, base, x) == x
    When only theirs changes and ours is untouched, the result is x cleanly.
    """
    res = merge3(base, base, x, "HEAD", "feature")
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == x


@settings(max_examples=100)
@given(base=_file_bytes_st, x=_file_bytes_st)
def test_property_merge3_unilateral_ours(base: bytes, x: bytes):
    """
    Formal algebraic invariant (DD Section 6.3):
    merge3(base, x, base) == x
    When only ours changes and theirs is untouched, the result is x cleanly.
    """
    res = merge3(base, x, base, "HEAD", "feature")
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == x


@settings(max_examples=50)
@given(x=_file_bytes_st)
def test_property_merge3_idempotence(x: bytes):
    """
    Idempotent merge:
    merge3(x, x, x) == x
    """
    res = merge3(x, x, x, "HEAD", "feature")
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == x


def _base_count(case: Tuple[Graph, str, str]) -> int:
    graph, u, v = case
    return len(_lowest_common_ancestors(_all_ancestors(graph), u, v))


# What dag_and_pair must draw: pairs with no merge base, one, and several (criss-cross).
DAG_REACH = {
    "no_merge_base": lambda case: _base_count(case) == 0,
    "one_merge_base": lambda case: _base_count(case) == 1,
    "several_merge_bases": lambda case: _base_count(case) >= 2,
}


@pytest.mark.parametrize("feature", DAG_REACH)
def test_dag_and_pair_reach(feature: str):
    assert share(draws(dag_and_pair(), count=150), DAG_REACH[feature]) >= 0.05


@st.composite
def disjoint_edits(draw) -> Tuple[bytes, bytes, bytes, bytes]:
    """
    (base, ours, theirs, expected): one side replaces base[a1:a2] and the other
    base[b1:b2] with new lines, with at least one unchanged line between the two
    regions (an empty region is an insertion, no new lines a deletion). Lines are all
    different, so each side's change can only be read one way.
    """
    n = draw(st.integers(min_value=1, max_value=12))
    base = [f"base {i}\n".encode() for i in range(n)]
    a1 = draw(st.integers(min_value=0, max_value=n - 1))
    a2 = draw(st.integers(min_value=a1, max_value=n - 1))
    b1 = draw(st.integers(min_value=a2 + 1, max_value=n))
    b2 = draw(st.integers(min_value=b1, max_value=n))
    first = [f"first {i}\n".encode() for i in range(draw(st.integers(min_value=0, max_value=3)))]
    second = [f"second {i}\n".encode() for i in range(draw(st.integers(min_value=0, max_value=3)))]

    edit_first = base[:a1] + first + base[a2:]
    edit_second = base[:b1] + second + base[b2:]
    expected = base[:a1] + first + base[a2:b1] + second + base[b2:]
    ours, theirs = (edit_first, edit_second) if draw(st.booleans()) else (edit_second, edit_first)
    return tuple(b"".join(lines) for lines in (base, ours, theirs, expected))


@settings(max_examples=200)
@given(case=disjoint_edits())
def test_property_merge3_keeps_both_sides_disjoint_edits(case):
    """Edits to different parts of the file, apart by at least one line, merge cleanly
    and the result has both (the general algorithm, not the identical-side shortcuts)."""
    base, ours, theirs, expected = case
    res = merge3(base, ours, theirs, "HEAD", "feature")

    assert (res.content, res.is_conflict, res.conflict_count, res.is_binary) == (expected, False, 0, False)
