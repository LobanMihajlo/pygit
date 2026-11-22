"""
Commit object model, canonical Git serialization, and parsing (DD Section 3.1 & 3.4).
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import List, Optional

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
from pygit.storage.lockfile import LockError
from pygit.storage.objects import read_object, write_object


class CommitCorruptError(Exception):
    """Raised when a commit object payload cannot be parsed or is malformed."""
    pass


class UnmergedConflictsError(Exception):
    """Raised when committing is blocked by unresolved index conflict stages."""
    def __init__(self, unmerged_files: List[str]):
        super().__init__(f"Committing is not possible because you have unmerged files: {', '.join(unmerged_files)}")
        self.unmerged_files = unmerged_files


class NothingToCommitError(Exception):
    """Raised when the working tree and index are clean and there is nothing to commit."""
    def __init__(self, branch_display: str, is_unborn: bool):
        super().__init__(f"nothing to commit on {branch_display}")
        self.branch_display = branch_display
        self.is_unborn = is_unborn


class EmptyCommitMessageError(Exception):
    """Raised when no commit message was specified and no merge message exists."""
    pass


@dataclass(frozen=True)
class CommitResult:
    """Result of a domain commit operation."""
    commit_sha: str
    branch_display: str
    is_root_commit: bool
    is_merge: bool
    message: str


_AUTHOR_LINE_REGEX = re.compile(
    r"^(author|committer)\s+(.+?)\s+<([^>]+)>\s+(-?\d+)\s+([+-]\d{4})$"
)


@dataclass
class Commit:
    """In-memory representation of a Git commit object."""
    tree_sha: str
    author_name: str
    author_email: str
    author_time: int
    author_tz: str
    committer_name: str
    committer_email: str
    committer_time: int
    committer_tz: str
    message: str
    parent_shas: List[str] = field(default_factory=list)


def serialize_commit(commit: Commit) -> bytes:
    """
    Serialize a Commit instance into Git's canonical commit object body (DD Section 3.4).

    Format:
      tree <40 hex>
      [parent <40 hex>]
      author <name> <<email>> <timestamp> <tz_offset>
      committer <name> <<email>> <timestamp> <tz_offset>

      <message>\n
    """
    lines: List[str] = [f"tree {commit.tree_sha}"]

    for parent in commit.parent_shas:
        lines.append(f"parent {parent}")

    lines.append(
        f"author {commit.author_name} <{commit.author_email}> {commit.author_time} {commit.author_tz}"
    )
    lines.append(
        f"committer {commit.committer_name} <{commit.committer_email}> {commit.committer_time} {commit.committer_tz}"
    )

    header_block = "\n".join(lines)
    msg = commit.message
    if not msg.endswith("\n"):
        msg += "\n"

    payload_str = f"{header_block}\n\n{msg}"
    return payload_str.encode("utf-8")


def parse_commit(payload: bytes) -> Commit:
    """
    Parse a decompressed commit object payload into a Commit dataclass.
    Raises CommitCorruptError if mandatory headers (tree, author, committer) are missing.
    """
    delimiter = b"\n\n"
    if delimiter not in payload:
        raise CommitCorruptError("Malformed commit object: missing header-message delimiter")

    header_bytes, msg_bytes = payload.split(delimiter, 1)

    try:
        header_text = header_bytes.decode("utf-8")
        message = msg_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CommitCorruptError(f"Commit payload is not valid UTF-8: {e}") from e

    tree_sha = None
    parent_shas: List[str] = []
    author_info = None
    committer_info = None

    for line in header_text.split("\n"):
        if not line:
            continue
        if line.startswith("tree "):
            tree_sha = line[5:].strip()
            if len(tree_sha) != 40:
                raise CommitCorruptError(f"Invalid tree SHA-1 in commit: '{tree_sha}'")
        elif line.startswith("parent "):
            parent = line[7:].strip()
            if len(parent) != 40:
                raise CommitCorruptError(f"Invalid parent SHA-1 in commit: '{parent}'")
            parent_shas.append(parent)
        elif line.startswith("author "):
            m = _AUTHOR_LINE_REGEX.match(line)
            if not m:
                raise CommitCorruptError(f"Malformed author header: '{line}'")
            author_info = (m.group(2).strip(), m.group(3).strip(), int(m.group(4)), m.group(5).strip())
        elif line.startswith("committer "):
            m = _AUTHOR_LINE_REGEX.match(line)
            if not m:
                raise CommitCorruptError(f"Malformed committer header: '{line}'")
            committer_info = (m.group(2).strip(), m.group(3).strip(), int(m.group(4)), m.group(5).strip())

    if not tree_sha:
        raise CommitCorruptError("Commit object missing mandatory 'tree' header")
    if not author_info:
        raise CommitCorruptError("Commit object missing mandatory 'author' header")
    if not committer_info:
        raise CommitCorruptError("Commit object missing mandatory 'committer' header")

    return Commit(
        tree_sha=tree_sha,
        parent_shas=parent_shas,
        author_name=author_info[0],
        author_email=author_info[1],
        author_time=author_info[2],
        author_tz=author_info[3],
        committer_name=committer_info[0],
        committer_email=committer_info[1],
        committer_time=committer_info[2],
        committer_tz=committer_info[3],
        message=message,
    )


def create_commit(
    repo_root,
    tree_sha: str,
    parent_shas: List[str],
    message: str,
    author: Optional[str] = None,
    date: Optional[str] = None,
) -> str:
    """
    Build, serialize, and write a Commit object to repository object storage.
    Resolves author and committer identities and timestamps according to Git specifications.
    Returns the 40-character commit SHA.
    """
    repo_path = Path(repo_root)
    author_name, author_email = resolve_identity(repo_path, author)
    epoch, tz = resolve_timestamp(date)

    msg = message
    if not msg.endswith("\n"):
        msg += "\n"

    commit = Commit(
        tree_sha=tree_sha,
        author_name=author_name,
        author_email=author_email,
        author_time=epoch,
        author_tz=tz,
        committer_name=author_name,
        committer_email=author_email,
        committer_time=epoch,
        committer_tz=tz,
        message=msg,
        parent_shas=list(parent_shas),
    )
    payload = serialize_commit(commit)
    return write_object(repo_path, "commit", payload)


def commit(
    repo_root: Path | str,
    message: Optional[str] = None,
    author: Optional[str] = None,
    date: Optional[str] = None,
) -> CommitResult:
    """
    Execute commit domain orchestration (DD Section 2.4 & 7 M2, M5).
    1. Validates that no unmerged conflict stages remain in the index.
    2. Inspects merge state (.pygit/MERGE_HEAD and .pygit/MERGE_MSG).
    3. Resolves commit message (options -> MERGE_MSG -> error).
    4. Builds root tree from index.
    5. Validates changes against parent tree (bypassed if merge).
    6. Assembles parent list (single or 2-parent merge).
    7. Creates, serializes, and writes Commit object.
    8. Atomically updates HEAD reference.
    9. Cleans up MERGE_HEAD and MERGE_MSG upon successful ref update.
    Returns CommitResult.
    """
    repo_path = Path(repo_root)

    # 1. Read index and check for unresolved conflicts
    index = Index.read_from(repo_path)
    if index.has_conflicts():
        unmerged_files = sorted(index.conflicts().keys())
        raise UnmergedConflictsError(unmerged_files)

    # 2. Check for merge state (MERGE_HEAD and MERGE_MSG)
    merge_head_file = repo_path / ".pygit" / "MERGE_HEAD"
    merge_msg_file = repo_path / ".pygit" / "MERGE_MSG"
    is_merge = merge_head_file.is_file()

    merge_head_sha: Optional[str] = None
    if is_merge:
        merge_head_content = merge_head_file.read_text(encoding="utf-8").strip()
        if merge_head_content:
            merge_head_sha = merge_head_content

    # 3. Resolve commit message: message -> MERGE_MSG -> error
    commit_msg = message
    if (not commit_msg or not commit_msg.strip()) and is_merge and merge_msg_file.is_file():
        commit_msg = merge_msg_file.read_text(encoding="utf-8")

    if not commit_msg or not commit_msg.strip():
        raise EmptyCommitMessageError("no commit message specified (use -m or fix conflicts from merge)")

    branch_name, parent_sha = get_head(repo_path)
    branch_display = branch_name or "HEAD (detached)"

    # 4. Build root tree from index
    root_tree_sha = build_tree_from_index(repo_path, index)

    # 5. Check 'nothing to commit'
    if parent_sha is None:
        if len(index.entries) == 0:
            raise NothingToCommitError(branch_display=branch_display, is_unborn=True)
    else:
        if not is_merge:
            _, parent_payload = read_object(repo_path, parent_sha)
            parent_commit = parse_commit(parent_payload)
            if root_tree_sha == parent_commit.tree_sha:
                raise NothingToCommitError(branch_display=branch_display, is_unborn=False)

    # 6. Assemble parent list (2 parents if merge)
    parents = [parent_sha] if parent_sha else []
    if is_merge and merge_head_sha and merge_head_sha not in parents:
        parents.append(merge_head_sha)

    # 7. Create commit object
    commit_sha = create_commit(
        repo_root=repo_path,
        tree_sha=root_tree_sha,
        parent_shas=parents,
        message=commit_msg,
        author=author,
        date=date,
    )

    # 8. Single point of commit: update ref atomically
    update_head(repo_path, commit_sha, expected_old_sha=parent_sha)

    # 9. Clean up merge state files
    if merge_head_file.is_file():
        try:
            merge_head_file.unlink()
        except OSError:
            pass
    if merge_msg_file.is_file():
        try:
            merge_msg_file.unlink()
        except OSError:
            pass

    return CommitResult(
        commit_sha=commit_sha,
        branch_display=branch_display,
        is_root_commit=(parent_sha is None),
        is_merge=is_merge,
        message=commit_msg,
    )
