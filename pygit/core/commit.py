"""
Commit object model, canonical Git serialization, and parsing (DD Section 3.1 & 3.4).
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import List, Optional

from pygit.core.identity import TZ_OFFSET, resolve_committer, resolve_identity, resolve_timestamp
from pygit.core.index import Index, index_file
from pygit.core.refs import HeadLock, clear_merge_state
from pygit.core.tree import build_tree_from_index
from pygit import names
from pygit.errors import PygitError
from pygit.storage.lockfile import LockFile
from pygit.storage.objects import ObjectError, read_object, write_object


class CommitCorruptError(PygitError):
    """Raised when a commit object payload cannot be parsed or is malformed."""
    pass


class UnmergedConflictsError(PygitError):
    """Raised when committing is blocked by unresolved index conflict stages."""
    def __init__(self, unmerged_files: List[str]):
        super().__init__(f"Committing is not possible because you have unmerged files: {', '.join(unmerged_files)}")
        self.unmerged_files = unmerged_files


class NothingToCommitError(PygitError):
    """Raised when the working tree and index are clean and there is nothing to commit."""
    exit_code = 1
    def __init__(self, branch_display: str, is_unborn: bool):
        super().__init__(f"nothing to commit on {branch_display}")
        self.branch_display = branch_display
        self.is_unborn = is_unborn


class CorruptMergeHeadError(PygitError):
    """MERGE_HEAD does not name a commit, so the merge cannot be recorded (git's wording)."""

    def __init__(self, content: str):
        super().__init__(f"Corrupt MERGE_HEAD file ({content})")


class EmptyCommitMessageError(PygitError):
    """Raised when no commit message was specified and no merge message exists."""
    exit_code = 1


class HeadMovedError(PygitError):
    """
    A clean merge's commit found HEAD no longer where the merge was made: another
    command ran between the merge writing the index and recording the commit. Nothing
    is committed; the merged index stays as it is.
    """

    def __init__(self, expected: str, found: str):
        super().__init__(f"HEAD moved during the merge (merged into {expected}, now {found}): nothing committed")


@dataclass(frozen=True)
class MergeParent:
    """
    What a clean merge has decided, handed to commit() (DD Section 4.4): the commit
    merged in, which becomes the second parent, and the HEAD it was merged into
    (branch, or None when detached, and commit). commit() records the merge only if
    HEAD is still there, and never reads MERGE_HEAD for it.
    """
    sha: str
    into_branch: Optional[str]
    into_sha: str


@dataclass(frozen=True)
class CommitResult:
    """Result of a domain commit operation."""
    commit_sha: str
    branch_display: str
    is_root_commit: bool
    is_merge: bool
    message: str


_AUTHOR_LINE_REGEX = re.compile(
    rf"^(author|committer)\s+(.+?)\s+<([^>]+)>\s+(-?[0-9]+)\s+({TZ_OFFSET})$"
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
    # The 'encoding' header: git writes it for a message that is not UTF-8. None without.
    encoding: Optional[str] = None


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
    if commit.encoding is not None:
        lines.append(f"encoding {commit.encoding}")

    header_block = "\n".join(lines)
    msg = commit.message
    if not msg.endswith("\n"):
        msg += "\n"

    payload_str = f"{header_block}\n\n{msg}"
    return names.to_bytes(payload_str)


def parse_commit(payload: bytes) -> Commit:
    """
    Parse a decompressed commit object payload into a Commit dataclass.
    Raises CommitCorruptError if mandatory headers (tree, author, committer) are missing.
    """
    delimiter = b"\n\n"
    if delimiter not in payload:
        raise CommitCorruptError("Malformed commit object: missing header-message delimiter")

    header_bytes, msg_bytes = payload.split(delimiter, 1)

    # Bytes, not text (DD 3.4): a name or a message that is not UTF-8 is read without
    # loss, so a commit pygit writes back (or a merge message naming a branch) keeps them.
    header_text = names.from_bytes(header_bytes)
    message = names.from_bytes(msg_bytes)

    tree_sha = None
    parent_shas: List[str] = []
    author_info = None
    committer_info = None
    encoding = None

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
        elif line.startswith("encoding "):
            encoding = line[9:]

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
        encoding=encoding,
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
    committer_name, committer_email = resolve_committer(repo_path, (author_name, author_email))
    epoch, tz = resolve_timestamp(date)  # --date sets both times: one flag gives a fixed commit id

    commit = Commit(
        tree_sha=tree_sha,
        author_name=author_name,
        author_email=author_email,
        author_time=epoch,
        author_tz=tz,
        committer_name=committer_name,
        committer_email=committer_email,
        committer_time=epoch,
        committer_tz=tz,
        message=message,  # serialize_commit adds the final newline
        parent_shas=list(parent_shas),
    )
    payload = utf8_like_git(serialize_commit(commit))
    return write_object(repo_path, "commit", payload)


def _is_noncharacter(cp: int) -> bool:
    """The code points Unicode reserves as noncharacters: the last two of each plane
    and the 32 of U+FDD0..U+FDEF."""
    return cp & 0xFFFE == 0xFFFE or 0xFDD0 <= cp <= 0xFDEF


def utf8_like_git(payload: bytes) -> bytes:
    """
    A new commit is stored as UTF-8, as git stores it (its verify_utf8, applied to
    the whole commit): each byte that does not start valid UTF-8 is read as Latin-1
    and written as the two UTF-8 bytes of that letter (0xff becomes 'ÿ', c3 bf), and
    the scan goes on after it. A message or a name given in another encoding (a
    branch name that is not UTF-8 in "Merge branch '...'") then gives the commit git
    would write, with the same SHA. Valid UTF-8 is left as it is, except the
    noncharacters, which git treats as invalid too: U+xxFFFE and U+xxFFFF of every
    plane and U+FDD0..U+FDEF. (git's check where it cuts text is looser, see
    names.utf8_prefix_length.)
    """
    out = bytearray()
    pos = 0
    while True:
        chunk = payload[pos:]
        try:
            text, bad = chunk.decode("utf-8"), None
        except UnicodeDecodeError as e:
            text, bad = chunk[:e.start].decode("utf-8"), e.start
        nonchar = next((i for i, ch in enumerate(text) if _is_noncharacter(ord(ch))), None)
        if nonchar is not None:
            bad = len(text[:nonchar].encode("utf-8"))
        if bad is None:
            out += chunk
            return bytes(out)
        out += chunk[:bad]
        c = chunk[bad]
        out += bytes([0xC0 | (c >> 6), 0x80 | (c & 0x3F)])
        pos += bad + 1


_SHA = re.compile(r"[0-9a-f]{40}")


def _describe_head(branch: Optional[str], sha: Optional[str]) -> str:
    """'main at 1a2b3c4', 'detached HEAD at 1a2b3c4', 'main (no commits)'."""
    where = branch if branch is not None else "detached HEAD"
    return f"{where} at {sha[:7]}" if sha is not None else f"{where} (no commits)"


def _read_merge_head(repo_path: Path) -> Optional[str]:
    """
    The commit MERGE_HEAD names, or None when no merge is in progress. Anything else
    (empty, not a SHA, a missing object, a blob) is refused, as git does: it would
    become a parent that does not exist, or no second parent at all.
    """
    path = repo_path / ".pygit" / "MERGE_HEAD"
    if not path.is_file():
        return None
    content = path.read_bytes().decode("utf-8", errors="replace").strip()
    if not _SHA.fullmatch(content):
        raise CorruptMergeHeadError(content)
    try:
        obj_type, _ = read_object(repo_path, content)
    except ObjectError as e:
        raise CorruptMergeHeadError(content) from e
    if obj_type != "commit":
        raise CorruptMergeHeadError(content)
    return content


def commit(
    repo_root: Path | str,
    message: Optional[str] = None,
    author: Optional[str] = None,
    date: Optional[str] = None,
    merge: Optional[MergeParent] = None,
) -> CommitResult:
    """
    Execute commit domain orchestration (DD Section 2.4 & 7 M2, M5).
    1. Validates that no unmerged conflict stages remain in the index.
    2. Takes the second parent: from `merge` when a clean merge records its commit,
       else from .pygit/MERGE_HEAD (`pygit commit` after a conflict).
    3. Takes the message: -m, else MERGE_MSG in a merge.
    4. Builds root tree from index.
    5. Validates changes against parent tree (bypassed if merge), then the message:
       given and not empty once cleaned up (cleanup_message).
    6. Assembles parent list (single or 2-parent merge).
    7. Creates, serializes, and writes Commit object.
    8. Atomically updates HEAD reference.
    9. Cleans up MERGE_HEAD and MERGE_MSG upon successful ref update.
    Returns CommitResult.

    All of it runs under HEAD.lock and index.lock (DD Section 4.2), from reading HEAD,
    the index and MERGE_HEAD until HEAD has moved and the merge state is gone. checkout,
    merge and merge --abort hold HEAD.lock for their whole run, so a commit never mixes
    their old and new state: e.g. a checkout's new index with the old HEAD (the
    target's tree committed onto the old branch), or the old index with the MERGE_HEAD
    a running merge has just written (a "merge" commit without the other side's
    changes). A commit that finds a lock taken fails instead (LockExistsError).

    commit does not change the index, so index.lock is never committed: leaving the
    `with` removes it. Moving HEAD stays the single commit point (DD Section 2.4).
    """
    with HeadLock(Path(repo_root)) as head:
        return commit_holding_head(head, message, author, date, merge)


def commit_holding_head(
    head: HeadLock,
    message: Optional[str] = None,
    author: Optional[str] = None,
    date: Optional[str] = None,
    merge: Optional[MergeParent] = None,
) -> CommitResult:
    """commit() for a command that already holds HEAD.lock (merge records its commit so)."""
    repo_path = head.repo_root
    # Like git, a malformed --date or --author is refused first, as a bad option: before
    # the index is read, so "nothing to commit" never hides it; with --author, so is a
    # committer identity that cannot be read from the config files.
    if date is not None:
        resolve_timestamp(date)
    if author is not None:
        resolve_committer(repo_path, resolve_identity(repo_path, author))
    with LockFile(index_file(repo_path)) as lock:
        raw = lock.read_existing()
        index = Index() if raw is None else Index.from_file_bytes(raw, index_file(repo_path))
        return _commit_under_index_lock(repo_path, head, index, message, author, date, merge)


# The whitespace git's message cleanup removes: its own isspace, without '\v' and '\f'.
_MESSAGE_SPACE = " \t\n\r"


def cleanup_message(text: str) -> str:
    """
    The message as git stores it from -m or, without an editor, from MERGE_MSG (git's
    whitespace cleanup, DD Section 3.4): trailing whitespace removed from every line,
    blank lines at the start and the end dropped, several blank lines in a row made
    one; every line ends with a newline. Lines starting with '#' are kept: only an
    editor's cleanup removes them. '' if nothing is left.
    """
    lines: List[str] = []
    blank_before = False
    for line in text.split("\n"):
        line = line.rstrip(_MESSAGE_SPACE)
        if not line:
            blank_before = True
            continue
        if blank_before and lines:
            lines.append("")
        lines.append(line)
        blank_before = False
    return "".join(line + "\n" for line in lines)


def _commit_under_index_lock(
    repo_path: Path,
    head: HeadLock,
    index: Index,
    message: Optional[str],
    author: Optional[str],
    date: Optional[str],
    merge: Optional[MergeParent],
) -> CommitResult:
    # 1. Check the index for unresolved conflicts
    if index.has_conflicts():
        raise UnmergedConflictsError(index.unmerged_paths())

    # 2. The second parent. A clean merge passes what it decided: reading MERGE_HEAD
    # again would take whatever a command run since then left there (or nothing).
    merge_msg_file = repo_path / ".pygit" / "MERGE_MSG"
    merge_head_sha = merge.sha if merge is not None else _read_merge_head(repo_path)
    is_merge = merge_head_sha is not None

    # 3. The message: -m if given (an empty one too, as in git), else MERGE_MSG in a merge.
    # It is checked after 'nothing to commit' (step 5), the order git checks them in.
    source_msg = message
    if source_msg is None and is_merge and merge_msg_file.is_file():
        source_msg = names.from_bytes(merge_msg_file.read_bytes())

    current = head.read()
    branch_name, parent_sha = current.branch, current.commit
    branch_display = branch_name or "HEAD (detached)"
    if merge is not None and (branch_name, parent_sha) != (merge.into_branch, merge.into_sha):
        # e.g. a checkout moved HEAD to another branch, or a commit already recorded
        # the merge: committing now would put the merge where it was not made
        raise HeadMovedError(_describe_head(merge.into_branch, merge.into_sha),
                             _describe_head(branch_name, parent_sha))

    # 4. Build root tree from index
    root_tree_sha = build_tree_from_index(repo_path, index)

    # 5. Check 'nothing to commit'. A parent whose commit or root tree cannot be read is
    # a damaged history, not one to build on (git: "could not parse HEAD", "bad tree
    # object HEAD"; fatal): its ObjectError propagates.
    if parent_sha is None:
        if len(index.entries) == 0:
            raise NothingToCommitError(branch_display=branch_display, is_unborn=True)
    else:
        _, parent_payload = read_object(repo_path, parent_sha)
        parent_commit = parse_commit(parent_payload)
        read_object(repo_path, parent_commit.tree_sha)
        if not is_merge and root_tree_sha == parent_commit.tree_sha:
            raise NothingToCommitError(branch_display=branch_display, is_unborn=False)

    if source_msg is None:
        raise EmptyCommitMessageError("no commit message specified (use -m or fix conflicts from merge)")
    commit_msg = cleanup_message(source_msg)
    if not commit_msg:
        raise EmptyCommitMessageError("Aborting commit due to empty commit message.")

    # 6. Assemble parent list (2 parents if merge)
    parents = [parent_sha] if parent_sha else []
    if merge_head_sha is not None and merge_head_sha not in parents:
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
    head.move(commit_sha, expected_old_sha=parent_sha)

    # 9. The merge (if any) is now recorded in the commit: forget the merge state
    clear_merge_state(repo_path)

    return CommitResult(
        commit_sha=commit_sha,
        branch_display=branch_display,
        is_root_commit=(parent_sha is None),
        is_merge=is_merge,
        message=commit_msg,
    )
