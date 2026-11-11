"""
Branch management and lifecycle operations for PyGit (DD Section 3.2, 7 M4).
Handles branch validation, listing, atomic creation, and safe deletion.
"""

import os
from pathlib import Path
from typing import List, Optional, Tuple

from pygit.core.refs import RefError, _read_ref_file, get_head, resolve_ref
from pygit.storage.lockfile import LockFile


def validate_branch_name(branch_name: str) -> None:
    """
    Validate branch name according to standard Git ref naming rules:
    - Cannot be empty.
    - Cannot start or end with '/' or '.'.
    - Cannot contain '..', '//', '@{', '\\'.
    - Cannot contain control chars, spaces, '~', '^', ':', '?', '*', '['.
    - Cannot end with '.lock'.
    - Cannot be 'HEAD'.
    - Path components cannot start with '.' (e.g. 'foo/.bar' is invalid).
    """
    if not branch_name:
        raise RefError("fatal: '' is not a valid branch name")

    if branch_name == "HEAD":
        raise RefError("fatal: 'HEAD' is not a valid branch name")

    if branch_name.startswith("/") or branch_name.endswith("/"):
        raise RefError(f"fatal: '{branch_name}' is not a valid branch name")

    if branch_name.startswith(".") or branch_name.endswith("."):
        raise RefError(f"fatal: '{branch_name}' is not a valid branch name")

    if branch_name.endswith(".lock"):
        raise RefError(f"fatal: '{branch_name}' is not a valid branch name")

    invalid_chars = set(" ~^:?*[\\")
    if any(c in invalid_chars or ord(c) < 32 or ord(c) == 127 for c in branch_name):
        raise RefError(f"fatal: '{branch_name}' is not a valid branch name")

    if ".." in branch_name or "//" in branch_name or "@{" in branch_name:
        raise RefError(f"fatal: '{branch_name}' is not a valid branch name")

    # Check each slash-separated component
    for part in branch_name.split("/"):
        if not part or part.startswith("."):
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
    target_sha = resolve_ref(repo_root, commit_target)

    if not target_sha:
        raise RefError(f"fatal: not a valid object name: '{commit_target}'")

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
    Delete a branch from .pygit/refs/heads/.
    Prevents deleting the currently checked-out branch.
    Returns the deleted commit SHA.
    """
    validate_branch_name(branch_name)

    current_branch, _ = get_head(repo_root)
    if current_branch == branch_name:
        raise RefError(f"error: cannot delete branch '{branch_name}' checked out at '{repo_root}'")

    ref_path = repo_root / ".pygit" / "refs" / "heads" / Path(branch_name)
    if not ref_path.is_file():
        raise RefError(f"error: branch '{branch_name}' not found")

    old_sha = _read_ref_file(ref_path)
    ref_path.unlink()

    # Clean empty parent directories up to refs/heads
    heads_dir = repo_root / ".pygit" / "refs" / "heads"
    parent = ref_path.parent
    while parent != heads_dir and parent.is_dir():
        try:
            parent.rmdir()
            parent = parent.parent
        except OSError:
            break

    return old_sha
