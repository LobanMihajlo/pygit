"""
Unit tests for Git Index version 2 binary engine (DD Section 3.4 & 3.5.3).
"""

import hashlib
import os
from pathlib import Path

import pytest

from pygit.core.index import (
    Index,
    IndexCorruptError,
    IndexEntry,
)


@pytest.fixture
def sample_entry() -> IndexEntry:
    return IndexEntry(
        ctime_s=1700000000,
        ctime_ns=123456789,
        mtime_s=1700000100,
        mtime_ns=987654321,
        dev=2049,
        ino=123456,
        mode=0o100644,
        uid=1000,
        gid=1000,
        file_size=42,
        sha1="4b825dc642cb6eb9a060e54bf8d69288fbee4904",
        flags=len("test_file.txt"),
        path="test_file.txt",
    )


def test_empty_index_roundtrip():
    idx = Index()
    data = idx.to_bytes()

    assert len(data) == 32  # 12-byte header + 20-byte trailer
    assert data[:4] == b"DIRC"
    # Trailer is SHA-1 of the first 12 bytes
    assert data[12:] == hashlib.sha1(data[:12]).digest()

    parsed = Index.from_bytes(data)
    assert len(parsed.entries) == 0


def test_single_entry_roundtrip(sample_entry: IndexEntry):
    idx = Index()
    idx.add(sample_entry)

    data = idx.to_bytes()
    assert data[:4] == b"DIRC"

    parsed = Index.from_bytes(data)
    assert len(parsed.entries) == 1
    retrieved = parsed.get("test_file.txt")
    assert retrieved is not None
    assert retrieved.ctime_s == sample_entry.ctime_s
    assert retrieved.ctime_ns == sample_entry.ctime_ns
    assert retrieved.mtime_s == sample_entry.mtime_s
    assert retrieved.mtime_ns == sample_entry.mtime_ns
    assert retrieved.dev == sample_entry.dev
    assert retrieved.ino == sample_entry.ino
    assert retrieved.mode == sample_entry.mode
    assert retrieved.uid == sample_entry.uid
    assert retrieved.gid == sample_entry.gid
    assert retrieved.file_size == sample_entry.file_size
    assert retrieved.sha1 == sample_entry.sha1
    assert retrieved.flags == sample_entry.flags
    assert retrieved.path == sample_entry.path
    assert retrieved.stage == 0


def test_padding_boundary_conditions():
    """
    Test entries with paths of varying lengths so that (62 + len(path)) % 8
    takes all possible remainder values (0 through 7).
    Total entry length must always be a multiple of 8, with 1 to 8 null bytes.
    """
    for length in range(1, 20):
        path = "x" * length
        entry = IndexEntry(
            ctime_s=0,
            ctime_ns=0,
            mtime_s=0,
            mtime_ns=0,
            dev=0,
            ino=0,
            mode=0o100644,
            uid=0,
            gid=0,
            file_size=0,
            sha1="0000000000000000000000000000000000000000",
            flags=len(path),
            path=path,
        )
        idx = Index()
        idx.add(entry)
        data = idx.to_bytes()

        # Total data length: 12 (header) + entry_size + 20 (trailer)
        entry_size = len(data) - 32
        assert entry_size % 8 == 0
        assert entry_size >= 62 + length + 1  # at least 1 null byte

        parsed = Index.from_bytes(data)
        assert path in parsed.entries


def test_entries_sorted_by_raw_bytes():
    idx = Index()
    names = ["c.txt", "a.txt", "b/sub.txt", "A.txt", "b.txt"]
    for name in names:
        idx.add(
            IndexEntry(
                ctime_s=0,
                ctime_ns=0,
                mtime_s=0,
                mtime_ns=0,
                dev=0,
                ino=0,
                mode=0o100644,
                uid=0,
                gid=0,
                file_size=0,
                sha1="1111111111111111111111111111111111111111",
                flags=len(name),
                path=name,
            )
        )

    data = idx.to_bytes()
    parsed = Index.from_bytes(data)

    # In ASCII order: "A.txt" < "a.txt" < "b.txt" < "b/sub.txt" < "c.txt"
    expected_order = sorted(names, key=lambda p: p.encode("utf-8"))
    assert list(parsed.entries.keys()) == expected_order


def test_index_entry_from_stat(tmp_path: Path):
    file_path = tmp_path / "script.sh"
    file_path.write_bytes(b"#!/bin/sh\necho hi\n")
    os.chmod(file_path, 0o755)

    st = file_path.stat()
    entry = IndexEntry.from_stat("script.sh", "abcdef1234567890abcdef1234567890abcdef12", st)

    assert entry.path == "script.sh"
    assert entry.mode == 0o100755  # Executable mode recognized
    assert entry.file_size == len(b"#!/bin/sh\necho hi\n")
    assert entry.sha1 == "abcdef1234567890abcdef1234567890abcdef12"


def test_corrupt_index_checksum():
    idx = Index()
    data = bytearray(idx.to_bytes())
    # Tamper with header
    data[11] ^= 0xFF

    with pytest.raises(IndexCorruptError, match="checksum mismatch"):
        Index.from_bytes(bytes(data))


def test_corrupt_index_signature():
    idx = Index()
    data = bytearray(idx.to_bytes())
    data[:4] = b"NOPE"
    # Fix checksum so signature check is reached
    data[-20:] = hashlib.sha1(data[:-20]).digest()

    with pytest.raises(IndexCorruptError, match="Invalid index signature"):
        Index.from_bytes(bytes(data))


def test_unsupported_index_version():
    idx = Index()
    data = bytearray(idx.to_bytes())
    data[7] = 3  # Version 3
    data[-20:] = hashlib.sha1(data[:-20]).digest()

    with pytest.raises(IndexCorruptError, match="Unsupported index version"):
        Index.from_bytes(bytes(data))


def test_truncated_index_data():
    with pytest.raises(IndexCorruptError, match="Index data truncated"):
        Index.from_bytes(b"DIRC")


def test_lockfile_atomic_write_and_read(tmp_path: Path):
    idx = Index()
    idx.add(
        IndexEntry(
            ctime_s=100,
            ctime_ns=0,
            mtime_s=100,
            mtime_ns=0,
            dev=1,
            ino=1,
            mode=0o100644,
            uid=0,
            gid=0,
            file_size=5,
            sha1="4b825dc642cb6eb9a060e54bf8d69288fbee4904",
            flags=len("a.txt"),
            path="a.txt",
        )
    )

    idx.write_to(tmp_path)
    index_file = tmp_path / ".pygit" / "index"
    assert index_file.is_file()

    read_back = Index.read_from(tmp_path)
    assert len(read_back.entries) == 1
    assert "a.txt" in read_back.entries
