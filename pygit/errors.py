"""
The base of every error pygit reports to the user (DD Section 2.5). It sits below every
layer (storage, algo, core and cli all import it) and imports nothing.

An error carries git's exit code for it: 128 when the command cannot go on (git's
`die()`, printed as "fatal: ..."), 1 when it refuses one operation (git's `error()`,
printed as "error: ..."). The message is the text after that prefix; `report()` adds
the prefix, so no message carries one and every command prints an error the same way.
cli.main is the one place that turns an error into output and an exit code.

A warning is the one other thing pygit writes to stderr: a failure that leaves the
command's change complete, such as a file whose removal failed after it (git's
"warning: unable to unlink ..."). The exit code stays the command's own.
"""

import sys
from typing import Optional


class PygitError(Exception):
    exit_code: int = 128
    # The first word of the report. None: "fatal" for exit code 128, "error" otherwise.
    # A class sets it where git's text starts with another word than its code implies
    # (e.g. "error: ...\nfatal: ..." exiting 128).
    prefix: Optional[str] = None

    def __init__(self, message: str = "", exit_code: Optional[int] = None):
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code

    def report(self) -> str:
        """The text written to stderr, without the final newline."""
        prefix = self.prefix or ("fatal" if self.exit_code == 128 else "error")
        return f"{prefix}: {self}"


def warn(message: str) -> None:
    """Write "warning: <message>" to stderr (see the module docstring)."""
    sys.stderr.write(f"warning: {message}\n")


def unable_to_remove(path: object, exc: OSError) -> str:
    """The warning text for a removal that failed: the file stays."""
    return f"unable to remove '{path}': {exc.strerror or exc}"

