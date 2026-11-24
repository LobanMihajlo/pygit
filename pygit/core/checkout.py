"""
Checkout engine for PyGit (DD Section 4.4 & Section 7 M4).
Handles branch switching, detached HEAD, working tree synchronization,
conflict detection pre-flight invariants, index rebuilding, and atomic ref updates.
"""

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pygit.core.branch import create_branch, validate_branch_name
from pygit.core.commit import parse_commit
from pygit.core.index import Index, IndexEntry, update_index
from pygit.core.refs import RefError, _read_ref_file, get_head, resolve_ref
from pygit.core.tree import flatten_tree
from pygit.core.worktree import is_modified, materialize_entry, remove_worktree_path
from pygit.storage.lockfile import LockFile
from pygit.storage.objects import read_object


class CheckoutConflictError(RefError):
    """Raised when uncommitted or untracked changes collide with target checkout."""

    def __init__(self, message: str, untracked: Optional[List[str]] = None, dirty: Optional[List[str]] = None):
        super().__init__(message)
        self.untracked = untracked or []
        self.dirty = dirty or []


@dataclass
class CheckoutResult:
    """Summary of checkout operation."""
    target_commit_sha: str
    branch_name: Optional[str]
    is_new_branch: bool
    is_detached: bool
    already_on_branch: bool
    files_updated: int
    files_removed: int


def check_checkout_conflicts(
    repo_root: Path,
    current_index: Index,
    target_tree_files: Dict[str, Tuple[int, str]],
) -> Tuple[List[str], List[str]]:
    """
    Inspect working tree and index against target tree before any disk writes.
    Returns:
        (untracked_conflicts, dirty_conflicts)
    """
    untracked_conflicts: List[str] = []
    dirty_conflicts: List[str] = []

    # 1. Check for untracked files/directories that would be overwritten by target tree
    for path in target_tree_files:
        if path not in current_index.entries:
            disk_path = repo_root / path
            if disk_path.is_file() or disk_path.is_symlink() or disk_path.is_dir():
                untracked_conflicts.append(path)

        # Check if any parent directory of a target file collides with an untracked file on disk
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent_dir = "/".join(parts[:i])
            if parent_dir not in current_index.entries:
                parent_path = repo_root / parent_dir
                if parent_path.is_file() or parent_path.is_symlink():
                    untracked_conflicts.append(parent_dir)

    # 2. Check for locally modified tracked files that differ in target or are deleted in target
    index_file = repo_root / ".pygit" / "index"
    index_mtime_ns = None
    if index_file.exists():
        try:
            index_mtime_ns = index_file.stat().st_mtime_ns
        except OSError:
            pass

    for path, entry in current_index.entries.items():
        target_info = target_tree_files.get(path)

        # Check if file has local changes on disk
        if is_modified(repo_root, entry, index_mtime_ns=index_mtime_ns):
            if target_info is None:
                # Target deletes this file -> conflict
                dirty_conflicts.append(path)
            elif target_info[1] != entry.sha1:
                # Target changes this file -> conflict
                dirty_conflicts.append(path)

    untracked_conflicts = sorted(set(untracked_conflicts))
    dirty_conflicts = sorted(set(dirty_conflicts))
    return untracked_conflicts, dirty_conflicts


def _sync_worktree_and_index(
    repo_root: Path,
    current_index: Index,
    target_tree_files: Dict[str, Tuple[int, str]],
    force: bool,
) -> Tuple[int, int]:
    """
    Pre-flight checks, worktree update and index rebuild for checkout.
    Runs inside update_index(): index.lock is held from the read of current_index until
    the new index is written, so no other command can change the index in between.
    Returns (files_updated, files_removed).
    """
    # 3. Pre-flight conflict check (DD Section 4.4)
    if not force:
        # Conflicted paths have no merged entry to compare against; like git, refuse
        # until they are resolved (add/rm) or the merge is aborted.
        unmerged = current_index.unmerged_paths()
        if unmerged:
            needs_merge = "".join(f"{p}: needs merge\n" for p in unmerged)
            raise CheckoutConflictError(
                f"error: you need to resolve your current index first\n{needs_merge}".rstrip("\n")
            )
        untracked, dirty = check_checkout_conflicts(repo_root, current_index, target_tree_files)
        if untracked:
            files_str = "\n".join(f"\t{f}" for f in untracked)
            msg = (
                f"error: The following untracked working tree files would be overwritten by checkout:\n"
                f"{files_str}\n"
                f"Please move or remove them before you switch branches.\nAborting"
            )
            raise CheckoutConflictError(msg, untracked=untracked)
        if dirty:
            files_str = "\n".join(f"\t{f}" for f in dirty)
            msg = (
                f"error: Your local changes to the following files would be overwritten by checkout:\n"
                f"{files_str}\n"
                f"Please commit your changes or stash them before you switch branches.\nAborting"
            )
            raise CheckoutConflictError(msg, dirty=dirty)

    # 4. Synchronize working tree files
    files_removed = 0
    files_updated = 0

    # Delete tracked files not in target tree (all stages: with --force a conflicted
    # path that the target does not have must go too, e.g. during merge --abort)
    for path in sorted(current_index.all_paths()):
        if path not in target_tree_files:
            if remove_worktree_path(repo_root, path):
                files_removed += 1

    # Write / update target files
    for path, (mode, blob_sha) in target_tree_files.items():
        file_path = repo_root / path
        existing_entry = current_index.entries.get(path)

        # If not force and file is identical in current index and already exists on disk,
        # preserve disk file so any local modifications are carried over cleanly
        if not force and existing_entry and file_path.exists():
            if existing_entry.sha1 == blob_sha and existing_entry.mode == mode:
                continue
            elif existing_entry.sha1 == blob_sha and existing_entry.mode != mode:
                # Mode-only change
                if mode == 0o100755:
                    os.chmod(file_path, 0o755)
                elif mode == 0o100644:
                    os.chmod(file_path, 0o644)
                files_updated += 1
                continue

        _, blob_data = read_object(repo_root, blob_sha)
        materialize_entry(repo_root, path, mode, blob_data)
        files_updated += 1

    # 5. Rebuild binary index from target tree files with fresh stat
    new_index = Index()
    for path, (mode, blob_sha) in sorted(target_tree_files.items()):
        file_path = repo_root / path
        existing_entry = current_index.entries.get(path)
        # If preserving an unchanged file that was carried over, preserve its existing index entry
        if (
            not force
            and existing_entry
            and existing_entry.sha1 == blob_sha
            and existing_entry.mode == mode
            and file_path.exists()
        ):
            new_index.add(existing_entry)
        else:
            stat_res = file_path.lstat()
            entry = IndexEntry.from_stat(path, blob_sha, stat_res)
            new_index.add(entry)

    current_index.replace_with(new_index)
    return files_updated, files_removed


def checkout(
    repo_root: Path,
    target: str,
    start_point: Optional[str] = None,
    create_branch_flag: bool = False,
    force: bool = False,
) -> CheckoutResult:
    """
    Switch branches or checkout a commit, synchronizing working tree and index.

    Steps:
      1. Target resolution (branch name, commit SHA, or new branch).
      2. Tree flattening of target commit.
      3. Pre-flight conflict check (DD Section 4.4).
      4. Working tree synchronization (delete missing, write/chmod target).
      5. Rebuild binary index from target tree + fresh stat.
      6. Atomic update of .pygit/HEAD (and ref if -b).
    """
    current_branch, current_commit = get_head(repo_root)

    # 1. Target resolution
    if create_branch_flag:
        validate_branch_name(target)
        branch_ref_path = repo_root / ".pygit" / "refs" / "heads" / target
        if branch_ref_path.is_file() and not force:
            raise RefError(f"fatal: a branch named '{target}' already exists")

        start_ref = start_point if start_point is not None else "HEAD"
        target_commit_sha = resolve_ref(repo_root, start_ref)
        if not target_commit_sha:
            raise RefError(f"fatal: Cannot resolve '{start_ref}' to a commit")

        target_branch = target
        is_new_branch = True
        is_detached = False
    else:
        # Check existing branch under refs/heads/
        branch_ref_path = repo_root / ".pygit" / "refs" / "heads" / target
        if branch_ref_path.is_file():
            target_commit_sha = _read_ref_file(branch_ref_path)
            target_branch = target
            is_new_branch = False
            is_detached = False

            if current_branch == target and not force:
                return CheckoutResult(
                    target_commit_sha=target_commit_sha,
                    branch_name=target,
                    is_new_branch=False,
                    is_detached=False,
                    already_on_branch=True,
                    files_updated=0,
                    files_removed=0,
                )
        else:
            # Check commit SHA (detached HEAD)
            resolved_sha = resolve_ref(repo_root, target)
            if resolved_sha:
                target_commit_sha = resolved_sha
                target_branch = None
                is_new_branch = False
                is_detached = True

                if current_branch is None and current_commit == target_commit_sha and not force:
                    return CheckoutResult(
                        target_commit_sha=target_commit_sha,
                        branch_name=None,
                        is_new_branch=False,
                        is_detached=True,
                        already_on_branch=True,
                        files_updated=0,
                        files_removed=0,
                    )
            else:
                raise RefError(f"error: pathspec '{target}' did not match any file(s) known to git")

    # Verify target commit
    obj_type, commit_data = read_object(repo_root, target_commit_sha)
    if obj_type != "commit":
        raise RefError(f"fatal: reference is not a commit: '{target}'")
    commit_obj = parse_commit(commit_data)
    target_tree_sha = commit_obj.tree_sha

    # 2. Flatten target tree
    target_tree_files = flatten_tree(repo_root, target_tree_sha)

    # 3-5. Pre-flight checks, worktree update and index rebuild, all under index.lock
    files_updated, files_removed = update_index(
        repo_root,
        lambda index: _sync_worktree_and_index(repo_root, index, target_tree_files, force),
    )

    # 6. Atomic HEAD update
    head_file = repo_root / ".pygit" / "HEAD"
    if is_new_branch and target_branch is not None:
        create_branch(repo_root, target_branch, start_point=target_commit_sha, force=force)
        with LockFile(head_file) as lock:
            lock.write(f"ref: refs/heads/{target_branch}\n".encode("ascii"))
            lock.commit()
    elif target_branch is not None:
        with LockFile(head_file) as lock:
            lock.write(f"ref: refs/heads/{target_branch}\n".encode("ascii"))
            lock.commit()
    else:
        # Detached HEAD
        with LockFile(head_file) as lock:
            lock.write(f"{target_commit_sha}\n".encode("ascii"))
            lock.commit()

    return CheckoutResult(
        target_commit_sha=target_commit_sha,
        branch_name=target_branch,
        is_new_branch=is_new_branch,
        is_detached=is_detached,
        already_on_branch=False,
        files_updated=files_updated,
        files_removed=files_removed,
    )
