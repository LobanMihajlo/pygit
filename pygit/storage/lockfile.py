"""
Crash-safe, atomic state mutation via lock files (DD Section 4.2).
Guarantees mutual exclusion and rollback on failure.
"""

import os
from pathlib import Path
from typing import Optional

from pygit.errors import PygitError
from pygit.storage.fs import fsync_dir, fsync_file, write_all


class LockError(PygitError):
    """Base exception for LockFile operations."""
    pass


class LockExistsError(LockError, FileExistsError):
    """Raised when a lock file already exists on disk."""
    pass


class LockFile:
    """
    Context manager for atomic mutation of a target file using a '.lock' file.

    Usage:
        with LockFile(repo_dir / ".pygit" / "index") as lock:
            lock.write(serialized_index_data)
            lock.commit()
    """

    def __init__(self, target_path: Path):
        self.target = Path(target_path).resolve()
        self.lock_path = self.target.with_name(self.target.name + ".lock")
        self.fd: Optional[int] = None
        self.is_committed = False

    def __enter__(self) -> "LockFile":
        self.target.parent.mkdir(parents=True, exist_ok=True)
        try:
            # O_EXCL ensures atomic creation and mutual exclusion
            self.fd = os.open(
                str(self.lock_path),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o644,
            )
        except FileExistsError:
            # The lock may belong to a live process, so it is never removed for the user
            # (DD 4.2): only they can tell that no pygit is running and the lock is stale.
            raise LockExistsError(
                f"lock exists: {self.lock_path}; if pygit is not running, delete the lock file."
            )
        self.is_committed = False
        return self

    def read_existing(self) -> Optional[bytes]:
        """
        Read the target file contents while holding the lock.
        Returns None only if the target does not exist; any other read error is raised,
        because "can't read it" must not be mistaken for "it is not there".
        """
        if self.fd is None or self.is_committed:
            raise LockError(f"Cannot read existing target for {self.target}: lock is not held")

        try:
            fd = os.open(str(self.target), os.O_RDONLY)
        except FileNotFoundError:
            return None
        try:
            chunks = []
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    def write(self, data: bytes) -> None:
        """Write binary data to the lock file descriptor."""
        if self.fd is None or self.is_committed:
            raise LockError(f"Cannot write to lockfile for {self.target}: file descriptor is closed")
        write_all(self.fd, data)

    def commit(self) -> None:
        """
        Commit point: fsync lock file, close fd, atomically replace target file,
        and fsync the parent directory.
        """
        if self.fd is None or self.is_committed:
            raise LockError(f"Cannot commit lockfile for {self.target}: already committed or closed")

        try:
            fsync_file(self.fd)
        finally:
            os.close(self.fd)
            self.fd = None

        os.replace(str(self.lock_path), str(self.target))
        # The rename is the commit point: the new content is in place and our lock file
        # is gone. Mark it before fsync_dir, which can still fail: otherwise __exit__ would
        # "roll back" by deleting <target>.lock, which by then may be another process's lock.
        self.is_committed = True
        fsync_dir(self.target.parent)

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """
        Rollback if commit() was not reached (e.g. exception or KeyboardInterrupt).
        """
        if not self.is_committed:
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None

            if self.lock_path.exists():
                try:
                    os.unlink(str(self.lock_path))
                except OSError:
                    pass
