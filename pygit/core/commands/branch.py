import argparse
from pygit.core.commands.base import BaseCommand


class BranchCommand(BaseCommand):
    name = "branch"
    help = "List, create, or delete branches"
    description = "Manage branches pointing to commits in refs/heads/."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "name",
            nargs="?",
            default=None,
            help="Branch name to create (if omitted, list branches)",
        )
        parser.add_argument(
            "-d", "--delete",
            metavar="BRANCH_NAME",
            help="Delete specified branch",
        )
        parser.add_argument(
            "-a", "--all",
            action="store_true",
            help="List all branches",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
