"""
Reference and identity management for PyGit (DD Section 2.4, 3.2, 3.4).
Handles HEAD resolution, atomic ref updates via LockFile, and independent user identity resolution.
"""

import configparser
import os
from pathlib import Path
import re
import time
from typing import Optional, Tuple

from pygit.storage.fs import atomic_write
from pygit.storage.lockfile import LockFile

_AUTHOR_REGEX = re.compile(r"^\s*([^<]+?)\s*<\s*([^>]+?)\s*>\s*$")


class RefError(Exception):
    """Base error for reference operations."""
    pass


class IdentityError(RefError):
    """Raised when author identity cannot be resolved from flags or config."""
    pass


class ConcurrencyError(RefError):
    """Raised when a ref was modified concurrently between read and lock acquisition."""
    pass


def _read_ref_file(path: Path) -> str:
    """Read a reference file using low-level POSIX syscalls, wrapping OSError in RefError."""
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            chunks = []
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8").strip()
        finally:
            os.close(fd)
    except OSError as e:
        raise RefError(f"Failed to read ref file at {path}: {e}") from e


def resolve_identity(
    repo_root: Path,
    author_override: Optional[str] = None,
    global_config_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    Resolve (name, email) for commit metadata strictly according to:
    1. author_override argument ('Name <email>')
    2. .pygit/config in repository root ([user] section)
    3. ~/.pygitconfig in user home directory ([user] section)
    4. Raises IdentityError if unresolved.

    Zero dependency on environment variables or external Git configuration.
    """
    # 1. CLI Override
    if author_override:
        match = _AUTHOR_REGEX.match(author_override)
        if match:
            name = match.group(1).strip()
            email = match.group(2).strip()
            if name and email:
                return name, email
        raise IdentityError(
            f"Invalid author format '{author_override}'. Expected 'Name <email>'"
        )

    # 2. Local repository config & 3. Global user config
    local_cfg = repo_root / ".pygit" / "config"
    global_cfg = global_config_path or (Path.home() / ".pygitconfig")

    cp = configparser.ConfigParser(interpolation=None)
    config_paths = [p for p in [global_cfg, local_cfg] if p.is_file()]
    if config_paths:
        try:
            cp.read(config_paths, encoding="utf-8")
            name = cp.get("user", "name", fallback=None)
            email = cp.get("user", "email", fallback=None)
            if name and email:
                name_clean = name.strip()
                email_clean = email.strip()
                if name_clean and email_clean:
                    return name_clean, email_clean
        except Exception:
            # Corrupted config file falls through to IdentityError
            pass

    # 4. Fail fast if identity is unknown
    raise IdentityError(
        "Author identity unknown.\n"
        "Please configure your name and email in .pygit/config or ~/.pygitconfig:\n"
        "  [user]\n"
        "  name = Your Name\n"
        "  email = your@email.com\n"
        "Or pass --author \"Your Name <your@email.com>\""
    )


def resolve_timestamp(date_override: Optional[str] = None) -> Tuple[int, str]:
    """
    Resolve (epoch_seconds, timezone_offset) for commit metadata.
    1. date_override: e.g. "1700000000 +0000" or raw epoch integer "1700000000"
    2. System clock fallback: int(time.time()) and local timezone offset (e.g. "+0200").
    """
    if date_override:
        parts = date_override.strip().split()
        if len(parts) == 2:
            try:
                epoch = int(parts[0])
                tz = parts[1]
                if re.match(r"^[+-]\d{4}$", tz):
                    return epoch, tz
            except ValueError:
                pass
        elif len(parts) == 1:
            try:
                epoch = int(parts[0])
                tz = time.strftime("%z") or "+0000"
                if not re.match(r"^[+-]\d{4}$", tz):
                    tz = "+0000"
                return epoch, tz
            except ValueError:
                pass
        raise ValueError(
            f"Invalid date format '{date_override}'. Expected '<epoch> <tz_offset>' with timezone '[+-]HHMM' or '<epoch>'"
        )

    epoch = int(time.time())
    tz = time.strftime("%z") or "+0000"
    if not re.match(r"^[+-]\d{4}$", tz):
        tz = "+0000"
    return epoch, tz


def get_head(repo_root: Path) -> Tuple[Optional[str], Optional[str]]:
    """
    Inspect .pygit/HEAD and resolve current branch and parent commit.
    Returns:
      (branch_name, commit_sha) for a symbolic ref (commit_sha is None if unborn branch).
      (None, commit_sha) for a detached HEAD pointing directly to a commit SHA.
    """
    head_file = repo_root / ".pygit" / "HEAD"
    if not head_file.is_file():
        raise RefError(f"HEAD file not found at {head_file}")

    head_content = _read_ref_file(head_file)

    if head_content.startswith("ref:"):
        ref_path_str = head_content[4:].strip()
        if ref_path_str.startswith("refs/heads/"):
            branch_name = ref_path_str[len("refs/heads/"):]
        else:
            branch_name = ref_path_str

        ref_target = repo_root / ".pygit" / Path(ref_path_str)
        if ref_target.is_file():
            commit_sha = _read_ref_file(ref_target)
            return branch_name, commit_sha
        else:
            # Unborn branch (no commits yet)
            return branch_name, None
    else:
        # Detached HEAD: direct commit SHA
        return None, head_content


def update_head(
    repo_root: Path,
    new_commit_sha: str,
    expected_old_sha: Optional[str] = None,
) -> None:
    """
    Atomically update the current ref or detached HEAD to new_commit_sha using LockFile.
    Verifies that the ref still matches expected_old_sha before committing (optimistic concurrency).
    """
    head_file = repo_root / ".pygit" / "HEAD"
    if not head_file.is_file():
        raise RefError(f"HEAD file not found at {head_file}")

    head_content = head_file.read_text(encoding="utf-8").strip()

    if head_content.startswith("ref:"):
        ref_path_str = head_content[4:].strip()
        ref_target = repo_root / ".pygit" / Path(ref_path_str)
        ref_target.parent.mkdir(parents=True, exist_ok=True)

        with LockFile(ref_target) as lock:
            raw_existing = lock.read_existing()
            current_sha = raw_existing.decode("utf-8").strip() if raw_existing is not None else None

            # Concurrency verification (DD §2.4 Step 4) under the lock
            if expected_old_sha is not None:
                if current_sha is None:
                    raise ConcurrencyError(
                        f"Expected ref {ref_path_str} to be {expected_old_sha}, but it does not exist"
                    )
                if current_sha != expected_old_sha:
                    raise ConcurrencyError(
                        f"Ref {ref_path_str} was concurrently modified from {expected_old_sha} to {current_sha}"
                    )
            else:
                # Unborn branch: ref must NOT exist yet
                if current_sha is not None:
                    raise ConcurrencyError(
                        f"Expected unborn branch {ref_path_str}, but ref already exists at {current_sha}"
                    )

            lock.write(f"{new_commit_sha}\n".encode("ascii"))
            lock.commit()
    else:
        # Detached HEAD: update .pygit/HEAD directly under LockFile
        with LockFile(head_file) as lock:
            raw_existing = lock.read_existing()
            current_head = raw_existing.decode("utf-8").strip() if raw_existing is not None else ""

            if expected_old_sha is not None and current_head != expected_old_sha:
                raise ConcurrencyError(
                    f"HEAD was concurrently modified from {expected_old_sha} to {current_head}"
                )

            lock.write(f"{new_commit_sha}\n".encode("ascii"))
            lock.commit()


def _write_head(repo_root: Path, content: str) -> None:
    with LockFile(repo_root / ".pygit" / "HEAD") as lock:
        lock.write(content.encode("ascii"))
        lock.commit()


def set_head_to_branch(repo_root: Path, branch: str) -> None:
    """Point HEAD at refs/heads/<branch> (a symbolic ref), atomically."""
    _write_head(repo_root, f"ref: refs/heads/{branch}\n")


def set_head_detached(repo_root: Path, commit_sha: str) -> None:
    """Point HEAD directly at a commit (detached HEAD), atomically."""
    _write_head(repo_root, f"{commit_sha}\n")


MERGE_STATE_FILES = ("MERGE_HEAD", "MERGE_MSG")


def write_merge_state(repo_root: Path, merge_head_sha: str, message: str) -> None:
    """
    Record an in-progress merge: MERGE_MSG (the default commit message), then MERGE_HEAD
    (the commit being merged in). Each file is replaced atomically, so it is never seen
    half-written. MERGE_HEAD goes last because its existence is what "a merge is in
    progress" means: a crash in between leaves only a stray MERGE_MSG, which nothing
    reads without MERGE_HEAD.
    """
    git_dir = repo_root / ".pygit"
    atomic_write(git_dir / "MERGE_MSG", message.encode("utf-8"))
    atomic_write(git_dir / "MERGE_HEAD", f"{merge_head_sha}\n".encode("ascii"))


def clear_merge_state(repo_root: Path) -> None:
    """
    Forget an in-progress merge (MERGE_HEAD is a pseudo-ref, MERGE_MSG its message).
    A missing file is fine; any other error is raised, because a MERGE_HEAD that
    silently survives would turn the next commit into a merge commit.
    """
    for name in MERGE_STATE_FILES:
        try:
            os.unlink(repo_root / ".pygit" / name)
        except FileNotFoundError:
            pass


def resolve_ref(repo_root: Path, ref_name: str) -> Optional[str]:
    """
    Resolve a reference name to a 40-character commit SHA-1 digest.
    Checks:
    1. 'HEAD'
    2. Direct path relative to .pygit/ (e.g. 'refs/heads/main')
    3. Branch name under .pygit/refs/heads/ (e.g. 'main')
    4. Direct 40-char SHA
    """
    if ref_name == "HEAD":
        _, sha = get_head(repo_root)
        return sha

    # Check direct relative path
    direct_target = repo_root / ".pygit" / ref_name
    if direct_target.is_file():
        return _read_ref_file(direct_target)

    # Check branch name
    branch_target = repo_root / ".pygit" / "refs" / "heads" / ref_name
    if branch_target.is_file():
        return _read_ref_file(branch_target)

    # Check if raw 40-hex SHA
    if len(ref_name) == 40 and all(c in "0123456789abcdefABCDEF" for c in ref_name):
        return ref_name.lower()

    return None


def resolve_commit(repo_root: Path, rev: str) -> str:
    """
    Resolve a revision string (branch name, HEAD, or 40-hex SHA) to a verified commit SHA.
    Verifies that the object exists in storage and is of type 'commit'.
    Raises RefError if the revision cannot be resolved, does not exist, or is not a commit object.
    """
    from pygit.storage.objects import ObjectError, read_object

    target_sha = resolve_ref(repo_root, rev)
    if not target_sha:
        raise RefError(f"fatal: not a valid object name: '{rev}'")

    try:
        obj_type, _ = read_object(repo_root, target_sha)
    except ObjectError:
        raise RefError(f"fatal: not a valid branch point: '{rev}'")

    if obj_type != "commit":
        raise RefError(f"fatal: not a valid branch point: '{rev}'")

    return target_sha
