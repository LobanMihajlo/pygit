"""
Garbage collection (DD Section 4.3): mark, then sweep.

Mark: an object is reachable if a root leads to it: a commit leads to its tree and its
parents, a tree to its entries, a blob to nothing. Every object that is not reachable
can be removed without changing anything a ref, HEAD or the index can show.

Sweep: unreachable loose objects, and temporary files of interrupted object writes, are
removed only once they are older than the grace period, and only with --prune. An object
younger than the grace period also keeps what it refers to.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Iterable, Iterator, List, Set, Tuple

from pygit.core.commit import parse_commit
from pygit.core.index import Index
from pygit.core.refs import get_head, list_refs
from pygit.core.tree import parse_tree
from pygit.storage.objects import OBJECT_TMP_PREFIX, ObjectNotFoundError, get_object_path, read_object


def gc_roots(repo_root: Path) -> List[str]:
    """
    The objects history starts from, sorted: every ref, and HEAD (it can be detached on
    a commit no ref names). As in git, MERGE_HEAD is not a root: the commit being merged
    in is protected by the grace period, not by reachability.

    A broken ref or HEAD raises instead of being skipped: gc cannot tell what it pointed
    to, and deleting objects without knowing that could lose its history.
    """
    roots = set(list_refs(repo_root).values())
    head_sha = get_head(repo_root).commit  # None on an unborn branch
    if head_sha is not None:
        roots.add(head_sha)
    return sorted(roots)


def mark_reachable(repo_root: Path, roots: Iterable[str], skip_missing: bool = False) -> Set[str]:
    """
    Every object reachable from `roots`: a depth-first walk with an explicit stack (deep
    histories would overflow Python's recursion limit), reading each commit and tree
    once. Objects already marked are not read again, so a tree shared by many commits
    costs one read. Blobs are not read, as nothing lies below them, but each must exist.

    A missing or unreadable object raises: a reachable object gc cannot read means a
    damaged repository, and gc must not delete anything on an incomplete picture. With
    skip_missing, a missing object is left out instead (git's prune does so for the
    objects young unreachable ones refer to: garbage may well point at removed garbage).
    """
    reachable: Set[str] = set()
    stack = list(roots)
    while stack:
        sha = stack.pop()
        if sha in reachable:
            continue
        try:
            obj_type, data = read_object(repo_root, sha)
        except ObjectNotFoundError:
            if skip_missing:
                continue
            raise
        reachable.add(sha)
        if obj_type == "commit":
            commit = parse_commit(data)
            stack.append(commit.tree_sha)
            stack.extend(commit.parent_shas)
        elif obj_type == "tree":
            for entry in parse_tree(data):
                if entry.is_dir:
                    stack.append(entry.sha1)
                elif entry.sha1 not in reachable:
                    if skip_missing and not get_object_path(repo_root, entry.sha1).is_file():
                        continue
                    _require_object(repo_root, entry.sha1)
                    reachable.add(entry.sha1)
    return reachable


def _require_object(repo_root: Path, sha: str) -> None:
    """Raise ObjectNotFoundError unless the object's file exists. Only its presence is
    checked: reading every blob would make gc read the whole history's content."""
    path = get_object_path(repo_root, sha)
    if not path.is_file():
        raise ObjectNotFoundError(f"Object {sha} not found at {path}")


def find_reachable(repo_root: Path) -> Set[str]:
    """
    Every object gc must keep: what the roots reach, plus every blob the index names, in
    all stages. A file that was added but not committed yet is only in the index, and a
    conflicted merge keeps its base, ours and theirs versions there (theirs may be named
    by nothing else, since MERGE_HEAD is not a root).
    """
    reachable = mark_reachable(repo_root, gc_roots(repo_root))
    for entry in Index.read_from(repo_root).all_entries():
        if entry.sha1 not in reachable:
            _require_object(repo_root, entry.sha1)
            reachable.add(entry.sha1)
    return reachable


GRACE_PERIOD_SECONDS = 14 * 24 * 60 * 60  # two weeks, git's default gc.pruneExpire

# An object prune has set aside to check its age again: objects/<2 hex>/gc_pruning_<38 hex>.
SET_ASIDE_PREFIX = "gc_pruning_"

_FANOUT = re.compile(r"[0-9a-f]{2}")
_REST = re.compile(r"[0-9a-f]{38}")


@dataclass(frozen=True)
class GcPlan:
    """
    What gc found, all lists sorted:
      expired:   unreachable objects older than the grace period (removed by --prune)
      recent:    unreachable objects inside the grace period (kept: a running command
                 may be about to refer to them)
      protected: old unreachable objects a recent one refers to (kept with it: a branch
                 made at a recent commit must find its trees, blobs and parents)
      stale_tmp: temporary files of object writes older than the grace period, and copies
                 of objects an interrupted prune set aside whose object is in place again
                 (removed by --prune); a newer tmp file may belong to a write in progress
    """
    expired: List[str]
    recent: List[str]
    protected: List[str]
    stale_tmp: List[Path]


def _object_dir_files(repo_root: Path) -> Iterator[Tuple[str, Path]]:
    """(fan-out directory name, file) for every file in .pygit/objects/<2 hex>/. Other
    directories and files are not gc's: it never looks at or removes them."""
    objects = repo_root / ".pygit" / "objects"
    for fanout in sorted(objects.iterdir()):
        if fanout.is_dir() and _FANOUT.fullmatch(fanout.name):
            for path in sorted(fanout.iterdir()):
                yield fanout.name, path


def plan_gc(repo_root: Path, now: float) -> GcPlan:
    """
    First put back what an interrupted prune set aside, then mark, then list the object
    files: an object written after marking began has a fresh mtime and is kept by the
    grace period. Recent unreachable objects are roots too (DD Section 4.3), so what they
    refer to is kept however old it is. prune checks each age again before removing.
    """
    _put_back_set_aside(repo_root)
    reachable = find_reachable(repo_root)
    expire_before = now - GRACE_PERIOD_SECONDS
    old_garbage: List[str] = []
    recent: List[str] = []
    stale_tmp: List[Path] = []
    for fanout, path in _object_dir_files(repo_root):
        old = path.lstat().st_mtime < expire_before
        if path.name.startswith(OBJECT_TMP_PREFIX):
            if old:
                stale_tmp.append(path)
        elif path.name.startswith(SET_ASIDE_PREFIX):
            stale_tmp.append(path)  # left only when its object is in place again
        elif _REST.fullmatch(path.name) and fanout + path.name not in reachable:
            (old_garbage if old else recent).append(fanout + path.name)
    kept_by_recent = mark_reachable(repo_root, recent, skip_missing=True)
    expired = [sha for sha in old_garbage if sha not in kept_by_recent]
    protected = [sha for sha in old_garbage if sha in kept_by_recent]
    return GcPlan(expired, recent, protected, stale_tmp)


def _put_back_set_aside(repo_root: Path) -> None:
    """
    A prune killed between setting an object aside and removing or restoring it leaves
    gc_pruning_<rest>, and the object is missing from its place. Put it back: it is a
    whole object file (an old one at worst, which a later prune removes again). os.link
    never replaces: if a command has written the object anew meanwhile, that fresh copy
    (and its fresh mtime) stays, and the leftover is a duplicate for --prune to remove.
    A file another gc moves at the same time is skipped.
    """
    for _, path in _object_dir_files(repo_root):
        if path.name.startswith(SET_ASIDE_PREFIX):
            try:
                os.link(path, path.with_name(path.name[len(SET_ASIDE_PREFIX):]))
                os.unlink(path)
            except (FileExistsError, FileNotFoundError):
                continue


def prune(repo_root: Path, plan: GcPlan, now: float) -> List[Path]:
    """
    Remove the plan's expired objects and stale temporary files; returns the files
    removed. A command may have written (freshened) an expired object since the plan
    was made, and be about to refer to it. gc holds no lock a writer respects, so it
    checks again (DD Section 4.3): it first moves the object aside, out of every
    writer's reach, then reads its mtime. A writer that freshened it before the move
    made it fresh, and it is put back; one that comes after the move does not find it
    and writes a new copy (write_object). Only an object still old once set aside is
    removed. A file already gone (another gc) is skipped.
    """
    expire_before = now - GRACE_PERIOD_SECONDS
    removed: List[Path] = []
    for sha in plan.expired:
        path = get_object_path(repo_root, sha)
        aside = path.with_name(SET_ASIDE_PREFIX + path.name)
        try:
            os.rename(path, aside)
            if aside.lstat().st_mtime >= expire_before:
                os.replace(aside, path)  # fresh: a command is about to refer to it
                continue
            os.unlink(aside)
        except FileNotFoundError:
            continue
        removed.append(path)
    for path in plan.stale_tmp:  # only their own writer uses them, and never this late
        try:
            if path.name.startswith(OBJECT_TMP_PREFIX) and path.lstat().st_mtime >= expire_before:
                continue
            os.unlink(path)
        except FileNotFoundError:
            continue
        removed.append(path)
    return removed
