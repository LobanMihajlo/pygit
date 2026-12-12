"""
Core Diff Engine for PyGit (DD Section 5.1 & 7 M4).
Computes differences between working tree, index, and commit trees using Myers algorithm.

Each diff function yields one FileDiff per changed path, in the order of the paths'
bytes (git's order), as it goes: like git, a patch already printed stays printed when a
later file cannot be read.

Arguments (parse_diff_args): options first, then revisions, then paths. Not supported:
options after a revision, revision syntax beyond a name or SHA (A..B, HEAD~1), three or
more revisions, blob arguments, and glob pathspecs.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

from pygit import names
from pygit.algo.diff import (
    Edit,
    compute_numstat,
    format_unified_diff,
    generate_unified_hunks,
    is_binary,
    myers_diff,
    split_lines,
)
from pygit.core.commit import parse_commit
from pygit.core.index import Index, Version
from pygit.core.refs import BrokenRefError, get_head, resolve_ref
from pygit.core.tree import flatten_tree
from pygit.core.worktree import is_modified, read_worktree_blob, symlinked_parent, to_repo_path
from pygit.errors import PygitError
from pygit.storage.objects import ObjectError, hash_object, read_object, short

# A path's version on one side of a diff: (git mode, blob SHA). None = absent.


class DiffError(PygitError):
    """A diff cannot be computed: some content it needs cannot be read."""
    pass


class UnreadableBlobError(DiffError):
    """A blob named by the index or a tree is missing or corrupt (git: "unable to read")."""

    def __init__(self, sha: str):
        super().__init__(f"unable to read {sha}")
        self.sha = sha


class CannotHashError(DiffError):
    """A worktree file exists but cannot be read (git: "cannot hash")."""

    def __init__(self, path: str, error: OSError):
        super().__init__(f"cannot hash {path}")
        self.path = path
        self.reason = error.strerror or str(error)

    def report(self) -> str:  # git names the failed open() first, then dies
        return f'error: open("{self.path}"): {self.reason}\nfatal: {self}'


@dataclass(frozen=True)
class Added:
    mode: int
    sha: str


@dataclass(frozen=True)
class Deleted:
    mode: int
    sha: str


@dataclass(frozen=True)
class Modified:
    """Content or mode changed. A change of type (file <-> symlink) is Modified too:
    numstat counts it as a content change; the patch shows it as delete + add."""
    old_mode: int
    new_mode: int
    old_sha: str
    new_sha: str


@dataclass(frozen=True)
class Unmerged:
    """The path is in merge conflict: no single version to diff (git: '* Unmerged path')."""
    pass


FileChange = Added | Deleted | Modified | Unmerged


@dataclass(frozen=True)
class FileDiff:
    """One changed path: what changed, and the old and new content (b"" when absent).
    Edits, hunks and the binary check are derived from the content when formatting."""
    path: str
    change: FileChange
    old: bytes = b""
    new: bytes = b""


def matches_pathspecs(path: str, pathspecs: Optional[List[str]]) -> bool:
    """A repository-relative path matches a pathspec that names it or a directory
    above it; '' (the repository root) matches everything. No pathspecs: all match."""
    if not pathspecs:
        return True
    return any(ps == "" or path == ps or path.startswith(ps + "/") for ps in pathspecs)


def _read_blob(repo_root: Path, sha: str) -> bytes:
    try:
        obj_type, data = read_object(repo_root, sha)
    except ObjectError as e:
        raise UnreadableBlobError(sha) from e
    if obj_type != "blob":
        raise UnreadableBlobError(sha)
    return data


def _worktree_version(repo_root: Path, path: str) -> Tuple[Optional[Version], bytes]:
    """The version of `path` on disk and its content. A directory (or nothing) at the
    path, or a path beyond a symlink, is absent, as in git; a file that exists but cannot be read is an error, not
    "unchanged"."""
    disk_path = repo_root / path
    if symlinked_parent(repo_root, path) is not None or not (disk_path.is_file() or disk_path.is_symlink()):
        return None, b""
    try:
        mode, content = read_worktree_blob(disk_path)
    except OSError as e:
        raise CannotHashError(path, e) from e
    return Version(mode, hash_object("blob", content)[0]), content


def _file_diff(
    repo_root: Path,
    path: str,
    old: Optional[Version],
    new: Optional[Version],
    new_content: Optional[bytes] = None,
) -> FileDiff:
    """The diff of one path from `old` to `new` (at least one present). `new_content` is
    the new side's bytes when they come from the worktree, not the object store."""
    change: FileChange
    match old, new:
        case None, (mode, sha):
            change = Added(mode=mode, sha=sha)
        case (mode, sha), None:
            change = Deleted(mode=mode, sha=sha)
        case (old_mode, old_sha), (new_mode, new_sha):
            change = Modified(old_mode=old_mode, new_mode=new_mode, old_sha=old_sha, new_sha=new_sha)
        case _:
            raise AssertionError(f"{path}: absent on both sides")
    old_bytes = b"" if old is None else _read_blob(repo_root, old.sha)
    if new is None:
        new_bytes = b""
    elif new_content is not None:
        new_bytes = new_content
    else:
        new_bytes = _read_blob(repo_root, new.sha)
    return FileDiff(path=path, change=change, old=old_bytes, new=new_bytes)


def _tree_files(repo_root: Path, tree_sha: str) -> Dict[str, Version]:
    return flatten_tree(repo_root, tree_sha)


def _index_files(index: Index) -> Dict[str, Version]:
    return {path: Version(entry.mode, entry.sha1) for path, entry in index.entries.items()}


def _diff_maps(
    repo_root: Path,
    old_files: Dict[str, Version],
    new_files: Dict[str, Version],
    pathspecs: Optional[List[str]] = None,
    unmerged: Iterable[str] = (),
) -> Iterator[FileDiff]:
    """Differences between two flattened trees (or a tree and the index). `unmerged`
    paths are reported as Unmerged whatever the two sides hold."""
    unmerged = set(unmerged)
    for path in sorted(old_files.keys() | new_files.keys() | unmerged, key=names.to_bytes):
        if not matches_pathspecs(path, pathspecs):
            continue
        if path in unmerged:
            yield FileDiff(path=path, change=Unmerged())
            continue
        old, new = old_files.get(path), new_files.get(path)
        if old != new:
            yield _file_diff(repo_root, path, old, new)


def diff_trees(
    repo_root: Path,
    old_tree: str,
    new_tree: str,
    pathspecs: Optional[List[str]] = None,
) -> Iterator[FileDiff]:
    """Differences between two trees."""
    yield from _diff_maps(repo_root, _tree_files(repo_root, old_tree), _tree_files(repo_root, new_tree), pathspecs)


def diff_unstaged(
    repo_root: Path,
    pathspecs: Optional[List[str]] = None,
) -> Iterator[FileDiff]:
    """
    Compute unstaged changes: compares the Index against the Working Tree on disk.
    Only tracked files are considered (matches standard Git behavior).
    """
    index_path = repo_root / ".pygit" / "index"
    if not index_path.is_file():
        return
    index = Index.read_from(repo_root)
    index_mtime_ns = index_path.stat().st_mtime_ns

    unmerged = set(index.unmerged_paths())
    for path in sorted(index.all_paths(), key=names.to_bytes):
        if not matches_pathspecs(path, pathspecs):
            continue
        if path in unmerged:
            yield FileDiff(path=path, change=Unmerged())
            continue
        entry = index.entries[path]
        # Stat first: a file whose stat matches the index is not read (DD 5.1).
        if not is_modified(repo_root, entry, index_mtime_ns=index_mtime_ns):
            continue
        old = Version(entry.mode, entry.sha1)
        new, content = _worktree_version(repo_root, path)
        if new != old:
            yield _file_diff(repo_root, path, old, new, content)


def diff_staged(
    repo_root: Path,
    tree_sha: Optional[str] = None,
    pathspecs: Optional[List[str]] = None,
) -> Iterator[FileDiff]:
    """
    Compute staged changes: compares a tree (defaults to HEAD's) against the Index.
    """
    index = Index.read_from(repo_root)
    if tree_sha is None:
        try:
            head_sha = get_head(repo_root).commit
        except BrokenRefError:  # git diffs against the empty tree, as for an unborn HEAD
            head_sha = None
        tree_sha = _tree_of(repo_root, head_sha) if head_sha else None
    old_files = _tree_files(repo_root, tree_sha) if tree_sha else {}
    yield from _diff_maps(repo_root, old_files, _index_files(index), pathspecs, index.unmerged_paths())


def diff_tree_worktree(
    repo_root: Path,
    tree_sha: str,
    pathspecs: Optional[List[str]] = None,
) -> Iterator[FileDiff]:
    """
    Compute differences between a tree and the working tree, as `git diff <tree>`: the
    working tree as the index sees it. A path the index tracks (merged, or in conflict)
    is read from the disk; a path of the tree that the index does not track is absent
    (its deletion is staged), even when a file of that name exists: that file is
    untracked, not a new version.
    """
    tree_files = _tree_files(repo_root, tree_sha)
    index = Index.read_from(repo_root)
    tracked = index.entries.keys() | set(index.unmerged_paths())
    for path in sorted(tree_files.keys() | tracked, key=names.to_bytes):
        if not matches_pathspecs(path, pathspecs):
            continue
        old = tree_files.get(path)
        if path in tracked:
            new, content = _worktree_version(repo_root, path)
        else:
            new, content = None, b""
        if old != new:
            yield _file_diff(repo_root, path, old, new, content)


class DiffArgsError(DiffError):
    """The arguments name no diff pygit can compute."""
    pass


@dataclass(frozen=True)
class DiffRequest:
    """A diff to run: 0, 1 or 2 trees (from revisions), --cached, and repository-relative
    pathspecs ('' = the whole repository; none = everything)."""
    trees: Tuple[str, ...] = ()
    cached: bool = False
    pathspecs: Tuple[str, ...] = ()


def _tree_of(repo_root: Path, sha: str) -> Optional[str]:
    """The tree a commit or tree object stands for; None for any other object."""
    obj_type, payload = read_object(repo_root, sha)
    if obj_type == "commit":
        return parse_commit(payload).tree_sha
    return sha if obj_type == "tree" else None


def parse_diff_args(
    repo_root: Path,
    args: List[str],
    cached: bool = False,
    cwd: Optional[Path] = None,
) -> DiffRequest:
    """
    Split diff's arguments into revisions and paths, as git does:

    - With '--', the arguments before it are revisions and those after it are paths,
      which need not exist.
    - Without '--', arguments are revisions while they resolve as one, and the rest
      are paths. Each path must exist on disk, so that a mistyped revision is an error
      instead of a filter that matches nothing.
    - Paths are relative to the current directory and must be inside the repository.
    """
    cwd = Path(os.path.abspath(cwd or Path.cwd()))
    if "--" in args:
        split = args.index("--")
        revs, paths = args[:split], args[split + 1:]
    else:
        n = 0
        while n < len(args) and resolve_ref(repo_root, args[n]) is not None:
            n += 1
        revs, paths = args[:n], args[n:]
        for path in paths:
            # lexists: a dangling symlink is a path. '' would name cwd itself, so it is no path.
            if path == "" or not os.path.lexists(cwd / path):
                raise DiffArgsError(
                    f"ambiguous argument '{path}': not a revision or a path in the "
                    "working tree (use '--' to separate them)"
                )

    if len(revs) > 2:
        raise DiffArgsError("more than two revisions are not supported")
    if cached and len(revs) == 2:
        raise DiffArgsError("--cached takes at most one revision")
    trees = []
    for rev in revs:
        sha = resolve_ref(repo_root, rev)
        if sha is None:
            raise DiffArgsError(f"bad revision '{rev}'")
        tree = _tree_of(repo_root, sha)
        if tree is None:
            raise DiffArgsError(f"'{rev}' is not a commit or a tree")
        trees.append(tree)
    pathspecs = tuple(to_repo_path(repo_root, path, cwd) for path in paths)
    return DiffRequest(trees=tuple(trees), cached=cached, pathspecs=pathspecs)


def run_diff(repo_root: Path, request: DiffRequest) -> Iterator[FileDiff]:
    """The FileDiffs a DiffRequest asks for."""
    pathspecs = list(request.pathspecs)
    match request.trees:
        case ():
            if request.cached:
                return diff_staged(repo_root, pathspecs=pathspecs)
            return diff_unstaged(repo_root, pathspecs)
        case (tree,):
            if request.cached:
                return diff_staged(repo_root, tree, pathspecs)
            return diff_tree_worktree(repo_root, tree, pathspecs)
        case (old_tree, new_tree):
            return diff_trees(repo_root, old_tree, new_tree, pathspecs)
    raise AssertionError(f"{len(request.trees)} trees")


def _edits(old: bytes, new: bytes) -> List[Edit]:
    return myers_diff(split_lines(old), split_lines(new))


def _is_type_change(change: FileChange) -> bool:
    return isinstance(change, Modified) and stat.S_IFMT(change.old_mode) != stat.S_IFMT(change.new_mode)


def format_file_diff(file_diff: FileDiff, numstat: bool = False) -> str:
    """
    Format a single FileDiff into Git-compatible string output.
    Supports unified diff format and machine-readable numstat format.
    """
    path, change = file_diff.path, file_diff.change
    if isinstance(change, Unmerged):  # git quotes the name in --numstat only
        return f"0\t0\t{names.quote(path)}\n" if numstat else f"* Unmerged path {path}\n"
    if numstat:
        if is_binary(file_diff.old) or is_binary(file_diff.new):
            return f"-\t-\t{names.quote(path)}\n"
        added, removed = compute_numstat(_edits(file_diff.old, file_diff.new))
        return f"{added}\t{removed}\t{names.quote(path)}\n"
    if isinstance(change, Modified) and _is_type_change(change):
        # git shows a file <-> symlink change as the old path deleted and the new one added.
        return (_format_patch(path, Deleted(mode=change.old_mode, sha=change.old_sha), file_diff.old, b"")
                + _format_patch(path, Added(mode=change.new_mode, sha=change.new_sha), b"", file_diff.new))
    return _format_patch(path, change, file_diff.old, file_diff.new)


def _format_patch(path: str, change: FileChange, old: bytes, new: bytes) -> str:
    # The prefix is quoted with the name, as git does: "a/\303\274".
    a_label, b_label = names.quote(f"a/{path}"), names.quote(f"b/{path}")
    out: List[str] = [f"diff --git {a_label} {b_label}\n"]
    match change:
        case Added(mode=mode, sha=sha):
            out += [f"new file mode {mode:o}\n", f"index 0000000..{short(sha)}\n"]
            a_label = "/dev/null"
        case Deleted(mode=mode, sha=sha):
            out += [f"deleted file mode {mode:o}\n", f"index {short(sha)}..0000000\n"]
            b_label = "/dev/null"
        case Modified(old_mode=old_mode, new_mode=new_mode, old_sha=old_sha, new_sha=new_sha):
            if old_mode != new_mode:
                out += [f"old mode {old_mode:o}\n", f"new mode {new_mode:o}\n"]
            if old_sha == new_sha:  # mode-only change: no index line, no content
                return "".join(out)
            # The mode goes on the index line only when it did not change.
            mode_suffix = f" {new_mode:o}" if old_mode == new_mode else ""
            out.append(f"index {short(old_sha)}..{short(new_sha)}{mode_suffix}\n")
        case Unmerged():
            raise AssertionError("an unmerged path has no patch")
    if is_binary(old) or is_binary(new):
        out.append(f"Binary files {a_label} and {b_label} differ\n")
    else:
        hunks = generate_unified_hunks(_edits(old, new))
        # On the --- and +++ lines git ends a name that has a space with a tab, so that
        # patch knows where the name ends (/dev/null is no name).
        end = "\t" if " " in path else ""
        a_line = a_label if a_label == "/dev/null" else a_label + end
        b_line = b_label if b_label == "/dev/null" else b_label + end
        out.append(format_unified_diff(a_path=path, b_path=path, hunks=hunks, a_label=a_line, b_label=b_line))
    return "".join(out)
