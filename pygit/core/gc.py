"""
Garbage collection (DD Section 4.3), mark phase: which objects are still reachable.

An object is reachable if a root leads to it: a commit leads to its tree and its
parents, a tree to its entries, a blob to nothing. Every object that is not reachable
can be removed without changing anything a ref, HEAD or the index can show.
"""

from pathlib import Path
from typing import Iterable, List, Set

from pygit.core.commit import parse_commit
from pygit.core.index import Index
from pygit.core.refs import get_head, list_refs
from pygit.core.tree import parse_tree
from pygit.storage.objects import read_object


def gc_roots(repo_root: Path) -> List[str]:
    """
    The objects history starts from, sorted: every ref, and HEAD (it can be detached on
    a commit no ref names). As in git, MERGE_HEAD is not a root: the commit being merged
    in is protected by the grace period, not by reachability.

    A broken ref or HEAD raises instead of being skipped: gc cannot tell what it pointed
    to, and deleting objects without knowing that could lose its history.
    """
    roots = set(list_refs(repo_root).values())
    _, head_sha = get_head(repo_root)  # None on an unborn branch
    if head_sha is not None:
        roots.add(head_sha)
    return sorted(roots)


def mark_reachable(repo_root: Path, roots: Iterable[str]) -> Set[str]:
    """
    Every object reachable from `roots`: a depth-first walk with an explicit stack (deep
    histories would overflow Python's recursion limit), reading each commit and tree
    once. Objects already marked are not read again, so a tree shared by many commits
    costs one read. Blobs are marked without being read: nothing lies below them.

    A missing or unreadable object raises: a reachable object gc cannot read means a
    damaged repository, and gc must not delete anything on an incomplete picture.
    """
    reachable: Set[str] = set()
    stack = list(roots)
    while stack:
        sha = stack.pop()
        if sha in reachable:
            continue
        reachable.add(sha)
        obj_type, data = read_object(repo_root, sha)
        if obj_type == "commit":
            commit = parse_commit(data)
            stack.append(commit.tree_sha)
            stack.extend(commit.parent_shas)
        elif obj_type == "tree":
            for entry in parse_tree(data):
                if entry.is_dir:
                    stack.append(entry.sha1)
                else:
                    reachable.add(entry.sha1)
    return reachable


def find_reachable(repo_root: Path) -> Set[str]:
    """
    Every object gc must keep: what the roots reach, plus every blob the index names, in
    all stages. A file that was added but not committed yet is only in the index, and a
    conflicted merge keeps its base, ours and theirs versions there (theirs may be named
    by nothing else, since MERGE_HEAD is not a root).
    """
    reachable = mark_reachable(repo_root, gc_roots(repo_root))
    reachable.update(entry.sha1 for entry in Index.read_from(repo_root).all_entries())
    return reachable
