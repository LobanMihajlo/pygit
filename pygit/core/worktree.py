"""
Worktree traversal, repository root discovery, and path normalization (DD Section 2.3).
"""

import os
from pathlib import Path
from typing import List, Optional, Set, Tuple


class WorktreeError(Exception):
    """Raised when repository root cannot be found or path is invalid."""
    pass


def find_repo_root(start_dir: Optional[Path] = None) -> Path:
    """
    Locate the root directory containing '.pygit' by searching upwards
    from start_dir (defaults to current working directory).
    """
    current = Path(os.path.abspath(start_dir or Path.cwd()))

    while True:
        if (current / ".pygit").is_dir():
            return current
        parent = current.parent
        if parent == current:
            # Reached filesystem root without finding .pygit
            raise WorktreeError("fatal: not a pygit repository (or any of the parent directories): .pygit")
        current = parent


def is_ignored_directory(name: str) -> bool:
    """Check if directory name matches internal VCS directories to ignore."""
    return name in {".pygit", ".git"}


def scan_worktree_paths(
    repo_root: Path,
    target_paths: List[str],
    tracked_paths: Optional[Set[str]] = None,
) -> Tuple[List[Path], List[str]]:
    """
    Resolve and scan user-specified target paths relative to repo_root.
    Preserves symlinks (does not follow symlinks via .resolve()).

    Returns:
        tuple[list[Path], list[str]]:
            - files_to_stage: list of absolute Paths that exist on disk.
            - paths_to_remove: list of relative POSIX path strings of deleted tracked files.
    """
    repo_root = Path(os.path.abspath(repo_root))
    tracked = tracked_paths or set()
    files_to_stage: List[Path] = []
    paths_to_remove: List[str] = []
    cwd = Path(os.path.abspath(Path.cwd()))

    for target_str in target_paths:
        target = Path(target_str)
        # Use normpath to resolve '.' and '..' without following symlinks
        if not target.is_absolute():
            abs_target = Path(os.path.normpath(cwd / target))
        else:
            abs_target = Path(os.path.normpath(target))

        # Check if target is inside the repository
        try:
            rel_target = abs_target.relative_to(repo_root)
        except ValueError:
            raise WorktreeError(f"fatal: '{target_str}' is outside repository at '{repo_root}'")

        rel_posix = rel_target.as_posix()

        # Do not allow staging internal .pygit or .git files
        parts = rel_target.parts
        if any(is_ignored_directory(p) for p in parts):
            continue

        if abs_target.is_symlink() or abs_target.is_file():
            files_to_stage.append(abs_target)
        elif abs_target.is_dir():
            # Recursively walk directory, pruning .pygit and .git
            for root, dirs, files in os.walk(abs_target):
                # Prune in-place to prevent os.walk from entering ignored directories
                dirs[:] = [d for d in dirs if not is_ignored_directory(d)]

                root_path = Path(root)
                for f in files:
                    file_path = root_path / f
                    if file_path.is_symlink() or file_path.is_file():
                        files_to_stage.append(file_path)
        else:
            # Target does not exist on disk
            if rel_posix in tracked:
                # File was tracked but deleted from working tree: stage deletion
                paths_to_remove.append(rel_posix)
            else:
                raise WorktreeError(f"fatal: pathspec '{target_str}' did not match any files")

    # Remove duplicates while preserving order
    unique_files: List[Path] = []
    seen: Set[Path] = set()
    for f in files_to_stage:
        if f not in seen:
            seen.add(f)
            unique_files.append(f)

    return unique_files, paths_to_remove
