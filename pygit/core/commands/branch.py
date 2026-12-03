"""
Branch command implementation (DD Section 3.2, 7 M4).
Handles branch listing, creation, and deletion via references and LockFile.
"""

import argparse
from dataclasses import dataclass
import sys
from typing import Optional

from pygit.core.commands.base import BaseCommand
from pygit.core.branch import (
    create_branch,
    delete_branch,
    list_branches,
)
from pygit.core.commit import CommitCorruptError, parse_commit
from pygit.core.refs import BrokenRefError, RefError, read_ref
from pygit.core.worktree import find_repo_root
from pygit.storage.lockfile import LockError
from pygit.storage.objects import ObjectError, read_object


@dataclass(frozen=True)
class BranchOptions:
    """Typed options for 'pygit branch' execution."""
    name: Optional[str] = None
    start_point: Optional[str] = None
    delete: bool = False
    force: bool = False
    verbose: bool = False
    all: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "BranchOptions":
        delete_flag = bool(getattr(args, "delete", False) or getattr(args, "D", False))
        force_flag = bool(getattr(args, "force", False) or getattr(args, "D", False))
        return cls(
            name=getattr(args, "name", None),
            start_point=getattr(args, "start_point", None),
            delete=delete_flag,
            force=force_flag,
            verbose=bool(getattr(args, "verbose", False)),
            all=bool(getattr(args, "all", False)),
        )


class BranchCommand(BaseCommand):
    name = "branch"
    help = "List, create, or delete branches"
    description = "Manage branches pointing to commits in refs/heads/."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "name",
            nargs="?",
            default=None,
            help="Branch name to create or delete (if omitted, list branches)",
        )
        parser.add_argument(
            "start_point",
            nargs="?",
            default=None,
            help="The new branch head will point to this commit (defaults to HEAD)",
        )
        parser.add_argument(
            "-d", "--delete",
            action="store_true",
            help="Delete specified branch",
        )
        parser.add_argument(
            "-D",
            action="store_true",
            help="Shortcut for --delete --force",
        )
        parser.add_argument(
            "-f", "--force",
            action="store_true",
            help="Reset <branchname> to <startpoint>, even if <branchname> exists already",
        )
        parser.add_argument(
            "-v", "--verbose",
            action="store_true",
            help="Show sha1 and commit subject line for each branch",
        )
        parser.add_argument(
            "-a", "--all",
            action="store_true",
            help="List all branches",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | BranchOptions) -> BranchOptions:
        if isinstance(args, BranchOptions):
            return args
        return BranchOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | BranchOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()

        is_delete = options.delete
        is_force_delete = options.force

        # 1. Deletion Mode
        if is_delete:
            if not options.name:
                print("fatal: branch name required", file=sys.stderr)
                return 1
            try:
                old_sha = delete_branch(repo_root, options.name, force=is_force_delete)
                print(f"Deleted branch {options.name} (was {old_sha[:7]}).")
                return 0
            except RefError as e:
                print(str(e), file=sys.stderr)
                return 1
            except LockError as e:  # another process is updating this branch
                print(f"error: cannot lock ref 'refs/heads/{options.name}': {e}", file=sys.stderr)
                return 1

        # 2. Creation Mode
        if options.name:
            try:
                create_branch(
                    repo_root,
                    options.name,
                    start_point=options.start_point,
                    force=options.force,
                )
                return 0
            except RefError as e:  # every creation error is fatal in git: exit 128
                print(str(e), file=sys.stderr)
                return 128
            except ObjectError as e:  # the start point's object is corrupt or unreadable
                print(f"fatal: {e}", file=sys.stderr)
                return 128

        # 3. Listing Mode (default when no branch name is given)
        try:
            branches = list_branches(repo_root)
            if not branches:
                return 0

            use_color = sys.stdout.isatty()
            GREEN = "\033[32m" if use_color else ""
            RESET = "\033[0m" if use_color else ""

            for branch_name, is_current in branches:
                if is_current:
                    prefix = f"{GREEN}* {branch_name}{RESET}"
                    label_width = len(branch_name) + 2
                else:
                    prefix = f"  {branch_name}"
                    label_width = len(branch_name) + 2

                if options.verbose:
                    try:
                        sha = read_ref(repo_root, f"refs/heads/{branch_name}") or ""
                    except BrokenRefError:  # listed, but there is no commit to describe
                        sha = ""
                    subject = ""
                    if sha:
                        try:
                            _, data = read_object(repo_root, sha)
                            commit_obj = parse_commit(data)
                            subject = commit_obj.message.split("\n", 1)[0].strip()
                        except (ObjectError, CommitCorruptError):  # listed without a subject
                            pass
                    # Align column output
                    padding = max(1, 20 - label_width)
                    print(f"{prefix}{' ' * padding} {sha[:7]} {subject}".rstrip())
                else:
                    print(prefix)
            return 0
        except RefError as e:
            print(str(e), file=sys.stderr)
            return 1
