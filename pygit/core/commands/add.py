"""
Staging area command ('add').
Stages working tree changes in the Index v2 format (DD Section 2.3 & 3.5.2).
"""

import argparse
from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
from typing import List

from pygit.core.commands.base import BaseCommand
from pygit.core.index import Index, IndexEntry
from pygit.core.worktree import find_repo_root, scan_worktree_paths
from pygit.storage.lockfile import LockError
from pygit.storage.objects import write_object


@dataclass(frozen=True)
class AddOptions:
    """Typed options for 'pygit add' execution."""
    paths: List[str] = field(default_factory=list)

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "AddOptions":
        return cls(paths=list(getattr(args, "paths", []) or []))


class AddCommand(BaseCommand):
    name = "add"
    help = "Add file contents to the staging area (index)"
    description = "Stage files in the index v2 format for the next commit."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "paths",
            nargs="+",
            help="Files or directories to stage",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | AddOptions) -> AddOptions:
        if isinstance(args, AddOptions):
            return args
        return AddOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | AddOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()
        index = Index.read_from(repo_root)

        tracked_paths = set(index.entries.keys())
        files_to_stage, paths_to_remove = scan_worktree_paths(
            repo_root, options.paths, tracked_paths=tracked_paths
        )

        # Stage deletions for tracked files removed from disk
        for rel_posix in paths_to_remove:
            index.remove(rel_posix)

        # Stage new or updated files
        for abs_path in files_to_stage:
            if abs_path.is_symlink():
                # For symlinks, blob content is the target path string (DD Section 3.4)
                link_target = os.readlink(str(abs_path))
                content = link_target.encode("utf-8")
                stat_res = os.lstat(str(abs_path))
            else:
                content = abs_path.read_bytes()
                stat_res = os.lstat(str(abs_path))

            sha1 = write_object(repo_root, "blob", content)
            rel_path = abs_path.relative_to(repo_root).as_posix()
            entry = IndexEntry.from_stat(rel_path, sha1, stat_res)
            index.add(entry)

        # Atomically commit the updated index to disk using LockFile
        try:
            index.write_to(repo_root, merge_concurrent=True)
        except LockError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        return 0
