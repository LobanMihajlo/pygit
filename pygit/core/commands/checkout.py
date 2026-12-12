"""
CLI checkout command implementation (DD Section 2.3 & 7 M4).
"""

import argparse
from dataclasses import dataclass
import sys
from typing import List, Optional, Union

from pygit.core.checkout import CheckoutStatus, checkout
from pygit.core.refs import Detached, OnBranch
from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.worktree import EmptyPathspecError, find_repo_root
from pygit.storage.objects import short


@dataclass(frozen=True)
class SwitchTo:
    """'pygit checkout [-f] [<branch|commit>]'; no target: HEAD as it is (git's
    `checkout` alone, and `checkout -f` to throw local changes away)."""
    target: Optional[str]
    force: bool = False


@dataclass(frozen=True)
class CreateAndSwitch:
    """'pygit checkout [-f] -b <new-branch> [<start-point>]'."""
    name: str
    start_point: Optional[str] = None
    force: bool = False


CheckoutOptions = Union[SwitchTo, CreateAndSwitch]


def checkout_options(args: argparse.Namespace) -> CheckoutOptions:
    """
    The mode a 'pygit checkout' command line selects. git reads the arguments after the
    target as paths to restore from it, which pygit does not do (DD 1.1), so they are
    refused instead of ignored: switching the branch while skipping the paths would do
    something the user did not ask for. Every word after '--' is such a path, even one
    that names a branch (args.after_dashdash, set aside by cli before argparse reads
    the rest): `checkout -- main` restores a file in git and must not switch branches.
    """
    after_dashdash: List[str] = list(getattr(args, "after_dashdash", None) or [])
    if "" in args.paths or "" in after_dashdash:  # git refuses an empty path first, whatever the mode
        raise CommandLineError(str(EmptyPathspecError()), 128)
    positional: List[str] = ([] if args.target is None else [args.target]) + list(args.paths)
    if args.new_branch is not None:  # -b <name> [<start-point>]: -b takes its value, as in git
        if len(positional) > 1 or after_dashdash:
            raise CommandLineError(
                f"fatal: Cannot update paths and switch to branch '{args.new_branch}' at the same time.", 128
            )
        return CreateAndSwitch(args.new_branch, positional[0] if positional else None, force=bool(args.force))
    extra = list(args.paths) + after_dashdash
    if args.target == "":  # not a revision, so git reads it as a path, and refuses it
        raise CommandLineError(str(EmptyPathspecError()), 128)
    if extra:
        raise CommandLineError(
            "error: pygit checkout does not restore paths: " + " ".join(f"'{p}'" for p in extra), 1
        )
    return SwitchTo(args.target, force=bool(args.force))


class CheckoutCommand(BaseCommand):
    name = "checkout"
    help = "Switch branches or restore working tree files"
    description = "Update working tree files and HEAD to point to target branch or commit."
    paths_after_dashdash = True

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "target",
            nargs="?",
            help="Branch name or commit SHA to checkout (with -b: the start point)",
        )
        parser.add_argument(
            "paths",
            nargs="*",
            metavar="path",
            help="Paths to restore: refused, pygit checkout does not restore paths",
        )
        parser.add_argument(
            "-b",  # no long form: git's checkout has none ('--branch' is clone's)
            dest="new_branch",
            metavar="NEW_BRANCH",
            help="Create and switch to a new branch",
        )
        parser.add_argument(
            "-f", "--force",
            action="store_true",
            help="Force checkout (throw away local changes)",
        )

    @classmethod
    def run(cls, args: argparse.Namespace | CheckoutOptions) -> int:
        options = checkout_options(args) if isinstance(args, argparse.Namespace) else args
        repo_root = find_repo_root()

        if isinstance(options, CreateAndSwitch):
            result = checkout(
                repo_root=repo_root,
                target=options.name,
                start_point=options.start_point,
                create_branch_flag=True,
                force=options.force,
            )
        else:
            result = checkout(repo_root=repo_root, target=options.target, force=options.force)

        match result.head:
            case Detached(commit=sha):
                print(f"Note: switching to '{sha}'.\n", file=sys.stderr)
                print("You are in 'detached HEAD' state.\n", file=sys.stderr)
                print(f"HEAD is now at {short(sha)}", file=sys.stderr)
            case OnBranch(branch=name) if result.status == CheckoutStatus.ALREADY_ON:
                print(f"Already on '{name}'", file=sys.stderr)
            case OnBranch(branch=name) if result.status == CheckoutStatus.NEW_BRANCH:
                print(f"Switched to a new branch '{name}'", file=sys.stderr)
            case OnBranch(branch=name):
                print(f"Switched to branch '{name}'", file=sys.stderr)

        return 0
