from abc import ABC, abstractmethod
import argparse
from typing import Any


class BaseCommand(ABC):
    """Abstract base class for all PyGit commands."""

    name: str = ""
    help: str = ""
    description: str = ""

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
