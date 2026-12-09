"""
CLI log command (DD Section 2.3): resolves the start revision, walks the history
(core/log.py) and prints each commit as it goes.
"""

import argparse
from dataclasses import dataclass
import sys
from typing import Optional

from pygit.core.commands.base import BaseCommand
from pygit.core.log import (
    HistoryError,
    UnreadableParentError,
    format_commit_oneline,
    format_commit_standard,
    traverse_commits,
)
from pygit.core.refs import BrokenRefError, RefError, get_head, resolve_ref
from pygit.core.worktree import find_repo_root
from pygit.storage.objects import ObjectError


def _max_count(value: Optional[int]) -> Optional[int]:
    """-n/--max-count as git reads it: a negative count means no limit."""
    return None if value is None or value < 0 else value


@dataclass(frozen=True)
class LogOptions:
    """Typed options for 'pygit log' execution."""
    revision: str = "HEAD"
    oneline: bool = False
    max_count: Optional[int] = None
    first_parent: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "LogOptions":
        return cls(
            revision="HEAD" if getattr(args, "revision", None) is None else args.revision,
            oneline=bool(getattr(args, "oneline", False)),
            max_count=_max_count(getattr(args, "max_count", None)),
            first_parent=bool(getattr(args, "first_parent", False)),
        )


class LogCommand(BaseCommand):
    name = "log"
    help = "Show commit logs"
    description = "Traverse commit history DAG and print commit logs."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "revision",
            nargs="?",
            default=None,
            help="Starting revision or branch (default: HEAD)",
        )
        parser.add_argument(
            "--oneline",
            action="store_true",
            help="Display each commit on a single line",
        )
        parser.add_argument(
            "-n", "--max-count",
            type=int,
            default=None,
            help="Limit number of commits to show",
        )
        parser.add_argument(
            "--first-parent",
            action="store_true",
            help="Follow only the first parent commit on merge commits",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | LogOptions) -> LogOptions:
        if isinstance(args, LogOptions):
            return args
        return LogOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | LogOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()

        # 1. Resolve the starting revision (git's messages; all exit 128)
        try:
            start_sha = resolve_ref(repo_root, options.revision)
        except BrokenRefError:  # HEAD's branch holds no SHA: not "no commits yet"
            sys.stderr.write("fatal: your current branch appears to be broken\n")
            return 128
        except RefError as e:
            sys.stderr.write(f"{e}\n")
            return 128
        if not start_sha:
            if options.revision == "HEAD":
                branch_name, _ = get_head(repo_root)
                sys.stderr.write(
                    f"fatal: your current branch '{branch_name}' does not have any commits yet\n"
                )
            else:
                sys.stderr.write(
                    f"fatal: ambiguous argument '{options.revision}': unknown revision or path not in the working tree.\n"
                    "Use '--' to separate paths from revisions, like this:\n"
                    "'git <command> [<revision>...] -- [<file>...]'\n"
                )
            return 128

        # 2. Print as the walk goes: a commit already shown stays on screen if a later
        # parent turns out to be unreadable, as in git.
        try:
            for i, (current_sha, commit) in enumerate(traverse_commits(
                repo_root,
                [start_sha],
                max_count=options.max_count,
                first_parent=options.first_parent,
            )):
                if options.oneline:
                    sys.stdout.write(f"{format_commit_oneline(current_sha, commit)}\n")
                else:
                    separator = "\n" if i else ""
                    sys.stdout.write(f"{separator}{format_commit_standard(current_sha, commit)}\n")
        except UnreadableParentError as e:
            sys.stderr.write(
                f"error: Could not read {e.parent}\nfatal: Failed to traverse parents of commit {e.child}\n"
            )
            return 128
        except (HistoryError, ObjectError) as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 128

        return 0
