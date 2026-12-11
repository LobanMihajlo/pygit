"""
Unit tests for the Lowest Common Ancestor (merge base) algorithms.
Validates Design Document Section 5.2 and 6.3.
"""

from collections.abc import Iterator, Mapping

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


@pytest.mark.parametrize(("graph", "a", "b", "bases"), [
    # B's side reaches Y, which has no key: it ends there and meets nothing of A's.
    pytest.param({"A": ["X"], "B": ["Y"], "X": []}, "A", "B", [], id="a_side_commit"),
    # The only candidate, P, has no key: the minimality filter starts from no parents.
    pytest.param({"A": ["P"], "B": ["P"]}, "A", "B", ["P"], id="a_candidate"),
    # X is the candidate; R, its parent, has no key: the filter's search ends at R.
    pytest.param({"A": ["X"], "B": ["X"], "X": ["R"]}, "A", "B", ["X"], id="below_a_candidate"),
    # Both tips have no key at all: each is only itself.
    pytest.param({}, "A", "B", [], id="both_tips"),
])
def test_find_merge_bases_reads_a_commit_without_a_key_as_one_without_parents(graph, a, b, bases):
    """
    A graph may list a parent it has no key for (one built from part of a history).
    Every search reads such a commit as one with no parents: the result is the one of
    the same graph with an empty parent list added for it.
    """
    listed = {p for parents in graph.values() for p in parents} | {a, b}
    completed = {sha: graph.get(sha, []) for sha in listed}

    assert find_merge_bases(graph, a, b) == bases == find_merge_bases(completed, a, b)


class CountingGraph(Mapping):
    """A commit graph that counts the parent lists read from it: the work of a search."""

    def __init__(self, parents: dict[str, list[str]]):
        self._parents = parents
        self.lookups = 0

    def __getitem__(self, sha: str) -> list[str]:
        self.lookups += 1
        return self._parents[sha]

    def __iter__(self) -> Iterator[str]:
        return iter(self._parents)

    def __len__(self) -> int:
        return len(self._parents)


def _chain_of_diamonds(count: int) -> dict[str, list[str]]:
    """
    R, then `count` diamonds: each splits into two commits and joins again, so the
    number of paths from the top down to R doubles with each diamond. A is a second
    child of R: the merge base of A and the top is R, and the search from the top
    meets A's history only at R.
    """
    graph = {"R": [], "A": ["R"]}
    below = "R"
    for i in range(count):
        graph[f"L{i}"], graph[f"R{i}"] = [below], [below]
        graph[f"J{i}"] = [f"L{i}", f"R{i}"]
        below = f"J{i}"
    return graph


def _shared_history_merged_again_and_again(count: int) -> dict[str, list[str]]:
    """
    A chain S0..S{count-1}; a branch whose commit Bi merges Si, and A on top of the
    chain. The search from the branch's tip meets the chain at every Si, so all of
    them are candidates; only the last one is not an ancestor of another.
    """
    graph = {"S0": [], "B0": ["S0"]}
    for i in range(1, count):
        graph[f"S{i}"] = [f"S{i - 1}"]
        graph[f"B{i}"] = [f"B{i - 1}", f"S{i}"]
    graph["A"] = [f"S{count - 1}"]
    return graph


@pytest.mark.parametrize(("graph", "tip", "base"), [
    pytest.param(_chain_of_diamonds(12), "J11", "R", id="chain_of_12_diamonds"),
    pytest.param(_shared_history_merged_again_and_again(100), "B99", "S99", id="100_candidates"),
])
def test_find_merge_bases_reads_each_commit_a_bounded_number_of_times(graph, tip: str, base: str):
    """
    The work is linear (the docstring's O(V + E)): each of the three searches reads a
    commit's parents at most once, and the minimality filter reads each candidate's
    once more to start, so at most 4 reads per commit. Two shapes that punish a
    search revisiting commits: on the diamonds the number of paths doubles per diamond
    (2**12 paths here), and the repeated merges make 100 candidates, where one search
    per candidate or per pair of candidates reads the chain 100 or 10,000 times.
    """
    counting = CountingGraph(graph)

    assert find_merge_bases(counting, "A", tip) == [base]
    assert counting.lookups <= 4 * len(graph)
