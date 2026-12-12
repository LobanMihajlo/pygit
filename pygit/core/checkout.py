"""
Checkout engine for PyGit (DD Section 4.4 & Section 7 M4).
Handles branch switching, detached HEAD, working tree synchronization,
conflict detection pre-flight invariants, index rebuilding, and atomic ref updates.
"""

from dataclasses import dataclass, field
from enum import StrEnum
import os
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from pygit import names
from pygit.core.branch import BranchCreationError, check_new_branch, create_branch
from pygit.core.commit import parse_commit
from pygit.core.index import Index, IndexEntry, Version, index_file, update_index
from pygit.core.refs import (
    BrokenRefError,
    Detached,
    Head,
    OnBranch,
    RefError,
    HeadLock,
    clear_merge_state,
    is_valid_refname,
    missing_object,
    read_ref,
    resolve_ref,
)
from pygit.core.tree import flatten_tree
from pygit.core.worktree import is_modified, materialize_entry, remove_worktree_path, to_repo_path
from pygit.storage.lockfile import LockFile
from pygit.storage.objects import ObjectNotFoundError, read_object


class CheckoutConflictError(RefError):
    """Raised when uncommitted or untracked changes collide with target checkout (git: error, exit 1)."""

    def __init__(self, message: str, untracked: Optional[List[str]] = None, dirty: Optional[List[str]] = None):
        super().__init__(message, exit_code=1)
        self.untracked = untracked or []
        self.dirty = dirty or []


class CheckoutStatus(StrEnum):
    """What a checkout did to HEAD; each has its own message."""
    ALREADY_ON = "already_on"  # HEAD already on the target branch
    NEW_BRANCH = "new_branch"  # -b: created the branch and switched to it
    SWITCHED = "switched"      # switched to an existing branch
    DETACHED = "detached"      # HEAD now points at a commit, not a branch


@dataclass(frozen=True)
class CheckoutResult:
    """
    What a checkout did: its status, HEAD afterwards (OnBranch, whose commit is None
    after `checkout -b` on an unborn branch, or Detached), and the worktree files it
    wrote and removed. A Detached head goes with the DETACHED status and no other.
    """
    status: CheckoutStatus
    head: Head
    files_updated: int
    files_removed: int

    def __post_init__(self) -> None:
        if (self.status == CheckoutStatus.DETACHED) != isinstance(self.head, Detached):
            raise ValueError(f"checkout status {self.status} with HEAD {self.head}")


@dataclass
class CheckoutPlan:
    """
    What a checkout will do, decided for every path before anything is written.
    writes/removes are applied to the worktree and the index; every other index entry
    is carried over unchanged (with its stat data). Non-empty refusal lists abort.
    """
    writes: Dict[str, Version] = field(default_factory=dict)
    removes: List[str] = field(default_factory=list)
    local_changes: List[str] = field(default_factory=list)
    untracked: List[str] = field(default_factory=list)
    untracked_removed: List[str] = field(default_factory=list)
    untracked_dirs: List[str] = field(default_factory=list)

    def refusal_message(self, command: str = "checkout") -> Optional[str]:
        """
        git's error text for every refusal category that applies, or None.
        command is "checkout" or "merge" (a merge updates the worktree with these rules too).
        Each block is one "error: ..." of git; the first block's prefix is added when the
        error is reported (PygitError.report), so the text starts without it.
        """
        before = "switch branches" if command == "checkout" else command
        blocks = []
        if self.local_changes:
            blocks.append(
                f"Your local changes to the following files would be overwritten by {command}:\n"
                + "".join(f"\t{p}\n" for p in self.local_changes)
                + f"Please commit your changes or stash them before you {before}.\n"
            )
        if self.untracked_dirs:
            blocks.append(
                "Updating the following directories would lose untracked files in them:\n"
                + "".join(f"\t{p}\n" for p in self.untracked_dirs)
                + "\n"
            )
        if self.untracked:
            blocks.append(
                f"The following untracked working tree files would be overwritten by {command}:\n"
                + "".join(f"\t{p}\n" for p in self.untracked)
                + f"Please move or remove them before you {before}.\n"
            )
        if self.untracked_removed:
            blocks.append(
                f"The following untracked working tree files would be removed by {command}:\n"
                + "".join(f"\t{p}\n" for p in self.untracked_removed)
                + f"Please move or remove them before you {before}.\n"
            )
        return "error: ".join(blocks) + "Aborting" if blocks else None


def _changed_on_disk(repo_root: Path, path: str, entry: Optional[IndexEntry], index_mtime_ns: Optional[int]) -> bool:
    """
    Did the user change this path on disk (relative to the index)?
    - not in the index: a file or symlink there is untracked data -> changed
      (a directory is handled by the file/directory rules);
    - in the index: changed if its content, mode or type differs, or if a parent
      directory was replaced by a file. A missing file (ENOENT) is NOT a change:
      there is nothing to lose (git restores or drops it).
    """
    disk_path = repo_root / path
    if entry is None:
        return disk_path.is_symlink() or disk_path.is_file()
    try:
        os.lstat(disk_path)
    except FileNotFoundError:
        return False  # missing (ENOENT)
    except NotADirectoryError:
        return True  # a parent became a file (ENOTDIR): that file is your change
    return is_modified(repo_root, entry, index_mtime_ns=index_mtime_ns)


def _is_file_or_link(path: Path) -> bool:
    return path.is_symlink() or (os.path.lexists(path) and not path.is_dir())


def _untracked_parent_file(repo_root: Path, path: str, tracked: Set[str]) -> Optional[str]:
    """The first parent of path that is an untracked file or symlink on disk, if any."""
    parts = path.split("/")
    for i in range(1, len(parts)):
        parent = "/".join(parts[:i])
        if parent not in tracked and _is_file_or_link(repo_root / parent):
            return parent
    return None


def _files_under(directory: Path, repo_root: Path) -> List[str]:
    """Repo-relative paths of all files and symlinks below a real directory."""
    found: List[str] = []
    for root, dirs, files in os.walk(directory):
        names = files + [d for d in dirs if (Path(root) / d).is_symlink()]
        found.extend((Path(root) / n).relative_to(repo_root).as_posix() for n in names)
    return found


def plan_checkout(
    repo_root: Path,
    index: Index,
    head_tree: Dict[str, Version],
    target_tree: Dict[str, Version],
    force: bool,
) -> CheckoutPlan:
    """
    Decide, per path, how switching from HEAD's tree to the target tree treats the
    index and worktree (git's two-tree merge, `git read-tree -m -u HEAD target`):

        you_changed  = index != head  or  changed on disk
        feat_changes = target != head
        not feat_changes  -> keep      (your staged/unstaged state is carried over)
        index == target   -> keep      (you already have what the target wants)
        not you_changed   -> take the target version (write it, or remove the path)
        otherwise         -> refuse

    Then, for every path to be written, the worktree and the index must have room for
    it: a parent that is a file must be one the plan removes, a directory at the path
    must only contain files the plan removes, and no kept index entry may clash with it
    as file vs directory. A staged entry is never silently dropped (git drops
    staged files in such clashes; pygit refuses or keeps them instead).

    force: the index and worktree become the target: index paths the target lacks are
    removed, every target path is written, anything in the way is replaced.
    """
    plan = CheckoutPlan()
    index_file = repo_root / ".pygit" / "index"
    index_mtime_ns = index_file.stat().st_mtime_ns if index_file.exists() else None
    tracked = index.all_paths()

    for path in sorted(set(head_tree) | tracked | set(target_tree)):
        main, feat = head_tree.get(path), target_tree.get(path)
        if force:
            if feat is not None:
                plan.writes[path] = feat
            elif path in tracked:
                plan.removes.append(path)
            continue

        entry = index.get(path)
        staged: Optional[Version] = Version(entry.mode, entry.sha1) if entry else None
        if feat == main:
            continue  # keep
        if staged == feat:
            if staged is None:
                # main tracked it, you staged its deletion and the target deletes it too:
                # the target's deletion lands on whatever untracked data sits there now,
                # so git refuses rather than risk it
                disk_path = repo_root / path
                blocker = _untracked_parent_file(repo_root, path, tracked)
                if blocker is not None:
                    plan.untracked_removed.append(blocker)
                elif _is_file_or_link(disk_path):
                    plan.untracked_removed.append(path)
                elif disk_path.is_dir() and any(
                    f not in tracked for f in _files_under(disk_path, repo_root)
                ):
                    plan.untracked_dirs.append(path)
            continue  # keep
        if staged == main and not _changed_on_disk(repo_root, path, entry, index_mtime_ns):
            if feat is None:
                plan.removes.append(path)
            else:
                plan.writes[path] = feat
        elif entry is None and main is None:
            plan.untracked.append(path)  # your own file where the target adds one
        else:
            plan.local_changes.append(path)

    if force:
        return plan

    removed = set(plan.removes)
    refused = set(plan.local_changes) | set(plan.untracked)
    for path in plan.writes:
        # Rule 1: a parent that is a file on disk must be one the plan removes
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if _is_file_or_link(repo_root / parent) and parent not in removed and parent not in refused:
                plan.untracked.append(parent)
                refused.add(parent)
        # Rule 2: a directory at the path may only contain files the plan removes
        disk_path = repo_root / path
        if disk_path.is_dir() and not disk_path.is_symlink():
            blocking = [f for f in _files_under(disk_path, repo_root) if f not in removed]
            for f in blocking:
                if f in tracked and f not in refused:
                    plan.local_changes.append(f)  # a staged file of yours lives there
                    refused.add(f)
            if any(f not in tracked for f in blocking):
                plan.untracked_dirs.append(path)

    # Rule 3: an index entry that is kept must not clash (file vs directory) with a
    # written path, even when nothing is on disk: the new index could not hold both,
    # and dropping the staged entry would silently lose it (git does drop it).
    kept = tracked - removed - set(plan.writes)
    kept_dirs = {"/".join(k.split("/")[:i]) for k in kept for i in range(1, k.count("/") + 1)}
    for path in plan.writes:
        parts = path.split("/")
        clashes = [p for p in ("/".join(parts[:i]) for i in range(1, len(parts))) if p in kept]
        if path in kept_dirs:
            clashes += [k for k in kept if k.startswith(path + "/")]
        for k in clashes:
            if k not in refused:
                plan.local_changes.append(k)
                refused.add(k)

    for name in ("local_changes", "untracked", "untracked_removed", "untracked_dirs"):  # git's order: by bytes
        setattr(plan, name, sorted(set(getattr(plan, name)), key=names.to_bytes))
    return plan


def apply_checkout_plan(repo_root: Path, plan: CheckoutPlan, index: Index) -> Tuple[int, int]:
    """
    Carry out a plan that has no refusals: removals first (so a file can become a
    directory and vice versa), then writes; the index is updated in the same order.
    Returns (files_updated, files_removed).
    """
    files_removed = 0
    for path in sorted(plan.removes, key=lambda p: p.count("/"), reverse=True):
        if remove_worktree_path(repo_root, path):
            files_removed += 1
        index.remove(path)

    for path, (mode, blob_sha) in sorted(plan.writes.items()):
        _, blob_data = read_object(repo_root, blob_sha)
        materialize_entry(repo_root, path, mode, blob_data)
        # Index.add's file/directory rule drops a kept entry the target replaces (as git does)
        index.add(IndexEntry.from_stat(path, blob_sha, (repo_root / path).lstat()))
    return len(plan.writes), files_removed


def _checkout_under_index_lock(
    repo_root: Path,
    index: Index,
    head_tree: Dict[str, Version],
    target_tree: Dict[str, Version],
    force: bool,
) -> Tuple[int, int]:
    """Runs inside update_index(): index.lock is held from reading the index to writing it."""
    if not force:
        # Conflicted paths have no merged entry to compare against; like git, refuse
        # until they are resolved (add/rm) or the merge is aborted.
        unmerged = index.unmerged_paths()
        if unmerged:
            needs_merge = "".join(f"{p}: needs merge\n" for p in unmerged)
            raise CheckoutConflictError(
                f"you need to resolve your current index first\n{needs_merge}".rstrip("\n")
            )

    plan = plan_checkout(repo_root, index, head_tree, target_tree, force)
    message = plan.refusal_message()
    if message:
        raise CheckoutConflictError(
            message,
            untracked=plan.untracked + plan.untracked_removed + plan.untracked_dirs,
            dirty=plan.local_changes,
        )
    counts = apply_checkout_plan(repo_root, plan, index)
    # Switching abandons an in-progress merge (git removes MERGE_HEAD on every checkout).
    # Cleared here, while index.lock is held: a commit waits for the lock, so it never
    # sees the new index together with the old MERGE_HEAD (that would record a "merge"
    # of the target's tree). Also before HEAD moves: a crash in between leaves no
    # MERGE_HEAD to turn the next commit on the new branch into a bogus merge commit.
    clear_merge_state(repo_root)
    return counts


def _new_branch_at_head(repo_root: Path, head: HeadLock, name: str, head_sha: str) -> CheckoutResult:
    """
    `checkout -b <name>` without a start point, as git does it: the new branch starts at
    HEAD's commit, so the index and the worktree already match it. Neither is read or
    changed (an unmerged index stays unmerged, an unreadable one stays as it is); only
    HEAD's commit has to be one. As on every checkout, the merge in progress is
    forgotten, under index.lock and before HEAD moves (see _checkout_under_index_lock).
    """
    check_new_branch(repo_root, name, force=False)
    _verify_commit(repo_root, head_sha, "HEAD")
    with LockFile(index_file(repo_root)):  # nothing is written: leaving removes the lock
        clear_merge_state(repo_root)
    create_branch(repo_root, name, start_point=head_sha)
    head.point_to_branch(name)
    return CheckoutResult(CheckoutStatus.NEW_BRANCH, OnBranch(name, head_sha), files_updated=0, files_removed=0)


def _rename_unborn_branch(repo_root: Path, head: HeadLock, name: str) -> CheckoutResult:
    """
    `checkout -b <name>` on a branch that has no commit yet (DD Section 5.3), as git
    does it: there is no commit to start the new branch at, so HEAD just names the new
    branch, which is unborn too. The name is checked as for any new branch; the index
    and the worktree are not touched (staged files stay staged).
    """
    check_new_branch(repo_root, name, force=False)
    head.point_to_branch(name)
    return CheckoutResult(CheckoutStatus.NEW_BRANCH, OnBranch(name, None), files_updated=0, files_removed=0)


class PathsNotRestoredError(RefError):
    """A checkout target that names tracked paths, which git would restore (DD 1.1:
    pygit does not restore paths). git exits 0 there; pygit refuses (1)."""
    exit_code = 1


def _not_a_branch_or_commit(repo_root: Path, target: str) -> RefError:
    """
    The refusal for a target that names no branch and no commit. git then reads the
    target as a path to restore from the index, so the answer depends on the path:
    - outside the repository ('/', '..'): refused as git refuses it, 128 (raised by
      to_repo_path);
    - matching tracked files, as git matches a path (the file itself, or a directory
      holding one; '.' is the whole tree): pygit does not restore paths and says so,
      since "did not match" would name a wrong cause;
    - a pattern (names.is_pathspec_pattern), which git matches against every tracked
      path: refused (1) whatever it would match, as pygit reads no patterns (DD 3.5.4);
    - anything else: git's "did not match" (1). An untracked file matches nothing,
      as in git: a path is matched against the index, not the disk.
    """
    if names.is_pathspec_pattern(target):
        return PathsNotRestoredError(
            f"pygit checkout does not restore paths and reads no pathspec patterns: '{target}'")
    path = to_repo_path(repo_root, target)
    tracked = [e.path for e in Index.read_from(repo_root).all_entries()]
    if any(path == "" or p == path or p.startswith(path + "/") for p in tracked):
        return PathsNotRestoredError(f"pygit checkout does not restore paths: '{target}'")
    return RefError(f"pathspec '{target}' did not match any file(s) known to git", exit_code=1)


class NotACommitError(RefError):
    """The target names an object that is missing or not a commit (git: fatal, exit 128)."""


def _verify_commit(repo_root: Path, sha: str, rev: str) -> None:
    """The resolved object must exist and be a commit (git's checkout messages)."""
    # Only a missing object is a bad name: a corrupt or unreadable one is a damaged
    # repository and propagates with its own message (fatal, exit 128, as in git).
    try:
        obj_type, _ = read_object(repo_root, sha)
    except ObjectNotFoundError:
        raise NotACommitError(f"reference is not a tree: {rev}{missing_object(rev, sha)}") from None
    if obj_type == "tree":
        raise NotACommitError(f"Cannot switch branch to a non-commit '{rev}'")
    if obj_type != "commit":
        raise NotACommitError(f"reference is not a tree: {rev}")


def checkout(
    repo_root: Path,
    target: Optional[str],
    start_point: Optional[str] = None,
    create_branch_flag: bool = False,
    force: bool = False,
) -> CheckoutResult:
    """
    Switch branches or checkout a commit, synchronizing working tree and index.

    Steps:
      1. Resolve the target (new branch from a start point, existing branch, or a
         commit for a detached HEAD) and verify it is a commit.
      2. Flatten the HEAD tree and the target tree.
      3. Under index.lock: plan every path (plan_checkout), refuse before any write if
         local work would be lost (DD Section 4.4), else apply the plan to the
         worktree and the index, and forget any in-progress merge.
      4. The switch has happened: create the branch (-b) and point HEAD at the target.

    Checking out the branch (or detached commit) you are already on is not a shortcut:
    it runs the same steps, which keep every path (HEAD tree == target tree), refuse
    while the index is unmerged, and clear merge state, as git does. The target HEAD
    (and no target, as `pygit checkout` alone) is HEAD as it is: its branch stays
    checked out, where any other name of the same commit would detach HEAD.

    All of it runs under HEAD.lock (DD Section 4.4), from reading HEAD to pointing it at
    the target: another command cannot move HEAD in between, so HEAD, the index and
    the worktree end on the same branch.
    """
    with HeadLock(repo_root) as head:
        return _checkout_holding_head(repo_root, head, target, start_point, create_branch_flag, force)


def _checkout_holding_head(
    repo_root: Path,
    head: HeadLock,
    target: Optional[str],
    start_point: Optional[str],
    create_branch_flag: bool,
    force: bool,
) -> CheckoutResult:
    current = head.read()
    current_branch, current_commit = current.branch, current.commit
    if target is None:  # `checkout` alone checks out HEAD, which git refuses before its first commit
        if current_commit is None:
            raise RefError("You are on a branch yet to be born")
        target = "HEAD"
    if create_branch_flag and start_point is None:
        if current_commit is None:  # even with --force: git has no commit to reset to
            return _rename_unborn_branch(repo_root, head, target)
        if not force:  # with --force, git's -b is a forced checkout of HEAD: the full path below
            return _new_branch_at_head(repo_root, head, target, current_commit)

    # 1. Target resolution
    if create_branch_flag:
        # Every reason the branch cannot be created is checked before the switch: a
        # refusal changes nothing (git switches the worktree first and fails afterwards).
        # force is about the worktree only: -b never resets an existing branch (that
        # would be git's -B), so the branch's own commits cannot be lost by -f -b.
        check_new_branch(repo_root, target, force=False)
        rev = start_point if start_point is not None else "HEAD"
        target_commit_sha = resolve_ref(repo_root, rev)
        if not target_commit_sha:
            raise BranchCreationError(
                f"'{rev}' is not a commit and a branch '{target}' cannot be created from it"
            )
        target_branch: Optional[str] = target
    else:
        rev = target
        branch_sha = None
        if is_valid_refname(target):
            try:
                branch_sha = read_ref(repo_root, f"refs/heads/{target}")
            except BrokenRefError:  # git ignores a broken ref when it looks a name up
                pass
        resolved = branch_sha or resolve_ref(repo_root, target)
        if not resolved:
            raise _not_a_branch_or_commit(repo_root, target)
        target_commit_sha = resolved
        target_branch = target if branch_sha else None
        if target == "HEAD":  # HEAD as it is: on its branch (git does not detach it), or detached
            target_branch = current_branch
    _verify_commit(repo_root, target_commit_sha, rev)

    if target_branch is None:
        status = CheckoutStatus.DETACHED
    elif create_branch_flag:
        status = CheckoutStatus.NEW_BRANCH
    elif target_branch == current_branch:
        status = CheckoutStatus.ALREADY_ON
    else:
        status = CheckoutStatus.SWITCHED

    # 2. Flatten the trees of HEAD (empty on an unborn branch) and of the target
    _, commit_data = read_object(repo_root, target_commit_sha)
    target_tree_files = flatten_tree(repo_root, parse_commit(commit_data).tree_sha)
    head_tree_files: Dict[str, Version] = {}
    if current_commit is not None:
        _, head_data = read_object(repo_root, current_commit)
        head_tree_files = flatten_tree(repo_root, parse_commit(head_data).tree_sha)

    # 3. Plan, refuse or apply (worktree + index), all under index.lock
    files_updated, files_removed = update_index(
        repo_root,
        lambda index: _checkout_under_index_lock(
            repo_root, index, head_tree_files, target_tree_files, force
        ),
    )

    # 4. The switch has happened (and the merge state is gone): move HEAD
    if target_branch is not None:
        if status == CheckoutStatus.NEW_BRANCH:
            create_branch(repo_root, target_branch, start_point=target_commit_sha)
        head.point_to_branch(target_branch)
    else:
        head.detach(target_commit_sha)

    return CheckoutResult(
        status=status,
        head=Detached(target_commit_sha) if target_branch is None else OnBranch(target_branch, target_commit_sha),
        files_updated=files_updated,
        files_removed=files_removed,
    )
