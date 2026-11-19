"""
Git Index format version 2 parser and serializer (DD Section 3.4 & 3.5.3).
Provides binary I/O, integrity validation, and LockFile integration.
"""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import struct
from typing import Dict, List, Optional, Set

from pygit.storage.lockfile import LockFile

INDEX_SIGNATURE = b"DIRC"
INDEX_VERSION = 2
ENTRY_FIXED_FORMAT = ">10I20sH"
ENTRY_FIXED_SIZE = struct.calcsize(ENTRY_FIXED_FORMAT)  # 62 bytes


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

        # Determine mode (regular 100644 vs executable 100755 vs symlink 120000)
        mode_val = stat_res.st_mode
        if (mode_val & 0o170000) == 0o120000:
            mode = 0o120000
        elif bool(mode_val & 0o111):
            mode = 0o100755
        else:
            mode = 0o100644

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


class Index:
    """Represents the Git Index (Staging Area)."""

    def __init__(self, entries: Optional[Dict[str, IndexEntry]] = None):
        # Store entries by path. Normal stages map path -> entry.
        self.entries: Dict[str, IndexEntry] = entries or {}
        self._deleted_paths: Set[str] = set()

    def add(self, entry: IndexEntry) -> None:
        """Add or update an index entry, resolving file/directory conflicts."""
        # 1. If adding 'dir/file', remove any existing entry for 'dir'
        parts = entry.path.split("/")
        for i in range(1, len(parts)):
            parent_dir = "/".join(parts[:i])
            if parent_dir in self.entries:
                self.remove(parent_dir)

        # 2. If adding 'file', remove any existing entries starting with 'file/'
        prefix = entry.path + "/"
        for existing_path in list(self.entries.keys()):
            if existing_path.startswith(prefix):
                self.remove(existing_path)

        self.entries[entry.path] = entry
        self._deleted_paths.discard(entry.path)

    def remove(self, path: str) -> None:
        """Remove an entry by path."""
        self.entries.pop(path, None)
        self._deleted_paths.add(path)

    def get(self, path: str) -> Optional[IndexEntry]:
        """Retrieve an entry by path."""
        return self.entries.get(path)

    def to_bytes(self) -> bytes:
        """
        Serialize index entries into Git Index v2 binary format with SHA-1 trailer.
        Entries are strictly sorted by path bytes in ascending order.
        """
        # Header: DIRC (4 bytes), Version (4 bytes), Count (4 bytes)
        header = struct.pack(">4sII", INDEX_SIGNATURE, INDEX_VERSION, len(self.entries))
        body = bytearray(header)

        # Sort entries strictly by raw UTF-8 path bytes
        sorted_entries = sorted(self.entries.values(), key=lambda e: e.path.encode("utf-8"))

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

        entries: Dict[str, IndexEntry] = {}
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
            entries[path] = entry

        # Note: Any remaining data between curr and payload_end represents optional extension
        # blocks (e.g. TREE, REUC), which are ignored per DD Section 3.5.3.

        return cls(entries=entries)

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
                        for path, entry in disk_index.entries.items():
                            if path not in self.entries and path not in self._deleted_paths:
                                prefix = path + "/"
                                if not any(e.startswith(prefix) or path.startswith(e + "/") for e in self.entries):
                                    self.entries[path] = entry
                    except Exception:
                        pass

            lock.write(self.to_bytes())
            lock.commit()
