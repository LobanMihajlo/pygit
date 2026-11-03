import argparse
from pygit.core.commands.base import BaseCommand


class GcCommand(BaseCommand):
    name = "gc"
    help = "Cleanup unreachable objects and optimize local repository"
    description = "Garbage collect unreachable objects older than 2 weeks."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=True,
            help="Only display what objects would be removed (default)",
        )
        parser.add_argument(
            "--prune",
            action="store_true",
            help="Actually remove unreachable loose objects older than grace period",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
