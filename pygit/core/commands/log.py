"""
CLI log command (DD Section 2.3): reads the command line as git's log does, finds the
start commit (core/log.py), walks the history and prints each commit as it goes.
"""

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys
from typing import List, Optional, Tuple

from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.log import (
    UnreadableParentError,
    format_commit_oneline,
    format_commit_standard,
    log_start,
    traverse_commits,
)
from pygit.core.refs import BrokenRefError, get_head, resolve_ref
from pygit.core.worktree import find_repo_root

# A count as git reads one (strtol_i): C white space, a sign, ASCII digits, and a value
# that fits a C int. Python's int() alone would also take '1_0' and other scripts' digits.
_C_INT = re.compile(r"[ \t\n\v\f\r]*[+-]?[0-9]+")


def _count(value: str) -> int:
    if not _C_INT.fullmatch(value) or not -2**31 <= int(value) < 2**31:
        raise argparse.ArgumentTypeError(f"'{value}': not an integer")
    return int(value)


def _max_count(value: Optional[int]) -> Optional[int]:
    """-n/--max-count as git reads it: a negative count means no limit."""
    return None if value is None or value < 0 else value


def _add_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--oneline",
        action="store_true",
        help="Display each commit on a single line",
    )
    parser.add_argument(
        "-n", "--max-count",
        type=_count,
        default=None,
        help="Limit number of commits to show (also -<n>)",
    )
    parser.add_argument(
        "--first-parent",
        action="store_true",
        help="Follow only the first parent commit on merge commits",
    )


# The same flags, to read those that come after the first revision. exit_on_error=False:
# an error there is raised (and becomes git's 128), not argparse's exit.
_LATE_FLAGS = argparse.ArgumentParser(prog="pygit log", add_help=False, allow_abbrev=False, exit_on_error=False)
_add_flags(_LATE_FLAGS)


def _is_option(word: str) -> bool:
    return word.startswith("-") and word != "-"


def _late_option(word: str) -> argparse.Namespace:
    """One option word after the first revision, read as git's log reads it: fatal
    (128) when it is no option of log or its value is invalid."""
    try:
        if word[1:2].isascii() and word[1:2].isdigit():  # git's -<n>, the same as -n <n>
            return argparse.Namespace(oneline=False, first_parent=False, max_count=_count(word[1:]))
        flags, unknown = _LATE_FLAGS.parse_known_args([word])
    except (argparse.ArgumentError, argparse.ArgumentTypeError) as e:
        raise CommandLineError(f"fatal: {e}", 128)
    if unknown:
        raise CommandLineError(f"fatal: unrecognized argument: {word}", 128)
    return flags


@dataclass(frozen=True)
class LogOptions:
    """
    Typed options for 'pygit log' execution. args: the revision and path words as given,
    '--' included; core/log.py's log_start splits them, which needs the repository.
    """
    args: Tuple[str, ...] = ()
    oneline: bool = False
    max_count: Optional[int] = None
    first_parent: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "LogOptions":
        """
        As git's log: an option may come anywhere before '--' (`log main --oneline`,
        `log main -3`), and every word after '--' is a path. argparse cannot do both,
        so the words from the first revision on are collected as they are (REMAINDER,
        as diff does) and the options among them read here; a later count wins.
        """
        words: List[str] = list(getattr(args, "words", []) or [])
        split = words.index("--") if "--" in words else len(words)
        oneline = bool(getattr(args, "oneline", False))
        first_parent = bool(getattr(args, "first_parent", False))
        count = getattr(args, "max_count", None)
        operands: List[str] = []
        for word in words[:split]:
            if not _is_option(word):
                operands.append(word)
                continue
            flags = _late_option(word)
            oneline = oneline or flags.oneline
            first_parent = first_parent or flags.first_parent
            count = count if flags.max_count is None else flags.max_count
        return cls(
            args=tuple(operands + words[split:]),
            oneline=oneline,
            max_count=_max_count(count),
            first_parent=first_parent,
        )


class LogCommand(BaseCommand):
    name = "log"
    help = "Show commit logs"
    description = "Traverse commit history DAG and print commit logs."
    # git's log reads its command line with the revision parser, which dies (128) on a
    # word it cannot read, where git's other commands answer a usage error with 129.
    usage_exit_code = 128

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        _add_flags(parser)
        # REMAINDER keeps '--' and the options after the first revision; from_namespace
        # reads them.
        parser.add_argument(
            "words",
            nargs=argparse.REMAINDER,
            default=[],
            metavar="revision",
            help="Starting revision or branch (default: HEAD)",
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

        # 1. The start commit: the revision given, else HEAD (git's messages; all exit 128)
        try:
            start_sha = log_start(repo_root, list(options.args), Path.cwd()) or resolve_ref(repo_root, "HEAD")
        except BrokenRefError as e:  # HEAD's branch holds no SHA: not "no commits yet"
            sys.stderr.write(f"fatal: your current branch appears to be broken ({e.refname} holds no commit id)\n")
            return 128
        if not start_sha:
            branch_name = get_head(repo_root).branch
            sys.stderr.write(f"fatal: your current branch '{branch_name}' does not have any commits yet\n")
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
                    if i:
                        sys.stdout.write("\n")
                    for line in format_commit_standard(current_sha, commit):
                        sys.stdout.write(f"{line}\n")
        except UnreadableParentError as e:
            sys.stderr.write(
                f"error: Could not read {e.parent}\nfatal: Failed to traverse parents of commit {e.child}\n"
            )
            return 128

        return 0
