"""
Reference management for PyGit (DD Section 2.4, 3.2).
Handles HEAD resolution, name lookup and atomic ref updates via LockFile.
"""

import os
from pathlib import Path
import re
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple, Union

from pygit import names
from pygit.errors import PygitError, unable_to_remove, warn
from pygit.storage.fs import atomic_write, fsync_dir
from pygit.storage.lockfile import LockExistsError, LockFile
from pygit.storage.objects import ObjectNotFoundError, read_object


class RefError(PygitError):
    """Base error for reference operations (fatal unless raised with exit_code=1)."""
    pass


class ConcurrencyError(RefError):
    """Raised when a ref was modified concurrently between read and lock acquisition."""
    pass


class BrokenRefError(RefError):
    """A ref file exists but does not hold a SHA (git: "reference broken")."""

    def __init__(self, refname: str):
        super().__init__(f"unable to resolve reference '{refname}': reference broken")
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
        raise RefError(f"cannot read {path}: {e}") from e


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


def _raise(error: OSError) -> None:
    raise error


def list_refs(repo_root: Path) -> Dict[str, str]:
    """
    Every ref under .pygit/refs, as refname -> SHA ('refs/heads/main' -> sha), sorted.

    Lock files are skipped: 'main.lock' is an update in progress, not a ref, and its
    content may be half-written. A ref holding no SHA raises BrokenRefError, and a
    directory that cannot be read raises its OSError (os.walk would skip it silently):
    a caller that must see every ref, like gc, cannot safely do without one.
    """
    git_dir = repo_root / ".pygit"
    refs: Dict[str, str] = {}
    for root, _, files in os.walk(git_dir / "refs", onerror=_raise):
        for name in files:
            if name.endswith(".lock"):
                continue
            refname = (Path(root) / name).relative_to(git_dir).as_posix()
            sha = read_ref(repo_root, refname)
            if sha is not None:  # None: deleted since the directory was listed
                refs[refname] = sha
    return dict(sorted(refs.items()))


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


class OnBranch(NamedTuple):
    """HEAD names a branch. commit is None while the branch has no commit (unborn)."""
    branch: str
    commit: Optional[str]


class Detached(NamedTuple):
    """HEAD holds a commit itself, not a branch."""
    commit: str

    @property
    def branch(self) -> None:
        """A detached HEAD names no branch: head.branch is None exactly when detached."""
        return None


# What HEAD is. A branch with no commit is OnBranch(name, None); a detached HEAD always
# holds a commit, so "no branch and no commit" cannot be written. On either, head.branch
# is None only when detached and head.commit only when the branch has no commit. Both
# are tuples, so a test can compare with ("main", sha) or (sha,).
Head = Union[OnBranch, Detached]


def read_head(repo_root: Path) -> Union[str, Detached]:
    """HEAD as its symbolic ref name ("refs/heads/main"), or Detached; RefError if HEAD
    is missing or holds anything else (find_repo_root then sees no repository)."""
    head_file = repo_root / ".pygit" / "HEAD"
    raw = _read_file(head_file)
    if raw is None:
        raise RefError(f"HEAD file not found at {head_file}")
    if raw.startswith(b"ref:"):
        refname = names.from_bytes(raw[4:]).strip()
        if not refname.startswith("refs/") or not is_valid_refname(refname):
            raise RefError("HEAD is corrupt: not a valid symbolic ref")
        return refname
    sha = _sha_in(raw)
    if sha is None:
        raise RefError("HEAD is corrupt: neither a symbolic ref nor a SHA")
    return Detached(sha)


def get_head(repo_root: Path) -> Head:
    """
    HEAD with the commit it names: OnBranch(branch, commit, None while the branch has
    no commit) or Detached(commit). A current branch whose ref is broken raises
    BrokenRefError (it is not "unborn").
    """
    head = read_head(repo_root)
    if isinstance(head, Detached):
        return head
    return OnBranch(head.removeprefix("refs/heads/"), read_ref(repo_root, head))


def head_branch(repo_root: Path) -> Optional[str]:
    """
    The branch HEAD points at, or None when HEAD is detached. Its ref is not read: the
    branch may have no commits yet, and a broken ref does not change which branch it is.
    """
    head = read_head(repo_root)
    return None if isinstance(head, Detached) else head.removeprefix("refs/heads/")


class HeadLockedError(RefError):
    """
    HEAD.lock is taken: another command that reads and changes HEAD is running (or one
    crashed and left the lock). Fatal (128) for the whole command, git's answer to a
    taken lock; a command that tries several names (branch -d a b) stops at once.
    """


class HeadLock:
    """
    HEAD.lock, held by a command from the moment it reads HEAD to its last write that
    depends on what it read (DD Section 4.2). A second command that wants HEAD.lock is
    refused at once ("lock exists"), so it cannot switch or move HEAD in the middle:
    without the lock, two checkouts could leave HEAD on one branch and the index and
    worktree on the other.

    Locks are always taken in one order: HEAD.lock, then index.lock, then a branch's
    own lock, so two commands never wait for each other's lock.

    Who holds it, what they read to decide, and what they then write:
      commit         HEAD, index, MERGE_HEAD   -> commit object, branch or HEAD, merge state
      checkout       HEAD, index, worktree     -> worktree, index, merge state, -b branch, HEAD
      merge          HEAD, index, MERGE_HEAD,  -> merge state, worktree, index, then (fast-
                     worktree                     forward or merge commit) branch or HEAD
      merge --abort  HEAD, index, MERGE_HEAD   -> worktree, index, then merge state
      branch -d/-f   HEAD (its branch, commit) -> the named branch's ref
    Not held: add (decides on the index alone, under index.lock), branch <new> (writes
    only a ref that does not exist yet, under that ref's lock), gc (cannot lock every
    object; it checks an object's age again right before removing it, DD Section 4.3),
    and the readers (log, diff).

    Usage:
        with HeadLock(repo_root) as head:
            current = head.read()    # OnBranch or Detached
            ...                      # index, worktree, refs: under their own locks
            head.point_to_branch(name)   # or head.detach(sha): the last write
    Leaving the block without a final write (a refusal, an error) removes the lock and
    leaves HEAD as it was.
    """

    def __init__(self, repo_root: Path):
        self.repo_root = Path(repo_root)
        self._lock = LockFile(self.repo_root / ".pygit" / "HEAD")

    def __enter__(self) -> "HeadLock":
        try:
            self._lock.__enter__()
        except LockExistsError as e:
            raise HeadLockedError(str(e)) from None
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._lock.__exit__(exc_type, exc_val, exc_tb)

    def read(self) -> Head:
        """get_head, read while the lock is held."""
        return get_head(self.repo_root)

    def move(self, new_commit_sha: str, expected_old_sha: Optional[str]) -> None:
        """
        Move what HEAD names to new_commit_sha: the current branch, under that branch's
        own lock (HEAD.lock stays held), or a detached HEAD, written through HEAD.lock
        (its last write). expected_old_sha is the value the caller based its work on;
        None means none (a branch with no commit yet). It is compared with the current
        value under the lock (DD Section 2.4), so an update that did not go through
        HEAD.lock (a ref file edited by hand) is detected instead of overwritten. A
        broken ref is never overwritten.
        """
        refname = read_head(self.repo_root)
        if isinstance(refname, Detached):
            _expect(self._lock.read_existing(), "HEAD", expected_old_sha)
            self.detach(new_commit_sha)
            return
        with LockFile(self.repo_root / ".pygit" / refname) as lock:
            _expect(lock.read_existing(), refname, expected_old_sha)
            lock.write(f"{new_commit_sha}\n".encode("ascii"))
            lock.commit()

    def point_to_branch(self, branch: str) -> None:
        """Point HEAD at refs/heads/<branch> (a symbolic ref): the last write."""
        self._replace(f"ref: refs/heads/{branch}\n")

    def detach(self, commit_sha: str) -> None:
        """Point HEAD directly at a commit (detached HEAD): the last write."""
        self._replace(f"{commit_sha}\n")

    def _replace(self, content: str) -> None:
        """HEAD.lock, written, replaces HEAD atomically; that also releases the lock."""
        self._lock.write(names.to_bytes(content))
        self._lock.commit()


def _expect(raw: Optional[bytes], name: str, expected_sha: Optional[str]) -> None:
    """Raise unless the ref's content `raw` (None: no file) holds expected_sha."""
    current_sha = None if raw is None else _sha_in(raw)
    if raw is not None and current_sha is None:
        raise BrokenRefError(name)
    if current_sha != expected_sha:
        if expected_sha is None:
            raise ConcurrencyError(f"Expected unborn branch {name}, but ref already exists at {current_sha}")
        if current_sha is None:
            raise ConcurrencyError(f"Expected ref {name} to be {expected_sha}, but it does not exist")
        raise ConcurrencyError(f"Ref {name} was concurrently modified from {expected_sha} to {current_sha}")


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
    atomic_write(git_dir / "MERGE_MSG", names.to_bytes(message))
    atomic_write(git_dir / "MERGE_HEAD", f"{merge_head_sha}\n".encode("ascii"))


def clear_merge_state(repo_root: Path) -> None:
    """
    Forget an in-progress merge (MERGE_HEAD is a pseudo-ref, MERGE_MSG its message).
    A missing file is fine. MERGE_HEAD goes first, and an error removing it is raised:
    a MERGE_HEAD that survives would turn the next commit into a merge commit. Once it
    is gone the merge is over, and a MERGE_MSG left behind is read by nothing (commit
    reads it only with MERGE_HEAD): an error removing it is a warning.
    """
    for name in MERGE_STATE_FILES:
        path = repo_root / ".pygit" / name
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if name == "MERGE_HEAD":
                raise
            warn(unable_to_remove(path, exc))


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

    A word that matches nothing but is revision syntax git would read (HEAD~1, A..B, a
    short SHA; see is_revision_syntax) raises UnsupportedRevisionError (DD 1.1): every
    command that takes a revision refuses it the same way, naming the real cause.
    """
    if ref_name == "@":  # git's HEAD, even where a branch '@' exists
        raise UnsupportedRevisionError(ref_name)
    sha = _lookup(repo_root, ref_name)
    if sha is None and is_revision_syntax(repo_root, ref_name):
        raise UnsupportedRevisionError(ref_name)
    return sha


class UnsupportedRevisionError(RefError):
    """A revision form pygit does not implement (DD 1.1): fatal (128)."""

    def __init__(self, rev: str):
        super().__init__(
            f"revision syntax is not supported: '{rev}' (pygit takes a branch name, HEAD or a full 40-hex SHA)")


def split_revisions_and_paths(
    repo_root: Path, args: List[str], cwd: Path
) -> Tuple[List[Tuple[str, str]], List[str]]:
    """
    A command's revisions, each as (word, SHA), and its paths, split as git splits them
    (diff and log):

    - With '--', the words before it are revisions (each must resolve: "bad revision")
      and those after it are paths, which need not exist.
    - Without '--', words are revisions while they resolve as one, and the rest are
      paths; each of those must exist on disk (relative to cwd), so that a mistyped
      revision is an error instead of a filter that matches nothing. A word with a
      wildcard is a path without a file, as git takes it for a pattern (the commands
      then refuse patterns, or paths, naming that cause). A word that is a
      revision and also names a file or directory is refused: git will not guess which
      one is meant, and either guess would show something else than was asked for.
    """
    if "--" in args:
        split = args.index("--")
        revisions = []
        for word in args[:split]:
            sha = resolve_ref(repo_root, word)
            if sha is None:
                raise RefError(f"bad revision '{word}'")
            revisions.append((word, sha))
        return revisions, args[split + 1:]
    revisions = []
    for n, word in enumerate(args):
        sha = resolve_ref(repo_root, word)
        if sha is None:
            break
        if os.path.lexists(cwd / word):
            raise RefError(f"ambiguous argument '{word}': both a revision and a path in the working tree "
                           "(use '--' to separate them)")
        revisions.append((word, sha))
    paths = args[len(revisions):]
    for path in paths:
        # lexists: a dangling symlink is a path. '' would name cwd itself, so it is no path.
        if path == "" or not (names.is_pathspec_pattern(path) or os.path.lexists(cwd / path)):
            raise RefError(f"ambiguous argument '{path}': not a revision or a path in the working tree "
                           "(use '--' to separate them)")
    return revisions, paths


def _lookup(repo_root: Path, ref_name: str) -> Optional[str]:
    """resolve_ref without the revision-syntax check: None if nothing matches."""
    if ref_name == "HEAD":
        return get_head(repo_root).commit
    if _SHA_TEXT.fullmatch(ref_name):
        return ref_name.lower()
    found = _find_ref(repo_root, ref_name)
    return None if found is None else found[1]


def _find_ref(repo_root: Path, ref_name: str) -> Optional[Tuple[str, str]]:
    """(ref, sha) for the first _REF_LOOKUP candidate holding a SHA, or None."""
    if not is_valid_refname(ref_name):
        return None
    for pattern in _REF_LOOKUP:
        ref = pattern.format(ref_name)
        raw = _read_file(repo_root / ".pygit" / ref)
        sha = None if raw is None else _sha_in(raw)
        if sha is not None:
            return ref, sha
    return None


def matched_ref(repo_root: Path, ref_name: str) -> Optional[str]:
    """
    The ref a revision name resolves through, as git's dwim_ref finds it: 'main' ->
    'refs/heads/main', 'v1' -> 'refs/tags/v1' (a tag comes before a branch of the same
    name), 'ORIG_HEAD' -> 'ORIG_HEAD'. None for HEAD, a full SHA, or a name no ref has.
    """
    if ref_name == "HEAD" or _SHA_TEXT.fullmatch(ref_name):
        return None
    found = _find_ref(repo_root, ref_name)
    return None if found is None else found[0]


# Where a suffix operator starts: ~n, ^n, ^{type}, @{...}, :path.
_REV_OPERATOR = re.compile(r"[~^:]|@\{")
_SHORT_SHA = re.compile(r"[0-9a-fA-F]{4,39}")


def is_revision_syntax(repo_root: Path, word: str) -> bool:
    """
    True if git would read word as a revision form pygit does not implement. Only the
    form is not enough: git reads a word as one only when its parts name revisions,
    and otherwise as a path or a name (a file 'notes~' is a path). So:
    - '@' alone (HEAD);
    - A..B or A...B, split at the first '..' (a third dot after it makes it '...'),
      each side empty (HEAD) or a single revision: a side holding '..' itself is no
      revision, so 'a..b..' is a name ('..' alone is a path);
    - a base followed by ~, ^, :, @{, where the base is empty, '@' or a revision
      (HEAD~1, main^{commit}, HEAD@{0}, HEAD:a.txt, :a.txt);
    - 4 to 39 hex digits that begin the SHA of a stored object (a short SHA).
    """
    if word == "@":
        return True
    dots = word.find("..")
    if dots != -1 and word != "..":
        left = word[:dots]
        right = word[dots + 3:] if word[dots + 2:dots + 3] == "." else word[dots + 2:]
        return all(side == "" or (".." not in side and _is_revision(repo_root, side)) for side in (left, right))
    operator = _REV_OPERATOR.search(word)
    if operator:
        base = word[:operator.start()]
        return base in ("", "@") or _is_revision(repo_root, base)
    return _is_short_sha(repo_root, word)


def _is_revision(repo_root: Path, word: str) -> bool:
    return _lookup(repo_root, word) is not None or is_revision_syntax(repo_root, word)


def _is_short_sha(repo_root: Path, word: str) -> bool:
    if not _SHORT_SHA.fullmatch(word):
        return False
    fan_out = repo_root / ".pygit" / "objects" / word[:2].lower()
    rest = word[2:].lower()
    return fan_out.is_dir() and any(p.name.startswith(rest) for p in fan_out.iterdir())


def missing_object(rev: str, sha: str) -> str:
    """
    The cause to add to "not a valid ..." when rev resolved to sha but no object sha is
    stored. For a SHA the user typed, the name is the object: nothing to add. For a name
    that went through a ref (HEAD, a branch), the name is valid and the repository is
    damaged, so the message names the missing object (git names only the ref).
    """
    return "" if rev.lower() == sha else f" (object {sha} is missing)"


def resolve_commit(repo_root: Path, rev: str) -> str:
    """
    Resolve a revision string (branch name, HEAD, or 40-hex SHA) to a verified commit SHA.
    Verifies that the object exists in storage and is of type 'commit'.
    Raises RefError if the revision cannot be resolved, does not exist, or is not a commit object.
    A corrupt or unreadable object is not a bad revision: its ObjectError propagates.
    """
    target_sha = resolve_ref(repo_root, rev)
    if not target_sha:
        raise RefError(f"not a valid object name: '{rev}'")

    try:
        obj_type, _ = read_object(repo_root, target_sha)
    except ObjectNotFoundError:
        raise RefError(f"not a valid branch point: '{rev}'{missing_object(rev, target_sha)}") from None

    if obj_type != "commit":
        raise RefError(f"not a valid branch point: '{rev}'")

    return target_sha
