"""
CLI command adapter for 'pygit diff' (DD Section 5.1 & 7 M4).
"""

import argparse
from dataclasses import dataclass, field
import sys
from typing import List

from pygit.core.commands.base import BaseCommand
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


@dataclass(frozen=True)
class DiffOptions:
    """Typed options for 'pygit diff' execution."""
    cached: bool = False
    numstat: bool = False
    paths: List[str] = field(default_factory=list)

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "DiffOptions":
        return cls(
            cached=bool(getattr(args, "cached", False)),
            numstat=bool(getattr(args, "numstat", False)),
            paths=list(getattr(args, "paths", []) or []),
        )


class DiffCommand(BaseCommand):
    name = "diff"
    help = "Show changes between commits, commit and working tree, etc."
    description = "Compute differences using Myers diff algorithm."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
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
        # REMAINDER keeps '--': nargs="*" would silently drop it, and with it the
        # boundary between revisions and paths. Options must come before revisions.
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
