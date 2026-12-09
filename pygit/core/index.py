"""
Git Index format version 2 parser and serializer (DD Section 3.4 & 3.5.3).
Provides binary I/O, integrity validation, and LockFile integration.
"""

from dataclasses import dataclass, replace
import hashlib
import os
from pathlib import Path
import stat
import struct
from collections.abc import Iterator, Mapping
from typing import Callable, Dict, List, Optional, Set, Tuple, TypeVar

from pygit import names
from pygit.errors import PygitError
from pygit.storage.lockfile import LockFile

INDEX_SIGNATURE = b"DIRC"
INDEX_VERSION = 2
ENTRY_FIXED_FORMAT = ">10I20sH"
ENTRY_FIXED_SIZE = struct.calcsize(ENTRY_FIXED_FORMAT)  # 62 bytes

# 16-bit entry flags: assume-valid (1) | extended (1) | stage (2) | name length (12).
FLAG_EXTENDED = 0x4000  # must be 0 in index v2 (only v3+ has extended flags)
FLAG_NAME_MASK = 0xFFF  # name length, capped at 0xFFF for longer paths

# Git blob modes stored in index entries and tree entries (DD Section 3.4).
MODE_REGULAR = 0o100644
MODE_EXECUTABLE = 0o100755
MODE_SYMLINK = 0o120000


def git_mode_from_stat(st_mode: int) -> int:
    """
    Map an lstat() st_mode of a worktree file to the git blob mode.

    Git keeps only three blob modes. A symlink is 120000; a regular file is
    100755 if the *owner* execute bit (S_IXUSR) is set and 100644 otherwise.
    Group/other execute bits are ignored, as in git's create_ce_mode().
    Callers pass the result of lstat() (not stat()) so a symlink is seen as a link.
    """
    if stat.S_ISLNK(st_mode):
        return MODE_SYMLINK
    if st_mode & stat.S_IXUSR:
        return MODE_EXECUTABLE
    return MODE_REGULAR


def is_repository_name(name: str) -> bool:
    """
    '.git' or '.pygit' in any case: the name of a repository's own directory. On a file
    system that ignores case (macOS, Windows), '.GIT/config' is the file '.git/config'.
    """
    return name.lower() in (".git", ".pygit")


def is_unsafe_name(name: str) -> bool:
    """
    A path component pygit must never write to disk, as git refuses it (fsck: hasDot,
    hasDotdot, hasDotgit): '..' would leave its directory, so checkout would write
    outside the repository, and a repository name would overwrite repository metadata.
    Checked when trees and the index are read; `add` refuses such a name too.
    """
    return name in ("", ".", "..") or "/" in name or is_repository_name(name)


class IndexCorruptError(PygitError, ValueError):
    """Raised when the index binary format or checksum is invalid."""
    pass


@dataclass
class IndexEntry:
    ctime_s: int
    ctime_ns: int
    mtime_s: int
    mtime_ns: int
    dev: int
    ino: int
    mode: int
    uid: int
    gid: int
    file_size: int
    sha1: str  # 40-character hex string
    flags: int
    path: str

    @property
    def stage(self) -> int:
        """Extract stage (0=normal, 1=ancestor, 2=ours, 3=theirs) from flags."""
        return (self.flags >> 12) & 0x3

    @classmethod
    def from_stat(cls, path: str, sha1: str, stat_res: os.stat_result, stage: int = 0) -> "IndexEntry":
        """Construct an entry from os.stat information and computed blob SHA-1."""
        path_len = min(len(names.to_bytes(path)), FLAG_NAME_MASK)
        flags = ((stage & 0x3) << 12) | path_len
        mode = git_mode_from_stat(stat_res.st_mode)

        return cls(
            ctime_s=int(stat_res.st_ctime) & 0xFFFFFFFF,
            ctime_ns=getattr(stat_res, "st_ctime_ns", 0) % 1_000_000_000,
            mtime_s=int(stat_res.st_mtime) & 0xFFFFFFFF,
            mtime_ns=getattr(stat_res, "st_mtime_ns", 0) % 1_000_000_000,
            dev=stat_res.st_dev & 0xFFFFFFFF,
            ino=stat_res.st_ino & 0xFFFFFFFF,
            mode=mode,
            uid=stat_res.st_uid & 0xFFFFFFFF,
            gid=stat_res.st_gid & 0xFFFFFFFF,
            file_size=stat_res.st_size & 0xFFFFFFFF,
            sha1=sha1,
            flags=flags,
            path=path,
        )

    @classmethod
    def for_conflict(cls, path: str, sha1: str, mode: int = 0o100644, stage: int = 1) -> "IndexEntry":
        """Construct a minimal index entry for conflict recording (stages 1, 2, 3)."""
        path_len = min(len(names.to_bytes(path)), FLAG_NAME_MASK)
        flags = ((stage & 0x3) << 12) | path_len
        return cls(
            ctime_s=0,
            ctime_ns=0,
            mtime_s=0,
            mtime_ns=0,
            dev=0,
            ino=0,
            mode=mode,
            uid=0,
            gid=0,
            file_size=0,
            sha1=sha1,
            flags=flags,
            path=path,
        )


class _StageZeroView(Mapping[str, IndexEntry]):
    """
    Read-only, live view of the merged (stage 0) entries of an Index, keyed by path.

    It is not a copy: every lookup goes to the Index's single store, so it can never
    get out of sync. Paths that are in conflict (only stages 1-3) are not in it.
    """

    def __init__(self, store: Dict[Tuple[str, int], IndexEntry]):
        self._store = store

    def __getitem__(self, path: str) -> IndexEntry:
        return self._store[(path, 0)]

    def __contains__(self, path: object) -> bool:
        return (path, 0) in self._store

    def __iter__(self) -> Iterator[str]:
        return (path for (path, stage) in self._store if stage == 0)

    def __len__(self) -> int:
        return sum(1 for (_, stage) in self._store if stage == 0)


class Index:
    """
    The Git Index (staging area): cache entries keyed by (path, stage), as in git.

    Stage 0 is a normal, merged entry. During a merge conflict a path has no stage 0
    entry and instead up to three entries: 1 = base, 2 = ours, 3 = theirs.
    A path never has stage 0 together with stages 1-3.
    """

    def __init__(self) -> None:
        # The single source of truth.
        self._entries: Dict[Tuple[str, int], IndexEntry] = {}
        # For each directory, how many entries (any stage) lie below it: 'a' and 'a/b'
        # both count the entry 'a/b/c'. add() uses it to find a directory in the way
        # without scanning every path. Kept in step by _put and _drop, the only code
        # that changes _entries.
        self._below: Dict[str, int] = {}

    def _put(self, entry: IndexEntry) -> None:
        key = (entry.path, entry.stage)
        if key not in self._entries:
            for directory in _parents(entry.path):
                self._below[directory] = self._below.get(directory, 0) + 1
        self._entries[key] = entry

    def _drop(self, path: str, stage: int) -> None:
        if self._entries.pop((path, stage), None) is None:
            return
        for directory in _parents(path):
            if self._below[directory] == 1:
                del self._below[directory]
            else:
                self._below[directory] -= 1

    @property
    def entries(self) -> Mapping[str, IndexEntry]:
        """Merged (stage 0) entries by path. Conflicted paths are NOT included."""
        return _StageZeroView(self._entries)

    def all_paths(self) -> Set[str]:
        """Every path in the index, merged or conflicted."""
        return {path for (path, _) in self._entries}

    def unmerged_paths(self) -> List[str]:
        """Paths in conflict (have stage 1-3 entries), in the order of their bytes."""
        return sorted({path for (path, stage) in self._entries if stage > 0}, key=names.to_bytes)

    def staged_changes(self, tree: Dict[str, Tuple[int, str]]) -> List[str]:
        """
        Paths whose merged entry differs from a flattened tree (path -> (mode, sha)), in
        the order of their bytes, like `git diff --cached --name-only <tree>`: staged
        edits and mode changes, staged new files (not in the tree) and staged deletions
        (not in the index).
        Only stage 0 is compared; a conflicted path counts as missing from the index.
        """
        staged = {path: (entry.mode, entry.sha1) for path, entry in self.entries.items()}
        return sorted((p for p in set(staged) | set(tree) if staged.get(p) != tree.get(p)), key=names.to_bytes)

    def add(self, entry: IndexEntry) -> None:
        """
        Add or replace an entry, keeping the index a valid tree:
        - a file and a directory of the same name cannot coexist, so adding 'a/b'
          removes a file 'a', and adding a file 'a' removes everything under 'a/';
        - a stage 0 entry resolves a conflict: stages 1-3 of that path are dropped;
        - a stage 1-3 entry marks a conflict: the stage 0 entry of that path is dropped.
        """
        # Each check costs one lookup per path component, not a scan of the index.
        for parent in _parents(entry.path):
            self.remove(parent)  # a file where a directory of the new path must be
        if entry.path in self._below:  # a directory where the new file must be (rare)
            prefix = entry.path + "/"
            for path in {p for (p, _) in self._entries if p.startswith(prefix)}:
                self.remove(path)

        if entry.stage == 0:
            for stage in (1, 2, 3):
                self._drop(entry.path, stage)
        else:
            self._drop(entry.path, 0)
        self._put(entry)

    def set_conflict(
        self,
        path: str,
        base_sha: Optional[str] = None,
        base_mode: int = MODE_REGULAR,
        ours_sha: Optional[str] = None,
        ours_mode: int = MODE_REGULAR,
        theirs_sha: Optional[str] = None,
        theirs_mode: int = MODE_REGULAR,
    ) -> None:
        """Record conflict entries for path across stages 1 (base), 2 (ours), and 3 (theirs)."""
        self.remove(path)
        if base_sha is not None:
            self.add(IndexEntry.for_conflict(path, base_sha, base_mode, stage=1))
        if ours_sha is not None:
            self.add(IndexEntry.for_conflict(path, ours_sha, ours_mode, stage=2))
        if theirs_sha is not None:
            self.add(IndexEntry.for_conflict(path, theirs_sha, theirs_mode, stage=3))

    def remove(self, path: str) -> None:
        """Remove a path completely (all stages)."""
        for stage in (0, 1, 2, 3):
            self._drop(path, stage)

    def replace_with(self, other: "Index") -> None:
        """Make this index a copy of other (used when a whole new index is computed, e.g. checkout)."""
        self._entries = dict(other._entries)
        self._below = dict(other._below)

    def get(self, path: str) -> Optional[IndexEntry]:
        """The merged (stage 0) entry of path, or None (also None while path is in conflict)."""
        return self._entries.get((path, 0))

    def get_stage(self, path: str, stage: int) -> Optional[IndexEntry]:
        """The entry of path at a specific stage, or None."""
        return self._entries.get((path, stage))

    def has_conflicts(self) -> bool:
        """True if any path is unmerged (has stage 1-3 entries)."""
        return any(stage > 0 for (_, stage) in self._entries)

    def conflicts(self) -> Dict[str, Dict[int, IndexEntry]]:
        """All conflicted paths mapped to {stage: entry}."""
        res: Dict[str, Dict[int, IndexEntry]] = {}
        for (path, stage), entry in self._entries.items():
            if stage > 0:
                res.setdefault(path, {})[stage] = entry
        return res

    def all_entries(self) -> List[IndexEntry]:
        """All entries across all stages, in index order: by path bytes, then stage."""
        return sorted(self._entries.values(), key=lambda e: (names.to_bytes(e.path), e.stage))

    def to_bytes(self) -> bytes:
        """
        Serialize index entries into Git Index v2 binary format with SHA-1 trailer.
        Entries are strictly sorted by (path, stage) bytes in ascending order.
        """
        sorted_entries = self.all_entries()
        # Header: DIRC (4 bytes), Version (4 bytes), Count (4 bytes)
        header = struct.pack(">4sII", INDEX_SIGNATURE, INDEX_VERSION, len(sorted_entries))
        body = bytearray(header)

        for entry in sorted_entries:
            raw_sha = bytes.fromhex(entry.sha1)
            fixed_fields = struct.pack(
                ENTRY_FIXED_FORMAT,
                entry.ctime_s,
                entry.ctime_ns,
                entry.mtime_s,
                entry.mtime_ns,
                entry.dev,
                entry.ino,
                entry.mode,
                entry.uid,
                entry.gid,
                entry.file_size,
                raw_sha,
                entry.flags,
            )
            body.extend(fixed_fields)

            path_bytes = names.to_bytes(entry.path)
            body.extend(path_bytes)

            # Padding: 1 to 8 null bytes such that entry length is a multiple of 8
            entry_len = ENTRY_FIXED_SIZE + len(path_bytes)
            pad_len = 8 - (entry_len % 8)
            body.extend(b"\x00" * pad_len)

        # Trailer: 20-byte SHA-1 digest over all preceding bytes
        trailer = hashlib.sha1(body).digest()
        body.extend(trailer)

        return bytes(body)

    @classmethod
    def from_bytes(cls, data: bytes) -> "Index":
        """
        Parse Git Index v2 binary format, validating header and SHA-1 checksum.
        """
        # Minimum size: 12-byte header + 20-byte trailer = 32 bytes
        if len(data) < 32:
            raise IndexCorruptError(
                f"Index data truncated: size is {len(data)} bytes, minimum required is 32"
            )

        # Verify trailer SHA-1 checksum
        expected_sha = hashlib.sha1(data[:-20]).digest()
        actual_sha = data[-20:]
        if expected_sha != actual_sha:
            raise IndexCorruptError(
                f"Index checksum mismatch: expected {expected_sha.hex()}, found {actual_sha.hex()}"
            )

        # Parse header
        sig, version, entry_count = struct.unpack(">4sII", data[:12])
        if sig != INDEX_SIGNATURE:
            raise IndexCorruptError(f"Invalid index signature: {sig!r}, expected {INDEX_SIGNATURE!r}")
        if version != INDEX_VERSION:
            raise IndexCorruptError(f"Unsupported index version: {version}, expected {INDEX_VERSION}")

        idx = cls()
        curr = 12
        payload_end = len(data) - 20
        prev_key: Optional[Tuple[bytes, int]] = None

        for _ in range(entry_count):
            if curr + ENTRY_FIXED_SIZE > payload_end:
                raise IndexCorruptError(f"Index corrupted: unexpected EOF reading entry at offset {curr}")

            fixed_fields = data[curr : curr + ENTRY_FIXED_SIZE]
            (
                ctime_s,
                ctime_ns,
                mtime_s,
                mtime_ns,
                dev,
                ino,
                mode,
                uid,
                gid,
                file_size,
                raw_sha,
                flags,
            ) = struct.unpack(ENTRY_FIXED_FORMAT, fixed_fields)

            # Locate null-byte delimiter for path starting at curr + ENTRY_FIXED_SIZE
            path_start = curr + ENTRY_FIXED_SIZE
            null_pos = data.find(b"\x00", path_start, payload_end)
            if null_pos == -1:
                raise IndexCorruptError(f"Index corrupted: missing null-byte delimiter for path at offset {curr}")

            path_bytes = data[path_start:null_pos]
            # Any bytes, as in git (DD 3.4), read without loss: "replace" or a strict
            # decode would turn the path into another one or refuse a valid index.
            path = names.from_bytes(path_bytes)
            if any(is_unsafe_name(part) for part in path.split("/")):
                raise IndexCorruptError(f"Index entry has an unsafe path {path!r}")

            # flags: 1 bit assume-valid | 1 bit extended | 2 bits stage | 12 bits name length
            if flags & FLAG_EXTENDED:
                raise IndexCorruptError(f"Index entry {path!r} uses extended flags, not allowed in index v2")
            if (flags & FLAG_NAME_MASK) != min(len(path_bytes), FLAG_NAME_MASK):
                raise IndexCorruptError(f"Index entry {path!r}: name length in flags does not match the path")

            # Entries must be strictly sorted by (path bytes, stage); this also rejects duplicates.
            stage = (flags >> 12) & 0x3
            key = (path_bytes, stage)
            if prev_key is not None:
                if key <= prev_key:
                    raise IndexCorruptError(f"Index entries out of order or duplicated at {path!r} (stage {stage})")
                if prev_key[0] == path_bytes and prev_key[1] == 0:
                    raise IndexCorruptError(f"Index entry {path!r} has stage 0 together with conflict stages")
            prev_key = key

            entry_len = ENTRY_FIXED_SIZE + len(path_bytes)
            pad_len = 8 - (entry_len % 8)
            curr += entry_len + pad_len

            entry = IndexEntry(
                ctime_s=ctime_s,
                ctime_ns=ctime_ns,
                mtime_s=mtime_s,
                mtime_ns=mtime_ns,
                dev=dev,
                ino=ino,
                mode=mode,
                uid=uid,
                gid=gid,
                file_size=file_size,
                sha1=raw_sha.hex(),
                flags=flags,
                path=path,
            )
            idx._put(entry)

        _check_extensions(data, curr, payload_end)
        return idx

    @classmethod
    def read_from(cls, repo_dir: Path) -> "Index":
        """Read .pygit/index or return an empty Index if not present."""
        index_path = index_file(repo_dir)
        if not index_path.is_file():
            return cls()

        data = index_path.read_bytes()
        return cls.from_file_bytes(data, index_path)

    @classmethod
    def from_file_bytes(cls, data: bytes, path: Path) -> "Index":
        """from_bytes for the content of the index file at path: a corrupt index is
        reported with the file's path, so the user knows which file is damaged."""
        try:
            return cls.from_bytes(data)
        except IndexCorruptError as e:
            raise IndexCorruptError(f"{path}: {e}") from e

    def write_to(self, repo_dir: Path) -> None:
        """
        Overwrite .pygit/index with this index (atomically, via LockFile).

        This is a blind write: whatever happened to the file since this index was read
        is lost. Commands that read, change and write the index use update_index().
        """
        with LockFile(index_file(repo_dir)) as lock:
            lock.write(self.to_bytes())
            lock.commit()


def _parents(path: str) -> List[str]:
    """The directories above path: 'a/b/c' -> ['a', 'a/b']."""
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _check_extensions(data: bytes, curr: int, payload_end: int) -> None:
    """
    Walk the extensions between the last entry and the trailer: each is a 4-byte
    signature, a 4-byte big-endian size and that many bytes. pygit writes none (DD 1.1).
    - An optional extension (signature starting with 'A'-'Z', e.g. TREE, the cached
      trees) only speeds git up and can be rebuilt: skipped, and not written back.
    - A required one (lowercase first letter) changes what the entries mean, e.g.
      'link' (split index: the entries are only changes to a shared index) or 'sdir'
      (sparse index: an entry can stand for a whole directory). Reading the entries
      without it would give the wrong files, so the index is refused, as git refuses a
      required extension it does not know.
    Anything that is not a whole extension is corruption.
    """
    while curr < payload_end:
        if payload_end - curr < 8:
            raise IndexCorruptError(f"Index corrupted: {payload_end - curr} stray bytes after the entries")
        signature = data[curr : curr + 4]
        (size,) = struct.unpack(">I", data[curr + 4 : curr + 8])
        if not b"A" <= signature[:1] <= b"Z":
            raise IndexCorruptError(f"Index uses the {signature!r} extension, which pygit does not support")
        if curr + 8 + size > payload_end:
            raise IndexCorruptError(f"Index corrupted: extension {signature!r} runs past the end of the index")
        curr += 8 + size


def index_file(repo_dir: Path) -> Path:
    return Path(repo_dir) / ".pygit" / "index"


T = TypeVar("T")


def update_index(repo_dir: Path, mutate: Callable[[Index], T]) -> T:
    """
    Read-modify-write of the index while holding index.lock the whole time (as git does).

    The index is read through the lock, so no other command can change it between our
    read and our write: a concurrent command fails with LockExistsError instead of one
    update silently overwriting the other. If mutate raises, nothing is written and the
    lock is removed. Returns whatever mutate returns.

    Racy entries carried over from the old index are smudged before the write (see
    smudge_racy_entries). Entries that mutate created were just built from a fresh stat
    and hash, so they cannot hide an older edit and are not re-checked (as in git).
    """
    # worktree imports this module, so it is imported here, when the function runs.
    from pygit.core.worktree import smudge_racy_entries

    with LockFile(index_file(repo_dir)) as lock:
        raw = lock.read_existing()
        index = Index() if raw is None else Index.from_file_bytes(raw, index_file(repo_dir))
        old = {(e.path, e.stage): replace(e) for e in index.all_entries()}  # copies: mutate may edit
        result = mutate(index)
        if raw is not None:
            unchanged = [e for e in index.all_entries() if old.get((e.path, e.stage)) == e]
            smudge_racy_entries(repo_dir, unchanged, index_file(repo_dir).stat().st_mtime_ns)
        lock.write(index.to_bytes())
        lock.commit()
    return result
