"""
Commit Graph Traversal and Lowest Common Ancestor (LCA / merge-base) algorithms.
Implements Design Document Section 5.2 & Section 6.3.
Provides pure graph functions decoupled from disk I/O, along with a disk commit DAG loader.
"""

from collections import deque
import heapq
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from pygit.core.commit import Commit, parse_commit
from pygit.storage.objects import read_object


class GraphError(Exception):
    """Base exception for commit graph traversal errors."""
    pass


class NoMergeBaseError(GraphError):
    """Raised when two commits share no common ancestor (disconnected DAGs)."""
    pass


class MultipleMergeBasesError(GraphError):
    """
    Raised when find_merge_base encounters multiple independent LCAs (criss-cross merge).
    Contains candidates list.
    """

    def __init__(self, message: str, candidates: Optional[List[str]] = None):
        super().__init__(message)
        self.candidates: List[str] = candidates or []


def get_ancestors(graph: Dict[str, List[str]], start_sha: str) -> Set[str]:
    """
    Compute the reflexive-transitive closure of ancestors reachable from start_sha.
    Uses Breadth-First Search (BFS) in O(V + E) time.
    start_sha is included in the returned set.
    """
    visited: Set[str] = {start_sha}
    queue: deque[str] = deque([start_sha])

    while queue:
        curr = queue.popleft()
        for parent in graph.get(curr, []):
            if parent not in visited:
                visited.add(parent)
                queue.append(parent)

    return visited


def is_ancestor(graph: Dict[str, List[str]], potential_ancestor: str, descendant: str) -> bool:
    """
    Check if potential_ancestor is an ancestor of descendant (reflexive).
    Returns True if potential_ancestor == descendant or reachable via parent links.
    """
    if potential_ancestor == descendant:
        return True
    return potential_ancestor in get_ancestors(graph, descendant)


def find_merge_bases(graph: Dict[str, List[str]], sha_a: str, sha_b: str) -> List[str]:
    """
    Find all Lowest Common Ancestors (LCAs / merge-bases) between sha_a and sha_b.

    Algorithm (Design Document Section 5.2):
      1. BFS from sha_a collects anc(A).
      2. If sha_b is already in anc(A), sha_b is an ancestor of sha_a (fast-forward / up-to-date).
      3. BFS from sha_b stops at any node present in anc(A) and collects them as candidates.
      4. Minimality filter: from the candidates, eliminate any candidate that is a strict ancestor
         of another candidate.
      5. The remaining candidates are the LCAs, sorted deterministically.

    Complexity: O(V + E).
    """
    if sha_a == sha_b:
        return [sha_a]

    anc_a = get_ancestors(graph, sha_a)
    if sha_b in anc_a:
        return [sha_b]

    # BFS from sha_b stopping at nodes in anc_a
    candidates: Set[str] = set()
    queue: deque[str] = deque([sha_b])
    visited: Set[str] = {sha_b}

    while queue:
        curr = queue.popleft()
        if curr in anc_a:
            candidates.add(curr)
            # Prune search along this branch: any ancestor of curr cannot be a lowest common ancestor
            continue
        for parent in graph.get(curr, []):
            if parent not in visited:
                visited.add(parent)
                queue.append(parent)

    if not candidates:
        return []

    # Minimality filtering:
    # If candidate Ci is an ancestor of candidate Cj (Ci != Cj), Ci is not an LCA.
    strict_ancestors: Set[str] = set()
    for cand in candidates:
        anc = get_ancestors(graph, cand)
        anc.discard(cand)
        strict_ancestors.update(anc)

    lcas = [c for c in candidates if c not in strict_ancestors]
    return sorted(lcas)


def find_merge_base(graph: Dict[str, List[str]], sha_a: str, sha_b: str) -> str:
    """
    Find a single unique Lowest Common Ancestor.

    Returns:
        The 40-character hex SHA of the single LCA.

    Raises:
        NoMergeBaseError: If sha_a and sha_b share no common ancestors.
        MultipleMergeBasesError: If criss-cross merge results in multiple LCAs (DD Section 5.2).
    """
    bases = find_merge_bases(graph, sha_a, sha_b)
    if not bases:
        raise NoMergeBaseError(f"No common ancestor found between commits '{sha_a}' and '{sha_b}'")
    if len(bases) > 1:
        raise MultipleMergeBasesError(
            f"Multiple merge bases detected between commits '{sha_a}' and '{sha_b}': {bases}",
            candidates=bases,
        )
    return bases[0]


def topological_sort(graph: Dict[str, List[str]], roots: Iterable[str]) -> List[str]:
    """
    Topologically sort all reachable commits from roots such that a commit always appears
    before its parents (children before parents / reverse topological order).
    """
    visited: Set[str] = set()
    order: List[str] = []

    def dfs(node: str) -> None:
        if node in visited:
            return
        visited.add(node)
        for parent in graph.get(node, []):
            dfs(parent)
        order.append(node)

    for root in roots:
        dfs(root)

    order.reverse()
    return order


def load_commit_graph(repo_root: Path, start_shas: Iterable[str]) -> Dict[str, List[str]]:
    """
    Build an in-memory commit DAG mapping commit_sha -> list of parent_shas
    by iteratively reading commit objects from repo_root object storage.

    An unreadable commit, or a "parent" that is not a commit, is an error: treating it
    as a root would silently change the merge base (and so the merge result).
    """
    graph: Dict[str, List[str]] = {}
    visited: Set[str] = set()
    queue: deque[str] = deque([sha for sha in start_shas if sha])

    while queue:
        curr_sha = queue.popleft()
        if curr_sha in visited:
            continue
        visited.add(curr_sha)

        obj_type, payload = read_object(repo_root, curr_sha)
        if obj_type != "commit":
            raise GraphError(f"object {curr_sha} is a {obj_type}, not a commit")

        commit = parse_commit(payload)
        graph[curr_sha] = list(commit.parent_shas)

        for parent in commit.parent_shas:
            if parent not in visited:
                queue.append(parent)

    return graph


def traverse_commits(
    repo_root: Path,
    start_shas: Iterable[str],
    max_count: Optional[int] = None,
    first_parent: bool = False,
) -> Iterable[Tuple[str, Commit]]:
    """
    Traverse commit history DAG in reverse chronological order matching Git specification.
    Commits are yielded in descending order of committer timestamp (newest first).
    Uses a priority queue (max-heap) on committer timestamps, tie-breaking by discovery order.

    Args:
        repo_root: Root path of the repository containing the object store.
        start_shas: One or more starting commit SHAs (e.g. HEAD or branch heads).
        max_count: Optional maximum number of commits to yield.
        first_parent: If True, only the first parent of merge commits is followed.

    Yields:
        Tuple of (commit_sha, Commit object) in canonical traversal order.
    """
    visited: Set[str] = set()
    # Heap stores tuples: (-committer_time, counter, commit_sha, commit)
    heap: List[Tuple[int, int, str, Commit]] = []
    counter = 0
    yielded = 0

    def _enqueue(sha: str) -> None:
        nonlocal counter
        if not sha or sha in visited:
            return
        try:
            obj_type, payload = read_object(repo_root, sha)
        except Exception:
            return
        if obj_type != "commit":
            return
        commit = parse_commit(payload)
        heapq.heappush(heap, (-commit.committer_time, counter, sha, commit))
        counter += 1

    for start_sha in start_shas:
        _enqueue(start_sha)

    while heap:
        if max_count is not None and yielded >= max_count:
            break

        neg_time, _, current_sha, commit = heapq.heappop(heap)
        if current_sha in visited:
            continue
        visited.add(current_sha)

        yield current_sha, commit
        yielded += 1

        if first_parent:
            if commit.parent_shas:
                _enqueue(commit.parent_shas[0])
        else:
            for parent_sha in commit.parent_shas:
                _enqueue(parent_sha)
