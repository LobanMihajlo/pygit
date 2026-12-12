"""
Branch command implementation (DD Section 3.2, 7 M4).
Handles branch listing, creation, and deletion via references and LockFile.
"""

import argparse
from dataclasses import dataclass
import sys
from typing import List, Optional, Tuple, Union

from pygit import names
from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.branch import (
    create_branch,
    delete_branch,
    list_branches,
)
from pygit.core.commit import parse_commit
from pygit.core.refs import BrokenRefError, RefError, read_ref
from pygit.core.worktree import find_repo_root
from pygit.storage.lockfile import LockError
from pygit.storage.objects import ObjectNotFoundError, read_object, short


@dataclass(frozen=True)
class ListBranches:
    """'pygit branch [-v] [-a]': list the branches. -a lists remote-tracking branches
    too in git; pygit has none, so the list is the same."""
    verbose: bool = False


@dataclass(frozen=True)
class CreateBranch:
    """'pygit branch [-f] <name> [<start-point>]'."""
    name: str
    start_point: Optional[str] = None
    force: bool = False


@dataclass(frozen=True)
class DeleteBranches:
    """'pygit branch -d|-D <name>...': each name is deleted in turn, as in git."""
    names: Tuple[str, ...]
    force: bool = False


BranchOptions = Union[ListBranches, CreateBranch, DeleteBranches]


def branch_options(args: argparse.Namespace) -> BranchOptions:
    """
    The mode a 'pygit branch' command line selects, with git's refusal for a line that
    selects none: a flag of one mode cannot carry the arguments of another, so no
    argument is silently ignored.
    """
    names: List[str] = list(args.names)
    if args.delete or args.D:
        if args.all:
            raise CommandLineError("fatal: options '-d' and '-a' cannot be used together", 128)
        if not names:
            raise CommandLineError("fatal: branch name required", 128)
        # git deletes the branches it found in one ref update, which may name a ref only
        # once: with a name given twice it deletes none (1). Each name in turn would
        # delete the branch and then report the repetition as "not found".
        repeated = next((n for i, n in enumerate(names) if n in names[:i]), None)
        if repeated is not None:
            raise CommandLineError(f"error: branch '{repeated}' is named twice: no branch deleted", 1)
        return DeleteBranches(names=tuple(names), force=bool(args.D or args.force))
    if not names:
        return ListBranches(verbose=bool(args.verbose))  # -f alone lists, as in git
    if args.all:
        raise CommandLineError("fatal: the -a option does not take a branch name", 128)
    if len(names) > 2:
        raise CommandLineError("usage: pygit branch [-f] <branch-name> [<start-point>]")
    return CreateBranch(names[0], names[1] if len(names) == 2 else None, force=bool(args.force))


class BranchCommand(BaseCommand):
    name = "branch"
    help = "List, create, or delete branches"
    description = "Manage branches pointing to commits in refs/heads/."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "names",
            nargs="*",
            metavar="name",
            help="With -d/-D: the branches to delete. Otherwise: the branch to create and "
            "its start point (default HEAD); none lists the branches",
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
    def run(cls, args: argparse.Namespace | BranchOptions) -> int:
        options = branch_options(args) if isinstance(args, argparse.Namespace) else args
        repo_root = find_repo_root()

        if isinstance(options, DeleteBranches):
            # Like git: every name is tried; a refusal of one name (error:, exit 1) does
            # not stop the others, and the exit code is 1 if any was refused. A fatal
            # error (HEAD's branch is broken, an object cannot be read) stops the command.
            exit_code = 0
            for name in options.names:
                try:
                    old_sha = delete_branch(repo_root, name, force=options.force)
                    print(f"Deleted branch {name} (was {short(old_sha)}).")
                except RefError as e:
                    if e.exit_code != 1:
                        raise
                    print(e.report(), file=sys.stderr)
                    exit_code = 1
                except LockError as e:  # another process is updating this branch
                    print(f"error: cannot lock ref 'refs/heads/{name}': {e}", file=sys.stderr)
                    exit_code = 1
            return exit_code

        if isinstance(options, CreateBranch):
            create_branch(repo_root, options.name, start_point=options.start_point, force=options.force)
            return 0

        # ListBranches
        branches = list_branches(repo_root)
        if not branches:
            return 0

        use_color = sys.stdout.isatty()
        GREEN = "\033[32m" if use_color else ""
        RESET = "\033[0m" if use_color else ""

        # -v aligns the commits one column after the widest name, as git does.
        column = max(names.display_width(name) for name, _ in branches)
        for branch_name, is_current in branches:
            if is_current:
                prefix = f"{GREEN}* {branch_name}{RESET}"
            else:
                prefix = f"  {branch_name}"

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
                    except ObjectNotFoundError:  # listed without a subject, as by git
                        pass  # (a corrupt commit is fatal, as in git)
                padding = " " * (column - names.display_width(branch_name))
                print(f"{prefix}{padding} {short(sha)} {subject}".rstrip())
            else:
                print(prefix)
        return 0
