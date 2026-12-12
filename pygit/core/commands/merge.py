"""
CLI merge command implementation (DD Section 2.3, 5.2, 5.3, 7 M5).
Thin CLI adapter delegating to pygit.core.merge.
"""

import argparse
from dataclasses import dataclass
from typing import Optional, Union

from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.merge import (
    AlreadyUpToDate,
    Conflicted,
    FastForward,
    Merged,
    abort_merge,
    merge,
)
from pygit.core.worktree import find_repo_root
from pygit.storage.objects import short


@dataclass(frozen=True)
class MergeTarget:
    """'pygit merge [-m <message>] <branch|commit>'."""
    target: str
    message: Optional[str] = None


@dataclass(frozen=True)
class AbortMerge:
    """'pygit merge --abort': takes no other argument."""


MergeOptions = Union[MergeTarget, AbortMerge]


def merge_options(args: argparse.Namespace) -> MergeOptions:
    """The mode a 'pygit merge' command line selects, with git's refusals."""
    if args.abort:
        if args.branch is not None or args.message is not None:
            raise CommandLineError("fatal: --abort expects no arguments")  # git: a usage error
        return AbortMerge()
    if args.branch is None:  # git looks for a remote here, and pygit has none: fatal either way
        raise CommandLineError("fatal: No commit specified to merge.", 128)
    return MergeTarget(args.branch, args.message)


class MergeCommand(BaseCommand):
    name = "merge"
    help = "Join two or more development histories together"
    description = "Perform a 3-way merge using LCA (Lowest Common Ancestor)."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "branch",
            nargs="?",
            default=None,
            help="The branch name or commit to merge into current HEAD",
        )
        parser.add_argument(
            "-m", "--message",
            default=None,
            help="Set the commit message to be used for the merge commit",
        )
        parser.add_argument(
            "--abort",
            action="store_true",
            help="Abort the current in-progress merge and restore the pre-merge state",
        )

    @classmethod
    def run(cls, args: argparse.Namespace | MergeOptions) -> int:
        options = merge_options(args) if isinstance(args, argparse.Namespace) else args
        repo_root = find_repo_root()

        if isinstance(options, AbortMerge):
            abort_merge(repo_root)
            return 0

        match merge(repo_root, options.target, message=options.message):
            case AlreadyUpToDate():
                print("Already up to date.")
                return 0
            case FastForward(old_head_sha=old, new_head_sha=new):
                if old is not None:  # else the branch had no commit to update from
                    print(f"Updating {short(old)}..{short(new)}")
                print("Fast-forward")
                return 0
            case Merged(messages=messages):
                for message in messages:
                    print(message)
                print("Merge made by the '3way' strategy.")
                return 0
            case Conflicted(messages=messages):
                for message in messages:  # the CONFLICT lines: the conflicted paths
                    print(message)
                return 1
