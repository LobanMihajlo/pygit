"""
Unit tests for the Lowest Common Ancestor (merge base) algorithms.
Validates Design Document Section 5.2 and 6.3.
"""

import pytest

from pygit.algo.graph import (
    MultipleMergeBasesError,
    NoMergeBaseError,
    find_merge_base,
    find_merge_bases,
    get_ancestors,
    is_ancestor,
)


def test_get_ancestors_single_and_unknown():
    graph = {"A": []}
    assert get_ancestors(graph, "A") == {"A"}
    assert get_ancestors(graph, "UNKNOWN") == {"UNKNOWN"}


def test_get_ancestors_linear():
    # R <- C1 <- C2 <- C3
    graph = {
        "C3": ["C2"],
        "C2": ["C1"],
        "C1": ["R"],
        "R": [],
    }
    assert get_ancestors(graph, "C3") == {"C3", "C2", "C1", "R"}
    assert get_ancestors(graph, "C1") == {"C1", "R"}
    assert get_ancestors(graph, "R") == {"R"}


def test_is_ancestor():
    graph = {
        "C3": ["C2"],
        "C2": ["C1"],
        "C1": ["R"],
        "R": [],
    }
    assert is_ancestor(graph, "R", "C3") is True
    assert is_ancestor(graph, "C1", "C3") is True
    assert is_ancestor(graph, "C3", "C3") is True
    assert is_ancestor(graph, "C3", "R") is False
    assert is_ancestor(graph, "C2", "C1") is False


def test_find_merge_bases_reflexive():
    graph = {"A": []}
    assert find_merge_bases(graph, "A", "A") == ["A"]
    assert find_merge_base(graph, "A", "A") == "A"


def test_find_merge_bases_linear():
    # R <- A <- B <- C
    graph = {
        "C": ["B"],
        "B": ["A"],
        "A": ["R"],
        "R": [],
    }
    # Fast-forward / linear relationships
    assert find_merge_bases(graph, "A", "C") == ["A"]
    assert find_merge_base(graph, "A", "C") == "A"
    assert find_merge_bases(graph, "C", "A") == ["A"]
    assert find_merge_base(graph, "C", "A") == "A"
    assert find_merge_base(graph, "B", "C") == "B"
    assert find_merge_base(graph, "R", "C") == "R"


def test_find_merge_bases_diamond_fork_join():
    #        R
    #       / \
    #      B   C
    #       \ /
    #        D
    graph = {
        "D": ["B", "C"],
        "B": ["R"],
        "C": ["R"],
        "R": [],
    }
    # Two diverged branches B and C
    assert find_merge_bases(graph, "B", "C") == ["R"]
    assert find_merge_base(graph, "B", "C") == "R"
    assert find_merge_bases(graph, "C", "B") == ["R"]
    assert find_merge_base(graph, "C", "B") == "R"

    # Merge commit D and one of the branches
    assert find_merge_base(graph, "D", "B") == "B"
    assert find_merge_base(graph, "D", "C") == "C"


def test_find_merge_bases_criss_cross():
    # Classic criss-cross merge:
    #        R
    #       / \
    #      A   B
    #      |\ /|
    #      | X |
    #      |/ \|
    #      C   D
    # C merged A and B (parents: [A, B])
    # D merged B and A (parents: [B, A])
    graph = {
        "D": ["B", "A"],
        "C": ["A", "B"],
        "B": ["R"],
        "A": ["R"],
        "R": [],
    }
    bases = find_merge_bases(graph, "C", "D")
    assert bases == ["A", "B"]

    # Symmetric call
    bases_rev = find_merge_bases(graph, "D", "C")
    assert bases_rev == ["A", "B"]

    # find_merge_base should raise MultipleMergeBasesError in single-base mode
    with pytest.raises(MultipleMergeBasesError, match="^Multiple merge bases detected between commits 'C' and 'D'") as exc_info:
        find_merge_base(graph, "C", "D")
    assert exc_info.value.candidates == ["A", "B"]


def test_find_merge_bases_multi_parent_octopus():
    # R <- P1, P2, P3 <- M
    graph = {
        "M": ["P1", "P2", "P3"],
        "P1": ["R"],
        "P2": ["R"],
        "P3": ["R"],
        "R": [],
    }
    assert find_merge_bases(graph, "P1", "P2") == ["R"]
    assert find_merge_bases(graph, "P2", "P3") == ["R"]
    assert find_merge_base(graph, "M", "P1") == "P1"
    assert find_merge_base(graph, "M", "P3") == "P3"


def test_find_merge_bases_disconnected():
    # Two disjoint trees
    graph = {
        "A2": ["A1"],
        "A1": [],
        "B2": ["B1"],
        "B1": [],
    }
    assert find_merge_bases(graph, "A2", "B2") == []
    with pytest.raises(NoMergeBaseError, match="^No common ancestor found between commits 'A2' and 'B2'$"):
        find_merge_base(graph, "A2", "B2")


def test_find_merge_bases_redundant_shortcut():
    # Redundant bypass link:
    # R -> A -> B
    # R -> B (octopus or merge directly with root)
    graph = {
        "B": ["A", "R"],
        "A": ["R"],
        "R": [],
    }
    # Lowest common ancestor of A and B is A, not R!
    assert find_merge_bases(graph, "A", "B") == ["A"]
    assert find_merge_base(graph, "A", "B") == "A"
