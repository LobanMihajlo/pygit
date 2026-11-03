import argparse
from pygit.core.commands.base import BaseCommand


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
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
