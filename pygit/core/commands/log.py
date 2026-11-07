import argparse
import datetime
import sys
from typing import List, Optional, Set, Tuple

from pygit.core.commands.base import BaseCommand
from pygit.core.commit import Commit, parse_commit
from pygit.core.refs import RefError, get_head, resolve_ref
from pygit.core.worktree import WorktreeError, find_repo_root
from pygit.storage.objects import read_object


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
    def run(cls, args: argparse.Namespace) -> int:
        try:
            repo_root = find_repo_root()
        except WorktreeError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        # 1. Resolve starting revision
        start_sha = resolve_ref(repo_root, args.revision)
        if not start_sha:
            if args.revision == "HEAD":
                try:
                    branch_name, _ = get_head(repo_root)
                except RefError:
                    branch_name = "HEAD"
                sys.stderr.write(
                    f"fatal: your current branch '{branch_name or 'HEAD'}' does not have any commits yet\n"
                )
                return 1
            else:
                sys.stderr.write(
                    f"fatal: ambiguous argument '{args.revision}': unknown revision or path not in the working tree.\n"
                )
                return 1

        # 2. Traverse history DAG
        # Pending queue items: (committer_time, sha)
        visited: Set[str] = set()
        queue: List[str] = [start_sha]
        count = 0
        output_blocks: List[str] = []

        while queue:
            if args.max_count is not None and count >= args.max_count:
                break

            current_sha = queue.pop(0)
            if current_sha in visited:
                continue
            visited.add(current_sha)

            try:
                _, payload = read_object(repo_root, current_sha)
                commit = parse_commit(payload)
            except Exception as e:
                sys.stderr.write(f"error: Could not read commit {current_sha}: {e}\n")
                return 1

            if args.oneline:
                sys.stdout.write(f"{format_commit_oneline(current_sha, commit)}\n")
            else:
                output_blocks.append(format_commit_standard(current_sha, commit))

            count += 1

            # Determine next parents
            parents = commit.parent_shas
            if args.first_parent and parents:
                parents = [parents[0]]

            for p in parents:
                if p not in visited:
                    queue.append(p)

        # Print standard formatted output with double newlines between commits
        if not args.oneline and output_blocks:
            sys.stdout.write("\n\n".join(output_blocks) + "\n")

        return 0
