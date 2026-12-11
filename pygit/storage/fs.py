"""
Filesystem helpers providing crash-resilience and atomic writes.
"""

import os
import tempfile
from pathlib import Path

from pygit.errors import unable_to_remove, warn


def fsync_file(fd: int) -> None:
    """Flush file data and metadata to permanent storage."""
    os.fsync(fd)


def write_all(fd: int, data: bytes) -> None:
    """
    Write entire buffer to file descriptor, handling POSIX short writes.
    Loops until all bytes are written, or raises OSError.
    """
    view = memoryview(data)
    total_written = 0
    total_len = len(data)
    while total_written < total_len:
        written = os.write(fd, view[total_written:])
        if written == 0:
            raise OSError("write() returned 0 bytes without writing all data")
        total_written += written


def write_file(path: Path, data: bytes, executable: bool) -> None:
    """
    Create a new regular file at `path` holding `data`, the way git checks out a
    worktree file (entry.c: create_file + write_in_full).

    - O_CREAT | O_EXCL: the file must not exist yet; the caller removes the old path
      first. If anything is there, including a symlink (even a dangling one), open
      fails with EEXIST, so a write can never be redirected through a link.
    - Permissions 0o777 / 0o666 are filtered by the process umask, exactly like git:
      the user's umask decides (umask 022 -> 0755/0644, umask 077 -> 0700/0600).
    - Goes through os.open/os.write (write_all), so the fault-injection harness sees it.
    - Not fsynced and not atomic: worktree files can always be re-created from
      objects (DD 4.4, `checkout --force`); only repository state is made durable.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o777 if executable else 0o666)
    try:
        write_all(fd, data)
    finally:
        os.close(fd)


def remove_empty_parents(start_dir: Path, stop_dir: Path) -> None:
    """
    Remove `start_dir`, then its parents, for as long as each one is empty.
    Stops before reaching `stop_dir` and never touches anything outside it.

    Best effort, like git: the first rmdir that fails (directory not empty, already
    gone, no permission) ends the walk; the caller's real work already succeeded.
    """
    stop = Path(os.path.abspath(stop_dir))
    current = Path(os.path.abspath(start_dir))
    while current != stop and stop in current.parents:
        try:
            os.rmdir(current)
        except OSError:
            return
        current = current.parent


def fsync_dir(dir_path: Path) -> None:
    """
    Ensure directory entry changes (creates, unlinks, renames) are synced to disk.
    On POSIX systems, this is done by opening the directory in read-only mode and calling os.fsync.
    """
    dir_fd = os.open(str(dir_path), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def atomic_write(target_path: Path, data: bytes, tmp_prefix: str = "tmp_") -> None:
    """
    Atomically write data to target_path (DD 4.1):
    1. Write data to a temporary file `<tmp_prefix><random>` in the same directory
       (guaranteeing same filesystem), creating the directory if needed.
    2. fsync and close the temporary file.
    3. Atomically replace the target file via os.replace.
    4. fsync the parent directory to guarantee the new directory entry persists.
    """
    target = Path(target_path).resolve()
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_file_path = tempfile.mkstemp(prefix=tmp_prefix, dir=parent)
    try:
        try:
            write_all(fd, data)
            fsync_file(fd)
        finally:
            os.close(fd)

        os.replace(tmp_file_path, target)
        fsync_dir(parent)
    except Exception:
        if os.path.exists(tmp_file_path):
            try:
                os.unlink(tmp_file_path)
            except OSError as exc:  # the error raised below says what failed; this one stays
                warn(unable_to_remove(tmp_file_path, exc))
        raise
