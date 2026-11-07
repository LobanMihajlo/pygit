"""
Commit object model, canonical Git serialization, and parsing (DD Section 3.1 & 3.4).
"""

from dataclasses import dataclass, field
import re
from typing import List


class CommitCorruptError(Exception):
    """Raised when a commit object payload cannot be parsed or is malformed."""
    pass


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
