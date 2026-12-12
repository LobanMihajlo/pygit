"""
Reading commit history from the object store (DD Section 5.2), and printing it.

The graph algorithms in algo/graph.py are pure functions over a commit -> parents
mapping; this module does the I/O that builds that mapping (for merge), walks history
in date order, and formats each commit as `git log` prints it (as core/diff.py formats
patches; the CLI adapters only print). An unreadable commit is always an error here:
treating it as a root would silently cut history short and could change the merge base.
"""

from collections import deque
from dataclasses import replace
import heapq
import time
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from pygit import names
from pygit.core.commit import Commit, parse_commit
from pygit.core.identity import offset_seconds
from pygit.core.refs import split_revisions_and_paths
from pygit.errors import PygitError
from pygit.storage.objects import ObjectError, read_object, short


class HistoryError(PygitError):
    """History cannot be read: a commit or a parent is missing, corrupt or not a commit."""


class NotACommitError(HistoryError):
    def __init__(self, sha: str, obj_type: str):
        super().__init__(f"object {sha} is a {obj_type}, not a commit")


class LogArgsError(PygitError):
    """A log command line pygit does not run (fatal, 128: git's log never refuses with 129)."""


def log_start(repo_root: Path, args: List[str], cwd: Path) -> Optional[str]:
    """
    The commit 'pygit log' starts from, from its revision and path words split as git
    splits them (split_revisions_and_paths); None when no revision is given (HEAD).
    pygit log shows the history of one revision and does not limit it to paths. A path
    or a second revision is refused, not ignored: showing the whole history of 'main'
    for `log main -- f.txt` would answer another question than the one asked.
    """
    revisions, paths = split_revisions_and_paths(repo_root, args, cwd)
    if paths:
        raise LogArgsError("pygit log does not limit history to paths: " + " ".join(f"'{p}'" for p in paths))
    if len(revisions) > 1:
        raise LogArgsError("pygit log takes one revision: " + " ".join(f"'{word}'" for word, _ in revisions))
    return revisions[0][1] if revisions else None


class UnreadableParentError(HistoryError):
    """A parent of `child` cannot be read (missing, corrupt or not a commit)."""

    def __init__(self, parent: str, child: str):
        super().__init__(f"cannot read {parent}, a parent of commit {child}")
        self.parent = parent
        self.child = child


def read_commit(repo_root: Path, sha: str) -> Commit:
    """Read and parse the commit `sha`; any other object type is an error."""
    obj_type, payload = read_object(repo_root, sha)
    if obj_type != "commit":
        raise NotACommitError(sha, obj_type)
    return parse_commit(payload)


def _read_parent(repo_root: Path, parent: str, child: str) -> Commit:
    try:
        return read_commit(repo_root, parent)
    except (ObjectError, NotACommitError) as e:
        raise UnreadableParentError(parent, child) from e


def load_commit_graph(repo_root: Path, start_shas: Iterable[str]) -> Dict[str, List[str]]:
    """
    Build the commit -> parents mapping of everything reachable from start_shas
    (the input of algo.graph.find_merge_base).
    """
    graph: Dict[str, List[str]] = {}
    queue: deque[Tuple[str, Optional[str]]] = deque((sha, None) for sha in start_shas if sha)
    while queue:
        sha, child = queue.popleft()
        if sha in graph:
            continue
        commit = read_commit(repo_root, sha) if child is None else _read_parent(repo_root, sha, child)
        graph[sha] = list(commit.parent_shas)
        queue.extend((parent, sha) for parent in commit.parent_shas if parent not in graph)

    return graph


def traverse_commits(
    repo_root: Path,
    start_shas: Iterable[str],
    max_count: Optional[int] = None,
    first_parent: bool = False,
) -> Iterator[Tuple[str, Commit]]:
    """
    Yield (sha, commit) newest committer date first, like git log's default order.

    A max-heap on committer time (ties: the order commits were discovered) picks the next
    commit; first_parent follows only the first parent of merge commits. As in git, a
    commit's parents are read before the commit is shown, so a missing parent stops the
    walk before its child is printed.
    """
    seen: Set[str] = set()
    heap: List[Tuple[int, int, str, Commit]] = []
    counter = 0

    def push(sha: str, commit: Commit) -> None:
        nonlocal counter
        seen.add(sha)
        heapq.heappush(heap, (-commit.committer_time, counter, sha, commit))
        counter += 1

    for sha in start_shas:
        if not sha or sha in seen:
            continue
        obj_type, payload = read_object(repo_root, sha)
        if obj_type == "commit":  # git log shows only commits: a tree or blob start shows nothing
            push(sha, parse_commit(payload))

    yielded = 0
    while heap and (max_count is None or yielded < max_count):
        _, _, sha, commit = heapq.heappop(heap)
        parents = commit.parent_shas[:1] if first_parent else commit.parent_shas
        for parent in parents:
            if parent not in seen:
                push(parent, _read_parent(repo_root, parent, sha))
        yield sha, commit
        yielded += 1


class DateBeforeEpochError(PygitError):
    """A commit whose local time (epoch + offset) is before 1970: git log stops there
    ("Timestamp before Unix epoch"), and so does pygit log. pygit never writes one."""

    def __init__(self, epoch: int, tz: str):
        super().__init__(f"Timestamp before Unix epoch: {epoch} {tz}")


_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # tm_wday 0 is Monday
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def format_git_date(epoch: int, tz_str: str) -> str:
    """
    A commit date as git log prints it: 'Wed Nov 15 00:13:20 2023 +0200'. Like git, the
    local time is the epoch plus the offset, for any '+-HHMM' (another tool can write
    +2400 or +0060), split into fields by C's gmtime. Where gmtime cannot hold the year,
    git prints the epoch with +0000 instead; it prints the year as a C int, which wraps
    in the last year gmtime holds. English names, whatever the locale, as git prints them.
    """
    local = epoch + offset_seconds(tz_str)
    if local < 0:
        raise DateBeforeEpochError(epoch, tz_str)
    try:
        tm = time.gmtime(local)
    except (OverflowError, OSError):  # beyond C's time_t, or a year beyond a C int
        tm, tz_str = time.gmtime(0), "+0000"
    year = (tm.tm_year + 2**31) % 2**32 - 2**31  # as a 32-bit C int
    # git keeps the offset as the number HHMM and prints it with %+05d, so '-0000' is
    # printed '+0000'; and for -0001 (the number -1) it prints no offset at all.
    tz_number = int(tz_str)
    zone = "" if tz_number == -1 else f" {tz_number:+05d}"
    return (f"{_WEEKDAYS[tm.tm_wday]} {_MONTHS[tm.tm_mon - 1]} {tm.tm_mday} "
            f"{tm.tm_hour:02d}:{tm.tm_min:02d}:{tm.tm_sec:02d} {year}{zone}")


# What git trims from the end of a message line: its own isspace, without '\v' and '\f'.
_LOG_SPACE = " \t\n\r"
TAB_WIDTH = 8  # git log expands tabs in the standard format to every 8th column


def reencoded(commit: Commit) -> Commit:
    """
    The commit as git log shows it (DD Section 3.4): a commit with an 'encoding' header
    (git writes one for a message that is not UTF-8) has its names and message decoded
    from that encoding and is printed as UTF-8. An encoding Python does not know, or
    bytes that are not valid in it, leave the commit as stored: git prints the bytes too.
    """
    encoding = commit.encoding
    if encoding is None:
        return commit

    def decoded(text: str) -> str:
        return names.to_bytes(text).decode(encoding)

    try:
        return replace(
            commit,
            author_name=decoded(commit.author_name),
            author_email=decoded(commit.author_email),
            committer_name=decoded(commit.committer_name),
            committer_email=decoded(commit.committer_email),
            message=decoded(commit.message),
        )
    except (LookupError, UnicodeDecodeError):  # unknown, or not a text encoding; bad bytes
        return commit


def message_lines(message: str) -> List[str]:
    """The lines of a message as git log prints them: whitespace at the end of each line
    removed, blank lines at the start and at the end dropped (those in between kept)."""
    lines = [line.rstrip(_LOG_SPACE) for line in message.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def expand_tabs(line: str) -> str:
    """
    Each tab as the spaces up to the next column that is a multiple of TAB_WIDTH, counted
    in terminal columns (names.char_width). As in git, a character it cannot measure (a
    control character, a byte that is not UTF-8) before a tab stops the expansion: the
    rest of the line, its tabs too, is printed as it is.
    """
    expanded = ""
    while "\t" in line:
        before, after = line.split("\t", 1)
        width = 0
        for c in before:
            char_width = names.char_width(c)
            if char_width is None:
                return expanded + line
            width += char_width
        expanded += before + " " * (TAB_WIDTH - width % TAB_WIDTH)
        line = after
    return expanded + line


def format_commit_standard(sha: str, commit: Commit) -> Iterator[str]:
    """
    A commit's entry in git's standard log format, in parts printed one at a time: as in
    git, the 'commit' line of a commit whose date cannot be shown (DateBeforeEpochError)
    is printed before log stops. A message with no line left (message_lines) has no
    body, not even the blank line before it.
    """
    commit = reencoded(commit)
    yield f"commit {sha}"
    if len(commit.parent_shas) > 1:
        yield f"Merge: {' '.join(short(p) for p in commit.parent_shas)}"
    # One step, as git prints them: when the date fails, neither line is printed.
    date = format_git_date(commit.author_time, commit.author_tz)
    yield f"Author: {commit.author_name} <{commit.author_email}>\nDate:   {date}"
    lines = message_lines(commit.message)
    if lines:
        yield ""
    for line in lines:
        yield f"    {expand_tabs(line)}"


def format_commit_oneline(sha: str, commit: Commit) -> str:
    """
    A commit in git's '--oneline' format: '<short_sha> <subject>'. The subject is the
    first paragraph of the message (message_lines up to the first blank one), its lines
    joined with a space, as git does; tabs are kept.
    """
    lines = message_lines(reencoded(commit).message)
    paragraph = lines[:lines.index("")] if "" in lines else lines
    return f"{short(sha)} {' '.join(paragraph)}"
