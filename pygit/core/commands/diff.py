"""
CLI command adapter for 'pygit diff' (DD Section 5.1 & 7 M4).
"""

import argparse
from dataclasses import dataclass, field
import sys
from typing import List, Tuple

from pygit.core.commands.base import BaseCommand, CommandLineError
from pygit.core.diff import (
    CannotHashError,
    DiffArgsError,
    DiffError,
    format_file_diff,
    parse_diff_args,
    run_diff,
)
from pygit.core.refs import RefError
from pygit.core.worktree import find_repo_root
from pygit.storage.objects import ObjectError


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


# The same flags, to read those that come after the first revision or path.
_LATE_FLAGS = argparse.ArgumentParser(prog="pygit diff", add_help=False)
_add_flags(_LATE_FLAGS)


def _is_option(word: str) -> bool:
    return word.startswith("-") and word != "-"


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
        flags, _ = _LATE_FLAGS.parse_known_args([word for _, word in late])
        return cls(
            cached=bool(getattr(args, "cached", False)) or flags.cached,
            numstat=bool(getattr(args, "numstat", False)) or flags.numstat,
            paths=operands + words[split:],
            late_options=tuple(late),
        )


def _check_late_options(options: DiffOptions, revisions: int) -> None:
    """git's order of refusals: an option after a path (fatal, 128), then an unknown
    option (a usage error, 129)."""
    for before, word in options.late_options:
        if before > revisions:
            raise CommandLineError(f"fatal: option '{word}' must come before non-option arguments", 128)
    _, unknown = _LATE_FLAGS.parse_known_args([word for _, word in options.late_options])
    if unknown:
        raise CommandLineError(f"error: unknown option '{unknown[0]}'\n{_LATE_FLAGS.format_usage().rstrip()}")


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
        try:
            request = parse_diff_args(repo_root, options.paths, cached=options.cached)
        except DiffArgsError as e:
            sys.stderr.write(f"{e}\n")
            return 128
        _check_late_options(options, revisions=len(request.trees))

        # Patches are written one file at a time, as git does: those before a file that
        # cannot be read stay printed. numstat is computed in full before printing.
        file_diffs = run_diff(repo_root, request)
        try:
            if options.numstat:
                _write("".join(format_file_diff(fd, numstat=True) for fd in file_diffs))
            else:
                for fd in file_diffs:
                    _write(format_file_diff(fd))
        except CannotHashError as e:
            sys.stderr.write(f'error: open("{e.path}"): {e.reason}\nfatal: {e}\n')
            return 128
        except (DiffError, ObjectError) as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 128
        except RefError as e:  # its messages carry git's "fatal: " already
            sys.stderr.write(f"{e}\n")
            return 128
        return 0


def _write(text: str) -> None:
    raw = text.encode("utf-8", errors="surrogateescape")
    try:
        sys.stdout.buffer.write(raw)
    except AttributeError:
        sys.stdout.write(text)
