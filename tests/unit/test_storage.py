"""
Unit tests for storage utilities, object store, and repository initialization.
"""

import hashlib
import io
import os
import shutil
import tempfile
import zlib
from pathlib import Path

import pytest

from pygit.cli import main
from pygit.storage.fs import atomic_write, fsync_dir, fsync_file
from pygit.storage.objects import (
    CorruptObjectError,
    ObjectNotFoundError,
    get_object_path,
    hash_object,
    read_object,
    write_object,
)


@pytest.fixture
def temp_repo():
    """Create a temporary directory for repository tests."""
    temp_dir = tempfile.mkdtemp()
    yield Path(temp_dir)
    shutil.rmtree(temp_dir, ignore_errors=True)


def test_hash_object_blob():
    data = b"hello pygit world\n"
    sha1, payload = hash_object("blob", data)
    
    expected_payload = b"blob 18\x00hello pygit world\n"
    assert payload == expected_payload
    assert sha1 == hashlib.sha1(expected_payload).hexdigest()


def test_hash_object_invalid_type():
    with pytest.raises(ValueError, match="Invalid object type"):
        hash_object("invalid_type", b"some content")


def test_write_and_read_blob(temp_repo):
    # Initialize basic pygit directory structure
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)

    data = b"simple file content"
    sha1 = write_object(temp_repo, "blob", data)

    # Verify file is located at .pygit/objects/<2>/<38>
    obj_path = get_object_path(temp_repo, sha1)
    assert obj_path.is_file()
    assert obj_path.parent.name == sha1[:2]
    assert obj_path.name == sha1[2:]

    # Read back and verify
    obj_type, content = read_object(temp_repo, sha1)
    assert obj_type == "blob"
    assert content == data


def test_write_and_read_tree_and_commit(temp_repo):
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)

    tree_data = b"100644 file.txt\x00" + b"\x01" * 20
    tree_sha = write_object(temp_repo, "tree", tree_data)
    t_type, t_content = read_object(temp_repo, tree_sha)
    assert t_type == "tree"
    assert t_content == tree_data

    commit_data = f"tree {tree_sha}\nauthor Test <t@example.com> 0 +0000\n\nInit\n".encode("utf-8")
    commit_sha = write_object(temp_repo, "commit", commit_data)
    c_type, c_content = read_object(temp_repo, commit_sha)
    assert c_type == "commit"
    assert c_content == commit_data


def test_write_object_idempotency(temp_repo):
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    data = b"content to be written multiple times"

    sha1 = write_object(temp_repo, "blob", data)
    mtime_1 = get_object_path(temp_repo, sha1).stat().st_mtime_ns

    sha2 = write_object(temp_repo, "blob", data)
    mtime_2 = get_object_path(temp_repo, sha2).stat().st_mtime_ns

    assert sha1 == sha2
    # Ensure second write did not rewrite the file
    assert mtime_1 == mtime_2


def test_read_object_not_found(temp_repo):
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    non_existent_sha = "0" * 40
    with pytest.raises(ObjectNotFoundError):
        read_object(temp_repo, non_existent_sha)


def test_read_corrupt_object_checksum_mismatch(temp_repo):
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    data = b"original data"
    sha1 = write_object(temp_repo, "blob", data)
    obj_path = get_object_path(temp_repo, sha1)

    # Corrupt the compressed payload on disk with different data that still decompresses
    corrupt_payload = b"blob 12\x00tampered dat"
    with open(obj_path, "wb") as f:
        f.write(zlib.compress(corrupt_payload))

    with pytest.raises(CorruptObjectError, match="Object SHA-1 mismatch"):
        read_object(temp_repo, sha1)


def test_read_corrupt_object_invalid_zlib(temp_repo):
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    sha1 = write_object(temp_repo, "blob", b"valid")
    obj_path = get_object_path(temp_repo, sha1)

    # Overwrite with garbage bytes
    with open(obj_path, "wb") as f:
        f.write(b"garbage not zlib")

    with pytest.raises(CorruptObjectError, match="Failed to read/decompress"):
        read_object(temp_repo, sha1)


def test_atomic_write(temp_repo):
    target = temp_repo / "subdir" / "test_file.txt"
    content = b"atomic data content"
    atomic_write(target, content)

    assert target.is_file()
    assert target.read_bytes() == content


def test_pygit_init_fresh_and_reinit(temp_repo, capsys):
    target_repo = temp_repo / "new_repo"

    # Fresh init
    ret = main(["init", str(target_repo)])
    assert ret == 0
    captured = capsys.readouterr()
    expected_path = f"{(target_repo / '.pygit').resolve().as_posix()}/"
    assert f"Initialized empty PyGit repository in {expected_path}" in captured.out

    pygit_dir = target_repo / ".pygit"
    assert (pygit_dir / "objects").is_dir()
    assert (pygit_dir / "refs" / "heads").is_dir()
    head_file = pygit_dir / "HEAD"
    assert head_file.is_file()
    assert head_file.read_text() == "ref: refs/heads/main\n"

    # Reinit
    ret_reinit = main(["init", str(target_repo)])
    assert ret_reinit == 0
    captured_reinit = capsys.readouterr()
    assert f"Reinitialized existing PyGit repository in {expected_path}" in captured_reinit.out
    # Ensure HEAD content wasn't altered
    assert head_file.read_text() == "ref: refs/heads/main\n"
