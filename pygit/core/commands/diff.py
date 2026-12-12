"""
CLI command adapter for 'pygit diff' (DD Section 5.1 & 7 M4).
"""

import argparse
from dataclasses import dataclass, field
import sys
from typing import List, Optional, Tuple

from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.diff import (
    format_file_diff,
    parse_diff_args,
    run_diff,
)
from pygit.core.worktree import find_repo_root


def _add_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cached",
        "--staged",
        dest="cached",
        action="store_true",
        help="View changes staged for the next commit (HEAD vs Index)",
    )
    parser.add_argument(
        "--numstat",
        dest="numstat",
        action="store_true",
        help="Show number of added and deleted lines in decimal notation",
    )


# The same flags, to read those that come after the first revision or path: no
# abbreviations, as in the main parser (cli.build_parser), and exit_on_error=False, so
# that an invalid one is reported with git's code (129) instead of argparse's exit (2).
_LATE_FLAGS = argparse.ArgumentParser(prog="pygit diff", add_help=False, allow_abbrev=False, exit_on_error=False)
_add_flags(_LATE_FLAGS)


def _late_flag(word: str) -> Tuple[Optional[argparse.Namespace], str]:
    """The flags one late option word sets, or None and why it is no option of diff."""
    try:
        flags, unknown = _LATE_FLAGS.parse_known_args([word])
    except argparse.ArgumentError as e:  # an option of diff with a value it does not take
        return None, str(e)
    return (None, f"unknown option '{word}'") if unknown else (flags, "")


def _is_option(word: str) -> bool:
    """git's diff reads every word before '--' that starts with '-' as an option, a lone
    '-' too (an invalid one: 129)."""
    return word.startswith("-")


@dataclass(frozen=True)
class DiffOptions:
    """
    Typed options for 'pygit diff' execution. late_options: each option that came after
    the first revision or path, with the number of revisions and paths before it; git
    allows an option after a revision, not after a path (checked once the arguments are
    split, in DiffCommand.run).
    """
    cached: bool = False
    numstat: bool = False
    paths: List[str] = field(default_factory=list)
    late_options: Tuple[Tuple[int, str], ...] = ()

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "DiffOptions":
        """
        As git: an option may come after a revision (`diff HEAD --numstat`), and every
        word after '--' is a path, even one that starts with '-'. argparse cannot do both
        (a positional with nargs="*" drops the '--'), so the words after the first
        positional are collected as they are (REMAINDER) and the options among them read
        here.
        """
        words: List[str] = list(getattr(args, "paths", []) or [])
        split = words.index("--") if "--" in words else len(words)
        operands: List[str] = []
        late: List[Tuple[int, str]] = []
        for word in words[:split]:
            if _is_option(word):
                late.append((len(operands), word))
            else:
                operands.append(word)
        # An invalid word sets nothing here; _check_late_options refuses it, in git's order.
        flags = [f for f, _ in (_late_flag(word) for _, word in late) if f is not None]
        return cls(
            cached=bool(getattr(args, "cached", False)) or any(f.cached for f in flags),
            numstat=bool(getattr(args, "numstat", False)) or any(f.numstat for f in flags),
            paths=operands + words[split:],
            late_options=tuple(late),
        )


def _check_late_options(options: DiffOptions, revisions: int) -> None:
    """git's order of refusals: an option after a path (fatal, 128), then an unknown
    option (a usage error, 129)."""
    for before, word in options.late_options:
        if before > revisions:
            raise CommandLineError(f"fatal: option '{word}' must come before non-option arguments", 128)
    for _, word in options.late_options:
        flags, why = _late_flag(word)
        if flags is None:
            raise CommandLineError(f"error: {why}\n{_LATE_FLAGS.format_usage().rstrip()}")


class DiffCommand(BaseCommand):
    name = "diff"
    help = "Show changes between commits, commit and working tree, etc."
    description = "Compute differences using Myers diff algorithm."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        _add_flags(parser)
        # REMAINDER keeps '--' (the boundary between revisions and paths) and the options
        # after the first revision or path; DiffOptions.from_namespace reads them.
        parser.add_argument(
            "paths",
            nargs=argparse.REMAINDER,
            default=[],
            help="Revisions and/or path limiters",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | DiffOptions) -> DiffOptions:
        if isinstance(args, DiffOptions):
            return args
        return DiffOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | DiffOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()
        request = parse_diff_args(repo_root, options.paths, cached=options.cached)
        _check_late_options(options, revisions=len(request.trees))

        # Patches are written one file at a time, as git does: those before a file that
        # cannot be read stay printed. numstat is computed in full before printing.
        file_diffs = run_diff(repo_root, request)
        if options.numstat:
            _write("".join(format_file_diff(fd, numstat=True) for fd in file_diffs))
        else:
            for fd in file_diffs:
                _write(format_file_diff(fd))
        return 0


def _write(text: str) -> None:
    raw = text.encode("utf-8", errors="surrogateescape")
    try:
        sys.stdout.buffer.write(raw)
    except AttributeError:
        sys.stdout.write(text)
