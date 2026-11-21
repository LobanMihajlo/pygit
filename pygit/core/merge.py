"""
Tree-level 3-way merge engine (DD Section 5.3 & Section 7 M5).
Coordinates content reconciliation (merge3), structural conflicts (modify/delete,
add/add, file/directory), plan-then-execute safety checks, and multi-stage index recording.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
from typing import Dict, List, Optional, Set, Tuple

from pygit.algo.graph import (
    MultipleMergeBasesError,
    NoMergeBaseError,
    find_merge_base,
    load_commit_graph,
)
from pygit.algo.merge import merge3
from pygit.core.checkout import checkout
from pygit.core.commit import (
    Commit,
    parse_commit,
    serialize_commit,
)
from pygit.core.index import Index, IndexEntry
from pygit.core.refs import (
    ConcurrencyError,
    IdentityError,
    RefError,
    get_head,
    resolve_commit,
    resolve_identity,
    resolve_timestamp,
    update_head,
)
from pygit.core.tree import build_tree_from_index, flatten_tree
from pygit.core.worktree import entry_from_disk, is_modified, materialize_entry
from pygit.storage.lockfile import LockError
from pygit.storage.objects import read_object, write_object


class MergeError(Exception):
    """Base exception for merge errors."""
    pass


class UnresolvedMergeError(MergeError):
    """Raised when attempting to merge while an unresolved merge conflict exists."""
    pass


class NoMergeToAbortError(MergeError):
    """Raised when attempting to abort a merge when no MERGE_HEAD exists."""
    pass


class WorkingTreeCollisionError(MergeError):
    """Raised when untracked or locally modified working tree files would be overwritten by merge."""

    def __init__(self, untracked: List[str], dirty: List[str]):
        self.untracked = untracked
        self.dirty = dirty
        msg_parts = []
        if untracked:
            msg_parts.append(
                "error: The following untracked working tree files would be overwritten by merge:\n\t"
                + "\n\t".join(untracked)
                + "\nPlease move or remove them before you merge.\nAborting"
            )
        if dirty:
            msg_parts.append(
                "error: Your local changes to the following files would be overwritten by merge:\n\t"
                + "\n\t".join(dirty)
                + "\nPlease commit your changes or stash them before you merge.\nAborting"
            )
        super().__init__("\n".join(msg_parts))


@dataclass(frozen=True)
class TreeMergeResult:
    """Result of tree-level 3-way reconciliation."""
    clean: bool
    tree_sha: Optional[str]
    conflicts: List[str]
    messages: List[str]


def _prune_empty_dirs(repo_root: Path, rel_path: str) -> None:
    """Recursively remove empty parent directories up to repo_root."""
    parent = (repo_root / rel_path).parent
    while parent != repo_root and parent.is_dir():
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
            else:
                break
        except OSError:
            break


def check_merge_collisions(
    repo_root: Path,
    current_index: Index,
    paths_to_write: Set[str],
    paths_to_delete: Set[str],
) -> Tuple[List[str], List[str]]:
    """
    Verify working tree state before any destructive writes.
    Returns:
        (untracked_conflicts, dirty_conflicts)
    """
    untracked_conflicts: List[str] = []
    dirty_conflicts: List[str] = []

    index_file = repo_root / ".pygit" / "index"
    index_mtime_ns = None
    if index_file.exists():
        try:
            index_mtime_ns = index_file.stat().st_mtime_ns
        except OSError:
            pass

    # 1. Untracked file collisions: file not in index, but exists on disk where we want to write
    for path in sorted(paths_to_write):
        if path not in current_index.entries:
            disk_path = repo_root / path
            if disk_path.is_file() or disk_path.is_symlink() or disk_path.is_dir():
                untracked_conflicts.append(path)

        # Check if parent directories collide with untracked files
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent_dir = "/".join(parts[:i])
            if parent_dir not in current_index.entries:
                p_disk = repo_root / parent_dir
                if p_disk.is_file() or p_disk.is_symlink():
                    untracked_conflicts.append(parent_dir)

    # 2. Local uncommitted changes: tracked file modified on disk that merge touches
    affected_paths = paths_to_write | paths_to_delete
    for path in sorted(affected_paths):
        entry = current_index.get(path)
        if entry is not None and is_modified(repo_root, entry, index_mtime_ns=index_mtime_ns):
            dirty_conflicts.append(path)

    return sorted(set(untracked_conflicts)), sorted(set(dirty_conflicts))


def merge_trees(
    repo_root: Path,
    base_tree_sha: Optional[str],
    ours_tree_sha: str,
    theirs_tree_sha: str,
    ours_label: str = "HEAD",
    theirs_label: str = "branch",
) -> TreeMergeResult:
    """
    Perform complete tree-level 3-way merge between base, ours, and theirs trees.
    Reconciles content edits, structural conflicts, directory/file conflicts,
    and updates working tree and index according to Git specification.
    """
    base_files: Dict[str, Tuple[int, str]] = flatten_tree(repo_root, base_tree_sha) if base_tree_sha else {}
    ours_files: Dict[str, Tuple[int, str]] = flatten_tree(repo_root, ours_tree_sha)
    theirs_files: Dict[str, Tuple[int, str]] = flatten_tree(repo_root, theirs_tree_sha)

    # 1. Check for Directory/File (D/F) structural conflicts between branches
    # Case A: ours has file 'foo', theirs has 'foo/bar'
    # Case B: ours has 'foo/bar', theirs has file 'foo'
    df_conflicts: Dict[str, str] = {}  # file_path -> rename_target
    theirs_dir_prefixes = {p.split("/")[0] for p in theirs_files if "/" in p}
    ours_dir_prefixes = {p.split("/")[0] for p in ours_files if "/" in p}

    # Find full directory prefixes
    for t_path in theirs_files:
        parts = t_path.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            if prefix in ours_files:
                df_conflicts[prefix] = f"{prefix}~{ours_label}"

    for o_path in ours_files:
        parts = o_path.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            if prefix in theirs_files and prefix not in df_conflicts:
                df_conflicts[prefix] = f"{prefix}~{theirs_label}"

    all_paths = sorted(set(base_files.keys()) | set(ours_files.keys()) | set(theirs_files.keys()))

    paths_to_write: Set[str] = set()
    paths_to_delete: Set[str] = set()
    plan: Dict[str, str] = {}  # path -> action

    for path in all_paths:
        if path in df_conflicts:
            plan[path] = "DF_CONFLICT"
            paths_to_write.add(df_conflicts[path])
            continue

        base_info = base_files.get(path)
        ours_info = ours_files.get(path)
        theirs_info = theirs_files.get(path)

        if ours_info == theirs_info:
            # Both sides identical (or both deleted, or both unchanged)
            plan[path] = "KEEP_OURS"
        elif base_info == ours_info and theirs_info is not None:
            # Unilateral edit/add on theirs
            plan[path] = "TAKE_THEIRS"
            paths_to_write.add(path)
        elif base_info == ours_info and theirs_info is None:
            # Unilateral delete on theirs
            plan[path] = "DELETE"
            paths_to_delete.add(path)
        elif base_info == theirs_info and ours_info is not None:
            # Unilateral edit/add on ours
            plan[path] = "KEEP_OURS"
        elif base_info == theirs_info and ours_info is None:
            # Unilateral delete on ours
            plan[path] = "KEEP_OURS"
        elif base_info is not None and ours_info is not None and theirs_info is None:
            # Modify/Delete conflict: ours modified, theirs deleted
            plan[path] = "CONFLICT_MOD_DEL_OURS"
        elif base_info is not None and ours_info is None and theirs_info is not None:
            # Modify/Delete conflict: ours deleted, theirs modified
            plan[path] = "CONFLICT_MOD_DEL_THEIRS"
            paths_to_write.add(path)
        elif base_info is None and ours_info is not None and theirs_info is not None:
            # Add/Add: added on both sides
            plan[path] = "MERGE_CONTENT"
            paths_to_write.add(path)
        else:
            # Both modified from base
            plan[path] = "MERGE_CONTENT"
            paths_to_write.add(path)

    # 2. Pre-flight working tree collision check (Plan-then-Execute)
    current_index = Index.read_from(repo_root)
    untracked, dirty = check_merge_collisions(repo_root, current_index, paths_to_write, paths_to_delete)
    if untracked or dirty:
        raise WorkingTreeCollisionError(untracked, dirty)

    # 3. Execution Phase
    messages: List[str] = []
    conflicts: List[str] = []

    for path in all_paths:
        action = plan[path]

        if action == "KEEP_OURS":
            continue

        elif action == "TAKE_THEIRS":
            theirs_mode, theirs_sha = theirs_files[path]
            _, blob_data = read_object(repo_root, theirs_sha)
            materialize_entry(repo_root, path, theirs_mode, blob_data)
            entry = entry_from_disk(repo_root, path, theirs_sha, stage=0)
            current_index.add(entry)

        elif action == "DELETE":
            disk_path = repo_root / path
            if disk_path.is_file() or disk_path.is_symlink():
                disk_path.unlink()
                _prune_empty_dirs(repo_root, path)
            current_index.remove(path)

        elif action == "MERGE_CONTENT":
            messages.append(f"Auto-merging {path}")
            base_info = base_files.get(path)
            ours_info = ours_files[path]
            theirs_info = theirs_files[path]

            base_bytes = read_object(repo_root, base_info[1])[1] if base_info else b""
            ours_bytes = read_object(repo_root, ours_info[1])[1]
            theirs_bytes = read_object(repo_root, theirs_info[1])[1]

            m_res = merge3(
                base=base_bytes,
                ours=ours_bytes,
                theirs=theirs_bytes,
                ours_label=ours_label,
                theirs_label=theirs_label,
            )

            if m_res.is_conflict:
                conflicts.append(path)
                conflict_type = "add/add" if base_info is None else "content"
                messages.append(f"CONFLICT ({conflict_type}): Merge conflict in {path}")

                # Write content with conflict markers to working tree
                file_path = repo_root / path
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_bytes(m_res.content)
                if ours_info[0] == 0o100755 or theirs_info[0] == 0o100755:
                    os.chmod(file_path, 0o755)
                else:
                    os.chmod(file_path, 0o644)

                # Record multi-stage index entries
                current_index.set_conflict(
                    path,
                    base_sha=base_info[1] if base_info else None,
                    base_mode=base_info[0] if base_info else 0o100644,
                    ours_sha=ours_info[1],
                    ours_mode=ours_info[0],
                    theirs_sha=theirs_info[1],
                    theirs_mode=theirs_info[0],
                )
            else:
                # Clean line merge
                merged_sha = write_object(repo_root, "blob", m_res.content)
                merged_mode = theirs_info[0] if base_info and theirs_info[0] != base_info[0] and ours_info[0] == base_info[0] else ours_info[0]
                materialize_entry(repo_root, path, merged_mode, m_res.content)
                entry = entry_from_disk(repo_root, path, merged_sha, stage=0)
                current_index.add(entry)

        elif action == "CONFLICT_MOD_DEL_OURS":
            conflicts.append(path)
            messages.append(
                f"CONFLICT (modify/delete): {path} deleted in {theirs_label} and modified in {ours_label}.  Version {ours_label} of {path} left in tree."
            )
            base_info = base_files[path]
            ours_info = ours_files[path]
            current_index.set_conflict(
                path,
                base_sha=base_info[1],
                base_mode=base_info[0],
                ours_sha=ours_info[1],
                ours_mode=ours_info[0],
            )

        elif action == "CONFLICT_MOD_DEL_THEIRS":
            conflicts.append(path)
            messages.append(
                f"CONFLICT (modify/delete): {path} deleted in {ours_label} and modified in {theirs_label}.  Version {theirs_label} of {path} left in tree."
            )
            base_info = base_files[path]
            theirs_info = theirs_files[path]
            _, blob_data = read_object(repo_root, theirs_info[1])
            materialize_entry(repo_root, path, theirs_info[0], blob_data)
            current_index.set_conflict(
                path,
                base_sha=base_info[1],
                base_mode=base_info[0],
                theirs_sha=theirs_info[1],
                theirs_mode=theirs_info[0],
            )

        elif action == "DF_CONFLICT":
            conflicts.append(path)
            rename_target = df_conflicts[path]
            if rename_target.endswith(f"~{ours_label}"):
                messages.append(
                    f"CONFLICT (file/directory): directory in the way of {path} from {ours_label}; moving it to {rename_target} instead."
                )
                ours_mode, ours_sha = ours_files[path]
                current_index.remove(path)
                current_index.add(IndexEntry.for_conflict(rename_target, ours_sha, ours_mode, stage=2))
                orig_file = repo_root / path
                if orig_file.is_file() or orig_file.is_symlink():
                    orig_file.unlink()
                _, blob_data = read_object(repo_root, ours_sha)
                materialize_entry(repo_root, rename_target, ours_mode, blob_data)
            else:
                messages.append(
                    f"CONFLICT (file/directory): directory in the way of {path} from {theirs_label}; moving it to {rename_target} instead."
                )
                theirs_mode, theirs_sha = theirs_files[path]
                current_index.add(IndexEntry.for_conflict(rename_target, theirs_sha, theirs_mode, stage=3))
                _, blob_data = read_object(repo_root, theirs_sha)
                materialize_entry(repo_root, rename_target, theirs_mode, blob_data)

    current_index.write_to(repo_root)

    if conflicts:
        messages.append("Automatic merge failed; fix conflicts and then commit the result.")
        return TreeMergeResult(
            clean=False,
            tree_sha=None,
            conflicts=sorted(conflicts),
            messages=messages,
        )

    # Clean merge: write new tree from index
    new_tree_sha = build_tree_from_index(repo_root, current_index)
    return TreeMergeResult(
        clean=True,
        tree_sha=new_tree_sha,
        conflicts=[],
        messages=messages,
    )


@dataclass(frozen=True)
class MergeResult:
    """High-level result of a branch or commit merge operation."""
    status: str  # "ALREADY_UP_TO_DATE", "FAST_FORWARD", "CLEAN", "CONFLICT"
    head_sha: str
    target_sha: str
    merge_base: str
    merge_commit_sha: Optional[str] = None
    old_head_sha: Optional[str] = None
    conflicts: List[str] = field(default_factory=list)
    messages: List[str] = field(default_factory=list)


def abort_merge(repo_root: Path) -> None:
    """
    Abort the current in-progress merge and restore the pre-merge state.
    """
    merge_head_path = repo_root / ".pygit" / "MERGE_HEAD"
    if not merge_head_path.exists():
        raise NoMergeToAbortError("There is no merge to abort (MERGE_HEAD missing).")

    current_branch, head_sha = get_head(repo_root)
    if head_sha is None:
        raise NoMergeToAbortError("There is no merge to abort.")

    # Restore working directory and index to pre-merge HEAD
    checkout(repo_root, target=current_branch or head_sha, force=True)

    if merge_head_path.exists():
        merge_head_path.unlink()
    merge_msg_path = repo_root / ".pygit" / "MERGE_MSG"
    if merge_msg_path.exists():
        merge_msg_path.unlink()


def merge(
    repo_root: Path,
    branch_or_commit: str,
    message: Optional[str] = None,
) -> MergeResult:
    """
    High-level merge orchestrator (DD Section 5.2, 5.3, 7 M5).
    Performs fast-forward or 3-way tree merge using Lowest Common Ancestor (LCA).
    """
    if not branch_or_commit:
        raise ValueError("No branch or commit specified to merge")

    # Guard against starting a merge while an unmerged conflict exists
    merge_head_path = repo_root / ".pygit" / "MERGE_HEAD"
    if merge_head_path.exists():
        raise UnresolvedMergeError(
            "error: Merging is not possible because you have unmerged files.\n"
            "fatal: Exiting because of an unresolved conflict."
        )

    index = Index.read_from(repo_root)
    if index.has_conflicts():
        raise UnresolvedMergeError(
            "error: Merging is not possible because you have unmerged files.\n"
            "fatal: Exiting because of an unresolved conflict."
        )

    # Resolve HEAD and Target
    current_branch, head_sha = get_head(repo_root)
    if head_sha is None:
        raise RefError(f"merge: {branch_or_commit} - not something we can merge")

    try:
        target_sha = resolve_commit(repo_root, branch_or_commit)
    except RefError:
        raise RefError(f"merge: {branch_or_commit} - not something we can merge")

    # Build Commit DAG & Compute Merge Base (LCA)
    graph = load_commit_graph(repo_root, [head_sha, target_sha])
    merge_base = find_merge_base(graph, head_sha, target_sha)

    # Case 1: Already up to date
    if merge_base == target_sha:
        return MergeResult(
            status="ALREADY_UP_TO_DATE",
            head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
        )

    # Retrieve tree SHAs
    _, head_payload = read_object(repo_root, head_sha)
    head_commit = parse_commit(head_payload)
    ours_tree_sha = head_commit.tree_sha

    _, target_payload = read_object(repo_root, target_sha)
    target_commit = parse_commit(target_payload)
    theirs_tree_sha = target_commit.tree_sha

    _, base_payload = read_object(repo_root, merge_base)
    base_commit = parse_commit(base_payload)
    base_tree_sha = base_commit.tree_sha

    # Case 2: Fast-forward (merge_base == head_sha)
    if merge_base == head_sha:
        merge_trees(
            repo_root=repo_root,
            base_tree_sha=ours_tree_sha,
            ours_tree_sha=ours_tree_sha,
            theirs_tree_sha=theirs_tree_sha,
            ours_label="HEAD",
            theirs_label=branch_or_commit,
        )
        update_head(repo_root, target_sha, expected_old_sha=head_sha)
        return MergeResult(
            status="FAST_FORWARD",
            head_sha=target_sha,
            old_head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
        )

    # Case 3: True 3-way merge
    res = merge_trees(
        repo_root=repo_root,
        base_tree_sha=base_tree_sha,
        ours_tree_sha=ours_tree_sha,
        theirs_tree_sha=theirs_tree_sha,
        ours_label="HEAD",
        theirs_label=branch_or_commit,
    )

    if res.clean:
        author_name, author_email = resolve_identity(repo_root)
        epoch, tz = resolve_timestamp()
        commit_msg = message if message else f"Merge branch '{branch_or_commit}'\n"
        if not commit_msg.endswith("\n"):
            commit_msg += "\n"

        commit = Commit(
            tree_sha=res.tree_sha,
            author_name=author_name,
            author_email=author_email,
            author_time=epoch,
            author_tz=tz,
            committer_name=author_name,
            committer_email=author_email,
            committer_time=epoch,
            committer_tz=tz,
            message=commit_msg,
            parent_shas=[head_sha, target_sha],
        )
        commit_payload = serialize_commit(commit)
        commit_sha = write_object(repo_root, "commit", commit_payload)

        update_head(repo_root, commit_sha, expected_old_sha=head_sha)
        return MergeResult(
            status="CLEAN",
            head_sha=commit_sha,
            old_head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
            merge_commit_sha=commit_sha,
            messages=res.messages,
        )
    else:
        # Write MERGE_HEAD
        merge_head_path = repo_root / ".pygit" / "MERGE_HEAD"
        merge_head_path.write_text(f"{target_sha}\n", encoding="utf-8")

        # Write MERGE_MSG
        conflicts_str = "".join(f"#\t{c}\n" for c in res.conflicts)
        default_title = message.strip() if message else f"Merge branch '{branch_or_commit}'"
        msg_body = f"{default_title}\n\n# Conflicts:\n{conflicts_str}"
        merge_msg_path = repo_root / ".pygit" / "MERGE_MSG"
        merge_msg_path.write_text(msg_body, encoding="utf-8")

        return MergeResult(
            status="CONFLICT",
            head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
            conflicts=res.conflicts,
            messages=res.messages,
        )
