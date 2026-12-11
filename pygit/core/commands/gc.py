"""
Garbage collection command ('gc', DD Section 4.3).
"""

import argparse
from dataclasses import dataclass
import os
import sys
import time

from pygit.core.commands.base import BaseCommand
from pygit.core.gc import plan_gc, prune
from pygit.core.worktree import find_repo_root
from pygit.storage.objects import get_object_path


@dataclass(frozen=True)
class GcOptions:
    """Typed options for 'pygit gc': a dry run unless prune is set."""
    prune: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "GcOptions":
        return cls(prune=bool(getattr(args, "prune", False)))


class GcCommand(BaseCommand):
    name = "gc"
    help = "Cleanup unreachable objects and optimize local repository"
    description = "Garbage collect unreachable objects older than 2 weeks."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--dry-run",
            action="store_true",
            help="Only list what would be removed (the default)",
        )
        mode.add_argument(
            "--prune",
            action="store_true",
            help="Remove unreachable objects and stale temporary files older than 2 weeks",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | GcOptions) -> GcOptions:
        if isinstance(args, GcOptions):
            return args
        return GcOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | GcOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()
        now = time.time()
        plan = plan_gc(repo_root, now)

        def shown(path) -> str:
            return os.path.relpath(path, repo_root)

        if options.prune:
            for path in prune(repo_root, plan, now):
                sys.stdout.write(f"Removed {shown(path)}\n")
        else:
            candidates = [get_object_path(repo_root, sha) for sha in plan.expired] + plan.stale_tmp
            for path in candidates:
                sys.stdout.write(f"Would remove {shown(path)}\n")
            if candidates:
                sys.stdout.write("Run 'pygit gc --prune' to remove them.\n")
        if plan.recent:
            sys.stdout.write(f"Kept {len(plan.recent)} unreachable object(s) younger than 2 weeks.\n")
        if plan.protected:
            sys.stdout.write(f"Kept {len(plan.protected)} older unreachable object(s) they refer to.\n")
        return 0
