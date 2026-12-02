"""
CLI entry point for PyGit.
Dispatches command-line arguments to command classes defined in pygit.core.commands.
"""

import argparse
import sys
from typing import List, Optional

from pygit.core.commands import COMMANDS
from pygit.core.index import IndexCorruptError
from pygit.core.worktree import WorktreeError


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser and register all command subparsers."""
    parser = argparse.ArgumentParser(
        prog="pygit",
        description="PyGit - A lightweight Git-compatible Version Control System in Python",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        title="commands",
        description="valid pygit commands",
    )

    for cmd_cls in COMMANDS:
        sub = subparsers.add_parser(
            cmd_cls.name,
            help=cmd_cls.help,
            description=cmd_cls.description or cmd_cls.help,
        )
        cmd_cls.register_arguments(sub)
        sub.set_defaults(cmd_cls=cmd_cls)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI entrypoint."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    if not args.command or not hasattr(args, "cmd_cls"):
        parser.print_help(sys.stderr)
        return 1

    try:
        res = args.cmd_cls.run(args)
        return int(res) if isinstance(res, int) else 0
    except WorktreeError as exc:  # not in a repository, or a path outside it: git exits 128
        sys.stderr.write(f"{exc}\n")
        return 128
    except KeyboardInterrupt:
        sys.stderr.write("\nOperation aborted by user\n")
        return 130
    except IndexCorruptError as exc:  # git cannot use such an index either: fatal, exit 128
        sys.stderr.write(f"fatal: {exc}\n")
        return 128
    except NotImplementedError as exc:
        sys.stderr.write(f"pygit: {exc}\n")
        return 1
    except Exception as exc:
        sys.stderr.write(f"pygit error: {exc}\n")
        return 1
