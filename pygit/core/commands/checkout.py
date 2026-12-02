"""
CLI checkout command implementation (DD Section 2.3 & 7 M4).
"""

import argparse
from dataclasses import dataclass
import sys
from typing import Optional

from pygit.core.branch import BranchCreationError
from pygit.core.checkout import CheckoutConflictError, CheckoutStatus, NotACommitError, checkout
from pygit.core.commands.base import BaseCommand
from pygit.core.refs import RefError
from pygit.core.index import IndexCorruptError
from pygit.core.worktree import find_repo_root
from pygit.storage.lockfile import LockExistsError
from pygit.storage.objects import ObjectError


@dataclass(frozen=True)
class CheckoutOptions:
    """Typed options for 'pygit checkout' execution."""
    target: str
    start_point: Optional[str] = None
    branch: bool = False
    force: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "CheckoutOptions":
        return cls(
            target=getattr(args, "target", ""),
            start_point=getattr(args, "start_point", None),
            branch=bool(getattr(args, "branch", False)),
            force=bool(getattr(args, "force", False)),
        )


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
            "start_point",
            nargs="?",
            default=None,
            help="Commit or branch to start the new branch from (used with -b)",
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
    def parse_options(cls, args: argparse.Namespace | CheckoutOptions) -> CheckoutOptions:
        if isinstance(args, CheckoutOptions):
            return args
        return CheckoutOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | CheckoutOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()

        try:
            result = checkout(
                repo_root=repo_root,
                target=options.target,
                start_point=options.start_point,
                create_branch_flag=options.branch,
                force=options.force,
            )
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
