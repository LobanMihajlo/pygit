import argparse
from pygit.core.commands.base import BaseCommand


class CheckoutCommand(BaseCommand):
    name = "checkout"
    help = "Switch branches or restore working tree files"
    description = "Update working tree files and HEAD to point to target branch or commit."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "target",
            help="Branch name or commit SHA to checkout",
        )
        parser.add_argument(
            "-b", "--branch",
            action="store_true",
            help="Create and switch to a new branch",
        )
        parser.add_argument(
            "-f", "--force",
            action="store_true",
            help="Force checkout (throw away local changes)",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
