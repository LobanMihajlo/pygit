import argparse
import os
from pathlib import Path
import pytest

from pygit.core.commands.add import AddCommand
from pygit.core.commands.init import InitCommand
from pygit.core.index import Index
from pygit.storage.fs import atomic_write, write_all
from pygit.storage.objects import hash_object, read_object, write_object


def test_short_write_does_not_leave_a_corrupt_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    os.write may legally accept only part of the buffer. write_all keeps writing the
    rest, so every short write is completed: add succeeds, and the index and the blob
    hold exactly the file's content, never a truncated prefix.
    """
    monkeypatch.chdir(tmp_path)
    InitCommand.run(argparse.Namespace(directory="."))
    content = b"hello world\n" * 50
    (tmp_path / "f.txt").write_bytes(content)

    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: max(1, len(data) // 2)])

    monkeypatch.setattr(os, "write", short_write)
    try:
        assert AddCommand.run(argparse.Namespace(paths=["."])) == 0
    finally:
        monkeypatch.setattr(os, "write", real_write)

    entries = Index.read_from(tmp_path).entries  # must not raise IndexCorruptError
    blob_sha = hash_object("blob", content)[0]
    assert [(path, e.sha1, e.file_size) for path, e in entries.items()] == [("f.txt", blob_sha, len(content))]
    assert read_object(tmp_path, blob_sha) == ("blob", content)


def test_short_write_completes_object_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verify that write_object successfully loops across short writes and produces
    a fully valid object that passes read_object SHA-1 verification.
    """
    monkeypatch.chdir(tmp_path)
    InitCommand.run(argparse.Namespace(directory="."))

    real_write = os.write

    def short_write(fd, data):
        # Write only 3 bytes at a time
        return real_write(fd, data[: min(3, len(data))])

    payload = b"large test payload for object write resilience " * 100

    monkeypatch.setattr(os, "write", short_write)
    try:
        sha = write_object(tmp_path, "blob", payload)
    finally:
        monkeypatch.setattr(os, "write", real_write)

    obj_type, read_payload = read_object(tmp_path, sha)
    assert obj_type == "blob"
    assert read_payload == payload


def test_short_write_completes_atomic_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verify that atomic_write successfully handles short writes.
    """
    target = tmp_path / "atomic_target.bin"
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: max(1, len(data) // 3)])

    data = b"atomic write resilient data " * 50

    monkeypatch.setattr(os, "write", short_write)
    try:
        atomic_write(target, data)
    finally:
        monkeypatch.setattr(os, "write", real_write)

    assert target.read_bytes() == data


def test_write_all_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Direct unit test for write_all helper: handles chunked writes and detects 0-byte writes.
    """
    test_file = tmp_path / "test_write_all.bin"
    fd = os.open(str(test_file), os.O_CREAT | os.O_WRONLY)
    try:
        write_all(fd, b"hello world")
    finally:
        os.close(fd)

    assert test_file.read_bytes() == b"hello world"

    # Test error on 0 bytes written
    def zero_write(fd, data):
        return 0

    monkeypatch.setattr(os, "write", zero_write)
    with pytest.raises(OSError, match="write\\(\\) returned 0 bytes"):
        write_all(9999, b"abc")
