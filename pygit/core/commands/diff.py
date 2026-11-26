"""
CLI command adapter for 'pygit diff' (DD Section 5.1 & 7 M4).
"""

import argparse
from dataclasses import dataclass, field
import sys
from typing import Iterable, List

from pygit.core.commands.base import BaseCommand
from pygit.core.commit import parse_commit
from pygit.core.diff import (
    CannotHashError,
    DiffError,
    FileDiff,
    diff_commit_worktree,
    diff_commits,
    diff_staged,
    diff_unstaged,
    format_file_diff,
)
from pygit.core.index import Index
from pygit.core.refs import RefError, get_head, resolve_commit
from pygit.core.tree import flatten_tree
from pygit.core.worktree import find_repo_root
from pygit.storage.objects import ObjectError, read_object


@dataclass(frozen=True)
class DiffOptions:
    """Typed options for 'pygit diff' execution."""
    cached: bool = False
    numstat: bool = False
    paths: List[str] = field(default_factory=list)

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "DiffOptions":
        return cls(
            cached=bool(getattr(args, "cached", False)),
            numstat=bool(getattr(args, "numstat", False)),
            paths=list(getattr(args, "paths", []) or []),
        )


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
    def parse_options(cls, args: argparse.Namespace | DiffOptions) -> DiffOptions:
        if isinstance(args, DiffOptions):
            return args
        return DiffOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | DiffOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()
        if not repo_root:
            sys.stderr.write("fatal: not a pygit repository (or any of the parent directories)\n")
            return 128

        file_diffs: Iterable[FileDiff] = []
        raw_positional = options.paths or []

        if "--" in raw_positional:
            dash_idx = raw_positional.index("--")
            rev_args = raw_positional[:dash_idx]
            pathspec_args = raw_positional[dash_idx + 1:]
            is_explicit_pathspec = True
        else:
            rev_args = raw_positional
            pathspec_args = []
            is_explicit_pathspec = False

        def _is_rev(r: str) -> bool:
            try:
                resolve_commit(repo_root, r)
                return True
            except (RefError, ObjectError):
                return False

        def _path_exists_in_repo(p: str) -> bool:
            clean = p.strip().rstrip("/")
            if not clean:
                return True
            if (repo_root / clean).exists() or (repo_root / clean).is_symlink():
                return True
            try:
                idx = Index.read_from(repo_root)
                if any(k == clean or k.startswith(clean + "/") for k in idx.all_paths()):
                    return True
            except Exception:
                pass
            try:
                _, head_sha = get_head(repo_root)
                if head_sha:
                    _, payload = read_object(repo_root, head_sha)
                    commit = parse_commit(payload)
                    tf = flatten_tree(repo_root, commit.tree_sha)
                    if any(k == clean or k.startswith(clean + "/") for k in tf):
                        return True
            except Exception:
                pass
            return False

        if is_explicit_pathspec:
            pathspecs = pathspec_args if pathspec_args else None
            if len(rev_args) == 0:
                if args.cached:
                    file_diffs = diff_staged(repo_root, pathspecs=pathspecs)
                else:
                    file_diffs = diff_unstaged(repo_root, pathspecs=pathspecs)
            elif len(rev_args) == 1:
                if not _is_rev(rev_args[0]):
                    sys.stderr.write(
                        f"fatal: ambiguous argument '{rev_args[0]}': unknown revision or path not in the working tree.\n"
                    )
                    return 128
                if options.cached:
                    file_diffs = diff_staged(repo_root, rev=rev_args[0], pathspecs=pathspecs)
                else:
                    file_diffs = diff_commit_worktree(repo_root, rev_args[0], pathspecs=pathspecs)
            elif len(rev_args) == 2:
                if not _is_rev(rev_args[0]):
                    sys.stderr.write(
                        f"fatal: ambiguous argument '{rev_args[0]}': unknown revision or path not in the working tree.\n"
                    )
                    return 128
                if not _is_rev(rev_args[1]):
                    sys.stderr.write(
                        f"fatal: ambiguous argument '{rev_args[1]}': unknown revision or path not in the working tree.\n"
                    )
                    return 128
                file_diffs = diff_commits(repo_root, rev_args[0], rev_args[1], pathspecs=pathspecs)
            else:
                sys.stderr.write(f"fatal: more than two revisions specified: {rev_args}\n")
                return 128
        else:
            if len(rev_args) == 0:
                if options.cached:
                    file_diffs = diff_staged(repo_root)
                else:
                    file_diffs = diff_unstaged(repo_root)
            elif len(rev_args) >= 2 and _is_rev(rev_args[0]) and _is_rev(rev_args[1]):
                pathspecs = rev_args[2:] if len(rev_args) > 2 else None
                file_diffs = diff_commits(repo_root, rev_args[0], rev_args[1], pathspecs=pathspecs)
            elif len(rev_args) >= 1 and _is_rev(rev_args[0]):
                pathspecs = rev_args[1:] if len(rev_args) > 1 else None
                if options.cached:
                    file_diffs = diff_staged(repo_root, rev=rev_args[0], pathspecs=pathspecs)
                else:
                    file_diffs = diff_commit_worktree(repo_root, rev_args[0], pathspecs=pathspecs)
            else:
                if any(_is_rev(r) for r in rev_args[1:]):
                    sys.stderr.write(
                        f"fatal: ambiguous argument '{rev_args[0]}': unknown revision or path not in the working tree.\n"
                        f"Use '--' to separate paths from revisions, like this:\n"
                        f"'git <command> [<revision>...] -- [<file>...]'\n"
                    )
                    return 128

                for p in rev_args:
                    if not _path_exists_in_repo(p):
                        sys.stderr.write(
                            f"fatal: ambiguous argument '{p}': unknown revision or path not in the working tree.\n"
                            f"Use '--' to separate paths from revisions, like this:\n"
                            f"'git <command> [<revision>...] -- [<file>...]'\n"
                        )
                        return 128

                pathspecs = rev_args
                if options.cached:
                    file_diffs = diff_staged(repo_root, pathspecs=pathspecs)
                else:
                    file_diffs = diff_unstaged(repo_root, pathspecs=pathspecs)

        # Patches are written one file at a time, as git does: those before a file that
        # cannot be read stay printed. numstat is computed in full before printing.
        try:
            if options.numstat:
                _write("".join(format_file_diff(fd, numstat=True) for fd in file_diffs))
            else:
                for fd in file_diffs:
                    _write(format_file_diff(fd))
        except CannotHashError as e:
            sys.stderr.write(f'error: open("{e.path}"): {e.reason}\nfatal: {e}\n')
            return 128
        except (DiffError, ObjectError) as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 128
        except RefError as e:  # its messages carry git's "fatal: " already
            sys.stderr.write(f"{e}\n")
            return 128
        return 0


def _write(text: str) -> None:
    raw = text.encode("utf-8", errors="surrogateescape")
    try:
        sys.stdout.buffer.write(raw)
    except AttributeError:
        sys.stdout.write(text)
