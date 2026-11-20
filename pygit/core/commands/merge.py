import argparse
from dataclasses import dataclass

from pygit.core.commands.base import BaseCommand


@dataclass(frozen=True)
class MergeOptions:
    """Typed options for 'pygit merge' execution."""
    branch: str = ""

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "MergeOptions":
        return cls(branch=getattr(args, "branch", "") or "")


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
    def parse_options(cls, args: argparse.Namespace | MergeOptions) -> MergeOptions:
        if isinstance(args, MergeOptions):
            return args
        return MergeOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | MergeOptions) -> int:
        options = cls.parse_options(args)
        raise NotImplementedError(f"'{cls.name}' command is not implemented yet")
