from abc import ABC, abstractmethod
import argparse
from typing import Any

from pygit.errors import PygitError


class CommandLineError(PygitError):
    """
    A command line that selects no mode the command supports: a flag that does not
    belong with the others, a missing or extra argument. Raised while the parsed
    arguments are turned into a command's options record, before anything is read or
    written. exit_code is git's for the same command line: 129 for a usage error, and
    git's own code where git refuses it otherwise (128 for fatal:, 1 for error:).

    The message is printed as it is: git words these refusals in several forms (a usage
    line, "error:", or "fatal:" even with exit code 129), so the message carries its own.
    """

    def __init__(self, message: str, exit_code: int = 129):
        super().__init__(message, exit_code)

    def report(self) -> str:
        return str(self)


class BaseCommand(ABC):
    """Abstract base class for all PyGit commands."""

    name: str = ""
    help: str = ""
    description: str = ""
    # git's exit code for a command line the command cannot parse (argparse's is 2).
    usage_exit_code: int = 129
    # True for a command to which '--' means something more than "no options follow":
    # the words after it are paths (checkout). argparse drops a '--' that comes before
    # positional arguments, so cli takes those words out first and passes them as
    # args.after_dashdash (None when there is no '--').
    paths_after_dashdash: bool = False

    @classmethod
    @abstractmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Configure arguments and options for this command's subparser."""
        pass

    @classmethod
    @abstractmethod
    def run(cls, args: Any) -> int:
        """
        Execute the command logic.

        Returns:
            int: Exit code (0 for success, non-zero for errors/conflicts).
        """
        pass
