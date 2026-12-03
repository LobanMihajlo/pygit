"""
CLI merge command implementation (DD Section 2.3, 5.2, 5.3, 7 M5).
Thin CLI adapter delegating to pygit.core.merge.
"""

import argparse
from dataclasses import dataclass
import sys
from typing import Optional

from pygit.algo.graph import MultipleMergeBasesError, NoMergeBaseError
from pygit.core.commands.base import BaseCommand
from pygit.core.log import HistoryError
from pygit.core.merge import (
    AbortBlockedError,
    MergeStatus,
    NoMergeToAbortError,
    StagedChangesError,
    UnresolvedMergeError,
    WorkingTreeCollisionError,
    abort_merge,
    merge,
)
from pygit.core.identity import IdentityError
from pygit.core.refs import RefError
from pygit.core.index import IndexCorruptError
from pygit.core.worktree import BeyondSymlinkError, find_repo_root
from pygit.storage.lockfile import LockError, LockExistsError
from pygit.storage.objects import ObjectError


@dataclass(frozen=True)
class MergeOptions:
    """Typed options for 'pygit merge' execution."""
    branch: str = ""
    message: Optional[str] = None
    abort: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "MergeOptions":
        return cls(
            branch=getattr(args, "branch", "") or "",
            message=getattr(args, "message", None),
            abort=bool(getattr(args, "abort", False)),
        )


class MergeCommand(BaseCommand):
    name = "merge"
    help = "Join two or more development histories together"
    description = "Perform a 3-way merge using LCA (Lowest Common Ancestor)."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "branch",
            nargs="?",
            default="",
            help="The branch name or commit to merge into current HEAD",
        )
        parser.add_argument(
            "-m", "--message",
            default=None,
            help="Set the commit message to be used for the merge commit",
        )
        parser.add_argument(
            "--abort",
            action="store_true",
            help="Abort the current in-progress merge and restore the pre-merge state",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | MergeOptions) -> MergeOptions:
        if isinstance(args, MergeOptions):
            return args
        return MergeOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | MergeOptions) -> int:
        options = cls.parse_options(args)
        repo_root = find_repo_root()

        # 1. Handle --abort
        if options.abort:
            if options.branch:
                print("fatal: --abort expects no arguments", file=sys.stderr)
                return 129  # git: a usage error
            try:
                abort_merge(repo_root)
                return 0
            except NoMergeToAbortError as e:
                print(f"fatal: {e}", file=sys.stderr)
                return 128
            except AbortBlockedError as e:
                print(str(e), file=sys.stderr)  # git's text carries its own error:/fatal: lines
                return 128
            except (IndexCorruptError, LockExistsError) as e:
                print(f"fatal: {e}", file=sys.stderr)
                return 128
            except Exception as e:
                print(f"fatal: {e}", file=sys.stderr)
                return 1

        # 2. Validate branch argument
        if not options.branch:
            print("fatal: No commit specified to merge.", file=sys.stderr)
            return 128  # git exits 128 here too (it would look for a remote; pygit has none)

        # 3. Execute merge orchestration
        try:
            result = merge(repo_root, options.branch, message=options.message)
        except (UnresolvedMergeError, BeyondSymlinkError) as e:
            print(str(e), file=sys.stderr)
            return 128
        except (StagedChangesError, WorkingTreeCollisionError) as e:
            print(str(e), file=sys.stderr)
            return e.exit_code  # git: 2 if the merge strategy refused, 1 for a fast-forward
        except NoMergeBaseError:
            print("fatal: refusing to merge unrelated histories", file=sys.stderr)
            return 1
        except MultipleMergeBasesError:
            print("fatal: multiple merge bases found", file=sys.stderr)
            return 1
        except (HistoryError, ObjectError, IndexCorruptError) as e:  # history or index cannot be read
            print(f"fatal: {e}", file=sys.stderr)
            return 128
        except IdentityError as e:
            print(f"fatal: {e}", file=sys.stderr)
            return 128
        except RefError as e:  # also a ref moved by another process (ConcurrencyError)
            print(str(e), file=sys.stderr)
            return 1
        except LockExistsError as e:  # index.lock (or the branch's lock) is taken: fatal in git
            print(f"fatal: {e}", file=sys.stderr)
            return 128
        except LockError as e:
            print(f"fatal: {e}", file=sys.stderr)
            return 1
        except Exception as e:
            print(f"fatal: {e}", file=sys.stderr)
            return 1

        for msg in result.messages:
            print(msg)

        if result.status == MergeStatus.ALREADY_UP_TO_DATE:
            print("Already up to date.")
            return 0
        elif result.status == MergeStatus.FAST_FORWARD:
            print(f"Updating {result.old_head_sha[:7]}..{result.head_sha[:7]}")
            print("Fast-forward")
            return 0
        elif result.status == MergeStatus.CLEAN:
            print("Merge made by the '3way' strategy.")
            return 0
        elif result.status == MergeStatus.CONFLICT:
            return 1
        return 0
