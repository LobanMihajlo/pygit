"""
Branch command implementation (DD Section 3.2, 7 M4).
Handles branch listing, creation, and deletion via references and LockFile.
"""

import argparse
import sys

from pygit.core.commands.base import BaseCommand
from pygit.core.branch import (
    create_branch,
    delete_branch,
    list_branches,
)
from pygit.core.commit import parse_commit
from pygit.core.refs import (
    RefError,
    resolve_ref,
)
from pygit.core.worktree import WorktreeError, find_repo_root
from pygit.storage.objects import read_object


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
    def run(cls, args: argparse.Namespace) -> int:
        try:
            repo_root = find_repo_root()
        except WorktreeError as e:
            print(f"fatal: {e}", file=sys.stderr)
            return 1

        is_delete = bool(args.delete or args.D)
        is_force_delete = bool(args.D or (args.delete and args.force))

        # 1. Deletion Mode
        if is_delete:
            if not args.name:
                print("fatal: branch name required", file=sys.stderr)
                return 1
            try:
                old_sha = delete_branch(repo_root, args.name, force=is_force_delete)
                print(f"Deleted branch {args.name} (was {old_sha[:7]}).")
                return 0
            except RefError as e:
                print(str(e), file=sys.stderr)
                return 1

        # 2. Creation Mode
        if args.name:
            try:
                create_branch(
                    repo_root,
                    args.name,
                    start_point=args.start_point,
                    force=bool(args.force),
                )
                return 0
            except RefError as e:
                print(str(e), file=sys.stderr)
                return 1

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

                if args.verbose:
                    sha = resolve_ref(repo_root, branch_name) or ""
                    subject = ""
                    if sha:
                        try:
                            _, data = read_object(repo_root, sha)
                            commit_obj = parse_commit(data)
                            subject = commit_obj.message.split("\n", 1)[0].strip()
                        except Exception:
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
