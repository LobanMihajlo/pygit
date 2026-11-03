import argparse
from pygit.core.commands.base import BaseCommand


class LogCommand(BaseCommand):
    name = "log"
    help = "Show commit logs"
    description = "Traverse commit history DAG and print commit logs."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--oneline",
            action="store_true",
            help="Display each commit on a single line",
        )
        parser.add_argument(
            "-n", "--max-count",
            type=int,
            default=None,
            help="Limit number of commits to show",
        )
        parser.add_argument(
            "--first-parent",
            action="store_true",
            help="Follow only the first parent commit on merge commits",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
