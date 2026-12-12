"""
Crash-safe, atomic state mutation via lock files (DD Section 4.2).
Guarantees mutual exclusion and rollback on failure.
"""

from enum import Enum, auto
import os
from pathlib import Path
from typing import Optional

from pygit.errors import PygitError, unable_to_remove, warn
from pygit.storage.fs import fsync_dir, fsync_file, write_all


class LockError(PygitError):
    """Base exception for LockFile operations."""
    pass


class LockExistsError(LockError, FileExistsError):
    """Raised when a lock file already exists on disk."""
    pass


class _State(Enum):
    NEW = auto()  # created; __enter__ not run yet
    HELD = auto()  # our <target>.lock exists and self.fd is open on it
    COMMITTED = auto()  # the lock file was renamed onto the target
    RELEASED = auto()  # rolled back: our lock file is gone, the target unchanged


# Why an operation is refused in each state but HELD (the one state that allows them).
_NOT_HELD = {
    _State.NEW: "the lock is not taken yet",
    _State.COMMITTED: "the lock is already committed",
    _State.RELEASED: "the lock was released without a commit",
}


class LockFile:
    """
    Context manager for atomic mutation of a target file using a '.lock' file.

    Usage:
        with LockFile(repo_dir / ".pygit" / "index") as lock:
            lock.write(serialized_index_data)
            lock.commit()

    One state attribute says what the lock may do (new, held, committed, released);
    read_existing, write and commit work only while it is held, and refuse with a
    LockError naming the state otherwise (a use after the `with` block included).
    """

    def __init__(self, target_path: Path):
        self.target = Path(target_path).resolve()
        self.lock_path = self.target.with_name(self.target.name + ".lock")
        self.fd: Optional[int] = None  # open exactly while the state is HELD
        self._state = _State.NEW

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
        self._state = _State.HELD
        return self

    def _require_held(self, action: str) -> int:
        """The open descriptor of our lock file, or a LockError saying why there is none."""
        if self._state is not _State.HELD:
            raise LockError(f"Cannot {action} for {self.target}: {_NOT_HELD[self._state]}")
        assert self.fd is not None  # HELD always has the lock file open (see _State)
        return self.fd

    def read_existing(self) -> Optional[bytes]:
        """
        Read the target file contents while holding the lock.
        Returns None only if the target does not exist; any other read error is raised,
        because "can't read it" must not be mistaken for "it is not there".
        """
        self._require_held("read the target")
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
        write_all(self._require_held("write the lock file"), data)

    def commit(self) -> None:
        """
        Commit point: fsync lock file, close fd, atomically replace target file,
        and fsync the parent directory. If anything before the rename fails, the
        lock is released (the target unchanged) and the error raised.
        """
        fd = self._require_held("commit the lock file")
        try:
            try:
                fsync_file(fd)
            finally:
                self.fd = None
                os.close(fd)
            os.replace(str(self.lock_path), str(self.target))
        except BaseException:
            self._release()
            raise
        # The rename is the commit point: the new content is in place and our lock file
        # is gone. Mark it before fsync_dir, which can still fail: otherwise __exit__ would
        # "roll back" by deleting <target>.lock, which by then may be another process's lock.
        self._state = _State.COMMITTED
        fsync_dir(self.target.parent)

    def _release(self) -> None:
        """
        Roll back: close our descriptor if open, delete our lock file, keep the target.
        A lock file that cannot be deleted stays, and every later command refuses it
        with "lock exists": a warning names it, since nothing else would (git warns too).
        """
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        try:
            os.unlink(str(self.lock_path))
        except FileNotFoundError:
            pass
        except OSError as exc:
            warn(unable_to_remove(self.lock_path, exc))
        self._state = _State.RELEASED

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """
        Rollback if commit() was not reached (e.g. exception or KeyboardInterrupt).
        """
        if self._state is _State.HELD:
            self._release()
