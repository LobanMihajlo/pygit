"""
Unit tests for Git Index version 2 binary engine (DD Section 3.4 & 3.5.3).
"""

import hashlib
import os
from pathlib import Path
import stat

import pytest

from pygit.core.index import (
    MODE_EXECUTABLE,
    MODE_REGULAR,
    MODE_SYMLINK,
    Index,
    IndexCorruptError,
    IndexEntry,
    git_mode_from_stat,
)


@pytest.mark.parametrize(
    "st_mode, expected",
    [
        (stat.S_IFREG | 0o644, MODE_REGULAR),
        (stat.S_IFREG | 0o755, MODE_EXECUTABLE),
        (stat.S_IFREG | 0o700, MODE_EXECUTABLE),  # owner-only exec still counts
        (stat.S_IFREG | 0o744, MODE_EXECUTABLE),
        (stat.S_IFREG | 0o645, MODE_REGULAR),  # only "others" may execute: git ignores it
        (stat.S_IFREG | 0o654, MODE_REGULAR),  # only "group" may execute: git ignores it
        (stat.S_IFREG | 0o600, MODE_REGULAR),
        (stat.S_IFLNK | 0o777, MODE_SYMLINK),
    ],
)
def test_git_mode_from_stat_uses_owner_exec_bit_only(st_mode: int, expected: int):
    """Git records 100755 iff the owner execute bit (S_IXUSR) is set; symlinks are 120000."""
    assert git_mode_from_stat(st_mode) == expected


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


def _blob_sha(content: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\x00" + content).hexdigest()


def test_multi_stage_index_roundtrip():
    idx = Index()
    sha_base = _blob_sha(b"base version content\n")
    sha_ours = _blob_sha(b"our version content\n")
    sha_theirs = _blob_sha(b"their version content\n")

    idx.set_conflict("conflict.txt", base_sha=sha_base, ours_sha=sha_ours, theirs_sha=sha_theirs)
    assert idx.has_conflicts()
    assert len(idx.all_entries()) == 3
    assert "conflict.txt" in idx.entries

    # Dominant entry in idx.entries is stage 2 (ours)
    dominant = idx.get("conflict.txt")
    assert dominant is not None
    assert dominant.stage == 2
    assert dominant.sha1 == sha_ours

    # Stage specific retrievals
    assert idx.get_stage("conflict.txt", 1).sha1 == sha_base
    assert idx.get_stage("conflict.txt", 2).sha1 == sha_ours
    assert idx.get_stage("conflict.txt", 3).sha1 == sha_theirs

    # Binary roundtrip
    data = idx.to_bytes()
    parsed = Index.from_bytes(data)

    assert parsed.has_conflicts()
    assert len(parsed.all_entries()) == 3
    conflicts = parsed.conflicts()
    assert "conflict.txt" in conflicts
    assert set(conflicts["conflict.txt"].keys()) == {1, 2, 3}
    assert conflicts["conflict.txt"][1].sha1 == sha_base
    assert conflicts["conflict.txt"][2].sha1 == sha_ours
    assert conflicts["conflict.txt"][3].sha1 == sha_theirs


def test_index_add_resolves_conflict():
    idx = Index()
    sha_base = _blob_sha(b"initial base\n")
    sha_ours = _blob_sha(b"local edit\n")
    sha_theirs = _blob_sha(b"remote edit\n")
    resolved_sha = _blob_sha(b"manually resolved edit\n")

    idx.set_conflict(
        "file.txt",
        base_sha=sha_base,
        ours_sha=sha_ours,
        theirs_sha=sha_theirs,
    )
    assert idx.has_conflicts()
    assert len(idx.all_entries()) == 3

    # Resolve by adding normal stage 0 entry
    idx.add(IndexEntry.for_conflict("file.txt", resolved_sha, stage=0))

    assert not idx.has_conflicts()
    assert len(idx.all_entries()) == 1
    assert idx.get("file.txt").stage == 0
    assert idx.get("file.txt").sha1 == resolved_sha
    assert idx.get_stage("file.txt", 1) is None
    assert idx.get_stage("file.txt", 2) is None
    assert idx.get_stage("file.txt", 3) is None


def test_partial_conflict_stages_add_add_and_modify_delete():
    """
    Test 2-stage conflict scenarios:
      - Add/Add conflict: only stage 2 (ours) and stage 3 (theirs), no ancestor (stage 1).
      - Modify/Delete conflict: only stage 1 (base) and stage 2 (ours), no remote (stage 3).
    """
    idx = Index()
    sha_ours = _blob_sha(b"new file on ours\n")
    sha_theirs = _blob_sha(b"new file on theirs\n")

    # 1. Add/Add conflict
    idx.set_conflict("added_both.txt", ours_sha=sha_ours, theirs_sha=sha_theirs)
    assert idx.has_conflicts()
    assert len(idx.conflicts()["added_both.txt"]) == 2
    assert idx.get_stage("added_both.txt", 1) is None
    assert idx.get_stage("added_both.txt", 2).sha1 == sha_ours
    assert idx.get_stage("added_both.txt", 3).sha1 == sha_theirs
    # Dominant entry picks stage 2 (ours)
    assert idx.get("added_both.txt").stage == 2

    # 2. Modify/Delete conflict (ours modified, theirs deleted)
    sha_base = _blob_sha(b"original base content\n")
    sha_mod = _blob_sha(b"ours modified content\n")
    idx.set_conflict("mod_del.txt", base_sha=sha_base, ours_sha=sha_mod)
    assert len(idx.conflicts()["mod_del.txt"]) == 2
    assert idx.get_stage("mod_del.txt", 1).sha1 == sha_base
    assert idx.get_stage("mod_del.txt", 2).sha1 == sha_mod
    assert idx.get_stage("mod_del.txt", 3) is None
    assert idx.get("mod_del.txt").stage == 2

    # Binary roundtrip preserves both partial conflicts
    data = idx.to_bytes()
    parsed = Index.from_bytes(data)
    assert set(parsed.conflicts()["added_both.txt"].keys()) == {2, 3}
    assert set(parsed.conflicts()["mod_del.txt"].keys()) == {1, 2}


def test_index_remove_resolves_conflict_for_deletion():
    """Resolving a conflict by deleting the file (pygit rm) removes all conflict stages."""
    idx = Index()
    idx.set_conflict(
        "del_conflict.txt",
        base_sha=_blob_sha(b"base\n"),
        ours_sha=_blob_sha(b"ours\n"),
    )
    assert idx.has_conflicts()
    assert "del_conflict.txt" in idx.entries

    idx.remove("del_conflict.txt")
    assert not idx.has_conflicts()
    assert "del_conflict.txt" not in idx.entries
    assert len(idx.all_entries()) == 0


def test_build_tree_raises_on_conflict(tmp_path: Path):
    from pygit.core.tree import build_tree_from_index

    idx = Index()
    sha_ours = _blob_sha(b"ours\n")
    sha_theirs = _blob_sha(b"theirs\n")
    idx.set_conflict("conflict.txt", ours_sha=sha_ours, theirs_sha=sha_theirs)
    with pytest.raises(ValueError, match="unmerged index entries"):
        build_tree_from_index(tmp_path, idx)
