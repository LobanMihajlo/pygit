"""
Lowest Common Ancestor (merge base) algorithms over a commit graph (DD Sections 5.2, 6.3).

Pure functions over a mapping commit_sha -> [parent_sha, ...]; reading that mapping from
the object store is core/log.py's job (DD 2.3: algo does no I/O).
"""

from collections import deque
from typing import Dict, List, Optional, Set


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

    Complexity, with V = commits in the graph, E = parent links, C = candidates found in
    step 3: steps 1 and 3 are one BFS each, O(V + E); step 4 runs one BFS per candidate,
    O(C * (V + E)). Usually C = 1 (one fork point), so O(V + E); C > 1 only when the
    history has criss-cross merges.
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
