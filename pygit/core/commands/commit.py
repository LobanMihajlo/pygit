import argparse
from dataclasses import dataclass
import sys
from typing import Optional

from pygit.core.commands.base import BaseCommand
from pygit.core.commit import Commit, parse_commit, serialize_commit
from pygit.core.index import Index
from pygit.core.refs import (
    IdentityError,
    RefError,
    get_head,
    resolve_identity,
    resolve_timestamp,
    update_head,
)
from pygit.core.tree import build_tree_from_index
from pygit.core.worktree import WorktreeError, find_repo_root
from pygit.storage.lockfile import LockError
from pygit.storage.objects import read_object, write_object


@dataclass(frozen=True)
class CommitOptions:
    """Typed options for 'pygit commit' execution."""
    message: str = ""
    author: Optional[str] = None
    date: Optional[str] = None

    @classmethod
    def from_namespace(cls, args: argparse.Namespace) -> "CommitOptions":
        return cls(
            message=getattr(args, "message", "") or "",
            author=getattr(args, "author", None),
            date=getattr(args, "date", None),
        )


class CommitCommand(BaseCommand):
    name = "commit"
    help = "Record changes to the repository"
    description = "Create a new commit object pointing to a tree built from the staging area."

    @classmethod
    def register_arguments(cls, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "-m", "--message",
            required=True,
            help="Commit log message",
        )
        parser.add_argument(
            "--author",
            default=None,
            help="Override author in 'Name <email>' format",
        )
        parser.add_argument(
            "--date",
            default=None,
            help="Override author and committer date in '<epoch> <tz_offset>' or '<epoch>' format",
        )

    @classmethod
    def parse_options(cls, args: argparse.Namespace | CommitOptions) -> CommitOptions:
        if isinstance(args, CommitOptions):
            return args
        return CommitOptions.from_namespace(args)

    @classmethod
    def run(cls, args: argparse.Namespace | CommitOptions) -> int:
        options = cls.parse_options(args)
        try:
            repo_root = find_repo_root()
        except WorktreeError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        # 1. Read index and HEAD
        index = Index.read_from(repo_root)
        try:
            branch_name, parent_sha = get_head(repo_root)
        except RefError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        # 2. Build root tree from index
        root_tree_sha = build_tree_from_index(repo_root, index)

        # 3. Check 'nothing to commit'
        branch_display = branch_name or "HEAD (detached)"
        if parent_sha is None:
            # Initial commit on unborn branch
            if len(index.entries) == 0:
                sys.stdout.write(
                    f"On branch {branch_display}\n\n"
                    "Initial commit\n\n"
                    "nothing to commit (create/copy files and use 'pygit add' to track)\n"
                )
                return 1
        else:
            # Child commit: compare root tree with parent commit's tree
            _, parent_payload = read_object(repo_root, parent_sha)
            parent_commit = parse_commit(parent_payload)
            if root_tree_sha == parent_commit.tree_sha:
                sys.stdout.write(
                    f"On branch {branch_display}\n"
                    "nothing to commit, working tree clean\n"
                )
                return 1

        # 4. Resolve identity and timestamp
        try:
            author_name, author_email = resolve_identity(repo_root, options.author)
        except IdentityError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        try:
            epoch, tz = resolve_timestamp(options.date)
        except ValueError as e:
            sys.stderr.write(f"fatal: {e}\n")
            return 1

        # 5. Create commit object
        parents = [parent_sha] if parent_sha else []
        commit = Commit(
            tree_sha=root_tree_sha,
            author_name=author_name,
            author_email=author_email,
            author_time=epoch,
            author_tz=tz,
            committer_name=author_name,
            committer_email=author_email,
            committer_time=epoch,
            committer_tz=tz,
            message=options.message,
            parent_shas=parents,
        )

        payload = serialize_commit(commit)
        commit_sha = write_object(repo_root, "commit", payload)

        # 6. Single point of commit: update ref atomically (DD Section 2.4 step 4)
        try:
            update_head(repo_root, commit_sha, expected_old_sha=parent_sha)
        except (RefError, LockError) as e:
            sys.stderr.write(f"fatal: Failed to update ref: {e}\n")
            return 1

        # 7. Print summary
        first_line = args.message.strip().split("\n")[0]
        short_sha = commit_sha[:7]
        if parent_sha is None:
            sys.stdout.write(f"[{branch_display} (root-commit) {short_sha}] {first_line}\n")
        else:
            sys.stdout.write(f"[{branch_display} {short_sha}] {first_line}\n")

        return 0
