"""
CLI commit command implementation (DD Section 2.4 & 7 M2, M5).
Thin CLI adapter delegating to pygit.core.commit.
"""

import argparse
from dataclasses import dataclass
import sys
from typing import Optional

from pygit.core.commands.base import BaseCommand
from pygit.core.commit import (
    CorruptMergeHeadError,
    EmptyCommitMessageError,
    NothingToCommitError,
    UnmergedConflictsError,
    commit,
)
from pygit.core.identity import IdentityError, InvalidDateError
from pygit.core.refs import BrokenRefError, RefError
from pygit.core.worktree import find_repo_root
from pygit.storage.lockfile import LockError, LockExistsError


@dataclass(frozen=True)
class CommitOptions:
    """Typed options for 'pygit commit' execution."""
    message: Optional[str] = None
    author: Optional[str] = None
    date: Optional[str] = None

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "CommitOptions":
        messages = getattr(args, "message", None)
        return cls(
            # git joins repeated -m options as paragraphs, separated by one empty line
            message=None if messages is None else "\n\n".join(messages),
            author=getattr(args, "author", None),
            date=getattr(args, "date", None),
        )


class CommitCommand(BaseCommand):
    name = "commit"
    help = "Record changes to the repository"
    description = "Create a new commit object pointing to a tree built from the staging area."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "-m", "--message",
            action="append",
            default=None,
            help="Commit log message; given more than once, each is a paragraph",
        )
        parser.add_argument(
            "--author",
            default=None,
            help="Override author in 'Name <email>' format",
        )
        parser.add_argument(
            "--date",
            default=None,
            help="Override author and committer date in '<epoch> <tz_offset>' or '<epoch>' format",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | CommitOptions) -> CommitOptions:
        if isinstance(args, CommitOptions):
            return args
        return CommitOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | CommitOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()

        try:
            result = commit(
                repo_root=repo_root,
                message=options.message,
                author=options.author,
                date=options.date,
            )
        except UnmergedConflictsError as e:
            for f in e.unmerged_files:
                sys.stdout.write(f"U\t{f}\n")
            sys.stderr.write(
                "error: Committing is not possible because you have unmerged files.\n"
                "hint: Fix them up in the work tree, and then use 'pygit add/rm <file>'\n"
                "hint: as appropriate to mark resolution and make a commit.\n"
                "fatal: Exiting because of an unresolved conflict.\n"
            )
            return 128
        except EmptyCommitMessageError as e:
            sys.stderr.write(f"error: {e}\n")
            return 1
        except NothingToCommitError as e:
            if e.is_unborn:
                sys.stdout.write(
                    f"On branch {e.branch_display}\n\n"
                    "Initial commit\n\n"
                    "nothing to commit (create/copy files and use 'pygit add' to track)\n"
                )
            else:
                sys.stdout.write(
                    f"On branch {e.branch_display}\n"
                    "nothing to commit, working tree clean\n"
                )
            return 1
        except (IdentityError, InvalidDateError, CorruptMergeHeadError) as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 128
        except BrokenRefError as e:  # git's wording; the broken ref is left as it is
            sys.stderr.write(
                f"fatal: cannot lock ref 'HEAD': unable to resolve reference '{e.refname}': reference broken\n"
            )
            return 128
        except LockExistsError as e:  # index.lock or the branch's lock is taken: fatal in git
            sys.stderr.write(f"fatal: {e}\n")
            return 128
        except (RefError, LockError) as e:
            sys.stderr.write(f"fatal: Failed to update ref: {e}\n")
            return 1

        # Summary
        first_line = result.message.strip().split("\n")[0]
        short_sha = result.commit_sha[:7]
        if result.is_root_commit:
            sys.stdout.write(f"[{result.branch_display} (root-commit) {short_sha}] {first_line}\n")
        else:
            sys.stdout.write(f"[{result.branch_display} {short_sha}] {first_line}\n")

        return 0
