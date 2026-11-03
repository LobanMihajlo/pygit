import argparse
from pygit.core.commands.base import BaseCommand


class AddCommand(BaseCommand):
    name = "add"
    help = "Add file contents to the staging area (index)"
    description = "Stage files in the index v2 format for the next commit."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "paths",
            nargs="+",
            help="Files or directories to stage",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
