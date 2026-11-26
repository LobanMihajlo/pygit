"""
Reference and identity management for PyGit (DD Section 2.4, 3.2, 3.4).
Handles HEAD resolution, atomic ref updates via LockFile, and independent user identity resolution.
"""

import configparser
import os
from pathlib import Path
import re
import time
from typing import Callable, Optional, Tuple

from pygit.storage.fs import atomic_write, fsync_dir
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


class BrokenRefError(RefError):
    """A ref file exists but does not hold a SHA (git: "reference broken")."""

    def __init__(self, refname: str):
        super().__init__(f"fatal: unable to resolve reference '{refname}': reference broken")
        self.refname = refname


_SHA_BYTES = re.compile(rb"[0-9a-fA-F]{40}")
_SHA_TEXT = re.compile(r"[0-9a-fA-F]{40}")


def _read_file(path: Path) -> Optional[bytes]:
    """Raw content of a ref file; None when nothing is there (missing, or a directory)."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            chunks = []
            while chunk := os.read(fd, 4096):
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None
    except OSError as e:
        raise RefError(f"fatal: cannot read {path}: {e}") from e


def _sha_in(raw: bytes) -> Optional[str]:
    """The SHA a ref file holds ("<40 hex>\n"), or None if it holds anything else."""
    value = raw.strip()
    return value.decode("ascii").lower() if _SHA_BYTES.fullmatch(value) else None


def is_valid_refname(name: str) -> bool:
    """
    git's ref name rules (git check-ref-format --allow-onelevel): no empty, '.'-leading or
    '..' components, no component ending in '.lock', no leading or trailing '/', no control
    characters or any of ' ~^:?*[\\', no '@{', not ending in '.', and not '@' alone.
    Besides keeping names portable, the rules keep a name from leaving the refs directory
    ('..') or colliding with a lock file ('main.lock' is main's lock).
    """
    if not name or name == "@" or name.startswith("/") or name.endswith(("/", ".")):
        return False
    if ".." in name or "@{" in name:
        return False
    if any(c in " ~^:?*[\\" or ord(c) < 32 or ord(c) == 127 for c in name):
        return False
    return all(part and not part.startswith(".") and not part.endswith(".lock") for part in name.split("/"))


def read_ref(repo_root: Path, refname: str) -> Optional[str]:
    """
    The SHA stored in ref `refname` (e.g. 'refs/heads/main'); None if the ref does not exist.
    A ref file holding anything but a SHA raises BrokenRefError: whoever writes the ref next
    must not mistake it for "no commits yet" and start a new history over it.
    """
    raw = _read_file(repo_root / ".pygit" / refname)
    if raw is None:
        return None
    sha = _sha_in(raw)
    if sha is None:
        raise BrokenRefError(refname)
    return sha


def delete_ref(repo_root: Path, refname: str, may_delete: Callable[[str], None]) -> Optional[str]:
    """
    Delete ref `refname` while holding its lock, and return the SHA it held.
    may_delete(sha) runs under the lock and raises to refuse, so the value it approved is
    the value deleted: an update in between (a commit to that branch) cannot be lost.
    None if there is no ref to delete: missing, or broken (git's branch -d says "not
    found" for a broken ref too, and leaves the file).
    """
    path = repo_root / ".pygit" / refname
    if not path.is_file():
        return None
    with LockFile(path) as lock:
        raw = lock.read_existing()
        sha = None if raw is None else _sha_in(raw)
        if sha is None:
            return None
        may_delete(sha)
        os.unlink(path)
        fsync_dir(path.parent)
    return sha


def _read_head(repo_root: Path) -> Tuple[Optional[str], Optional[str]]:
    """HEAD as (symbolic ref name, None) or (None, detached SHA)."""
    head_file = repo_root / ".pygit" / "HEAD"
    raw = _read_file(head_file)
    if raw is None:
        raise RefError(f"HEAD file not found at {head_file}")
    if raw.startswith(b"ref:"):
        try:
            refname = raw[4:].decode("utf-8").strip()
        except UnicodeDecodeError:
            refname = ""
        if not refname.startswith("refs/") or not is_valid_refname(refname):
            raise RefError("fatal: HEAD is corrupt: not a valid symbolic ref")
        return refname, None
    sha = _sha_in(raw)
    if sha is None:
        raise RefError("fatal: HEAD is corrupt: neither a symbolic ref nor a SHA")
    return None, sha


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
    A current branch whose ref is broken raises BrokenRefError (it is not "unborn").
    """
    refname, detached_sha = _read_head(repo_root)
    if refname is None:
        return None, detached_sha
    return refname.removeprefix("refs/heads/"), read_ref(repo_root, refname)


def update_head(
    repo_root: Path,
    new_commit_sha: str,
    expected_old_sha: Optional[str],
) -> None:
    """
    Atomically move the current branch (or a detached HEAD) to new_commit_sha.

    expected_old_sha is the value the caller based its work on; None means "no value"
    (an unborn branch). It is compared with the current value under the lock
    (DD Section 2.4), so a concurrent update is detected instead of overwritten.
    A broken ref is never overwritten.
    """
    refname, _ = _read_head(repo_root)
    target = repo_root / ".pygit" / (refname or "HEAD")
    name = refname or "HEAD"
    target.parent.mkdir(parents=True, exist_ok=True)

    with LockFile(target) as lock:
        raw = lock.read_existing()
        current_sha = None if raw is None else _sha_in(raw)
        if raw is not None and current_sha is None:
            raise BrokenRefError(name)

        if current_sha != expected_old_sha:
            if expected_old_sha is None:
                raise ConcurrencyError(f"Expected unborn branch {name}, but ref already exists at {current_sha}")
            if current_sha is None:
                raise ConcurrencyError(f"Expected ref {name} to be {expected_old_sha}, but it does not exist")
            raise ConcurrencyError(f"Ref {name} was concurrently modified from {expected_old_sha} to {current_sha}")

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


# Where git looks for a name, in order (gitrevisions(7), "<refname>"): the first one that
# holds a SHA wins. So 'main' is refs/heads/main, 'heads/main' is refs/heads/main, and
# 'ORIG_HEAD' or 'MERGE_HEAD' are files in .pygit itself.
_REF_LOOKUP = ("{}", "refs/{}", "refs/tags/{}", "refs/heads/{}", "refs/remotes/{}", "refs/remotes/{}/HEAD")


def resolve_ref(repo_root: Path, ref_name: str) -> Optional[str]:
    """
    Resolve a revision name to a SHA (not checked to exist): 'HEAD', a full 40-hex SHA,
    or a ref name looked up as git does (_REF_LOOKUP). None if nothing matches.

    A candidate that exists but holds no SHA is skipped, as git ignores broken refs when
    looking a name up: 'config' or 'index' name files in .pygit, but not refs. A name
    that breaks the ref name rules ('..', ...) never matches, so it cannot reach a file
    outside .pygit.
    """
    if ref_name == "HEAD":
        _, sha = get_head(repo_root)
        return sha
    if _SHA_TEXT.fullmatch(ref_name):
        return ref_name.lower()
    if not is_valid_refname(ref_name):
        return None
    for pattern in _REF_LOOKUP:
        raw = _read_file(repo_root / ".pygit" / pattern.format(ref_name))
        sha = None if raw is None else _sha_in(raw)
        if sha is not None:
            return sha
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
