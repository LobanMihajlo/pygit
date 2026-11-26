import argparse
from dataclasses import dataclass
import datetime
import sys
from typing import List, Optional

from pygit.core.commands.base import BaseCommand
from pygit.core.commit import Commit
from pygit.core.log import HistoryError, UnreadableParentError, traverse_commits
from pygit.core.refs import BrokenRefError, RefError, get_head, resolve_ref
from pygit.core.worktree import WorktreeError, find_repo_root
from pygit.storage.objects import ObjectError


@dataclass(frozen=True)
class LogOptions:
    """Typed options for 'pygit log' execution."""
    revision: str = "HEAD"
    oneline: bool = False
    max_count: Optional[int] = None
    first_parent: bool = False

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "LogOptions":
        return cls(
            revision=getattr(args, "revision", "HEAD") or "HEAD",
            oneline=bool(getattr(args, "oneline", False)),
            max_count=getattr(args, "max_count", None),
            first_parent=bool(getattr(args, "first_parent", False)),
        )


def format_git_date(epoch: int, tz_str: str) -> str:
    """
    Format epoch timestamp and timezone offset into canonical Git date format:
    e.g. 'Wed Nov 15 00:13:20 2023 +0200' or 'Sun Nov 5 00:00:00 2023 +0000'.
    """
    sign = 1 if tz_str.startswith("+") else -1
    try:
        hours = int(tz_str[1:3])
        minutes = int(tz_str[3:5])
    except (ValueError, IndexError):
        hours, minutes = 0, 0

    offset = datetime.timedelta(hours=hours * sign, minutes=minutes * sign)
    tz = datetime.timezone(offset)
    dt = datetime.datetime.fromtimestamp(epoch, tz=tz)

    # Format: '%a %b <day_no_leading_zero> %H:%M:%S %Y <tz>'
    return f"{dt.strftime('%a %b')} {dt.day} {dt.strftime('%H:%M:%S %Y')} {tz_str}"


def format_commit_standard(sha: str, commit: Commit) -> str:
    """Format a single commit into Git's standard multi-line log entry."""
    lines: List[str] = [f"commit {sha}"]

    if len(commit.parent_shas) > 1:
        merge_parts = [p[:7] for p in commit.parent_shas]
        lines.append(f"Merge: {' '.join(merge_parts)}")

    lines.append(f"Author: {commit.author_name} <{commit.author_email}>")
    date_str = format_git_date(commit.author_time, commit.author_tz)
    lines.append(f"Date:   {date_str}")
    lines.append("")

    for line in commit.message.rstrip("\n").split("\n"):
        if line:
            lines.append(f"    {line}")
        else:
            lines.append("    ")

    return "\n".join(lines)


def format_commit_oneline(sha: str, commit: Commit) -> str:
    """Format a single commit into Git's '--oneline' format: '<short_sha> <subject>'."""
    short_sha = sha[:7]
    subject = commit.message.strip().split("\n")[0]
    return f"{short_sha} {subject}"


class LogCommand(BaseCommand):
    name = "log"
    help = "Show commit logs"
    description = "Traverse commit history DAG and print commit logs."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "revision",
            nargs="?",
            default="HEAD",
            help="Starting revision or branch (default: HEAD)",
        )
        parser.add_argument(
            "--oneline",
            action="store_true",
            help="Display each commit on a single line",
        )
        parser.add_argument(
            "-n", "--max-count",
            type=int,
            default=None,
            help="Limit number of commits to show",
        )
        parser.add_argument(
            "--first-parent",
            action="store_true",
            help="Follow only the first parent commit on merge commits",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | LogOptions) -> LogOptions:
        if isinstance(args, LogOptions):
            return args
        return LogOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | LogOptions) -> int:
        options = cls.parse_options(args)
        try:
            repo_root = find_repo_root()
        except WorktreeError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        # 1. Resolve the starting revision (git's messages; all exit 128)
        try:
            start_sha = resolve_ref(repo_root, options.revision)
        except BrokenRefError:  # HEAD's branch holds no SHA: not "no commits yet"
            sys.stderr.write("fatal: your current branch appears to be broken\n")
            return 128
        except RefError as e:
            sys.stderr.write(f"{e}\n")
            return 128
        if not start_sha:
            if options.revision == "HEAD":
                branch_name, _ = get_head(repo_root)
                sys.stderr.write(
                    f"fatal: your current branch '{branch_name}' does not have any commits yet\n"
                )
            else:
                sys.stderr.write(
                    f"fatal: ambiguous argument '{options.revision}': unknown revision or path not in the working tree.\n"
                    "Use '--' to separate paths from revisions, like this:\n"
                    "'git <command> [<revision>...] -- [<file>...]'\n"
                )
            return 128

        # 2. Print as the walk goes: a commit already shown stays on screen if a later
        # parent turns out to be unreadable, as in git.
        try:
            for i, (current_sha, commit) in enumerate(traverse_commits(
                repo_root,
                [start_sha],
                max_count=options.max_count,
                first_parent=options.first_parent,
            )):
                if options.oneline:
                    sys.stdout.write(f"{format_commit_oneline(current_sha, commit)}\n")
                else:
                    separator = "\n" if i else ""
                    sys.stdout.write(f"{separator}{format_commit_standard(current_sha, commit)}\n")
        except UnreadableParentError as e:
            sys.stderr.write(
                f"error: Could not read {e.parent}\nfatal: Failed to traverse parents of commit {e.child}\n"
            )
            return 128
        except (HistoryError, ObjectError) as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 128

        return 0
