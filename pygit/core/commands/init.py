"""
Repository initialization command ('init').
"""

import argparse
from dataclasses import dataclass
import sys
from pathlib import Path

from pygit.core.commands.base import BaseCommand
from pygit.storage.fs import atomic_write


@dataclass(frozen=True)
class InitOptions:
    """Typed options for 'pygit init' execution."""
    directory: str = "."

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "InitOptions":
        return cls(directory=getattr(args, "directory", ".") or ".")


class InitCommand(BaseCommand):
    name = "init"
    help = "Create an empty Git repository or reinitialize an existing one"
    description = "Initialize a new .pygit repository in the specified directory."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "directory",
            nargs="?",
            default=".",
            help="Directory to initialize repository in (default: current directory)",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | InitOptions) -> InitOptions:
        if isinstance(args, InitOptions):
            return args
        return InitOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | InitOptions) -> int:
        options = cls.parse_options(args)
        target_dir = Path(options.directory).resolve()
        pygit_dir = target_dir / ".pygit"
        reinit = pygit_dir.is_dir()

        # Create objects and refs directories
        (pygit_dir / "objects").mkdir(parents=True, exist_ok=True)
        (pygit_dir / "refs" / "heads").mkdir(parents=True, exist_ok=True)

        # Initialize HEAD if it does not already exist
        head_path = pygit_dir / "HEAD"
        if not head_path.exists():
            atomic_write(head_path, b"ref: refs/heads/main\n")

        formatted_path = f"{pygit_dir.as_posix()}/"
        if reinit:
            sys.stdout.write(f"Reinitialized existing PyGit repository in {formatted_path}\n")
        else:
            sys.stdout.write(f"Initialized empty PyGit repository in {formatted_path}\n")

        return 0
