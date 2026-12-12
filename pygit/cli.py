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
        # No abbreviated long options: pygit knows fewer options than git, so a prefix
        # unique here ('--f' for --force) can be ambiguous in git, which refuses it (129).
        # pygit would act where git refuses; it refuses every abbreviation instead.
        sub = subparsers.add_parser(
            cmd_cls.name,
            help=cmd_cls.help,
            description=cmd_cls.description or cmd_cls.help,
            allow_abbrev=False,
        )
        cmd_cls.register_arguments(sub)
        sub.set_defaults(cmd_cls=cmd_cls)

    return parser


def parse_command_line(parser: argparse.ArgumentParser, argv: List[str]) -> argparse.Namespace:
    """parser.parse_args, with the values of the command's options attached first
    (attach_option_values), and for a command whose paths follow '--'
    (BaseCommand.paths_after_dashdash) the words after the first '--' set aside as
    args.after_dashdash, which argparse would otherwise read as more positionals.
    argparse's SystemExit propagates."""
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    after_dashdash: Optional[List[str]] = None
    if argv and argv[0] in commands:
        words = attach_option_values(commands[argv[0]], argv[1:])
        command = next(c for c in COMMANDS if c.name == argv[0])
        if command.paths_after_dashdash and "--" in words:
            split = words.index("--")
            words, after_dashdash = words[:split], words[split + 1:]
        argv = [argv[0], *words]
    args = parser.parse_args(argv)
    args.after_dashdash = after_dashdash
    return args


def attach_option_values(parser: argparse.ArgumentParser, args: List[str]) -> List[str]:
    """
    An option that takes a value takes the next word as it, as in git, even a word that
    starts with '-' (`commit -m "-x"`, `checkout -b -x`): argparse would read that word
    as another option and refuse the command line. Each such pair becomes one word that
    argparse reads as option and value ('-m=-x', '--message=-x'; an empty value stays
    given: '-m='). A value attached to a short option ('-mx', '-m=x') is git's too:
    everything after the letter, '=' included, so '-m=x' becomes '-m==x' (argparse
    would drop that '=': git's message is '=x'). After '--' every word is a plain
    argument, as before.
    """
    takes_value = {
        opt for action in parser._actions if action.option_strings and action.nargs is None
        and isinstance(action, (argparse._StoreAction, argparse._AppendAction))
        for opt in action.option_strings
    }
    out: List[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            return out + args[i:]
        if word in takes_value and i + 1 < len(args):
            value = args[i + 1]
            out.append(f"{word}={value}")  # argparse splits at the first "=", so value keeps its own
            i += 2
            continue
        if not word.startswith("--") and word[:2] in takes_value and len(word) > 2:
            out.append(f"{word[:2]}={word[2:]}")  # '-mx' -> '-m=x', '-m=x' -> '-m==x'
            i += 1
            continue
        out.append(word)
        i += 1
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI entrypoint."""
    argv = sys.argv[1:] if argv is None else argv
    # A name that is not UTF-8 (a branch, a path) is held with stand-in characters
    # (pygit.names): print it as its own bytes, as git does, instead of failing.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="surrogateescape")
    names = {cmd_cls.name for cmd_cls in COMMANDS}
    if argv and not argv[0].startswith("-") and argv[0] not in names:
        sys.stderr.write(f"pygit: '{argv[0]}' is not a pygit command. See 'pygit --help'.\n")
        return 1  # as git does for an unknown command

    parser = build_parser()
    try:
        args = parse_command_line(parser, argv)
    except SystemExit as exc:  # --help exits 0; every parse error exits 2 in argparse
        code = exc.code if isinstance(exc.code, int) else 2
        if code != 2:
            return code
        command = next((c for c in COMMANDS if argv and c.name == argv[0]), None)
        return 129 if command is None else command.usage_exit_code  # 129: git's usage error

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
