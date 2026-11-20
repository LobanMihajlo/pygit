"""
CLI command adapter for 'pygit diff' (DD Section 5.1 & 7 M4).
"""

import argparse
import sys
from pathlib import Path
from typing import List

from pygit.core.commands.base import BaseCommand
from pygit.core.diff import (
    FileDiff,
    diff_commits,
    diff_staged,
    diff_unstaged,
    format_file_diff,
)
from pygit.core.refs import RefError, resolve_ref
from pygit.core.worktree import find_repo_root


class DiffCommand(BaseCommand):
    name = "diff"
    help = "Show changes between commits, commit and working tree, etc."
    description = "Compute differences using Myers diff algorithm."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--cached",
            "--staged",
            dest="cached",
            action="store_true",
            help="View changes staged for the next commit (HEAD vs Index)",
        )
        parser.add_argument(
            "--numstat",
            dest="numstat",
            action="store_true",
            help="Show number of added and deleted lines in decimal notation",
        )
        parser.add_argument(
            "paths",
            nargs="*",
            default=[],
            help="Revisions and/or path limiters",
        )

    @classmethod
    def run(cls, args: argparse.Namespace) -> int:
        repo_root = find_repo_root()
        if not repo_root:
            sys.stderr.write("fatal: not a pygit repository (or any of the parent directories)\n")
            return 128

        file_diffs: List[FileDiff] = []

        # Inspect positional arguments for revision specifications
        positional = args.paths or []
        is_rev_comparison = False

        if len(positional) >= 2:
            rev1_sha = resolve_ref(repo_root, positional[0])
            rev2_sha = resolve_ref(repo_root, positional[1])
            if rev1_sha and rev2_sha:
                is_rev_comparison = True
                pathspecs = positional[2:] if len(positional) > 2 else None
                try:
                    file_diffs = diff_commits(repo_root, positional[0], positional[1], pathspecs=pathspecs)
                except RefError as err:
                    sys.stderr.write(f"fatal: {err}\n")
                    return 128

        if not is_rev_comparison:
            pathspecs = positional if positional else None
            if args.cached:
                file_diffs = diff_staged(repo_root, pathspecs=pathspecs)
            else:
                file_diffs = diff_unstaged(repo_root, pathspecs=pathspecs)

        # Format and output results
        for fd in file_diffs:
            formatted = format_file_diff(fd, numstat=args.numstat)
            raw = formatted.encode("utf-8", errors="surrogateescape")
            try:
                sys.stdout.buffer.write(raw)
            except AttributeError:
                sys.stdout.write(formatted)

        return 0
