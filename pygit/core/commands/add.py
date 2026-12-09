"""
Staging area command ('add').
Stages working tree changes in the Index v2 format (DD Section 2.3 & 3.5.2).
"""

import argparse
from dataclasses import dataclass, field
import sys
from typing import List

from pygit.core.add import add_paths
from pygit.core.commands.base import BaseCommand
from pygit.core.worktree import find_repo_root
from pygit.storage.lockfile import LockError, LockExistsError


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
            nargs="*",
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
        if not options.paths:  # git: not an error, but nothing is staged
            sys.stderr.write("Nothing specified, nothing added.\nhint: Maybe you wanted to say 'pygit add .'?\n")
            return 0
        try:
            add_paths(repo_root, options.paths)
        except LockExistsError as e:  # index.lock is taken: fatal in git
            sys.stderr.write(f"fatal: {e}\n")
            return 128
        except LockError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1
        return 0
