"""
Git Index format version 2 parser and serializer (DD Section 3.4 & 3.5.3).
Provides binary I/O, integrity validation, and LockFile integration.
"""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import struct
from typing import Dict, List, Optional, Set, Tuple

from pygit.storage.lockfile import LockFile

INDEX_SIGNATURE = b"DIRC"
INDEX_VERSION = 2
ENTRY_FIXED_FORMAT = ">10I20sH"
ENTRY_FIXED_SIZE = struct.calcsize(ENTRY_FIXED_FORMAT)  # 62 bytes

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


class IndexCorruptError(ValueError):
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
        path_len = min(len(path.encode("utf-8")), 0xFFF)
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
        path_len = min(len(path.encode("utf-8")), 0xFFF)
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


class Index:
    """
    Represents the Git Index (Staging Area).
    Directly models Git index_state holding cache_entry records keyed by (path, stage).
    """

    def __init__(
        self,
        entries: Optional[Dict[str, IndexEntry] | Dict[Tuple[str, int], IndexEntry]] = None,
    ):
        self._entries: Dict[Tuple[str, int], IndexEntry] = {}
        self._path_view: Dict[str, IndexEntry] = {}
        self._deleted_paths: Set[str] = set()

        if entries:
            for k, v in entries.items():
                if isinstance(k, tuple):
                    self._entries[k] = v
                else:
                    self._entries[(k, v.stage)] = v
            self._rebuild_path_view()

    @property
    def entries(self) -> Dict[str, IndexEntry]:
        """Path-keyed dictionary of dominant entries (stage 0 > stage 2 > stage 3 > stage 1)."""
        return self._path_view

    def _rebuild_path_view(self) -> None:
        """Reconstruct dominant path view from _entries."""
        self._path_view.clear()
        priority = {0: 4, 2: 3, 3: 2, 1: 1}
        for (path, stage), entry in self._entries.items():
            if path not in self._path_view:
                self._path_view[path] = entry
            else:
                curr_stage = self._path_view[path].stage
                if priority.get(stage, 0) > priority.get(curr_stage, 0):
                    self._path_view[path] = entry

    def add(self, entry: IndexEntry) -> None:
        """Add or update an index entry, resolving file/directory conflicts."""
        # 1. If adding 'dir/file', remove any existing entry for 'dir'
        parts = entry.path.split("/")
        for i in range(1, len(parts)):
            parent_dir = "/".join(parts[:i])
            if parent_dir in self._path_view:
                self.remove(parent_dir)

        # 2. If adding 'file', remove any existing entries starting with 'file/'
        prefix = entry.path + "/"
        for existing_path in list(self._path_view.keys()):
            if existing_path.startswith(prefix):
                self.remove(existing_path)

        # 3. Add to _entries and update _path_view
        if entry.stage == 0:
            # Resolves any conflict: purge all stages for this path
            for s in (0, 1, 2, 3):
                self._entries.pop((entry.path, s), None)
            self._entries[(entry.path, 0)] = entry
            self._path_view[entry.path] = entry
        else:
            # Adding conflict stage: remove stage 0
            self._entries.pop((entry.path, 0), None)
            self._entries[(entry.path, entry.stage)] = entry
            # Update path_view with dominant stage
            priority = {0: 4, 2: 3, 3: 2, 1: 1}
            current = self._path_view.get(entry.path)
            if current is None or current.stage == 0 or priority.get(entry.stage, 0) > priority.get(current.stage, 0):
                self._path_view[entry.path] = entry

        self._deleted_paths.discard(entry.path)

    def add_stage(self, entry: IndexEntry) -> None:
        """Add a specific stage entry (stages 1, 2, or 3) during merge."""
        self.add(entry)

    def set_conflict(
        self,
        path: str,
        base_sha: Optional[str] = None,
        base_mode: int = 0o100644,
        ours_sha: Optional[str] = None,
        ours_mode: int = 0o100644,
        theirs_sha: Optional[str] = None,
        theirs_mode: int = 0o100644,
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
        """Remove an entry by path across all stages."""
        for s in (0, 1, 2, 3):
            self._entries.pop((path, s), None)
        self._path_view.pop(path, None)
        self._deleted_paths.add(path)

    def remove_stage(self, path: str, stage: int) -> None:
        """Remove a specific stage entry by (path, stage)."""
        self._entries.pop((path, stage), None)
        remaining = [e for (p, _), e in self._entries.items() if p == path]
        if not remaining:
            self._path_view.pop(path, None)
        else:
            priority = {0: 4, 2: 3, 3: 2, 1: 1}
            remaining.sort(key=lambda e: priority.get(e.stage, 0), reverse=True)
            self._path_view[path] = remaining[0]

    def get(self, path: str) -> Optional[IndexEntry]:
        """Retrieve an entry by path (stage 0 or dominant stage)."""
        return self._path_view.get(path)

    def get_stage(self, path: str, stage: int) -> Optional[IndexEntry]:
        """Retrieve an entry by (path, stage)."""
        return self._entries.get((path, stage))

    def has_conflicts(self) -> bool:
        """Check if index contains any unmerged entries (stage > 0)."""
        return any(stage > 0 for _, stage in self._entries.keys())

    def conflicts(self) -> Dict[str, Dict[int, IndexEntry]]:
        """Return all conflicted paths mapped to their stage entries."""
        res: Dict[str, Dict[int, IndexEntry]] = {}
        for (path, stage), entry in self._entries.items():
            if stage > 0:
                res.setdefault(path, {})[stage] = entry
        return res

    def all_entries(self) -> List[IndexEntry]:
        """Return all index entries across all stages, sorted strictly by (path, stage)."""
        return sorted(self._entries.values(), key=lambda e: (e.path.encode("utf-8"), e.stage))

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

            path_bytes = entry.path.encode("utf-8")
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
            path = path_bytes.decode("utf-8", errors="replace")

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
            idx._entries[(entry.path, entry.stage)] = entry

        idx._rebuild_path_view()
        return idx

    @classmethod
    def read_from(cls, repo_dir: Path) -> "Index":
        """Read .pygit/index or return an empty Index if not present."""
        index_path = Path(repo_dir) / ".pygit" / "index"
        if not index_path.is_file():
            return cls()

        data = index_path.read_bytes()
        return cls.from_bytes(data)

    def write_to(self, repo_dir: Path, merge_concurrent: bool = False) -> None:
        """Write index atomically using LockFile, optionally preserving concurrent non-conflicting additions."""
        pygit_dir = Path(repo_dir) / ".pygit"
        pygit_dir.mkdir(parents=True, exist_ok=True)
        index_path = pygit_dir / "index"

        with LockFile(index_path) as lock:
            if merge_concurrent:
                raw_existing = lock.read_existing()
                if raw_existing:
                    try:
                        disk_index = Index.from_bytes(raw_existing)
                        for (path, stage), entry in disk_index._entries.items():
                            if path not in self.entries and path not in self._deleted_paths:
                                prefix = path + "/"
                                if not any(e.startswith(prefix) or path.startswith(e + "/") for e in self.entries):
                                    self._entries[(path, stage)] = entry
                        self._rebuild_path_view()
                    except Exception:
                        pass

            lock.write(self.to_bytes())
            lock.commit()
