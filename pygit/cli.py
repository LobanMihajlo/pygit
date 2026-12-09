"""
CLI entry point for PyGit.
Dispatches command-line arguments to command classes defined in pygit.core.commands.
"""

import argparse
import sys
from typing import List, Optional

from pygit.core.commands import COMMANDS
from pygit.errors import PygitError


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


# git's exit code for a command line it cannot parse; argparse's own is 2.
USAGE_ERROR = 129


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI entrypoint."""
    argv = sys.argv[1:] if argv is None else argv
    names = {cmd_cls.name for cmd_cls in COMMANDS}
    if argv and not argv[0].startswith("-") and argv[0] not in names:
        sys.stderr.write(f"pygit: '{argv[0]}' is not a pygit command. See 'pygit --help'.\n")
        return 1  # as git does for an unknown command

    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help exits 0; every parse error exits 2 in argparse
        code = exc.code if isinstance(exc.code, int) else 2
        return USAGE_ERROR if code == 2 else code

    if not args.command or not hasattr(args, "cmd_cls"):
        parser.print_help(sys.stderr)
        return 1

    # The one place an error becomes output and an exit code (DD Section 2.5): each
    # error carries git's code and prefix (pygit.errors), so commands only catch what
    # they print differently (e.g. commit's "nothing to commit" status).
    try:
        res = args.cmd_cls.run(args)
        return int(res) if isinstance(res, int) else 0
    except PygitError as exc:
        sys.stderr.write(f"{exc.report()}\n")
        return exc.exit_code
    except KeyboardInterrupt:
        sys.stderr.write("\nOperation aborted by user\n")
        return 130
    except OSError as exc:  # the disk refused a read or a write: git dies (128)
        sys.stderr.write(f"fatal: {exc}\n")
        return 128
    except Exception as exc:  # a bug: no error pygit expects ends here
        sys.stderr.write(f"pygit error: {exc}\n")
        return 1
