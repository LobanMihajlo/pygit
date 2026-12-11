"""
Unit tests for LockFile state mutation primitive (DD Section 4.2).
"""

import os
from pathlib import Path

import pytest

from pygit.storage.lockfile import LockError, LockExistsError, LockFile


@pytest.fixture
def temp_dir(tmp_path: Path) -> Path:
    return tmp_path


def test_lockfile_commit_creates_target(temp_dir: Path):
    target = temp_dir / "index"
    lock_file = temp_dir / "index.lock"

    with LockFile(target) as lock:
        assert lock_file.is_file()
        lock.write(b"new state data")
        lock.commit()

    assert not lock_file.exists()
    assert target.is_file()
    assert target.read_bytes() == b"new state data"


def test_lockfile_commit_overwrites_existing_target(temp_dir: Path):
    target = temp_dir / "refs" / "heads" / "main"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"initial commit sha")

    with LockFile(target) as lock:
        lock.write(b"updated commit sha")
        lock.commit()

    assert not target.with_name("main.lock").exists()
    assert target.read_bytes() == b"updated commit sha"


def test_lockfile_mutual_exclusion(temp_dir: Path):
    target = temp_dir / "HEAD"

    with LockFile(target) as lock1:
        assert target.with_name("HEAD.lock").is_file()
        # Attempting to open a second lock on the same target must fail
        with pytest.raises(LockExistsError) as exc_info:
            with LockFile(target):
                pass
        lock_path = target.resolve().with_name("HEAD.lock")
        assert str(exc_info.value) == (
            f"lock exists: {lock_path}; if pygit is not running, delete the lock file."
        )

        lock1.write(b"ref: refs/heads/main\n")
        lock1.commit()

    assert target.read_bytes() == b"ref: refs/heads/main\n"


def test_lockfile_stale_lock_detection(temp_dir: Path):
    target = temp_dir / "index"
    lock_path = temp_dir / "index.lock"

    # Simulate a stale lock left by an interrupted process
    lock_path.write_bytes(b"stale lock content")

    with pytest.raises(LockExistsError) as exc_info:
        with LockFile(target):
            pass

    assert str(lock_path) in str(exc_info.value)
    # The lock must not be deleted or overwritten implicitly
    assert lock_path.is_file()
    assert lock_path.read_bytes() == b"stale lock content"


def test_lockfile_rollback_on_exception(temp_dir: Path):
    target = temp_dir / "state.txt"
    target.write_bytes(b"original content")
    lock_path = temp_dir / "state.txt.lock"

    with pytest.raises(RuntimeError, match="simulated failure"):
        with LockFile(target) as lock:
            lock.write(b"uncommitted changes")
            raise RuntimeError("simulated failure")

    assert not lock_path.exists()
    assert target.read_bytes() == b"original content"


def test_a_lock_file_that_cannot_be_deleted_stays_with_a_warning(temp_dir: Path, monkeypatch, capsys):
    """
    The rollback deletes the lock file; when that fails, the file stays and every later
    command will refuse it ("lock exists"), so the failure is not swallowed: a warning
    names the file. The error that started the rollback is still raised.
    """
    target = temp_dir / "state.txt"
    target.write_bytes(b"original content")
    lock_path = temp_dir / "state.txt.lock"
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if str(path) == str(lock_path):
            raise OSError(5, "Input/output error", str(path))
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(os, "unlink", unlink)

    with pytest.raises(RuntimeError, match="^simulated failure$"):
        with LockFile(target) as lock:
            lock.write(b"uncommitted changes")
            raise RuntimeError("simulated failure")

    assert capsys.readouterr().err == f"warning: unable to remove '{lock_path}': Input/output error\n"
    assert lock_path.exists()
    assert target.read_bytes() == b"original content"
    monkeypatch.setattr(os, "unlink", real_unlink)
    lock_path.unlink()


def test_lockfile_rollback_on_keyboard_interrupt(temp_dir: Path):
    target = temp_dir / "state.txt"
    lock_path = temp_dir / "state.txt.lock"

    with pytest.raises(KeyboardInterrupt):
        with LockFile(target) as lock:
            lock.write(b"partial write")
            raise KeyboardInterrupt()

    assert not lock_path.exists()
    assert not target.exists()


def test_lockfile_failing_dir_fsync_after_commit_keeps_another_process_lock(
    temp_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Once the lock file is renamed onto the target, it no longer exists: another process
    can take a new lock right away. If the directory fsync then fails, the error must
    propagate, but leaving the `with` must not delete that other process's lock.
    """
    target = temp_dir / "index"

    def other_process_locks_then_fsync_fails(dir_path: Path) -> None:
        (temp_dir / "index.lock").write_bytes(b"other process\n")
        raise OSError(5, "simulated EIO from fsync")

    monkeypatch.setattr("pygit.storage.lockfile.fsync_dir", other_process_locks_then_fsync_fails)
    with pytest.raises(OSError, match="simulated EIO"):
        with LockFile(target) as lock:
            lock.write(b"new state\n")
            lock.commit()

    assert target.read_bytes() == b"new state\n"
    assert (temp_dir / "index.lock").read_bytes() == b"other process\n"


def test_lockfile_target_gets_mode_0644(temp_dir: Path):
    """State files are plain rw-r--r-- files, never executable (with the usual umask 022)."""
    target = temp_dir / "HEAD"
    old_umask = os.umask(0o022)
    try:
        with LockFile(target) as lock:
            lock.write(b"ref: refs/heads/main\n")
            lock.commit()
    finally:
        os.umask(old_umask)
    assert target.stat().st_mode & 0o777 == 0o644


def test_lockfile_read_existing_returns_a_file_larger_than_one_read(temp_dir: Path):
    """read_existing reads in 4 KB chunks; a larger file comes back whole and in order."""
    target = temp_dir / "index"
    content = b"".join(b"%06d\n" % i for i in range(3000))  # 21,000 bytes: six chunks
    target.write_bytes(content)

    with LockFile(target) as lock:
        assert lock.read_existing() == content


def test_lockfile_creates_nested_parent_directories(temp_dir: Path):
    target = temp_dir / "deep" / "nested" / "dir" / "file.txt"

    with LockFile(target) as lock:
        lock.write(b"nested")
        lock.commit()

    assert target.is_file()
    assert target.read_bytes() == b"nested"


def _lock_in_state(target: Path, state: str) -> LockFile:
    """A LockFile for target that is new (never entered), committed, or released (its
    block left without a commit). The target holds b"before\n" (b"committed\n" once
    committed)."""
    target.write_bytes(b"before\n")
    lock = LockFile(target)
    if state == "committed":
        with lock:
            lock.write(b"committed\n")
            lock.commit()
    elif state == "released":
        with lock:
            lock.write(b"never committed\n")
    return lock


OPERATIONS = {
    "read_existing": (lambda lock: lock.read_existing(), "read the target"),
    "write": (lambda lock: lock.write(b"data"), "write the lock file"),
    "commit": (lambda lock: lock.commit(), "commit the lock file"),
}


@pytest.mark.parametrize("operation", list(OPERATIONS))
@pytest.mark.parametrize(("state", "reason", "content"), [
    pytest.param("new", "the lock is not taken yet", b"before\n", id="new"),
    pytest.param("committed", "the lock is already committed", b"committed\n", id="committed"),
    pytest.param("released", "the lock was released without a commit", b"before\n", id="released"),
])
def test_lockfile_refuses_every_operation_unless_held(temp_dir: Path, state, reason, content, operation):
    """
    Outside its block (before it, after a commit, after a rollback) a lock is not held:
    every operation is refused with a LockError that says why, and nothing changes on
    disk: no lock file appears, the target keeps its content. It holds no descriptor
    either (fd is None: open exactly while held).
    """
    target = temp_dir / "index"
    lock = _lock_in_state(target, state)
    call, action = OPERATIONS[operation]

    with pytest.raises(LockError) as exc_info:
        call(lock)

    assert str(exc_info.value) == f"Cannot {action} for {target}: {reason}"
    assert not lock.lock_path.exists()
    assert target.read_bytes() == content
    assert lock.fd is None


@pytest.mark.parametrize("operation", ["write", "commit"])
def test_lockfile_refuses_to_write_or_commit_twice_inside_its_block(temp_dir: Path, operation):
    """After commit() the lock file is the target: a write or a second commit inside the
    same block is refused, and the committed content stays."""
    target = temp_dir / "index"
    with LockFile(target) as lock:
        lock.write(b"payload")
        lock.commit()
        call, action = OPERATIONS[operation]
        with pytest.raises(LockError) as exc_info:
            call(lock)

    assert str(exc_info.value) == f"Cannot {action} for {target}: the lock is already committed"
    assert target.read_bytes() == b"payload"
    assert not lock.lock_path.exists()


@pytest.mark.parametrize("failing", ["fsync_file", "replace"])
def test_lockfile_commit_that_fails_before_the_rename_releases_the_lock(
    temp_dir: Path, monkeypatch: pytest.MonkeyPatch, failing: str
):
    """
    commit() failing before its rename (the fsync of the lock file, or the rename
    itself) leaves the target unchanged and releases the lock at once: the lock file is
    gone and the lock refuses further use, even inside its block.
    """
    import pygit.storage.lockfile as lockfile_module

    def fail(*args, **kwargs):
        raise OSError(5, f"simulated EIO from {failing}")
    if failing == "replace":
        monkeypatch.setattr(lockfile_module.os, "replace", fail)
    else:
        monkeypatch.setattr(lockfile_module, "fsync_file", fail)
    target = temp_dir / "index"
    target.write_bytes(b"before\n")

    with LockFile(target) as lock:
        lock.write(b"after\n")
        with pytest.raises(OSError, match=f"simulated EIO from {failing}"):
            lock.commit()
        assert not lock.lock_path.exists()
        with pytest.raises(LockError) as exc_info:
            lock.write(b"retry\n")

    assert str(exc_info.value) == f"Cannot write the lock file for {target}: the lock was released without a commit"
    assert target.read_bytes() == b"before\n"
    assert lock.fd is None


def test_lockfile_read_existing(temp_dir: Path):
    target = temp_dir / "state.txt"
    # Target does not exist yet -> returns None under lock
    with LockFile(target) as lock:
        assert lock.read_existing() is None
        lock.write(b"first version\n")
        lock.commit()

    # Target exists -> returns bytes under lock
    with LockFile(target) as lock:
        assert lock.read_existing() == b"first version\n"
        lock.write(b"second version\n")
        lock.commit()

    assert target.read_bytes() == b"second version\n"


def _make_directory(target: Path) -> None:
    target.mkdir()


def _make_unreadable_file(target: Path) -> None:
    target.write_bytes(b"secret\n")
    target.chmod(0o000)


@pytest.mark.parametrize(
    "make_target, error",
    [(_make_directory, IsADirectoryError), (_make_unreadable_file, PermissionError)],
    ids=["directory", "no_read_permission"],
)
def test_lockfile_read_existing_raises_when_target_exists_but_cannot_be_read(
    temp_dir: Path, make_target, error
):
    """Only a missing target means "no current value"; an unreadable one must not look missing."""
    if make_target is _make_unreadable_file and os.geteuid() == 0:
        pytest.skip("root can read files without read permission")
    target = temp_dir / "state.txt"
    make_target(target)

    with LockFile(target) as lock:
        with pytest.raises(error):
            lock.read_existing()
    assert not lock.lock_path.exists()
