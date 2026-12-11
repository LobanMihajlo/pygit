"""
Branch management and lifecycle operations for PyGit (DD Section 3.2, 7 M4).
Handles branch validation, listing, atomic creation, and safe deletion.
"""

import os
from pathlib import Path
from typing import List, Optional, Tuple

from pygit import names
from pygit.algo.graph import is_ancestor
from pygit.core.log import load_commit_graph
from pygit.core.refs import HeadLock, RefError, delete_ref, get_head, head_branch, is_valid_refname, resolve_commit
from pygit.storage.fs import remove_empty_parents
from pygit.storage.lockfile import LockFile


def is_valid_branch_name(branch_name: str) -> bool:
    """
    git's rule: refs/heads/<name> must be a valid ref name, <name> is not 'HEAD', and
    it does not start with '-' (a valid ref, but on a command line it would read as an
    option). Checked as the full ref, so '@' is a valid branch (only a ref named '@'
    alone is not).
    """
    return (
        branch_name != "HEAD"
        and not branch_name.startswith("-")
        and is_valid_refname(f"refs/heads/{branch_name}")
    )


class BranchCreationError(RefError):
    """A new branch cannot be created. git treats every such case as fatal (exit 128)."""


def validate_branch_name(branch_name: str) -> None:
    if not is_valid_branch_name(branch_name):
        raise BranchCreationError(f"'{branch_name}' is not a valid branch name")


def _ref_in_the_way(heads_dir: Path, branch_name: str) -> Optional[str]:
    """
    The existing branch that keeps refs/heads/<branch_name> from being created, if any.
    A ref is a file named by its path, so branches 'a' and 'a/b' cannot coexist: 'a'
    would have to be a file and a directory at once.
    """
    parts = branch_name.split("/")
    for i in range(1, len(parts)):
        prefix = "/".join(parts[:i])
        if (heads_dir / prefix).is_file():
            return prefix  # creating a/b: branch a is in the way
    below = heads_dir / branch_name
    if below.is_dir():  # creating a: a branch a/... is in the way
        inside = sorted((p.relative_to(heads_dir).as_posix() for p in below.rglob("*") if not p.is_dir()),
                        key=names.to_bytes)
        return inside[0] if inside else branch_name
    return None


def check_new_branch(repo_root: Path, branch_name: str, force: bool) -> None:
    """
    Raise BranchCreationError unless branch_name can be created now: a valid name, no
    branch a/b when creating a (or a when creating a/b), and no branch of that name
    unless force. Even with force, the branch HEAD is on is not moved: the index and
    worktree would stay at its old commit, so they would look like staged changes that
    undo everything between the two commits, and the next commit would record that.
    Run before anything is written, so a refused `checkout -b` changes nothing.
    create_branch checks the existing name again under the ref's lock.
    """
    validate_branch_name(branch_name)
    heads_dir = repo_root / ".pygit" / "refs" / "heads"
    in_the_way = _ref_in_the_way(heads_dir, branch_name)
    if in_the_way is not None:
        raise BranchCreationError(
            f"cannot lock ref 'refs/heads/{branch_name}': "
            f"'refs/heads/{in_the_way}' exists; cannot create 'refs/heads/{branch_name}'"
        )
    if (heads_dir / branch_name).is_file():
        if not force:
            raise BranchCreationError(f"a branch named '{branch_name}' already exists")
        if head_branch(repo_root) == branch_name:
            raise BranchCreationError(
                f"cannot force update the branch '{branch_name}' used by worktree at '{repo_root}'"
            )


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

    branches.sort(key=lambda b: names.to_bytes(b[0]))  # git's order: by the bytes of the name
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

    With force (-f), an existing branch is moved, but never the branch HEAD is on
    (check_new_branch): that is decided under HEAD.lock (DD Section 4.2), so a checkout
    cannot switch to the branch between the check and the write. Without force no
    existing branch changes, and HEAD.lock is not needed: `checkout -b`, which holds it,
    creates its branch here.
    """
    if force:
        with HeadLock(repo_root):
            return _create_branch(repo_root, branch_name, start_point, force)
    return _create_branch(repo_root, branch_name, start_point, force)


def _create_branch(repo_root: Path, branch_name: str, start_point: Optional[str], force: bool) -> str:
    check_new_branch(repo_root, branch_name, force)

    # Resolve commit to point to
    commit_target = start_point if start_point is not None else "HEAD"
    target_sha = resolve_commit(repo_root, commit_target)

    ref_path = repo_root / ".pygit" / "refs" / "heads" / Path(branch_name)
    with LockFile(ref_path) as lock:
        # Checked again under the lock: another process may have created the branch
        # since check_new_branch, and its value must not be overwritten.
        if lock.read_existing() is not None and not force:
            raise BranchCreationError(f"a branch named '{branch_name}' already exists")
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
    eventually delete them. The check and the deletion happen under the branch's lock,
    and under HEAD.lock (DD Section 4.2): the current branch and HEAD's commit cannot
    change between the checks and the deletion.
    """
    not_found = RefError(f"branch '{branch_name}' not found", exit_code=1)
    if not is_valid_branch_name(branch_name):
        raise not_found  # git: an invalid name names no branch
    with HeadLock(repo_root) as head:
        return _delete_branch_holding_head(repo_root, head, branch_name, force, not_found)


def _delete_branch_holding_head(
    repo_root: Path, head: HeadLock, branch_name: str, force: bool, not_found: RefError
) -> str:
    current_branch, head_sha = head.read()
    if current_branch == branch_name:
        raise RefError(f"cannot delete branch '{branch_name}' used by worktree at '{repo_root}'", exit_code=1)

    def refuse_unless_merged(tip: str) -> None:
        if force:
            return
        try:
            merged = head_sha is not None and is_ancestor(load_commit_graph(repo_root, [head_sha]), tip, head_sha)
        except Exception:
            return
        if not merged:
            raise RefError(
                f"the branch '{branch_name}' is not fully merged.\n"
                f"If you are sure you want to delete it, run 'git branch -D {branch_name}'",
                exit_code=1,
            )

    old_sha = delete_ref(repo_root, f"refs/heads/{branch_name}", refuse_unless_merged)
    if old_sha is None:
        raise not_found

    # Hierarchical names (feature/ui) leave directories behind; prune up to refs/heads
    ref_dir = (repo_root / ".pygit" / "refs" / "heads" / branch_name).parent
    remove_empty_parents(ref_dir, repo_root / ".pygit" / "refs" / "heads")

    return old_sha
