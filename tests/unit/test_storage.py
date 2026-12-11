"""
Unit tests for storage utilities, object store, and repository initialization.
"""

import hashlib
import time
import zlib
from pathlib import Path

import pytest

from pygit.cli import main
import errno
import os
import stat
import subprocess

from pygit.storage.fs import atomic_write, remove_empty_parents, write_file
from pygit.storage.objects import (
    CorruptObjectError,
    ObjectNotFoundError,
    ObjectReadError,
    get_object_path,
    hash_object,
    read_object,
    write_object,
)


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    """An empty directory for repository tests (tmp_path, so the teardown check sees its repository)."""
    return tmp_path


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
    inode_1 = get_object_path(temp_repo, sha1).stat().st_ino

    sha2 = write_object(temp_repo, "blob", data)
    inode_2 = get_object_path(temp_repo, sha2).stat().st_ino

    assert sha1 == sha2
    # The second write did not replace the file (a rewrite would create a new inode)
    assert inode_1 == inode_2


def test_write_object_refreshes_the_mtime_of_an_existing_object(temp_repo):
    """Freshen (DD 4.3): writing an object that exists restarts gc's grace period."""
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    sha = write_object(temp_repo, "blob", b"old content\n")
    path = get_object_path(temp_repo, sha)
    month_ago = time.time() - 30 * 24 * 3600
    os.utime(path, (month_ago, month_ago))

    write_object(temp_repo, "blob", b"old content\n")

    assert path.stat().st_mtime > time.time() - 60


def test_read_object_not_found(temp_repo):
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    non_existent_sha = "0" * 40
    path = get_object_path(temp_repo, non_existent_sha)
    with pytest.raises(ObjectNotFoundError, match=f"^Object {non_existent_sha} not found at {path}$"):
        read_object(temp_repo, non_existent_sha)


@pytest.mark.parametrize("obj_type, content", [("tree", b""), ("blob", b"")], ids=["empty_tree", "empty_blob"])
def test_read_object_has_no_built_in_empty_objects(temp_repo, obj_type: str, content: bytes):
    """
    Only objects stored in the repository exist for pygit. git builds the empty tree
    (4b825dc...) in, so a commit or diff can name it unwritten; pygit refuses such a
    repository instead (an intentional divergence, see CLAUDE.md).
    """
    (temp_repo / ".pygit" / "objects").mkdir(parents=True)
    sha = hash_object(obj_type, content)[0]

    with pytest.raises(ObjectNotFoundError, match=f"^Object {sha} not found at "):
        read_object(temp_repo, sha)


def test_read_object_reads_a_large_object_written_by_git(tmp_path: Path):
    """
    read_object reads the file in 64 KB chunks; an object that compresses to several
    chunks must come back whole. Written by git, so the reader is checked against
    an independent writer.
    """
    # 200 KB of hash output: incompressible, so the object file is ~200 KB (4 reads)
    content = b"".join(hashlib.sha256(i.to_bytes(4, "big")).digest() for i in range(6400))
    git_dir = tmp_path / ".pygit"
    subprocess.run(["git", "init", "-q", "--bare", str(git_dir)], check=True)
    sha1 = subprocess.run(
        ["git", "--git-dir", str(git_dir), "hash-object", "-w", "--stdin"],
        input=content, capture_output=True, check=True,
    ).stdout.decode().strip()
    assert get_object_path(tmp_path, sha1).stat().st_size > 3 * 65536

    assert read_object(tmp_path, sha1) == ("blob", content)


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

    with pytest.raises(CorruptObjectError, match=f"^Failed to decompress object {sha1}: "):
        read_object(temp_repo, sha1)


def test_atomic_write(temp_repo):
    target = temp_repo / "subdir" / "test_file.txt"
    content = b"atomic data content"
    atomic_write(target, content)

    assert target.is_file()
    assert target.read_bytes() == content


def test_atomic_write_warns_about_a_temporary_file_it_cannot_remove(temp_repo, monkeypatch, capsys):
    """
    When the rename fails, atomic_write deletes its temporary file and raises the
    rename's error; if the deletion fails too, the file stays and a warning names it.
    """
    import pygit.storage.fs as fs
    target = temp_repo / "f"
    target.write_bytes(b"old")

    def replace(src, dst):
        raise OSError(errno.EIO, "Input/output error")

    def unlink(path):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(fs.os, "replace", replace)
    monkeypatch.setattr(fs.os, "unlink", unlink)

    with pytest.raises(OSError, match=r"^\[Errno 5\] Input/output error$"):
        atomic_write(target, b"new")

    monkeypatch.undo()
    leftovers = [p for p in temp_repo.iterdir() if p.name.startswith("tmp_")]
    assert len(leftovers) == 1
    assert capsys.readouterr().err == f"warning: unable to remove '{leftovers[0]}': Input/output error\n"
    assert target.read_bytes() == b"old"
    leftovers[0].unlink()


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


# --- write_file -----------------------------------------------------------------

@pytest.mark.parametrize(
    "umask, regular_perms, exec_perms",
    [(0o022, 0o644, 0o755), (0o077, 0o600, 0o700), (0o002, 0o664, 0o775)],
    ids=["umask022", "umask077", "umask002"],
)
def test_write_file_permissions_follow_umask_like_git(tmp_path: Path, umask, regular_perms, exec_perms):
    """Files are created 0o666 / 0o777 and the user's umask removes bits, as git does."""
    old_umask = os.umask(umask)
    try:
        write_file(tmp_path / "a.txt", b"a\n", executable=False)
        write_file(tmp_path / "run.sh", b"#!/bin/sh\n", executable=True)
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(os.lstat(tmp_path / "a.txt").st_mode) == regular_perms
    assert stat.S_IMODE(os.lstat(tmp_path / "run.sh").st_mode) == exec_perms
    assert (tmp_path / "a.txt").read_bytes() == b"a\n"


def test_write_file_refuses_an_existing_file(tmp_path: Path):
    """O_EXCL: write_file only creates; replacing is the caller's job (unlink first)."""
    f = tmp_path / "f"
    f.write_bytes(b"old\n")
    with pytest.raises(FileExistsError):
        write_file(f, b"new\n", executable=False)
    assert f.read_bytes() == b"old\n"


@pytest.mark.parametrize("dangling", [False, True], ids=["symlink", "dangling_symlink"])
def test_write_file_never_writes_through_a_symlink(tmp_path: Path, dangling: bool):
    """
    O_CREAT|O_EXCL fails with EEXIST if *anything* is at the path, symlinks included
    (even dangling ones), so a write can never be redirected to the link's target.
    """
    outside = tmp_path / "outside.txt"
    if not dangling:
        outside.write_bytes(b"precious\n")
    (tmp_path / "link").symlink_to(outside)

    with pytest.raises(OSError) as exc:
        write_file(tmp_path / "link", b"overwritten\n", executable=False)

    assert exc.value.errno == errno.EEXIST
    if dangling:
        assert not outside.exists()  # a plain O_CREAT would have created the link target
    else:
        assert outside.read_bytes() == b"precious\n"


# --- remove_empty_parents -------------------------------------------------------

def test_remove_empty_parents_removes_empty_chain_but_not_stop_dir(tmp_path: Path):
    (tmp_path / "a" / "b" / "c").mkdir(parents=True)
    remove_empty_parents(tmp_path / "a" / "b" / "c", tmp_path)
    assert not (tmp_path / "a").exists()
    assert tmp_path.is_dir()


def test_remove_empty_parents_stops_at_first_non_empty_dir(tmp_path: Path):
    (tmp_path / "a" / "b" / "c").mkdir(parents=True)
    (tmp_path / "a" / "keep.txt").write_bytes(b"x")
    remove_empty_parents(tmp_path / "a" / "b" / "c", tmp_path)
    assert not (tmp_path / "a" / "b").exists()
    assert (tmp_path / "a" / "keep.txt").is_file()


def test_remove_empty_parents_never_leaves_stop_dir(tmp_path: Path):
    """A start directory outside stop_dir must not be touched (guards against climbing out)."""
    stop = tmp_path / "repo"
    stop.mkdir()
    outside = tmp_path / "elsewhere" / "empty"
    outside.mkdir(parents=True)
    remove_empty_parents(outside, stop)
    assert outside.is_dir()


def test_remove_empty_parents_accepts_relative_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Mixed relative/absolute arguments must compare equal after normalisation."""
    (tmp_path / "a" / "b").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    remove_empty_parents(Path("a/b"), tmp_path)
    assert not (tmp_path / "a").exists()
    assert tmp_path.is_dir()


def _store_raw(repo: Path, payload: bytes) -> str:
    """Store `payload` (header included) as a loose object under its own SHA-1, so
    the checksum passes and only the header is under test."""
    sha1 = hashlib.sha1(payload).hexdigest()
    path = get_object_path(repo, sha1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zlib.compress(payload))
    return sha1


@pytest.mark.parametrize(("payload", "shown"), [
    pytest.param(b"bogus 3\x00abc", b"bogus 3\x00abc", id="unknown_type"),
    pytest.param(b"blob +3\x00abc", b"blob +3\x00abc", id="signed_size"),
    pytest.param(b"blob  3\x00abc", b"blob  3\x00abc", id="two_spaces"),
    pytest.param(b"blob 3", b"blob 3", id="no_null_byte"),
    pytest.param(b"blob 3\x01abc", b"blob 3\x01abc", id="other_byte_for_the_null"),
    pytest.param(b"\x00blob 3", b"\x00blob 3", id="null_byte_first"),
    # the message shows the first 32 bytes only, however long the object is
    pytest.param(b"blob x" + b"y" * 1000, b"blob x" + b"y" * 26, id="long_object_cut_at_32_bytes"),
])
def test_read_object_refuses_a_bad_header(temp_repo: Path, payload: bytes, shown: bytes):
    sha1 = _store_raw(temp_repo, payload)

    with pytest.raises(CorruptObjectError) as exc_info:
        read_object(temp_repo, sha1)

    assert str(exc_info.value) == f"Corrupt header in object {sha1}: {shown!r}"


def test_read_object_refuses_a_size_that_does_not_match_the_content(temp_repo: Path):
    sha1 = _store_raw(temp_repo, b"blob 4\x00abc")

    with pytest.raises(CorruptObjectError, match=f"^Object {sha1} size mismatch: header specifies 4 bytes, got 3$"):
        read_object(temp_repo, sha1)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_unreadable_object_is_a_read_error_not_corruption(temp_repo: Path):
    sha1 = write_object(temp_repo, "blob", b"fine\n")
    path = get_object_path(temp_repo, sha1)
    path.chmod(0)
    try:
        with pytest.raises(ObjectReadError, match=f"^Cannot read object {sha1}: "):
            read_object(temp_repo, sha1)
    finally:
        path.chmod(0o444)


@pytest.mark.parametrize("sha1", [
    pytest.param("A" * 40, id="uppercase"),
    pytest.param("g" * 40, id="not_hex"),
    pytest.param("a" * 39, id="short"),
    pytest.param("../" + "a" * 37, id="path_in_sha"),
])
def test_object_path_needs_40_lowercase_hex(temp_repo: Path, sha1: str):
    with pytest.raises(ValueError, match="expected 40 lowercase hex characters"):
        get_object_path(temp_repo, sha1)
