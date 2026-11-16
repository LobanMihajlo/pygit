"""
Property-based testing with Hypothesis for commit DAG and Lowest Common Ancestor (LCA) algorithms.
Implements formal verification specified in Design Document Section 6.3.
"""

from typing import Dict, List, Tuple
from hypothesis import given, settings, strategies as st

from pygit.algo.graph import (
    find_merge_bases,
    get_ancestors,
    is_ancestor,
)
from pygit.algo.merge import merge3


@st.composite
def random_dag_and_pair(draw) -> Tuple[Dict[str, List[str]], str, str]:
    """
    Generate an acyclic commit graph by construction (DD Section 6.3).
    For node i, parents are chosen strictly from {0 ... i-1}.
    """
    num_nodes = draw(st.integers(min_value=5, max_value=60))
    nodes = [f"c_{i:02d}" for i in range(num_nodes)]
    graph: Dict[str, List[str]] = {nodes[0]: []}

    for i in range(1, num_nodes):
        # Pick 1 to min(3, i) parents from preceding nodes
        max_parents = min(3, i)
        k = draw(st.integers(min_value=1, max_value=max_parents))
        possible_parents = nodes[:i]
        parents = draw(st.lists(st.sampled_from(possible_parents), min_size=k, max_size=k, unique=True))
        graph[nodes[i]] = sorted(parents)

    u = draw(st.sampled_from(nodes))
    v = draw(st.sampled_from(nodes))
    return graph, u, v


@settings(max_examples=100)
@given(dag_and_pair=random_dag_and_pair())
def test_property_lca_mathematical_invariants(dag_and_pair):
    """
    Formally verify mathematical LCA invariants on fuzzed DAG topologies:
    1. Every LCA is a common ancestor: lca in anc(u) and lca in anc(v).
    2. Minimality/Maximality: No common ancestor c is a strict descendant of lca.
    3. Mutual Incomparability: No two LCAs are ancestors of each other.
    4. Symmetry: find_merge_bases(u, v) == find_merge_bases(v, u).
    """
    graph, u, v = dag_and_pair

    anc_u = get_ancestors(graph, u)
    anc_v = get_ancestors(graph, v)
    common_ancestors = anc_u & anc_v

    lcas_uv = find_merge_bases(graph, u, v)
    lcas_vu = find_merge_bases(graph, v, u)

    # Invariant 4: Symmetry / Commutativity
    assert lcas_uv == lcas_vu, f"Asymmetric LCAs for {u} and {v}: {lcas_uv} vs {lcas_vu}"

    if not common_ancestors:
        # If no common ancestor exists, LCA list must be empty
        assert lcas_uv == []
        return

    # Invariant 2: At least one LCA must exist if common ancestors exist
    assert len(lcas_uv) >= 1, f"Common ancestors exist {common_ancestors} but no LCA found for {u}, {v}"

    # Invariant 1: Every LCA must be in common_ancestors
    for lca in lcas_uv:
        assert lca in common_ancestors, f"LCA {lca} is not in common_ancestors {common_ancestors}"

    # Invariant 2: No common ancestor is a strict descendant of an LCA
    # (i.e. if c is in common_ancestors and lca in anc(c), then c == lca)
    for lca in lcas_uv:
        for c in common_ancestors:
            if is_ancestor(graph, lca, c) and c != lca:
                assert False, (
                    f"Candidate {lca} is not a lowest common ancestor: "
                    f"common ancestor {c} is a descendant of {lca}"
                )

    # Invariant 3: Mutual Incomparability between multiple LCAs
    for i, l1 in enumerate(lcas_uv):
        for j, l2 in enumerate(lcas_uv):
            if i != j:
                assert not is_ancestor(graph, l1, l2), f"LCA {l1} is an ancestor of LCA {l2}"
                assert not is_ancestor(graph, l2, l1), f"LCA {l2} is an ancestor of LCA {l1}"


@settings(max_examples=20)
@given(dag_and_pair=random_dag_and_pair())
def test_property_lca_reflexivity(dag_and_pair):
    """Verify reflexive invariant: LCA(u, u) == [u]."""
    graph, u, _ = dag_and_pair
    assert find_merge_bases(graph, u, u) == [u]


def test_property_lca_large_dag_100_nodes():
    """
    Verify LCA correctness on a generated DAG with 120 nodes as specified in DD Section 6.3.
    """
    n = 120
    nodes = [f"node_{i:03d}" for i in range(n)]
    graph: Dict[str, List[str]] = {nodes[0]: []}

    # Deterministic multi-branch generator
    for i in range(1, n):
        # Connect to up to 2 prior nodes
        parents = [nodes[i - 1]]
        if i >= 4 and i % 3 == 0:
            parents.append(nodes[i - 4])
        graph[nodes[i]] = parents

    # Test arbitrary pairs
    u = nodes[115]
    v = nodes[118]
    lcas = find_merge_bases(graph, u, v)
    assert len(lcas) >= 1

    common = get_ancestors(graph, u) & get_ancestors(graph, v)
    for l in lcas:
        assert l in common
        # Minimality check
        for c in common:
            if c != l:
                assert not is_ancestor(graph, l, c)


# Strategy for generating arbitrary text lines with valid newlines
_line_st = st.text(
    alphabet=st.characters(min_codepoint=32, max_codepoint=126),
    min_size=0,
    max_size=30,
).map(lambda s: (s + "\n").encode("utf-8"))

_file_bytes_st = st.lists(_line_st, min_size=0, max_size=20).map(lambda lines: b"".join(lines))


@settings(max_examples=100)
@given(base=_file_bytes_st, x=_file_bytes_st)
def test_property_merge3_identical_changes(base: bytes, x: bytes):
    """
    Formal algebraic invariant (DD Section 6.3):
    merge3(base, x, x) == x
    When both sides make identical changes, the result is x with zero conflicts.
    """
    res = merge3(base, x, x)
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
    res = merge3(base, base, x)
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
    res = merge3(base, x, base)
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
    res = merge3(x, x, x)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == x

