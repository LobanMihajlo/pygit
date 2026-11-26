"""
Branch management and lifecycle operations for PyGit (DD Section 3.2, 7 M4).
Handles branch validation, listing, atomic creation, and safe deletion.
"""

import os
from pathlib import Path
from typing import List, Optional, Tuple

from pygit.algo.graph import is_ancestor
from pygit.core.log import load_commit_graph
from pygit.core.refs import RefError, delete_ref, get_head, is_valid_refname, resolve_commit
from pygit.storage.fs import remove_empty_parents
from pygit.storage.lockfile import LockFile


def is_valid_branch_name(branch_name: str) -> bool:
    """
    git's rule: refs/heads/<name> must be a valid ref name, and <name> is not 'HEAD'.
    Checked as the full ref, so '@' is a valid branch (only a ref named '@' alone is not).
    """
    return branch_name != "HEAD" and is_valid_refname(f"refs/heads/{branch_name}")


def validate_branch_name(branch_name: str) -> None:
    if not is_valid_branch_name(branch_name):
        raise RefError(f"fatal: '{branch_name}' is not a valid branch name")


def list_branches(repo_root: Path) -> List[Tuple[str, bool]]:
    """
    List all local branches stored under .pygit/refs/heads/.
    Returns a sorted list of (branch_name, is_current_active_branch).
    """
    heads_dir = repo_root / ".pygit" / "refs" / "heads"
    if not heads_dir.is_dir():
        return []

    current_branch, _ = get_head(repo_root)

    branches: List[Tuple[str, bool]] = []
    # Walk heads_dir recursively to discover hierarchical branches (e.g., feature/ui)
    for root, _, files in os.walk(heads_dir):
        for file in files:
            if file.endswith(".lock"):
                continue
            full_path = Path(root) / file
            if full_path.is_file():
                rel_name = full_path.relative_to(heads_dir).as_posix()
                is_current = (current_branch == rel_name)
                branches.append((rel_name, is_current))

    branches.sort(key=lambda b: b[0])
    return branches


def create_branch(
    repo_root: Path,
    branch_name: str,
    start_point: Optional[str] = None,
    force: bool = False,
) -> str:
    """
    Create a new branch pointing to start_point (or HEAD commit).
    Writes atomically via LockFile.
    Returns the resolved target commit SHA.
    """
    validate_branch_name(branch_name)

    # Resolve commit to point to
    commit_target = start_point if start_point is not None else "HEAD"
    target_sha = resolve_commit(repo_root, commit_target)

    ref_path = repo_root / ".pygit" / "refs" / "heads" / Path(branch_name)

    if ref_path.is_file() and not force:
        raise RefError(f"fatal: a branch named '{branch_name}' already exists")

    # Atomic write using LockFile
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    with LockFile(ref_path) as lock:
        lock.write(f"{target_sha}\n".encode("ascii"))
        lock.commit()

    return target_sha


def delete_branch(
    repo_root: Path,
    branch_name: str,
    force: bool = False,
) -> str:
    """
    Delete refs/heads/<branch_name> (git branch -d, or -D with force); returns its SHA.

    Refused: the current branch, and without force a branch whose tip is not reachable
    from HEAD ("not fully merged"): its commits would be left unreachable, and gc would
    eventually delete them. The check and the deletion happen under the branch's lock.
    """
    not_found = RefError(f"error: branch '{branch_name}' not found")
    if not is_valid_branch_name(branch_name):
        raise not_found  # git: an invalid name names no branch

    current_branch, head_sha = get_head(repo_root)
    if current_branch == branch_name:
        raise RefError(f"error: cannot delete branch '{branch_name}' used by worktree at '{repo_root}'")

    def refuse_unless_merged(tip: str) -> None:
        if force:
            return
        if head_sha is None or not is_ancestor(load_commit_graph(repo_root, [head_sha]), tip, head_sha):
            raise RefError(
                f"error: the branch '{branch_name}' is not fully merged.\n"
                f"If you are sure you want to delete it, run 'git branch -D {branch_name}'"
            )

    old_sha = delete_ref(repo_root, f"refs/heads/{branch_name}", refuse_unless_merged)
    if old_sha is None:
        raise not_found

    # Hierarchical names (feature/ui) leave directories behind; prune up to refs/heads
    ref_dir = (repo_root / ".pygit" / "refs" / "heads" / branch_name).parent
    remove_empty_parents(ref_dir, repo_root / ".pygit" / "refs" / "heads")

    return old_sha
