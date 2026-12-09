"""
CLI checkout command implementation (DD Section 2.3 & 7 M4).
"""

import argparse
from dataclasses import dataclass
import sys
from typing import List, Optional, Union

from pygit.core.branch import BranchCreationError
from pygit.core.checkout import CheckoutConflictError, CheckoutStatus, NotACommitError, checkout
from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.refs import RefError
from pygit.core.index import IndexCorruptError
from pygit.core.worktree import EmptyPathspecError, find_repo_root
from pygit.storage.lockfile import LockExistsError
from pygit.storage.objects import ObjectError


@dataclass(frozen=True)
class SwitchTo:
    """'pygit checkout [-f] <branch|commit>'."""
    target: str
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
    something the user did not ask for.
    """
    extra: List[str] = list(args.paths)
    if args.branch:
        if len(extra) > 1:
            raise CommandLineError(
                f"fatal: Cannot update paths and switch to branch '{args.target}' at the same time.", 128
            )
        return CreateAndSwitch(args.target, extra[0] if extra else None, force=bool(args.force))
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

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "target",
            help="Branch name or commit SHA to checkout (or new branch name if -b is set)",
        )
        parser.add_argument(
            "paths",
            nargs="*",
            metavar="start_point",
            help="With -b: the commit or branch to start the new branch from (default HEAD)",
        )
        parser.add_argument(
            "-b", "--branch",
            action="store_true",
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

        try:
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
        except (BranchCreationError, NotACommitError, LockExistsError) as e:  # fatal in git
            print(str(e), file=sys.stderr)
            return 128
        except (CheckoutConflictError, RefError) as e:
            print(str(e), file=sys.stderr)
            return 1
        except (ObjectError, IndexCorruptError) as e:  # the target's objects or the index cannot be read
            print(f"fatal: {e}", file=sys.stderr)
            return 128
        except Exception as e:
            print(f"fatal: {e}", file=sys.stderr)
            return 1

        if result.status == CheckoutStatus.ALREADY_ON:
            print(f"Already on '{result.branch_name}'", file=sys.stderr)
        elif result.status == CheckoutStatus.NEW_BRANCH:
            print(f"Switched to a new branch '{result.branch_name}'", file=sys.stderr)
        elif result.status == CheckoutStatus.SWITCHED:
            print(f"Switched to branch '{result.branch_name}'", file=sys.stderr)
        else:
            short_sha = result.target_commit_sha[:7]
            print(f"Note: switching to '{result.target_commit_sha}'.\n", file=sys.stderr)
            print("You are in 'detached HEAD' state.\n", file=sys.stderr)
            print(f"HEAD is now at {short_sha}", file=sys.stderr)

        return 0
