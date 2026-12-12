"""
Staging files in the index ('add', DD Section 2.3 & 3.5.2).
"""

import os
from pathlib import Path
from typing import List

from pygit.core.index import Index, IndexEntry, update_index
from pygit.core.worktree import read_worktree_blob, refuse_pathspec_patterns, scan_worktree_paths
from pygit.storage.objects import write_object


def stage_file(repo_root: Path, abs_path: Path) -> IndexEntry:
    """
    Store a worktree file (or symlink) as a blob and return its stage 0 index entry.

    The file is stat'ed BEFORE it is read, as git does. If it changes while being read,
    the stored stat is older than the file, so the next stat comparison (is_modified)
    sees a difference and re-hashes. Stat'ing after the read could store the new stat
    with the old content's SHA, and the edit would look clean.
    """
    st = os.lstat(abs_path)
    _, content = read_worktree_blob(abs_path)
    sha1 = write_object(repo_root, "blob", content)
    rel_path = abs_path.relative_to(repo_root).as_posix()
    return IndexEntry.from_stat(rel_path, sha1, st)


def add_paths(repo_root: Path, pathspecs: List[str]) -> None:
    """
    Stage the given paths (files or directories, relative to the cwd): new and changed
    files are hashed and staged; tracked files missing from disk are staged as deleted.

    Everything happens inside update_index(), so index.lock is held from reading the
    index until writing it (git's builtin/add.c does the same). A pattern is refused
    first, before the lock is taken or any file read.
    """
    refuse_pathspec_patterns(pathspecs)

    def stage(index: Index) -> None:
        # all_paths() includes conflicted paths, so 'add' of a deleted conflicted file resolves it
        files_to_stage, paths_to_remove = scan_worktree_paths(
            repo_root, pathspecs, tracked_paths=index.all_paths()
        )
        for rel_path in paths_to_remove:
            index.remove(rel_path)
        for abs_path in files_to_stage:
            index.add(stage_file(repo_root, abs_path))

    update_index(repo_root, stage)
