"""
Worktree traversal, repository root discovery, and path normalization (DD Section 2.3).
"""

import os
from pathlib import Path
import shutil
import stat
from typing import Iterable, List, Optional, Set, Tuple

from pygit import names
from pygit.errors import PygitError
from pygit.core.index import (
    MODE_EXECUTABLE, MODE_REGULAR, MODE_SYMLINK, IndexEntry, git_mode_from_stat, is_repository_name,
)
from pygit.core.refs import RefError, read_head
from pygit.storage.fs import remove_empty_parents, write_file
from pygit.storage.objects import hash_object


class WorktreeError(PygitError):
    """Raised when repository root cannot be found or path is invalid."""
    pass


class UnsupportedRepositoryError(WorktreeError):
    """The repository holds data in a form pygit does not read (DD 3.5.3)."""


class BeyondSymlinkError(WorktreeError):
    """A command needs a path whose parent directory is a symlink on disk (see symlinked_parent)."""


class OutsideRepositoryError(WorktreeError):
    """A path given by the user is not inside the repository (git's wording)."""

    def __init__(self, user_path: str, repo_root: Path):
        super().__init__(f"{user_path}: '{user_path}' is outside repository at '{repo_root}'")


class InvalidPathError(WorktreeError):
    """A path with a repository name ('.git' or '.pygit', any case) below the root or in
    another case: it never enters the index (DD 3.4). git refuses '.GIT/x' and 'd/.git'
    the same way (128), and pygit refuses '.pygit' like '.git'."""

    def __init__(self, path: str):
        super().__init__(f"invalid path '{path}'")


class NestedRepositoryError(WorktreeError):
    """A directory with a '.git' or '.pygit' of its own: another repository (a submodule
    in git, out of scope, DD 1.1). git records its commit as a gitlink, or refuses (128)
    if it has none; pygit always refuses rather than add its files to this repository."""

    def __init__(self, path: str):
        super().__init__(f"'{path}' is a repository of its own: pygit does not add nested repositories")


class PathspecPatternError(WorktreeError):
    """A path git reads as a pattern (names.is_pathspec_pattern): a wildcard, an escape
    or a leading ':' (magic). pygit reads no patterns (DD 3.5.4); it refuses the path
    instead of answering for the one file of that name, or for none, without a word."""

    def __init__(self, path: str):
        super().__init__(f"pygit does not read pathspec patterns: '{path}' "
                         "('*', '?', '[', '\\' and a leading ':' make one)")


def refuse_pathspec_patterns(paths: Iterable[str]) -> None:
    """Raise PathspecPatternError for the first path git would read as a pattern."""
    for path in paths:
        if names.is_pathspec_pattern(path):
            raise PathspecPatternError(path)


class EmptyPathspecError(WorktreeError):
    """An empty string given as a path (git's wording). It names no file: read as the
    current directory, `pygit add "$FILES"` with FILES empty would stage everything."""

    def __init__(self) -> None:
        super().__init__(
            "empty string is not a valid pathspec. please use . instead if you meant to match all paths"
        )


def to_repo_path(repo_root: Path, user_path: str, cwd: Optional[Path] = None) -> str:
    """
    The repository-relative POSIX path ('' for the root itself) that a path given by
    the user names. A relative path is taken from the current directory, as git does.
    Lexical (os.path.normpath): '..' is resolved and symlinks are not followed, so a
    symlink inside the repository is a path inside it. An empty user_path is refused
    (EmptyPathspecError): the root is named '.', never ''.
    """
    if user_path == "":
        raise EmptyPathspecError()
    base = Path(os.path.abspath(cwd or Path.cwd()))
    abs_path = Path(os.path.normpath(base / user_path))  # an absolute user_path replaces base
    try:
        rel = abs_path.relative_to(os.path.abspath(repo_root))
    except ValueError:
        raise OutsideRepositoryError(user_path, repo_root) from None
    return "" if rel == Path(".") else rel.as_posix()


def find_repo_root(start_dir: Optional[Path] = None) -> Path:
    """
    Locate the root directory containing '.pygit' by searching upwards
    from start_dir (defaults to current working directory).

    As in git, a .pygit whose HEAD is missing or names neither a branch nor a commit is
    not a repository (exit 128): every command refuses it the same way, before reading
    anything else. A HEAD naming a branch whose ref is broken is still a repository.

    A repository with packed refs or packfiles is refused too (DD 3.5.3), so that no
    command reads only the loose part of it.
    """
    current = Path(os.path.abspath(start_dir or Path.cwd()))

    while True:
        if (current / ".pygit").is_dir():
            try:
                read_head(current)
            except RefError as e:
                raise WorktreeError(f"not a pygit repository: '{current / '.pygit'}' ({e})") from None
            check_supported(current)
            return current
        parent = current.parent
        if parent == current:
            # Reached filesystem root without finding .pygit
            raise WorktreeError("not a pygit repository (or any of the parent directories): .pygit")
        current = parent


def _lists_a_ref(packed_refs: bytes) -> bool:
    """True if packed-refs holds a line other than a '#' header: a ref, or a '^' line
    that peels one (any such line means refs live in the file)."""
    return any(line.strip() and not line.startswith(b"#") for line in packed_refs.splitlines())


def check_supported(repo_root: Path) -> None:
    """
    Refuse a repository that keeps refs in packed-refs or objects in packfiles (DD 3.5.3;
    git gc and git pack-refs create them). pygit reads only loose refs and objects, so
    such a repository would look like another one: a branch whose ref is packed looks
    unborn, and commit would start a new root commit on it; a packed object looks
    missing, and gc would decide what is garbage without it. One check here, before
    any command reads or writes, covers every command.

    A packed-refs file that lists no ref is accepted: it hides nothing, and git leaves
    one with only its header line after deleting a branch (git branch -D).
    """
    git_dir = repo_root / ".pygit"
    packed_refs = git_dir / "packed-refs"
    if packed_refs.exists() and _lists_a_ref(packed_refs.read_bytes()):
        raise UnsupportedRepositoryError(
            f"pygit does not read packed refs: '{packed_refs}' lists refs (created by git gc or git pack-refs)")
    pack = next((git_dir / "objects" / "pack").glob("*.pack"), None)
    if pack is not None:
        raise UnsupportedRepositoryError(
            f"pygit does not read packfiles: '{pack}' exists (created by git gc or git repack)")


def symlinked_parent(repo_root: Path, rel_path: str) -> Optional[str]:
    """
    The first parent directory of rel_path that is a symlink on disk, if any: rel_path
    is then "beyond a symbolic link". In git a symlink is itself a tracked file (its
    target is the blob), so git never follows one to reach another tracked path: such
    a path is absent from the worktree, and reading or writing it through the link
    could touch files outside the repository. Each parent is lstat'ed, never followed.
    """
    parts = rel_path.split("/")
    for i in range(1, len(parts)):
        parent = "/".join(parts[:i])
        try:
            mode = os.lstat(Path(repo_root) / parent).st_mode
        except (FileNotFoundError, NotADirectoryError):
            return None  # the path does not exist on disk at all
        if stat.S_ISLNK(mode):
            return parent
        if not stat.S_ISDIR(mode):
            return None  # a file where a directory should be: nothing beyond it
    return None


# The repository's own directory at the root: never staged, and skipped without an error
# (git skips its .git the same way). .git too, for a .pygit used next to a git repository.
OWN_REPOSITORY_DIRS = (".pygit", ".git")


def _holds_a_repository(directory: Path) -> bool:
    return any(os.path.lexists(directory / name) for name in OWN_REPOSITORY_DIRS)


def _check_stageable(repo_root: Path, rel_posix: str) -> None:
    """
    Refuse a path given to add that must never enter the index: one with a repository
    name in it (InvalidPathError), or one in or at a nested repository, a directory
    below the root that holds a .git or .pygit (NestedRepositoryError).
    """
    parts = rel_posix.split("/") if rel_posix else []
    if any(is_repository_name(part) for part in parts):
        raise InvalidPathError(rel_posix)
    for i in range(1, len(parts) + 1):  # each directory from the top, the path itself last
        directory = repo_root / "/".join(parts[:i])
        if directory.is_symlink() or not directory.is_dir():
            break  # a symlink or a file is staged as it is; nothing below it is read
        if _holds_a_repository(directory):
            raise NestedRepositoryError("/".join(parts[:i]))


def scan_worktree_paths(
    repo_root: Path,
    target_paths: List[str],
    tracked_paths: Optional[Set[str]] = None,
) -> Tuple[List[Path], List[str]]:
    """
    Resolve and scan user-specified target paths relative to repo_root.
    Preserves symlinks (does not follow symlinks via .resolve()).

    Returns:
        tuple[list[Path], list[str]]:
            - files_to_stage: list of absolute Paths that exist on disk.
            - paths_to_remove: list of relative POSIX path strings of deleted tracked files.
    """
    repo_root = Path(os.path.abspath(repo_root))
    tracked = tracked_paths or set()
    files_to_stage: List[Path] = []
    paths_to_remove: List[str] = []

    for target_str in target_paths:
        rel_posix = to_repo_path(repo_root, target_str)
        abs_target = repo_root / rel_posix
        prefix = rel_posix + "/" if rel_posix else ""

        if rel_posix.split("/")[0] in OWN_REPOSITORY_DIRS:
            if not os.path.lexists(abs_target):  # as for any path, one that matches nothing
                raise WorktreeError(f"pathspec '{target_str}' did not match any files")
            continue
        _check_stageable(repo_root, rel_posix)
        if symlinked_parent(repo_root, rel_posix) is not None:
            raise BeyondSymlinkError(f"pathspec '{target_str}' is beyond a symbolic link")

        if abs_target.is_symlink() or abs_target.is_file():
            files_to_stage.append(abs_target)
        elif abs_target.is_dir():
            # If a tracked file was replaced by a directory with the same name,
            # stage the deletion of that tracked file
            if rel_posix in tracked:
                paths_to_remove.append(rel_posix)

            for root, dirs, files in os.walk(abs_target):
                root_path = Path(root)
                if root_path == repo_root:
                    dirs[:] = [d for d in dirs if d not in OWN_REPOSITORY_DIRS]
                    files = [f for f in files if f not in OWN_REPOSITORY_DIRS]
                for name in dirs + files:
                    if is_repository_name(name):
                        raise InvalidPathError((root_path / name).relative_to(repo_root).as_posix())

                remaining_dirs = []
                for d in dirs:
                    d_path = root_path / d
                    if d_path.is_symlink():  # os.walk lists a symlink to a directory under dirs
                        files_to_stage.append(d_path)
                    elif _holds_a_repository(d_path):
                        raise NestedRepositoryError(d_path.relative_to(repo_root).as_posix())
                    else:
                        remaining_dirs.append(d)
                dirs[:] = remaining_dirs  # in place: os.walk enters only these

                for f in files:
                    file_path = root_path / f
                    if file_path.is_symlink() or file_path.is_file():
                        files_to_stage.append(file_path)

            # Check for deleted tracked files under this directory; a file beyond a
            # symlink is not in the worktree either (git stages the link and the deletion)
            for tracked_path in tracked:
                if tracked_path.startswith(prefix):
                    target_file = repo_root / tracked_path
                    if symlinked_parent(repo_root, tracked_path) is not None or not (
                        target_file.is_file() or target_file.is_symlink()
                    ):
                        paths_to_remove.append(tracked_path)
        else:
            # Target does not exist on disk
            matched = False
            if rel_posix in tracked:
                paths_to_remove.append(rel_posix)
                matched = True
            for tracked_path in tracked:
                if tracked_path.startswith(prefix):
                    paths_to_remove.append(tracked_path)
                    matched = True
            if not matched:
                raise WorktreeError(f"pathspec '{target_str}' did not match any files")

    # Remove duplicates while preserving order
    unique_files: List[Path] = []
    seen: Set[Path] = set()
    for file_path in files_to_stage:
        if file_path not in seen:
            seen.add(file_path)
            unique_files.append(file_path)

    unique_removals: List[str] = []
    seen_removals: Set[str] = set()
    for p in paths_to_remove:
        if p not in seen_removals:
            seen_removals.add(p)
            unique_removals.append(p)

    return unique_files, unique_removals


def read_worktree_blob(path: Path) -> Tuple[int, bytes]:
    """
    Read a worktree path the way git stores it: (git mode, blob content).

    For a symlink the blob is the link *target* as raw bytes (the link is not
    followed); for a regular file it is the file content. Reading the target with
    a bytes path keeps targets that are not valid UTF-8 intact.
    """
    mode = git_mode_from_stat(os.lstat(path).st_mode)
    if mode == MODE_SYMLINK:
        return mode, os.readlink(os.fsencode(path))
    return mode, Path(path).read_bytes()


def _second(mtime_ns: int) -> int:
    """The whole second of a time in nanoseconds, as the index stores it (32 bits)."""
    return (mtime_ns // 1_000_000_000) & 0xFFFFFFFF


def is_gone(repo_root: Path, rel_path: str) -> bool:
    """
    Whether nothing is at rel_path: lstat finds no such entry (git's test in
    verify_uptodate, where a file that is gone counts as up to date, since it holds no
    edits to lose). A path whose parent became a file (ENOTDIR) is not gone: something
    else is in its place.
    """
    try:
        (Path(repo_root) / rel_path).lstat()
    except FileNotFoundError:
        return True
    except NotADirectoryError:
        return False
    return False


def _same_stat(entry: IndexEntry, stat_res: os.stat_result) -> bool:
    """
    Whether a file's stat is the one the index entry recorded, by the fields git compares
    (statinfo.c match_stat_data, default build): size, modification time, change time
    (whole seconds), inode, owner and group.
    Size and mtime alone are not enough: a tool that rewrites a file and then restores
    its old mtime (rsync -a, cp -p, tar, touch -r) leaves both as they were, and an edit
    of the same size would be trusted as unchanged; checkout would then overwrite it
    without a word. Such a write still changes the ctime (the kernel sets it on every
    change and no call can set it back), and a file replaced by another (rsync's rename)
    has a new inode. The device is not compared, as in git (only with USE_STDEV).
    The values are taken through IndexEntry.from_stat, so they are cut to 32 bits
    exactly as the stored ones were.
    """
    now = IndexEntry.from_stat(entry.path, entry.sha1, stat_res)
    return (now.file_size, now.mtime_s, now.mtime_ns, now.ctime_s, now.ino, now.uid, now.gid) == (
        entry.file_size, entry.mtime_s, entry.mtime_ns, entry.ctime_s, entry.ino, entry.uid, entry.gid
    )


def is_modified(
    repo_root: Path,
    entry: IndexEntry,
    index_mtime_ns: Optional[int] = None,
) -> bool:
    """
    Check if a tracked index entry is modified in the working tree.
    Compares the mode and git's stat fields (_same_stat), and applies git's racy-entry
    rule by hashing the disk content.
    """
    disk_path = Path(repo_root) / entry.path
    if symlinked_parent(repo_root, entry.path) is not None:
        return True  # beyond a symlink: deleted from the worktree, as git sees it
    if not (disk_path.is_file() or disk_path.is_symlink()):
        return True

    try:
        stat_res = disk_path.lstat()
    except OSError:
        return True

    if git_mode_from_stat(stat_res.st_mode) != entry.mode:
        return True

    # Fast path (regular files only): if the stat is the one the index recorded
    # (_same_stat), the content is assumed unchanged and is not re-hashed. This is unsafe
    # for "racy" entries: a file modified in the same second in which the index was
    # written can keep an identical stat, so such files are always re-hashed. The
    # second, not the nanosecond, is git's unit here (its default build ignores the
    # nanoseconds), and pygit uses the same rule as git, which reads the same index.
    # Size 0 is never trusted either: it is how an entry is marked "re-hash me" when the
    # index is rewritten (smudge_racy_entries), and an empty file costs nothing to hash.
    if entry.mode != MODE_SYMLINK:
        is_racy = index_mtime_ns is not None and _second(stat_res.st_mtime_ns) >= _second(index_mtime_ns)
        if not is_racy and entry.file_size != 0 and _same_stat(entry, stat_res):
            return False

    # Slow path: hash what is on disk (file content, or symlink target) and compare.
    try:
        disk_mode, content = read_worktree_blob(disk_path)
    except OSError:
        return True

    disk_sha, _ = hash_object("blob", content)
    return disk_mode != entry.mode or disk_sha != entry.sha1


def smudge_racy_entries(repo_root: Path, entries: List[IndexEntry], old_index_mtime_ns: int) -> None:
    """
    Before the index is rewritten: set the size of every racy entry whose file has
    changed to 0 (git's "smudging"), so that the change stays visible.

    A racy entry was recorded in the same second in which the old index was written
    (entry second >= index second; whole seconds, because git, which reads this index
    too, compares only those). Readers re-hash such entries, so an edit made in that
    second is still noticed while the old index exists. Once the index is rewritten,
    its second is newer and the entry looks trustworthy again: an edit that kept the
    size and the second would be hidden for good. Size 0 makes every reader, pygit
    and git, re-hash the file instead. Only entries whose content really changed are
    smudged.
    """
    for entry in entries:
        if entry.stage != 0 or entry.mode == MODE_SYMLINK or entry.file_size == 0:
            continue
        if entry.mtime_s >= _second(old_index_mtime_ns) and is_modified(
            repo_root, entry, index_mtime_ns=old_index_mtime_ns
        ):
            entry.file_size = 0


def materialize_entry(
    repo_root: Path,
    rel_path: str,
    mode: int,
    blob_data: bytes,
) -> None:
    """
    Write a tree/index entry into the working tree at `rel_path`, replacing whatever
    is there (file, symlink or directory) with a regular file (100644 / 100755, with
    permissions decided by the umask as in git) or a symlink (120000) whose target
    is `blob_data`.

    The old path is removed first and the new file is created fresh (git's
    unlink + O_EXCL create), so a symlink at the path is never followed and a
    hard-linked copy elsewhere is never modified.
    A directory in the way is removed recursively, and a file or symlink where a parent
    directory must be is removed (so nothing is ever written through a symlinked
    parent): callers must have verified before any write that nothing untracked is
    lost (checkout/merge pre-flight checks).
    """
    if mode not in (MODE_REGULAR, MODE_EXECUTABLE, MODE_SYMLINK):
        raise ValueError(f"Cannot materialize {rel_path!r}: unsupported mode {mode:o}")

    file_path = Path(repo_root) / rel_path
    parent = Path(repo_root)
    for part in Path(rel_path).parts[:-1]:
        parent = parent / part
        if parent.is_symlink() or parent.is_file():
            parent.unlink()
    file_path.parent.mkdir(parents=True, exist_ok=True)

    if file_path.is_symlink() or file_path.is_file():
        file_path.unlink()
    elif file_path.is_dir():
        shutil.rmtree(file_path)

    if mode == MODE_SYMLINK:
        # Both arguments as bytes: the blob is the raw target, which need not be UTF-8.
        os.symlink(blob_data, os.fsencode(file_path))
    else:
        write_file(file_path, blob_data, executable=(mode == MODE_EXECUTABLE))


def remove_worktree_path(repo_root: Path, rel_path: str) -> bool:
    """
    Delete the file or symlink at `rel_path` (never a directory tree) and prune
    parent directories left empty, up to but excluding `repo_root`.
    Returns True if something was deleted.
    """
    file_path = Path(repo_root) / rel_path
    removed = False
    if symlinked_parent(repo_root, rel_path) is not None:
        return False  # not in the worktree; deleting through the link would hit its target
    if file_path.is_symlink() or file_path.is_file():
        file_path.unlink()
        removed = True
    remove_empty_parents(file_path.parent, Path(repo_root))
    return removed
