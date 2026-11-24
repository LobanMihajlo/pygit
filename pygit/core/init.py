"""
Repository initialization ('init'): the object store and state files of DD Sections 3.1-3.2 (M1).
"""

from pathlib import Path
from typing import Tuple

from pygit.storage.fs import atomic_write


def init_repository(directory: Path) -> Tuple[Path, bool]:
    """
    Create .pygit (objects/, refs/heads/, HEAD -> refs/heads/main) in directory.

    Running it again is safe: missing parts are created, existing ones (including HEAD)
    are left alone. Returns (path of .pygit, True if it already existed).
    """
    pygit_dir = Path(directory).resolve() / ".pygit"
    reinitialized = pygit_dir.is_dir()

    (pygit_dir / "objects").mkdir(parents=True, exist_ok=True)
    (pygit_dir / "refs" / "heads").mkdir(parents=True, exist_ok=True)

    head_path = pygit_dir / "HEAD"
    if not head_path.exists():
        atomic_write(head_path, b"ref: refs/heads/main\n")

    return pygit_dir, reinitialized
