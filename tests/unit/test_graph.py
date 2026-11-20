"""
Unit tests for commit graph traversal and Lowest Common Ancestor (LCA) algorithms.
Validates Design Document Section 5.2 and 6.3.
"""

from pathlib import Path
import pytest

from pygit.algo.graph import (
    MultipleMergeBasesError,
    NoMergeBaseError,
    find_merge_base,
    find_merge_bases,
    get_ancestors,
    is_ancestor,
    load_commit_graph,
    topological_sort,
    traverse_commits,
)
from pygit.core.commit import Commit, serialize_commit
from pygit.storage.objects import write_object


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
    with pytest.raises(MultipleMergeBasesError) as exc_info:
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
    with pytest.raises(NoMergeBaseError):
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


def test_topological_sort():
    graph = {
        "D": ["B", "C"],
        "B": ["A"],
        "C": ["A"],
        "A": [],
    }
    order = topological_sort(graph, ["D"])
    assert order.index("D") < order.index("B")
    assert order.index("D") < order.index("C")
    assert order.index("B") < order.index("A")
    assert order.index("C") < order.index("A")



def test_load_commit_graph_from_storage(repo: Path):
    """Verify load_commit_graph correctly reads real commits from object storage."""
    tree_sha = write_object(repo, "tree", b"")

    # Create commit R
    c_r = Commit(
        tree_sha=tree_sha,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=1700000000,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=1700000000,
        committer_tz="+0000",
        message="Root commit",
        parent_shas=[],
    )
    sha_r = write_object(repo, "commit", serialize_commit(c_r))

    # Create commit A with parent R
    c_a = Commit(
        tree_sha=tree_sha,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=1700000100,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=1700000100,
        committer_tz="+0000",
        message="Branch A",
        parent_shas=[sha_r],
    )
    sha_a = write_object(repo, "commit", serialize_commit(c_a))

    # Create commit B with parent R
    c_b = Commit(
        tree_sha=tree_sha,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=1700000200,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=1700000200,
        committer_tz="+0000",
        message="Branch B",
        parent_shas=[sha_r],
    )
    sha_b = write_object(repo, "commit", serialize_commit(c_b))

    graph = load_commit_graph(repo, [sha_a, sha_b])
    assert sha_a in graph
    assert sha_b in graph
    assert sha_r in graph
    assert graph[sha_a] == [sha_r]
    assert graph[sha_b] == [sha_r]
    assert graph[sha_r] == []

    assert find_merge_base(graph, sha_a, sha_b) == sha_r


def test_traverse_commits_chronological_order(repo: Path):
    """
    traverse_commits yields commits in descending order of committer timestamp,
    ensuring that across merge branches, newer commits are yielded before older commits.
    """
    tree_sha = write_object(repo, "tree", b"")

    # Root commit at t = 100
    c_root = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "root", [])
    sha_root = write_object(repo, "commit", serialize_commit(c_root))

    # Parent 1 on branch 1 at t = 200 (older branch)
    c_p1 = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "p1 (older)", [sha_root])
    sha_p1 = write_object(repo, "commit", serialize_commit(c_p1))

    # Parent 2 on branch 2 at t = 300 (newer branch)
    c_p2 = Commit(tree_sha, "A", "a@ex.com", 300, "+0000", "A", "a@ex.com", 300, "+0000", "p2 (newer)", [sha_root])
    sha_p2 = write_object(repo, "commit", serialize_commit(c_p2))

    # Merge commit at t = 400 with parents [p1, p2]
    c_merge = Commit(tree_sha, "A", "a@ex.com", 400, "+0000", "A", "a@ex.com", 400, "+0000", "merge", [sha_p1, sha_p2])
    sha_merge = write_object(repo, "commit", serialize_commit(c_merge))

    # Traversal must follow: merge (400) -> p2 (300) -> p1 (200) -> root (100)
    shas = [sha for sha, _ in traverse_commits(repo, [sha_merge])]
    assert shas == [sha_merge, sha_p2, sha_p1, sha_root]


def test_traverse_commits_first_parent_flag(repo: Path):
    """first_parent=True ignores secondary parents of merge commits."""
    tree_sha = write_object(repo, "tree", b"")

    c_root = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "root", [])
    sha_root = write_object(repo, "commit", serialize_commit(c_root))

    c_p1 = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "p1", [sha_root])
    sha_p1 = write_object(repo, "commit", serialize_commit(c_p1))

    c_p2 = Commit(tree_sha, "A", "a@ex.com", 300, "+0000", "A", "a@ex.com", 300, "+0000", "p2", [sha_root])
    sha_p2 = write_object(repo, "commit", serialize_commit(c_p2))

    c_merge = Commit(tree_sha, "A", "a@ex.com", 400, "+0000", "A", "a@ex.com", 400, "+0000", "merge", [sha_p1, sha_p2])
    sha_merge = write_object(repo, "commit", serialize_commit(c_merge))

    # First parent only: merge -> p1 -> root (p2 is completely omitted)
    shas = [sha for sha, _ in traverse_commits(repo, [sha_merge], first_parent=True)]
    assert shas == [sha_merge, sha_p1, sha_root]


def test_traverse_commits_max_count(repo: Path):
    """max_count limits the total number of yielded commits."""
    tree_sha = write_object(repo, "tree", b"")

    c1 = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "c1", [])
    sha1 = write_object(repo, "commit", serialize_commit(c1))

    c2 = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "c2", [sha1])
    sha2 = write_object(repo, "commit", serialize_commit(c2))

    c3 = Commit(tree_sha, "A", "a@ex.com", 300, "+0000", "A", "a@ex.com", 300, "+0000", "c3", [sha2])
    sha3 = write_object(repo, "commit", serialize_commit(c3))

    shas = [sha for sha, _ in traverse_commits(repo, [sha3], max_count=2)]
    assert shas == [sha3, sha2]
