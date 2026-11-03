import argparse
from pygit.core.commands.base import BaseCommand


class MergeCommand(BaseCommand):
    name = "merge"
    help = "Join two or more development histories together"
    description = "Perform a 3-way merge using LCA (Lowest Common Ancestor)."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "branch",
            help="The branch name to merge into current HEAD",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
