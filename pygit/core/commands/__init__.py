"""Commands package exposing the command classes and registry."""

from pygit.core.commands.base import BaseCommand
from pygit.core.commands.init import InitCommand
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.checkout import CheckoutCommand
from pygit.core.commands.branch import BranchCommand
from pygit.core.commands.log import LogCommand
from pygit.core.commands.merge import MergeCommand
from pygit.core.commands.diff import DiffCommand
from pygit.core.commands.gc import GcCommand

COMMANDS = [
    InitCommand,
    AddCommand,
    CommitCommand,
    CheckoutCommand,
    BranchCommand,
    LogCommand,
    MergeCommand,
    DiffCommand,
    GcCommand,
]

__all__ = [
    "BaseCommand",
    "COMMANDS",
    "InitCommand",
    "AddCommand",
    "CommitCommand",
    "CheckoutCommand",
    "BranchCommand",
    "LogCommand",
    "MergeCommand",
    "DiffCommand",
    "GcCommand",
]
