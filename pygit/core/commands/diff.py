import argparse
from pygit.core.commands.base import BaseCommand


class DiffCommand(BaseCommand):
    name = "diff"
    help = "Show changes between commits, commit and working tree, etc."
    description = "Compute differences using Myers diff algorithm."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "paths",
            nargs="*",
            default=[],
            help="Limit diff to specific paths",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
