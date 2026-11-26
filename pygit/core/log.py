"""
Reading commit history from the object store (DD Section 5.2).

The graph algorithms in algo/graph.py are pure functions over a commit -> parents
mapping; this module does the I/O that builds that mapping (for merge) and walks
history in date order (for log). An unreadable commit is always an error here:
treating it as a root would silently cut history short and could change the merge base.
"""

from collections import deque
import heapq
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from pygit.core.commit import Commit, parse_commit
from pygit.storage.objects import ObjectError, read_object


class HistoryError(Exception):
    """History cannot be read: a commit or a parent is missing, corrupt or not a commit."""


class NotACommitError(HistoryError):
    def __init__(self, sha: str, obj_type: str):
        super().__init__(f"object {sha} is a {obj_type}, not a commit")


class UnreadableParentError(HistoryError):
    """A parent of `child` cannot be read (missing, corrupt or not a commit)."""

    def __init__(self, parent: str, child: str):
        super().__init__(f"cannot read {parent}, a parent of commit {child}")
        self.parent = parent
        self.child = child


def read_commit(repo_root: Path, sha: str) -> Commit:
    """Read and parse the commit `sha`; any other object type is an error."""
    obj_type, payload = read_object(repo_root, sha)
    if obj_type != "commit":
        raise NotACommitError(sha, obj_type)
    return parse_commit(payload)


def _read_parent(repo_root: Path, parent: str, child: str) -> Commit:
    try:
        return read_commit(repo_root, parent)
    except (ObjectError, NotACommitError) as e:
        raise UnreadableParentError(parent, child) from e


def load_commit_graph(repo_root: Path, start_shas: Iterable[str]) -> Dict[str, List[str]]:
    """
    Build the commit -> parents mapping of everything reachable from start_shas
    (the input of algo.graph.find_merge_base).
    """
    graph: Dict[str, List[str]] = {}
    queue: deque[Tuple[str, Optional[str]]] = deque((sha, None) for sha in start_shas if sha)
    while queue:
        sha, child = queue.popleft()
        if sha in graph:
            continue
        commit = read_commit(repo_root, sha) if child is None else _read_parent(repo_root, sha, child)
        graph[sha] = list(commit.parent_shas)
        queue.extend((parent, sha) for parent in commit.parent_shas if parent not in graph)

    return graph


def traverse_commits(
    repo_root: Path,
    start_shas: Iterable[str],
    max_count: Optional[int] = None,
    first_parent: bool = False,
) -> Iterator[Tuple[str, Commit]]:
    """
    Yield (sha, commit) newest committer date first, like git log's default order.

    A max-heap on committer time (ties: the order commits were discovered) picks the next
    commit; first_parent follows only the first parent of merge commits. As in git, a
    commit's parents are read before the commit is shown, so a missing parent stops the
    walk before its child is printed.
    """
    seen: Set[str] = set()
    heap: List[Tuple[int, int, str, Commit]] = []
    counter = 0

    def push(sha: str, commit: Commit) -> None:
        nonlocal counter
        seen.add(sha)
        heapq.heappush(heap, (-commit.committer_time, counter, sha, commit))
        counter += 1

    for sha in start_shas:
        if not sha or sha in seen:
            continue
        obj_type, payload = read_object(repo_root, sha)
        if obj_type == "commit":  # git log shows only commits: a tree or blob start shows nothing
            push(sha, parse_commit(payload))

    yielded = 0
    while heap and (max_count is None or yielded < max_count):
        _, _, sha, commit = heapq.heappop(heap)
        parents = commit.parent_shas[:1] if first_parent else commit.parent_shas
        for parent in parents:
            if parent not in seen:
                push(parent, _read_parent(repo_root, parent, sha))
        yield sha, commit
        yielded += 1
