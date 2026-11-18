"""
Filesystem helpers providing crash-resilience and atomic writes.
"""

import os
import tempfile
from pathlib import Path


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


def atomic_write(target_path: Path, data: bytes) -> None:
    """
    Atomically write data to target_path:
    1. Write data to a temporary file in the same directory (guaranteeing same filesystem).
    2. fsync and close the temporary file.
    3. Atomically replace the target file via os.replace.
    4. fsync the parent directory to guarantee the new directory entry persists.
    """
    target = Path(target_path).resolve()
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)

    # Prefix with tmp_ and place in parent directory
    fd, tmp_file_path = tempfile.mkstemp(prefix="tmp_", dir=parent)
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
            except OSError:
                pass
        raise
