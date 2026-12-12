"""
Unit tests for Git Index version 2 binary engine (DD Section 3.4 & 3.5.3).
"""

import hashlib
import os
from pathlib import Path
import stat
import subprocess
from typing import Optional

import pytest

from pygit.cli import main
from pygit.core.index import (
    MODE_EXECUTABLE,
    MODE_REGULAR,
    MODE_SYMLINK,
    Index,
    IndexCorruptError,
    IndexEntry,
    Version,
    git_mode_from_stat,
    update_index,
)
from pygit.storage.lockfile import LockExistsError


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


def _blob_sha(content: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(content)).encode() + b"\x00" + content).hexdigest()


def test_multi_stage_index_roundtrip():
    idx = Index()
    sha_base = _blob_sha(b"base version content\n")
    sha_ours = _blob_sha(b"our version content\n")
    sha_theirs = _blob_sha(b"their version content\n")

    idx.set_conflict("conflict.txt", {1: Version(MODE_REGULAR, sha_base), 2: Version(MODE_REGULAR, sha_ours), 3: Version(MODE_REGULAR, sha_theirs)})
    assert idx.has_conflicts()
    assert len(idx.all_entries()) == 3

    # A conflicted path has no merged (stage 0) entry: it is not in `entries`/`get`,
    # only reachable through the explicit conflict API.
    assert "conflict.txt" not in idx.entries
    assert idx.get("conflict.txt") is None
    assert idx.unmerged_paths() == ["conflict.txt"]
    assert idx.all_paths() == {"conflict.txt"}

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

    idx.set_conflict("file.txt", {1: Version(MODE_REGULAR, sha_base), 2: Version(MODE_REGULAR, sha_ours), 3: Version(MODE_REGULAR, sha_theirs)})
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
    idx.set_conflict("added_both.txt", {2: Version(MODE_REGULAR, sha_ours), 3: Version(MODE_REGULAR, sha_theirs)})
    assert idx.has_conflicts()
    assert len(idx.conflicts()["added_both.txt"]) == 2
    assert idx.get_stage("added_both.txt", 1) is None
    assert idx.get_stage("added_both.txt", 2).sha1 == sha_ours
    assert idx.get_stage("added_both.txt", 3).sha1 == sha_theirs
    assert idx.get("added_both.txt") is None

    # 2. Modify/Delete conflict (ours modified, theirs deleted)
    sha_base = _blob_sha(b"original base content\n")
    sha_mod = _blob_sha(b"ours modified content\n")
    idx.set_conflict("mod_del.txt", {1: Version(MODE_REGULAR, sha_base), 2: Version(MODE_REGULAR, sha_mod)})
    assert len(idx.conflicts()["mod_del.txt"]) == 2
    assert idx.get_stage("mod_del.txt", 1).sha1 == sha_base
    assert idx.get_stage("mod_del.txt", 2).sha1 == sha_mod
    assert idx.get_stage("mod_del.txt", 3) is None
    assert idx.get("mod_del.txt") is None
    assert idx.unmerged_paths() == ["added_both.txt", "mod_del.txt"]

    # Binary roundtrip preserves both partial conflicts
    data = idx.to_bytes()
    parsed = Index.from_bytes(data)
    assert set(parsed.conflicts()["added_both.txt"].keys()) == {2, 3}
    assert set(parsed.conflicts()["mod_del.txt"].keys()) == {1, 2}


def test_index_remove_resolves_conflict_for_deletion():
    """Resolving a conflict by deleting the file (pygit rm) removes all conflict stages."""
    idx = Index()
    idx.set_conflict("del_conflict.txt", {1: Version(MODE_REGULAR, _blob_sha(b"base\n")), 2: Version(MODE_REGULAR, _blob_sha(b"ours\n"))})
    assert idx.has_conflicts()
    assert "del_conflict.txt" in idx.all_paths()

    idx.remove("del_conflict.txt")
    assert not idx.has_conflicts()
    assert "del_conflict.txt" not in idx.all_paths()
    assert len(idx.all_entries()) == 0


# --- File/directory rule: the index must always describe a valid tree ----------

def test_add_file_under_existing_file_path_removes_the_file():
    """Adding 'lib/mod.py' removes a file entry 'lib' (a tree cannot have both)."""
    idx = Index()
    idx.add(IndexEntry.for_conflict("lib", _blob_sha(b"x"), stage=0))
    idx.add(IndexEntry.for_conflict("lib/mod.py", _blob_sha(b"y"), stage=0))
    assert idx.all_paths() == {"lib/mod.py"}


def test_add_file_over_existing_directory_removes_everything_under_it():
    idx = Index()
    idx.add(IndexEntry.for_conflict("lib/a.py", _blob_sha(b"a"), stage=0))
    idx.add(IndexEntry.for_conflict("lib/sub/b.py", _blob_sha(b"b"), stage=0))
    idx.add(IndexEntry.for_conflict("libx.py", _blob_sha(b"c"), stage=0))  # shares a prefix, not a dir
    idx.add(IndexEntry.for_conflict("lib", _blob_sha(b"d"), stage=0))
    assert idx.all_paths() == {"lib", "libx.py"}


def test_set_conflict_keeps_each_stage_mode():
    """Each stage keeps its version's mode and sha."""
    idx = Index()
    base, ours, theirs = _blob_sha(b"b"), _blob_sha(b"o"), _blob_sha(b"t")

    idx.set_conflict("p", {1: Version(MODE_REGULAR, base), 2: Version(MODE_SYMLINK, ours), 3: Version(MODE_EXECUTABLE, theirs)})

    assert [(e.stage, e.mode, e.sha1) for e in idx.all_entries()] == [
        (1, MODE_REGULAR, base), (2, MODE_SYMLINK, ours), (3, MODE_EXECUTABLE, theirs),
    ]


def test_set_conflict_drops_the_stages_it_is_not_given():
    """The new stages replace every entry of the path: a stage the path held before and
    the new conflict lacks (here the base) does not stay behind."""
    idx = Index()
    idx.set_conflict("p", {1: Version(MODE_REGULAR, _blob_sha(b"b")), 2: Version(MODE_REGULAR, _blob_sha(b"o"))})
    ours, theirs = _blob_sha(b"o2"), _blob_sha(b"t2")

    idx.set_conflict("p", {2: Version(MODE_REGULAR, ours), 3: Version(MODE_REGULAR, theirs)})

    assert [(e.stage, e.sha1) for e in idx.all_entries()] == [(2, ours), (3, theirs)]


def test_directory_file_rule_also_removes_conflicted_paths():
    """The D/F rule applies to all stages: a conflicted file 'a' is removed by adding 'a/b'."""
    idx = Index()
    idx.set_conflict("a", {2: Version(MODE_REGULAR, _blob_sha(b"o")), 3: Version(MODE_REGULAR, _blob_sha(b"t"))})
    idx.add(IndexEntry.for_conflict("a/b", _blob_sha(b"x"), stage=0))
    assert idx.all_paths() == {"a/b"}
    assert not idx.has_conflicts()


# --- from_bytes rejects malformed indexes even when the checksum is valid ----------

def _entry_record(path: str, stage: int = 0) -> bytes:
    """The serialized bytes of exactly one entry (header and trailer stripped)."""
    idx = Index()
    idx.add(IndexEntry.for_conflict(path, _blob_sha(path.encode("utf-8", "surrogateescape")), stage=stage))
    return idx.to_bytes()[12:-20]


def _index_bytes(*records: bytes, count: Optional[int] = None) -> bytes:
    """Assemble entry records in the given order into an index with a VALID checksum.
    The header counts the records, unless `count` says otherwise."""
    count = len(records) if count is None else count
    body = b"DIRC" + (2).to_bytes(4, "big") + count.to_bytes(4, "big") + b"".join(records)
    return body + hashlib.sha1(body).digest()


FLAGS_OFFSET = 60  # 10 x 4-byte stat fields + 20-byte SHA-1, then 2 bytes of flags


def _with_flags(record: bytes, flags: int) -> bytes:
    return record[:FLAGS_OFFSET] + flags.to_bytes(2, "big") + record[FLAGS_OFFSET + 2:]


def test_from_bytes_accepts_well_formed_conflict_entries():
    data = _index_bytes(_entry_record("a.txt"), _entry_record("c.txt", 1), _entry_record("c.txt", 2))
    assert Index.from_bytes(data).unmerged_paths() == ["c.txt"]


ENTRY_PATH_START = 62  # the fixed part of an entry: 10 stat fields, SHA-1, flags


@pytest.mark.parametrize(
    "records, count, message",
    [
        ([_entry_record("a.txt"), _entry_record("a.txt")], None,
         "Index entries out of order or duplicated at 'a.txt' (stage 0)"),
        ([_entry_record("b.txt"), _entry_record("a.txt")], None,
         "Index entries out of order or duplicated at 'a.txt' (stage 0)"),
        ([_entry_record("c.txt", 2), _entry_record("c.txt", 1)], None,
         "Index entries out of order or duplicated at 'c.txt' (stage 1)"),
        ([_entry_record("c.txt", 0), _entry_record("c.txt", 2)], None,
         "Index entry 'c.txt' has stage 0 together with conflict stages"),
        ([_with_flags(_entry_record("a.txt"), 4)], None,
         "Index entry 'a.txt': name length in flags does not match the path"),
        ([_with_flags(_entry_record("a.txt"), 0x4000 | 5)], None,
         "Index entry 'a.txt' uses extended flags, not allowed in index v2"),
        ([_entry_record("../x")], None, "Index entry has an unsafe path '../x'"),
        ([_entry_record("a/../b")], None, "Index entry has an unsafe path 'a/../b'"),
        ([_entry_record("/abs")], None, "Index entry has an unsafe path '/abs'"),
        ([_entry_record("a//b")], None, "Index entry has an unsafe path 'a//b'"),
        ([_entry_record(".pygit/config")], None, "Index entry has an unsafe path '.pygit/config'"),
        ([_entry_record("sub/.Git/hooks")], None, "Index entry has an unsafe path 'sub/.Git/hooks'"),
        # the header counts 2 entries, 1 is present: the second would start at offset
        # 12 + 72 (the first entry, padded), where only the trailer is left
        ([_entry_record("a.txt")], 2, "Index corrupted: unexpected EOF reading entry at offset 84"),
        # the path runs to the end of the entries with no NUL byte to end it
        ([_entry_record("a.txt")[:ENTRY_PATH_START + len("a.txt")]], None,
         "Index corrupted: missing null-byte delimiter for path at offset 12"),
    ],
    ids=["duplicate", "unsorted_paths", "unsorted_stages", "stage0_with_stage2",
         "wrong_name_length", "extended_flag",
         "dotdot", "dotdot_inside", "absolute", "empty_component", "pygit_dir", "git_dir_any_case",
         "count_beyond_the_entries", "path_without_its_null_byte"],
)
def test_from_bytes_rejects_malformed_entries_with_valid_checksum(records, count, message):
    """
    A valid checksum only says the file is what its writer wrote; each check of the
    entries still names its own cause. Without the count and NUL checks, Python's
    own error (a struct buffer too short, a path running into the trailer) would
    reach the user instead.
    """
    with pytest.raises(IndexCorruptError) as exc_info:
        Index.from_bytes(_index_bytes(*records, count=count))

    assert str(exc_info.value) == message


def test_a_path_that_is_not_utf8_is_read_and_written_back_unchanged():
    """git allows any bytes in a path (DD 3.4): the entry is read without loss and
    written back as the same bytes."""
    data = _index_bytes(_entry_record("cafX").replace(b"cafX", b"caf\xe9"))
    index = Index.from_bytes(data)
    assert [e.path for e in index.all_entries()] == ["caf\udce9"]
    assert index.to_bytes() == data


@pytest.mark.parametrize("path, length", [("abc", 3), ("ünï", 5), ("日本", 6), ("🙂", 4), ("b\udcff", 2)],
                         ids=["ascii", "two_byte", "three_byte", "four_byte", "not_utf8"])
def test_the_name_length_in_the_flags_counts_bytes(path: str, length: int):
    """git reads an entry's name by the length in its flags, in bytes: counted in
    letters, git would read a shorter name (and pygit's own reader would agree)."""
    record = _entry_record(path)
    assert int.from_bytes(record[FLAGS_OFFSET:FLAGS_OFFSET + 2], "big") & 0x0FFF == length


def test_checkout_with_an_unsafe_index_path_deletes_nothing_outside(repo: Path, capsys: pytest.CaptureFixture):
    """checkout -f resets every index path to the target, removing those the target
    does not have: an index entry '../x' would unlink a file next to the repository.
    A crafted index must stop it first."""
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0
    assert main(["commit", "-m", "base", "--author", "A <a@x>", "--date", "1700000000 +0000"]) == 0
    assert main(["branch", "other"]) == 0
    victim = repo.parent / "victim.txt"
    victim.write_text("keep me\n")
    index_path = repo / ".pygit" / "index"
    saved = index_path.read_bytes()
    index_path.write_bytes(_index_bytes(_entry_record("../victim.txt")))
    capsys.readouterr()
    try:
        assert main(["checkout", "-f", "other"]) == 128  # an unusable index is fatal
        assert capsys.readouterr().err == f"fatal: {index_path}: Index entry has an unsafe path '../victim.txt'\n"
        assert victim.read_text() == "keep me\n"
    finally:
        index_path.write_bytes(saved)  # git fsck (run on every test repo) checks the index


# ---------------------------------------------------------------------------
# update_index: read-modify-write under index.lock
# ---------------------------------------------------------------------------

def _file_entry(path: str) -> IndexEntry:
    return IndexEntry.for_conflict(path, _blob_sha(path.encode()), MODE_REGULAR, stage=0)


def _index_with(tmp_path: Path, *paths: str) -> bytes:
    idx = Index()
    for path in paths:
        idx.add(_file_entry(path))
    idx.write_to(tmp_path)
    return (tmp_path / ".pygit" / "index").read_bytes()


def test_update_index_writes_the_mutation_and_returns_its_result(tmp_path: Path):
    _index_with(tmp_path, "a.txt")

    def stage_b(index: Index) -> str:
        index.add(_file_entry("b.txt"))
        return "done"

    assert update_index(tmp_path, stage_b) == "done"
    assert sorted(Index.read_from(tmp_path).entries) == ["a.txt", "b.txt"]
    assert not (tmp_path / ".pygit" / "index.lock").exists()


def test_update_index_creates_the_index_when_there_is_none(tmp_path: Path):
    (tmp_path / ".pygit").mkdir()
    update_index(tmp_path, lambda index: index.add(_file_entry("a.txt")))
    assert sorted(Index.read_from(tmp_path).entries) == ["a.txt"]


def test_update_index_writes_nothing_when_mutate_raises(tmp_path: Path):
    before = _index_with(tmp_path, "a.txt")

    def fail_halfway(index: Index) -> None:
        index.remove("a.txt")
        raise RuntimeError("pathspec did not match")

    with pytest.raises(RuntimeError, match="pathspec did not match"):
        update_index(tmp_path, fail_halfway)
    assert (tmp_path / ".pygit" / "index").read_bytes() == before
    assert not (tmp_path / ".pygit" / "index.lock").exists()


def test_update_index_refuses_to_overwrite_a_corrupt_index(tmp_path: Path):
    corrupt = bytearray(_index_with(tmp_path, "a.txt"))
    corrupt[-1] ^= 0xFF  # break the checksum
    (tmp_path / ".pygit" / "index").write_bytes(bytes(corrupt))

    with pytest.raises(IndexCorruptError, match="checksum mismatch"):
        update_index(tmp_path, lambda index: index.add(_file_entry("b.txt")))
    assert (tmp_path / ".pygit" / "index").read_bytes() == bytes(corrupt)
    assert not (tmp_path / ".pygit" / "index.lock").exists()


def test_update_index_blocks_other_index_updates_until_it_has_written(tmp_path: Path):
    _index_with(tmp_path, "a.txt")

    def stage_b_while_another_command_tries_to_stage_c(index: Index) -> None:
        with pytest.raises(LockExistsError):
            update_index(tmp_path, lambda other: other.add(_file_entry("c.txt")))
        index.add(_file_entry("b.txt"))

    update_index(tmp_path, stage_b_while_another_command_tries_to_stage_c)
    assert sorted(Index.read_from(tmp_path).entries) == ["a.txt", "b.txt"]


def test_update_index_reads_the_index_only_after_taking_the_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Another command's update that lands just before we lock must be in what we read and write."""
    import pygit.core.index as index_module
    from pygit.storage.lockfile import LockFile

    _index_with(tmp_path, "a.txt")

    class OtherUpdateLandsFirst(LockFile):
        def __enter__(self):
            monkeypatch.setattr(index_module, "LockFile", LockFile)  # interleave only once
            update_index(tmp_path, lambda other: other.add(_file_entry("b.txt")))
            return super().__enter__()

    monkeypatch.setattr(index_module, "LockFile", OtherUpdateLandsFirst)
    update_index(tmp_path, lambda index: index.add(_file_entry("c.txt")))
    assert sorted(Index.read_from(tmp_path).entries) == ["a.txt", "b.txt", "c.txt"]


# ---------------------------------------------------------------------------
# Racy git: an edit made in the same timestamp tick as the index write keeps the file's
# size and mtime, so only the "entry mtime >= index mtime" rule reveals it. Rewriting the
# index makes its mtime newer; the entry must then be smudged (size 0) or the edit is
# hidden for good. Native git, reading pygit's index, is the oracle: it trusts the
# stored stat exactly like pygit, so it sees the edit only if the index is honest.
# ---------------------------------------------------------------------------

_TICK_NS = 1_700_000_000 * 10**9  # one fixed timestamp stands for "the same tick"


def _add_in_one_tick(repo: Path, content: bytes) -> None:
    """add f.txt so that the file, its index entry and the index share one mtime."""
    f = repo / "f.txt"
    f.write_bytes(content)
    os.utime(f, ns=(_TICK_NS, _TICK_NS))
    assert main(["add", "f.txt"]) == 0
    os.utime(repo / ".pygit" / "index", ns=(_TICK_NS, _TICK_NS))


def _edit_in_the_same_tick(repo: Path, content: bytes) -> None:
    f = repo / "f.txt"
    assert len(content) == f.stat().st_size
    f.write_bytes(content)
    os.utime(f, ns=(_TICK_NS, _TICK_NS))


def _git_unstaged(repo: Path) -> str:
    """Files git sees as changed in the worktree. core.trustctime=false: git then judges an
    entry by its size and mtime only, as pygit does; the ctime that a real write sets (and
    os.utime cannot) would otherwise reveal some edits to git by the clock, not by the index."""
    git = ["git", "--git-dir", str(repo / ".pygit"), "--work-tree", str(repo), "-c", "core.trustctime=false"]
    return subprocess.run(git + ["diff", "--name-only"], capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize(
    "rewrite",
    [["add", "g.txt"], ["checkout", "-b", "other", "HEAD"]],
    ids=["add_of_another_file", "checkout_new_branch_at_a_start_point"],  # without one, the index is not written
)
def test_racy_edit_stays_visible_after_the_index_is_rewritten(
    repo_with_commit: tuple[Path, str], capsysbinary, rewrite: list[str]
):
    repo, _ = repo_with_commit
    _add_in_one_tick(repo, b"staged\n")
    _edit_in_the_same_tick(repo, b"edited\n")
    (repo / "g.txt").write_bytes(b"g\n")

    assert main(rewrite) == 0

    assert _git_unstaged(repo) == "f.txt\n"
    capsysbinary.readouterr()
    assert main(["diff"]) == 0
    assert capsysbinary.readouterr().out == (
        b"diff --git a/f.txt b/f.txt\n"
        b"index 19d9cc8..7663aa7 100644\n"
        b"--- a/f.txt\n"
        b"+++ b/f.txt\n"
        b"@@ -1 +1 @@\n"
        b"-staged\n"
        b"+edited\n"
    )
    assert Index.read_from(repo).entries["f.txt"].file_size == 0  # git's smudge marker


def test_racy_edit_within_the_second_of_the_index_stays_visible_to_git(repo_with_commit: tuple[Path, str]):
    """
    git compares modification times in whole seconds (its default build ignores the
    nanoseconds), so for git an entry is racy when its second is not older than the
    index's second, even if the entry is 0.4 s older than the index. pygit must smudge
    such an entry too, or git, reading pygit's index, trusts it and misses the edit.
    """
    repo, _ = repo_with_commit
    f, index = repo / "f.txt", repo / ".pygit" / "index"
    f.write_bytes(b"staged\n")
    os.utime(f, ns=(_TICK_NS + 100_000_000, _TICK_NS + 100_000_000))  # second S + 0.1 s
    assert main(["add", "f.txt"]) == 0
    os.utime(index, ns=(_TICK_NS + 500_000_000, _TICK_NS + 500_000_000))  # S + 0.5 s
    f.write_bytes(b"edited\n")  # same size, same second S as the entry
    os.utime(f, ns=(_TICK_NS + 900_000_000, _TICK_NS + 900_000_000))
    (repo / "g.txt").write_bytes(b"g\n")

    assert main(["add", "g.txt"]) == 0  # rewrites the index, now in a later second

    assert _git_unstaged(repo) == "f.txt\n"
    assert Index.read_from(repo).entries["f.txt"].file_size == 0


def test_racy_but_unchanged_entry_keeps_its_size(repo_with_commit: tuple[Path, str]):
    """Only a changed file is smudged: an unchanged one keeps its stat, so it is not
    re-hashed by every later command."""
    repo, _ = repo_with_commit
    _add_in_one_tick(repo, b"staged\n")
    (repo / "g.txt").write_bytes(b"g\n")

    assert main(["add", "g.txt"]) == 0

    assert Index.read_from(repo).entries["f.txt"].file_size == len(b"staged\n")
    assert _git_unstaged(repo) == ""


# ---------------------------------------------------------------------------
# Extensions: <4-byte signature><4-byte size><data> after the entries, before the
# trailer. Optional ones (A-Z first) are skipped; required ones are refused.
# ---------------------------------------------------------------------------

def _with_tail(tail: bytes) -> bytes:
    """A one-entry index with `tail` between the entries and the trailer, checksummed."""
    idx = Index()
    idx.add(_file_entry("f"))
    body = idx.to_bytes()[:-20] + tail
    return body + hashlib.sha1(body).digest()


def _extension(signature: bytes, payload: bytes) -> bytes:
    return signature + len(payload).to_bytes(4, "big") + payload


@pytest.mark.parametrize(
    "tail",
    [_extension(b"TREE", b"\x00" * 10), _extension(b"ABCD", b""), _extension(b"TREE", b"x") + _extension(b"REUC", b"yz")],
    ids=["tree", "unknown_optional", "two_optional"],
)
def test_index_skips_optional_extensions(tail: bytes):
    assert list(Index.from_bytes(_with_tail(tail)).entries) == ["f"]


@pytest.mark.parametrize("signature", [b"link", b"sdir", b"abcd"], ids=["split_index", "sparse_index", "unknown"])
def test_index_refuses_a_required_extension(signature: bytes):
    """link and sdir change what the entries mean; pygit implements neither."""
    with pytest.raises(IndexCorruptError, match=f"^Index uses the {signature!r} extension, which pygit does not support$"):
        Index.from_bytes(_with_tail(_extension(signature, b"\x00" * 20)))


@pytest.mark.parametrize(
    "tail, message",
    [
        (b"\x01\x02\x03", "^Index corrupted: 3 stray bytes after the entries$"),
        (b"ABCD" + (1000).to_bytes(4, "big") + b"x", r"^Index corrupted: extension b'ABCD' runs past the end of the index$"),
    ],
    ids=["stray_bytes", "size_past_the_end"],
)
def test_index_refuses_bytes_that_are_not_a_whole_extension(tail: bytes, message: str):
    with pytest.raises(IndexCorruptError, match=message):
        Index.from_bytes(_with_tail(tail))


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
@pytest.mark.parametrize("args", [["add", "f.txt"], ["diff", "--cached"]], ids=["under_its_lock", "without_a_lock"])
def test_an_index_that_cannot_be_read_is_fatal_and_named(repo: Path, capsys: pytest.CaptureFixture, args: list):
    """
    A read error is not "no index": the command stops (128) and the message names the
    file and the cause, whether the index is read under index.lock (add) or without it
    (diff). Nothing is written: the index keeps its bytes and no lock is left.
    """
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    (repo / "f.txt").write_text("changed\n")
    index = repo / ".pygit" / "index"
    before = index.read_bytes()
    index.chmod(0o000)
    capsys.readouterr()

    try:
        code = main(args)
    finally:
        index.chmod(0o644)

    assert code == 128
    assert capsys.readouterr().err == f"fatal: [Errno 13] Permission denied: '{index}'\n"
    assert index.read_bytes() == before
    assert not (repo / ".pygit" / "index.lock").exists()
