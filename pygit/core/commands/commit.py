import argparse
from pygit.core.commands.base import BaseCommand


class CommitCommand(BaseCommand):
    name = "commit"
    help = "Record changes to the repository"
    description = "Create a new commit object pointing to a tree built from the staging area."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "-m", "--message",
            required=True,
            help="Commit log message",
        )
        parser.add_argument(
            "--author",
            default=None,
            help="Override author in 'Name <email>' format",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
