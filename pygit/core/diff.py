"""
Core Diff Engine for PyGit (DD Section 5.1 & 7 M4).
Computes differences between working tree, index, and commit trees using Myers algorithm.
"""

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

from pygit.algo.diff import (
    Edit,
    Hunk,
    compute_numstat,
    format_unified_diff,
    generate_unified_hunks,
    is_binary,
    myers_diff,
    split_lines,
)
from pygit.core.commit import parse_commit
from pygit.core.index import Index
from pygit.core.refs import RefError, get_head, resolve_commit, resolve_ref
from pygit.core.tree import flatten_tree
from pygit.core.worktree import is_modified
from pygit.storage.objects import ObjectError, hash_object, read_object


@dataclass(frozen=True)
class Added:
    mode: int
    sha: str


@dataclass(frozen=True)
class Deleted:
    mode: int
    sha: str


@dataclass(frozen=True)
class Modified:
    old_mode: int
    new_mode: int
    old_sha: str
    new_sha: str


FileChange = Added | Deleted | Modified


@dataclass(frozen=True)
class FileDiff:
    """Represents the computed difference for a single file path."""
    path: str
    status: Literal["modified", "added", "deleted"]
    old_sha: Optional[str]
    new_sha: Optional[str]
    old_mode: Optional[int]
    new_mode: Optional[int]
    edits: List[Edit]
    hunks: List[Hunk]
    is_binary: bool
    change: Optional[FileChange] = None


def matches_pathspecs(path: str, pathspecs: Optional[List[str]]) -> bool:
    """Check if path matches any of the given pathspecs (file path or directory prefix)."""
    if not pathspecs:
        return True
    for ps in pathspecs:
        clean = ps.strip().rstrip("/")
        if not clean:
            return True
        if path == clean or path.startswith(clean + "/"):
            return True
    return False


def _compute_single_file_diff(
    path: str,
    status: Literal["modified", "added", "deleted"],
    old_bytes: Optional[bytes],
    new_bytes: Optional[bytes],
    old_sha: Optional[str],
    new_sha: Optional[str],
    old_mode: Optional[int],
    new_mode: Optional[int],
) -> FileDiff:
    """Helper to compute Myers diff and hunks between old and new byte contents."""
    a = old_bytes or b""
    b = new_bytes or b""

    binary_flag = is_binary(a) or is_binary(b)
    if binary_flag:
        edits: List[Edit] = []
        hunks: List[Hunk] = []
    else:
        lines_a = split_lines(a)
        lines_b = split_lines(b)
        edits = myers_diff(lines_a, lines_b)
        hunks = generate_unified_hunks(edits)

    change: FileChange
    if status == "added":
        change = Added(mode=new_mode or 0o100644, sha=new_sha or "")
    elif status == "deleted":
        change = Deleted(mode=old_mode or 0o100644, sha=old_sha or "")
    else:
        change = Modified(
            old_mode=old_mode or 0o100644,
            new_mode=new_mode or 0o100644,
            old_sha=old_sha or "",
            new_sha=new_sha or "",
        )

    return FileDiff(
        path=path,
        status=status,
        old_sha=old_sha,
        new_sha=new_sha,
        old_mode=old_mode,
        new_mode=new_mode,
        edits=edits,
        hunks=hunks,
        is_binary=binary_flag,
        change=change,
    )


def diff_unstaged(
    repo_root: Path,
    pathspecs: Optional[List[str]] = None,
) -> List[FileDiff]:
    """
    Compute unstaged changes: compares the Index against the Working Tree on disk.
    Only tracked files are considered (matches standard Git behavior).
    """
    index_path = repo_root / ".pygit" / "index"
    if not index_path.is_file():
        return []

    index = Index.read_from(repo_root)
    file_diffs: List[FileDiff] = []

    index_mtime_ns = None
    try:
        index_mtime_ns = index_path.stat().st_mtime_ns
    except OSError:
        pass

    for path, entry in sorted(index.entries.items(), key=lambda item: item[0]):
        if not matches_pathspecs(path, pathspecs):
            continue

        disk_path = repo_root / path

        if not (disk_path.exists() or disk_path.is_symlink()):
            # File deleted on disk
            try:
                _, old_bytes = read_object(repo_root, entry.sha1)
            except Exception:
                old_bytes = b""

            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="deleted",
                    old_bytes=old_bytes,
                    new_bytes=None,
                    old_sha=entry.sha1,
                    new_sha=None,
                    old_mode=entry.mode,
                    new_mode=None,
                )
            )
            continue

        # File exists on disk: perform fast stat check
        try:
            if not is_modified(repo_root, entry, index_mtime_ns=index_mtime_ns):
                continue

            stat_res = disk_path.lstat()
            if (stat_res.st_mode & 0o170000) == 0o120000:
                disk_data = os.readlink(str(disk_path)).encode("utf-8")
                new_mode = 0o120000
            else:
                disk_data = disk_path.read_bytes()
                new_mode = 0o100755 if bool(stat_res.st_mode & 0o111) else 0o100644

            disk_sha, _ = hash_object("blob", disk_data)
            if disk_sha == entry.sha1 and new_mode == entry.mode:
                continue

            _, old_bytes = read_object(repo_root, entry.sha1)

            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="modified",
                    old_bytes=old_bytes,
                    new_bytes=disk_data,
                    old_sha=entry.sha1,
                    new_sha=disk_sha,
                    old_mode=entry.mode,
                    new_mode=new_mode,
                )
            )
        except OSError:
            continue

    return file_diffs


def diff_staged(
    repo_root: Path,
    rev: Optional[str] = None,
    pathspecs: Optional[List[str]] = None,
) -> List[FileDiff]:
    """
    Compute staged changes: compares a commit tree (defaults to HEAD) against the Index.
    """
    index = Index.read_from(repo_root)

    # Resolve commit tree (defaults to HEAD)
    head_commit_sha = None
    if rev is not None:
        head_commit_sha = resolve_commit(repo_root, rev)
    else:
        try:
            _, head_commit_sha = get_head(repo_root)
        except Exception:
            head_commit_sha = None

    head_tree_files: Dict[str, Tuple[int, str]] = {}

    if head_commit_sha:
        _, commit_payload = read_object(repo_root, head_commit_sha)
        commit = parse_commit(commit_payload)
        head_tree_files = flatten_tree(repo_root, commit.tree_sha)

    # Union of all paths in HEAD tree and Index
    all_paths = sorted(set(head_tree_files.keys()) | set(index.entries.keys()))
    file_diffs: List[FileDiff] = []

    for path in all_paths:
        if not matches_pathspecs(path, pathspecs):
            continue

        in_head = path in head_tree_files
        in_index = path in index.entries

        if in_head and in_index:
            head_mode, head_sha = head_tree_files[path]
            entry = index.entries[path]
            if head_sha == entry.sha1 and head_mode == entry.mode:
                continue

            _, old_bytes = read_object(repo_root, head_sha)
            _, new_bytes = read_object(repo_root, entry.sha1)

            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="modified",
                    old_bytes=old_bytes,
                    new_bytes=new_bytes,
                    old_sha=head_sha,
                    new_sha=entry.sha1,
                    old_mode=head_mode,
                    new_mode=entry.mode,
                )
            )
        elif in_index:
            # File added to index
            entry = index.entries[path]
            _, new_bytes = read_object(repo_root, entry.sha1)

            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="added",
                    old_bytes=None,
                    new_bytes=new_bytes,
                    old_sha=None,
                    new_sha=entry.sha1,
                    old_mode=None,
                    new_mode=entry.mode,
                )
            )
        elif in_head:
            # File deleted from index
            head_mode, head_sha = head_tree_files[path]
            _, old_bytes = read_object(repo_root, head_sha)

            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="deleted",
                    old_bytes=old_bytes,
                    new_bytes=None,
                    old_sha=head_sha,
                    new_sha=None,
                    old_mode=head_mode,
                    new_mode=None,
                )
            )

    return file_diffs


def diff_commit_worktree(
    repo_root: Path,
    rev: str,
    pathspecs: Optional[List[str]] = None,
) -> List[FileDiff]:
    """
    Compute differences between a commit tree and the working tree.
    """
    commit_sha = resolve_commit(repo_root, rev)
    _, commit_payload = read_object(repo_root, commit_sha)
    commit = parse_commit(commit_payload)
    tree_files = flatten_tree(repo_root, commit.tree_sha)

    index = Index.read_from(repo_root)
    all_paths = sorted(set(tree_files.keys()) | set(index.entries.keys()))
    file_diffs: List[FileDiff] = []

    for path in all_paths:
        if not matches_pathspecs(path, pathspecs):
            continue

        disk_path = repo_root / path
        disk_exists = disk_path.is_file() or disk_path.is_symlink()
        in_tree = path in tree_files

        if in_tree and disk_exists:
            tree_mode, tree_sha = tree_files[path]
            try:
                stat_res = disk_path.lstat()
                mode_val = stat_res.st_mode
                if (mode_val & 0o170000) == 0o120000:
                    disk_data = os.readlink(str(disk_path)).encode("utf-8")
                    disk_mode = 0o120000
                else:
                    disk_data = disk_path.read_bytes()
                    disk_mode = 0o100755 if bool(mode_val & 0o111) else 0o100644

                disk_sha, _ = hash_object("blob", disk_data)
                if disk_sha == tree_sha and disk_mode == tree_mode:
                    continue

                _, old_bytes = read_object(repo_root, tree_sha)
                file_diffs.append(
                    _compute_single_file_diff(
                        path=path,
                        status="modified",
                        old_bytes=old_bytes,
                        new_bytes=disk_data,
                        old_sha=tree_sha,
                        new_sha=disk_sha,
                        old_mode=tree_mode,
                        new_mode=disk_mode,
                    )
                )
            except OSError:
                continue

        elif in_tree and not disk_exists:
            tree_mode, tree_sha = tree_files[path]
            try:
                _, old_bytes = read_object(repo_root, tree_sha)
            except Exception:
                old_bytes = b""
            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="deleted",
                    old_bytes=old_bytes,
                    new_bytes=None,
                    old_sha=tree_sha,
                    new_sha=None,
                    old_mode=tree_mode,
                    new_mode=None,
                )
            )

        elif not in_tree and disk_exists:
            try:
                stat_res = disk_path.lstat()
                mode_val = stat_res.st_mode
                if (mode_val & 0o170000) == 0o120000:
                    disk_data = os.readlink(str(disk_path)).encode("utf-8")
                    disk_mode = 0o120000
                else:
                    disk_data = disk_path.read_bytes()
                    disk_mode = 0o100755 if bool(mode_val & 0o111) else 0o100644

                disk_sha, _ = hash_object("blob", disk_data)
                file_diffs.append(
                    _compute_single_file_diff(
                        path=path,
                        status="added",
                        old_bytes=None,
                        new_bytes=disk_data,
                        old_sha=None,
                        new_sha=disk_sha,
                        old_mode=None,
                        new_mode=disk_mode,
                    )
                )
            except OSError:
                continue

    return file_diffs


def diff_trees(
    repo_root: Path,
    tree1_files: Dict[str, Tuple[int, str]],
    tree2_files: Dict[str, Tuple[int, str]],
    pathspecs: Optional[List[str]] = None,
) -> List[FileDiff]:
    """
    Compute differences between two flattened trees.
    """
    all_paths = sorted(set(tree1_files.keys()) | set(tree2_files.keys()))
    file_diffs: List[FileDiff] = []

    for path in all_paths:
        if not matches_pathspecs(path, pathspecs):
            continue

        in_t1 = path in tree1_files
        in_t2 = path in tree2_files

        if in_t1 and in_t2:
            m1, sha1 = tree1_files[path]
            m2, sha2 = tree2_files[path]
            if sha1 == sha2 and m1 == m2:
                continue

            _, b1 = read_object(repo_root, sha1)
            _, b2 = read_object(repo_root, sha2)

            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="modified",
                    old_bytes=b1,
                    new_bytes=b2,
                    old_sha=sha1,
                    new_sha=sha2,
                    old_mode=m1,
                    new_mode=m2,
                )
            )
        elif in_t2:
            m2, sha2 = tree2_files[path]
            _, b2 = read_object(repo_root, sha2)
            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="added",
                    old_bytes=None,
                    new_bytes=b2,
                    old_sha=None,
                    new_sha=sha2,
                    old_mode=None,
                    new_mode=m2,
                )
            )
        elif in_t1:
            m1, sha1 = tree1_files[path]
            _, b1 = read_object(repo_root, sha1)
            file_diffs.append(
                _compute_single_file_diff(
                    path=path,
                    status="deleted",
                    old_bytes=b1,
                    new_bytes=None,
                    old_sha=sha1,
                    new_sha=None,
                    old_mode=m1,
                    new_mode=None,
                )
            )

    return file_diffs


def diff_commits(
    repo_root: Path,
    rev1: str,
    rev2: str,
    pathspecs: Optional[List[str]] = None,
) -> List[FileDiff]:
    """
    Compute differences between two commit revisions.
    """
    c1_sha = resolve_ref(repo_root, rev1)
    if not c1_sha:
        raise RefError(f"Cannot resolve revision: '{rev1}'")

    c2_sha = resolve_ref(repo_root, rev2)
    if not c2_sha:
        raise RefError(f"Cannot resolve revision: '{rev2}'")

    _, p1 = read_object(repo_root, c1_sha)
    _, p2 = read_object(repo_root, c2_sha)

    t1_sha = parse_commit(p1).tree_sha
    t2_sha = parse_commit(p2).tree_sha

    t1_files = flatten_tree(repo_root, t1_sha)
    t2_files = flatten_tree(repo_root, t2_sha)

    return diff_trees(repo_root, t1_files, t2_files, pathspecs=pathspecs)


def format_file_diff(file_diff: FileDiff, numstat: bool = False) -> str:
    """
    Format a single FileDiff into Git-compatible string output.
    Supports unified diff format and machine-readable numstat format.
    """
    if numstat:
        if file_diff.is_binary:
            return f"-\t-\t{file_diff.path}\n"
        add, rm = compute_numstat(file_diff.edits)
        return f"{add}\t{rm}\t{file_diff.path}\n"

    # Unified diff format
    out: List[str] = [f"diff --git a/{file_diff.path} b/{file_diff.path}\n"]

    if file_diff.status == "added":
        mode_oct = f"{file_diff.new_mode:o}" if file_diff.new_mode else "100644"
        out.append(f"new file mode {mode_oct}\n")
        new_hash = file_diff.new_sha[:7] if file_diff.new_sha else "0000000"
        out.append(f"index 0000000..{new_hash}\n")
        if file_diff.is_binary:
            out.append(f"Binary files /dev/null and b/{file_diff.path} differ\n")
            return "".join(out)
        diff_body = format_unified_diff(
            a_path=file_diff.path,
            b_path=file_diff.path,
            hunks=file_diff.hunks,
            a_label="/dev/null",
            b_label=f"b/{file_diff.path}",
        )
        out.append(diff_body)
        return "".join(out)

    elif file_diff.status == "deleted":
        mode_oct = f"{file_diff.old_mode:o}" if file_diff.old_mode else "100644"
        out.append(f"deleted file mode {mode_oct}\n")
        old_hash = file_diff.old_sha[:7] if file_diff.old_sha else "0000000"
        out.append(f"index {old_hash}..0000000\n")
        if file_diff.is_binary:
            out.append(f"Binary files a/{file_diff.path} and /dev/null differ\n")
            return "".join(out)
        diff_body = format_unified_diff(
            a_path=file_diff.path,
            b_path=file_diff.path,
            hunks=file_diff.hunks,
            a_label=f"a/{file_diff.path}",
            b_label="/dev/null",
        )
        out.append(diff_body)
        return "".join(out)

    else:
        # status == "modified"
        old_hash = file_diff.old_sha[:7] if file_diff.old_sha else "0000000"
        new_hash = file_diff.new_sha[:7] if file_diff.new_sha else "0000000"
        mode_changed = (
            file_diff.old_mode is not None
            and file_diff.new_mode is not None
            and file_diff.old_mode != file_diff.new_mode
        )
        if mode_changed:
            out.append(f"old mode {file_diff.old_mode:o}\n")
            out.append(f"new mode {file_diff.new_mode:o}\n")

        content_changed = (file_diff.old_sha != file_diff.new_sha)
        if content_changed:
            if mode_changed:
                out.append(f"index {old_hash}..{new_hash}\n")
            else:
                mode_str = f"{file_diff.new_mode:o}" if file_diff.new_mode else (f"{file_diff.old_mode:o}" if file_diff.old_mode else "100644")
                out.append(f"index {old_hash}..{new_hash} {mode_str}\n")

            if file_diff.is_binary:
                out.append(f"Binary files a/{file_diff.path} and b/{file_diff.path} differ\n")
                return "".join(out)

            diff_body = format_unified_diff(
                a_path=file_diff.path,
                b_path=file_diff.path,
                hunks=file_diff.hunks,
                a_label=f"a/{file_diff.path}",
                b_label=f"b/{file_diff.path}",
            )
            out.append(diff_body)

        return "".join(out)
