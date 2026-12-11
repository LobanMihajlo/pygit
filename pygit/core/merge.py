"""
Tree-level 3-way merge (DD Section 5.3 & Section 7 M5), structured like git's merge-ort:

1. merge_trees() merges in memory, like `git merge-tree --write-tree`: plan_tree_merge()
   decides every path from base/ours/theirs (a pure function), then line merges run.
   The result is the merged tree (a conflicted path holds what goes into the worktree)
   and the conflict stages. Only new objects are written; worktree and index are untouched.
2. merge() moves the worktree and the index from HEAD's tree to the merged tree with
   checkout's two-tree rules (refusing before any write if local work would be lost),
   records the conflict stages, then commits or leaves MERGE_HEAD.
3. abort_merge() is git's `reset --merge`: only the paths the merge changed go back to
   HEAD; other local edits survive.

Order of writes in a 3-way merge (DD Section 4.4): all checks and refusals first, then
MERGE_HEAD/MERGE_MSG, then worktree and index. An interrupted merge therefore always
leaves MERGE_HEAD behind, so it is recognisable and can be aborted or committed.
"""

from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

from pygit import names
from pygit.algo.graph import MultipleMergeBasesError, NoMergeBaseError, find_merge_base
from pygit.algo.merge import merge3
from pygit.core.checkout import CheckoutPlan, Version, apply_checkout_plan, plan_checkout
from pygit.core.commit import MergeParent, commit_holding_head, parse_commit
from pygit.core.identity import resolve_identity
from pygit.core.index import MODE_SYMLINK, Index, IndexEntry, update_index
from pygit.core.log import load_commit_graph
from pygit.core.refs import (
    HeadLock,
    RefError,
    UnsupportedRevisionError,
    clear_merge_state,
    matched_ref,
    resolve_commit,
    write_merge_state,
)
from pygit.core.worktree import BeyondSymlinkError, is_gone, is_modified, symlinked_parent
from pygit.core.tree import flatten_tree
from pygit.errors import PygitError
from pygit.storage.objects import read_object, write_object


class MergeError(PygitError):
    """Base exception for merge errors."""
    pass


class UnresolvedMergeError(MergeError):
    """Raised when attempting to merge while an unresolved merge conflict exists."""
    prefix = "error"  # git's text: an error line, then a fatal one (exit 128)

    def __init__(self) -> None:
        super().__init__(
            "Merging is not possible because you have unmerged files.\n"
            "fatal: Exiting because of an unresolved conflict."
        )


class NoMergeToAbortError(MergeError):
    """Raised when attempting to abort a merge when no MERGE_HEAD exists."""
    pass


class AbortBlockedError(MergeError):
    """
    Raised when `merge --abort` would lose work: a path the merge changed (merged
    cleanly, stage 0) also has unstaged edits in the worktree. Nothing is changed.
    """

    prefix = "error"  # git's text: an error line, then a fatal one (exit 128)

    def __init__(self, path: str):
        self.path = path
        super().__init__(
            f"Entry '{path}' not uptodate. Cannot merge.\n"
            "fatal: Could not reset index file to revision 'HEAD'."
        )


class StagedChangesError(MergeError):
    """
    Raised when the index differs from HEAD before a 3-way merge. The merge result is
    built in the index, so staged changes would be folded into the merge commit.
    """
    exit_code = 2  # git: the merge strategy refused

    def __init__(self, paths: List[str]):
        self.paths = paths
        super().__init__(
            "Your local changes to the following files would be overwritten by merge:\n  "
            + " ".join(paths)
        )


class WorkingTreeCollisionError(MergeError):
    """Raised when updating the worktree to the merge result would lose local changes or untracked files."""

    def __init__(self, message: str, exit_code: int):
        super().__init__(message)
        self.exit_code = exit_code


# git's exit code when the worktree update refuses: a fast-forward refuses with 1, the
# merge strategy with 2, and a merge into a branch with no commit dies (its read-tree
# fails) with 128.
REFUSED_FAST_FORWARD, REFUSED_MERGE, REFUSED_INTO_UNBORN = 1, 2, 128


class NotSomethingWeCanMergeError(RefError):
    """The argument names no commit (git: "merge: <name> - not something we can merge", exit 1)."""
    prefix = "merge"
    exit_code = 1

    def __init__(self, name: str):
        super().__init__(f"{name} - not something we can merge")


class ConflictKind(StrEnum):
    """The kinds of per-path conflict, named as in git's 'CONFLICT (<kind>)' messages."""
    MODIFY_DELETE = "modify/delete"
    CONTENT = "content"
    ADD_ADD = "add/add"
    DISTINCT_TYPES = "distinct types"


@dataclass(frozen=True)
class LineMerge:
    """Both sides changed a regular file in different ways: merge3 decides the content."""
    base: Version
    ours: Tuple[int, str]
    theirs: Tuple[int, str]
    mode: int  # 3-way merged mode; ours when both sides changed it differently
    mode_conflict: bool


@dataclass(frozen=True)
class PathPlan:
    """
    The planned outcome for one path.
      path:       where the result lands (renamed for file/directory and distinct types)
      result:     what the merged tree holds there (None: nothing), or a LineMerge to run
      stages:     index stages {1: base, 2: ours, 3: theirs} if the path is conflicted
                  (a LineMerge gets them only if its line merge conflicts)
      kind:       which CONFLICT message git prints for this path, if any
      moved_from: the original path, if a directory forced the file to move away
    """
    path: str
    result: Union[Version, LineMerge]
    stages: Dict[int, Tuple[int, str]] = field(default_factory=dict)
    kind: Optional[ConflictKind] = None
    moved_from: Optional[str] = None


def _is_link(version: Tuple[int, str]) -> bool:
    return version[0] == MODE_SYMLINK


def _merge_modes(base: Version, ours: Tuple[int, str], theirs: Tuple[int, str]) -> Tuple[int, bool]:
    """3-way merge of the modes of two regular files: (mode, conflicted)."""
    if ours[0] == theirs[0]:
        return ours[0], False
    if base is not None and base[0] == ours[0]:
        return theirs[0], False
    if base is not None and base[0] == theirs[0]:
        return ours[0], False
    return ours[0], True


def _unique_path(path: str, label: str, taken: Set[str]) -> str:
    """git's name for a moved file: path~label ('/' in label -> '_'), then _0, _1, ... if taken."""
    candidate = f"{path}~{label.replace('/', '_')}"
    unique, n = candidate, 0
    while unique in taken:
        unique = f"{candidate}_{n}"
        n += 1
    taken.add(unique)
    return unique


def _plan_path(
    path: str,
    base: Version,
    ours: Version,
    theirs: Version,
    ours_label: str,
    theirs_label: str,
    taken: Set[str],
) -> List[PathPlan]:
    """Decide one path from its three versions (git's per-path rules)."""
    if ours == theirs:
        return [PathPlan(path, ours)]  # same on both sides (also: both deleted)
    if base == ours:
        return [PathPlan(path, theirs)]  # only theirs changed it (edit, add or delete)
    if base == theirs:
        return [PathPlan(path, ours)]  # only ours changed it

    # Both sides changed the path, in different ways
    stages = {s: v for s, v in ((1, base), (2, ours), (3, theirs)) if v is not None}
    if ours is None or theirs is None:
        return [PathPlan(path, ours or theirs, stages, ConflictKind.MODIFY_DELETE)]

    if _is_link(ours) != _is_link(theirs):
        # A symlink and a regular file cannot be merged. git keeps the symlink at the path
        # and moves the regular file to path~<its side>; the base stage goes with the
        # side of the same type.
        file_stage, link_stage = (2, 3) if _is_link(theirs) else (3, 2)
        file_version, link_version = (ours, theirs) if file_stage == 2 else (theirs, ours)
        base_is_link = base is not None and _is_link(base)
        link_stages = {link_stage: link_version, **({1: base} if base_is_link else {})}
        file_stages = {file_stage: file_version, **({1: base} if base and not base_is_link else {})}
        file_label = ours_label if file_stage == 2 else theirs_label
        return [
            PathPlan(path, link_version, link_stages, ConflictKind.DISTINCT_TYPES),
            PathPlan(_unique_path(path, file_label, taken), file_version, file_stages),
        ]

    if _is_link(ours):
        # Two different symlink targets: never merged line by line; ours stays on disk
        kind = ConflictKind.ADD_ADD if base is None else ConflictKind.CONTENT
        return [PathPlan(path, ours, stages, kind)]

    mode, mode_conflict = _merge_modes(base, ours, theirs)
    return [PathPlan(path, LineMerge(base, ours, theirs, mode, mode_conflict))]


def _move_files_out_of_directories(
    plans: List[PathPlan],
    ours: Dict[str, Tuple[int, str]],
    ours_label: str,
    theirs_label: str,
    taken: Set[str],
) -> List[PathPlan]:
    """
    File/directory conflicts, decided on the merge's outcome, not on its inputs: a file
    that survives the merge while another surviving path lies below it cannot both be
    stored. git moves the file (with its stages) to path~<side it came from>.

    Exactly one side holds the file: a side with the directory cannot also have the
    file, so the file comes from the other side.
    """
    dirs = set()
    for plan in plans:
        if plan.result is not None:
            parts = plan.path.split("/")
            dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))

    moved = []
    for plan in plans:
        if plan.result is None or plan.path not in dirs:
            moved.append(plan)
            continue
        side = 2 if (2 in plan.stages if plan.stages else plan.result == ours.get(plan.path)) else 3
        stages = plan.stages or {side: plan.result}
        label = ours_label if side == 2 else theirs_label
        moved.append(replace(plan, path=_unique_path(plan.path, label, taken), stages=stages, moved_from=plan.path))
    return moved


def plan_tree_merge(
    base: Dict[str, Tuple[int, str]],
    ours: Dict[str, Tuple[int, str]],
    theirs: Dict[str, Tuple[int, str]],
    ours_label: str,
    theirs_label: str,
) -> List[PathPlan]:
    """
    Decide every path of a 3-way merge of flattened trees (path -> (mode, sha)).
    Pure: no disk access; line merges are planned (LineMerge) but not run.
    """
    paths = set(base) | set(ours) | set(theirs)
    # A moved file must not take the name of a path or of a directory in any of the
    # three trees (git's set of merge paths holds both): a file d~HEAD cannot be stored
    # where a directory d~HEAD holds d~HEAD/keep.
    taken = paths | {path[:i] for path in paths for i, c in enumerate(path) if c == "/"}
    plans: List[PathPlan] = []
    for path in sorted(paths, key=names.to_bytes):
        plans.extend(_plan_path(path, base.get(path), ours.get(path), theirs.get(path), ours_label, theirs_label, taken))
    return _move_files_out_of_directories(plans, ours, ours_label, theirs_label, taken)


@dataclass(frozen=True)
class TreeMerge:
    """
    Result of merging three trees in memory.
      tree:      the merged tree (path -> (mode, sha)); a conflicted path holds what goes
                 into the worktree (e.g. the file with conflict markers)
      conflicts: path -> {stage: (mode, sha)} for the index
    """
    tree: Dict[str, Tuple[int, str]]
    conflicts: Dict[str, Dict[int, Tuple[int, str]]]
    messages: List[str]

    @property
    def clean(self) -> bool:
        return not self.conflicts


def _run_line_merge(
    repo_root: Path,
    path: str,
    plan: LineMerge,
    ours_label: str,
    theirs_label: str,
    messages: List[str],
) -> Tuple[Tuple[int, str], bool]:
    """Merge a regular file's content: ((mode, merged blob sha), conflicted)."""
    if plan.ours[1] == plan.theirs[1]:
        return (plan.mode, plan.ours[1]), plan.mode_conflict  # same content, only modes differ
    messages.append(f"Auto-merging {path}")
    merged = merge3(
        base=read_object(repo_root, plan.base[1])[1] if plan.base else b"",
        ours=read_object(repo_root, plan.ours[1])[1],
        theirs=read_object(repo_root, plan.theirs[1])[1],
        ours_label=ours_label,
        theirs_label=theirs_label,
    )
    merged_sha = write_object(repo_root, "blob", merged.content)
    return (plan.mode, merged_sha), merged.is_conflict or plan.mode_conflict


def _conflict_message(kind: ConflictKind, path: str, stages: Dict[int, Tuple[int, str]], ours_label: str, theirs_label: str) -> str:
    if kind == ConflictKind.MODIFY_DELETE:
        deleted_in, modified_in = (theirs_label, ours_label) if 2 in stages else (ours_label, theirs_label)
        return (
            f"CONFLICT (modify/delete): {path} deleted in {deleted_in} and modified in {modified_in}.  "
            f"Version {modified_in} of {path} left in tree."
        )
    if kind == ConflictKind.DISTINCT_TYPES:
        return (
            f"CONFLICT (distinct types): {path} had different types on each side; "
            "renamed one of them so each can be recorded somewhere."
        )
    return f"CONFLICT ({kind}): Merge conflict in {path}"


def merge_trees(
    repo_root: Path,
    base_tree_sha: Optional[str],
    ours_tree_sha: str,
    theirs_tree_sha: str,
    ours_label: str = "HEAD",
    theirs_label: str = "branch",
) -> TreeMerge:
    """
    Merge three trees in memory (like `git merge-tree --write-tree`): plan every path,
    run the line merges, and return the merged tree and the conflicts. Writes only new
    blobs (merged contents); the worktree and the index are not touched.
    """
    base = flatten_tree(repo_root, base_tree_sha) if base_tree_sha else {}
    ours = flatten_tree(repo_root, ours_tree_sha)
    theirs = flatten_tree(repo_root, theirs_tree_sha)

    tree: Dict[str, Tuple[int, str]] = {}
    conflicts: Dict[str, Dict[int, Tuple[int, str]]] = {}
    messages: List[str] = []
    for plan in plan_tree_merge(base, ours, theirs, ours_label, theirs_label):
        result, stages, kind = plan.result, plan.stages, plan.kind
        if plan.moved_from is not None:
            side = ours_label if 2 in stages else theirs_label
            messages.append(
                f"CONFLICT (file/directory): directory in the way of {plan.moved_from} from {side}; "
                f"moving it to {plan.path} instead."
            )
        if isinstance(result, LineMerge):
            line_merge = result
            result, conflicted = _run_line_merge(repo_root, plan.path, line_merge, ours_label, theirs_label, messages)
            if conflicted:
                stages = {
                    s: v for s, v in ((1, line_merge.base), (2, line_merge.ours), (3, line_merge.theirs)) if v is not None
                }
                kind = ConflictKind.ADD_ADD if line_merge.base is None else ConflictKind.CONTENT
        if kind is not None:
            messages.append(_conflict_message(kind, plan.path, stages, ours_label, theirs_label))
        if result is not None:
            tree[plan.path] = result
        if stages:
            conflicts[plan.path] = stages
    if conflicts:
        messages.append("Automatic merge failed; fix conflicts and then commit the result.")
    return TreeMerge(tree, conflicts, messages)


def _plan_worktree_update(
    repo_root: Path,
    index: Index,
    head_tree: Dict[str, Tuple[int, str]],
    merged_tree: Dict[str, Tuple[int, str]],
    refusal_exit_code: int,
) -> CheckoutPlan:
    """
    Plan moving the worktree and the index from HEAD's tree to the merged tree with
    checkout's two-tree rules, as git does (a merge's worktree update is a checkout of
    its result): paths the merge does not change keep your local edits; a change that
    would overwrite local work or untracked files refuses here, before anything is
    written. Runs inside update_index(); the caller applies the plan.
    """
    if index.has_conflicts():
        raise UnresolvedMergeError()
    plan = plan_checkout(repo_root, index, head_tree, merged_tree, force=False)
    message = plan.refusal_message("merge")
    if message:
        raise WorkingTreeCollisionError(message, refusal_exit_code)
    return plan


def _fast_forward_worktree(
    repo_root: Path, index: Index, head_tree: Dict[str, Tuple[int, str]], target_tree: Dict[str, Tuple[int, str]],
    refusal_exit_code: int = REFUSED_FAST_FORWARD,
) -> None:
    """Runs inside update_index(): a fast-forward is a switch to the target tree."""
    plan = _plan_worktree_update(repo_root, index, head_tree, target_tree, refusal_exit_code)
    apply_checkout_plan(repo_root, plan, index)


def _apply_tree_merge(
    repo_root: Path,
    index: Index,
    head_tree: Dict[str, Tuple[int, str]],
    result: TreeMerge,
    target_sha: str,
    merge_msg: str,
) -> None:
    """
    Runs inside update_index(): check the index, refuse or plan the worktree update,
    mark the merge as in progress, then update worktree + index and record conflicts.
    """
    if index.has_conflicts():
        raise UnresolvedMergeError()
    # A path of HEAD beyond a symlink on disk is deleted from the worktree, and its local
    # state cannot be read or kept through the link. git refuses such a merge before its
    # merge strategy runs: it first saves the worktree's changes against HEAD, and staging
    # that path fails. (A fast-forward is a checkout and goes on; a path that is only
    # staged, not in HEAD, is refused below as a staged change, as in git.)
    for path in sorted(head_tree):
        link = symlinked_parent(repo_root, path)
        if link is not None:
            raise BeyondSymlinkError(f"cannot merge: '{path}' is beyond a symbolic link ('{link}')")
    # The merge commit is built from the index, so it must equal HEAD: a staged change
    # would otherwise end up in the merge commit unreviewed (or be overwritten).
    staged = index.staged_changes(head_tree)
    if staged:
        raise StagedChangesError(staged)
    plan = _plan_worktree_update(repo_root, index, head_tree, result.tree, REFUSED_MERGE)

    # Every check passed. MERGE_HEAD goes in before the first worktree write, so a merge
    # interrupted from here on is always recognisable as one (and can be aborted).
    write_merge_state(repo_root, target_sha, merge_msg)
    apply_checkout_plan(repo_root, plan, index)
    for path, stages in result.conflicts.items():
        index.remove(path)
        for stage, (mode, sha) in stages.items():
            index.add(IndexEntry.for_conflict(path, sha, mode, stage=stage))


class MergeStatus(StrEnum):
    """How a merge ended."""
    ALREADY_UP_TO_DATE = "already up to date"  # the target is already in HEAD's history
    FAST_FORWARD = "fast-forward"  # HEAD moved to the target, no merge commit
    CLEAN = "clean"  # a merge commit was created
    CONFLICT = "conflict"  # conflicts recorded; MERGE_HEAD left for commit or --abort


@dataclass(frozen=True)
class MergeResult:
    """High-level result of a branch or commit merge operation."""
    status: MergeStatus
    head_sha: str
    target_sha: str
    merge_base: Optional[str] = None  # None when merged into a branch with no commit
    merge_commit_sha: Optional[str] = None
    old_head_sha: Optional[str] = None  # None when merged into a branch with no commit
    conflicts: List[str] = field(default_factory=list)
    messages: List[str] = field(default_factory=list)


def _reset_merge(repo_root: Path, index: Index, head_tree: Dict[str, Tuple[int, str]]) -> None:
    """
    git's `reset --merge` to HEAD. Runs inside update_index(); the caller forgets the
    merge state once the index is written.

    Since a merge starts only when the index equals HEAD, every path whose index entry
    now differs from HEAD (conflicted, or merged differently) was changed by the merge,
    or staged afterwards; those paths go back to HEAD's version in the index and the
    worktree, and are removed if HEAD does not have them. Paths whose index entry still
    equals HEAD are not touched, so local edits made before the merge survive.

    A merged (stage 0) path with unstaged edits on top refuses the whole abort, because
    resetting it would lose those edits; a file the user deleted holds none, so it is
    restored or stays removed like any other (DD Section 5.3). A conflicted path is reset even if you edited
    it: its worktree file holds the conflict, and its versions are in the stages.
    """
    unmerged = set(index.unmerged_paths())
    changed = set(index.staged_changes(head_tree)) | unmerged
    index_file = repo_root / ".pygit" / "index"
    index_mtime_ns = index_file.stat().st_mtime_ns if index_file.exists() else None
    for path in sorted(changed - unmerged):
        entry = index.get(path)
        if entry is None or is_gone(repo_root, path):
            continue  # a file that is gone has no edits to lose (git's verify_uptodate)
        if is_modified(repo_root, entry, index_mtime_ns=index_mtime_ns):
            raise AbortBlockedError(path)

    plan = CheckoutPlan(
        writes={p: head_tree[p] for p in changed if p in head_tree},
        removes=[p for p in changed if p not in head_tree],
    )
    apply_checkout_plan(repo_root, plan, index)


def abort_merge(repo_root: Path) -> None:
    """
    Abort the in-progress merge: restore the paths the merge changed to HEAD (keeping
    unrelated local edits), then forget the merge state.

    git's order (DD Section 4.4): the index is written first and the merge state is
    removed last, so an abort that fails or is interrupted on the way leaves MERGE_HEAD,
    and running `merge --abort` again finishes it. All of it runs under HEAD.lock: a
    commit cannot run in between and record the reset index (HEAD's tree) as a "merge"
    with the MERGE_HEAD still there.
    """
    with HeadLock(repo_root) as head:
        merge_head_path = repo_root / ".pygit" / "MERGE_HEAD"
        if not merge_head_path.exists():
            raise NoMergeToAbortError("There is no merge to abort (MERGE_HEAD missing).")

        _, head_sha = head.read()
        if head_sha is None:
            raise NoMergeToAbortError("There is no merge to abort.")

        head_tree = flatten_tree(repo_root, parse_commit(read_object(repo_root, head_sha)[1]).tree_sha)
        update_index(repo_root, lambda index: _reset_merge(repo_root, index, head_tree))
        clear_merge_state(repo_root)


# What a merged name is called in the default message, by the ref it resolved through.
_MERGED_KINDS = (("refs/heads/", "branch"), ("refs/tags/", "tag"), ("refs/remotes/", "remote-tracking branch"))


def merge_title(name: str, ref: Optional[str], current_branch: Optional[str]) -> str:
    """
    git's default merge message (fmt-merge-msg; DD Section 5.3). The name is kept as
    typed and called after the ref it resolved through (matched_ref): a branch, a tag,
    a remote-tracking branch, and otherwise (a SHA, ORIG_HEAD, refs/x) a commit. ' into
    <current branch>' follows unless that branch is main or master, and ' into HEAD' on
    a detached HEAD.
    """
    kind = next((kind for prefix, kind in _MERGED_KINDS if ref is not None and ref.startswith(prefix)), "commit")
    title = f"Merge {kind} '{name}'"
    if current_branch not in ("main", "master"):
        title += f" into {current_branch or 'HEAD'}"
    return title


def _commented(text: str) -> str:
    """
    text as comment lines of a commit message, as git writes them: '#' before every
    line, then a space unless the line is empty or starts with a tab. A name with a
    newline in it ("a\\nb") stays a comment on both lines, so no part of it is left in
    the message when the comments are removed.
    """
    return "".join(("#" if line == "" or line.startswith("\t") else "# ") + line + "\n"
                   for line in text.split("\n"))


def merge(
    repo_root: Path,
    branch_or_commit: str,
    message: Optional[str] = None,
) -> MergeResult:
    """
    High-level merge orchestrator (DD Section 5.2, 5.3, 7 M5).
    Already up to date, fast-forward (a two-tree switch to the target, like checkout),
    or a 3-way merge with the Lowest Common Ancestor as base.

    All of it runs under HEAD.lock (DD Section 4.4), from reading HEAD and the merge
    state to moving HEAD or recording the merge commit: no other command can switch
    branches, commit or end the merge in between.
    """
    with HeadLock(repo_root) as head:
        return _merge_holding_head(repo_root, head, branch_or_commit, message)


def _merge_holding_head(
    repo_root: Path,
    head: HeadLock,
    branch_or_commit: str,
    message: Optional[str],
) -> MergeResult:
    # Guard against starting a merge while an unmerged conflict exists
    merge_head_path = repo_root / ".pygit" / "MERGE_HEAD"
    if merge_head_path.exists() or Index.read_from(repo_root).has_conflicts():
        raise UnresolvedMergeError()

    # Resolve HEAD and Target
    current_branch, head_sha = head.read()
    try:
        target_sha = resolve_commit(repo_root, branch_or_commit)
    except UnsupportedRevisionError:
        raise  # a revision form pygit does not read: not a name that names nothing
    except RefError:
        raise NotSomethingWeCanMergeError(branch_or_commit) from None

    def tree_of(commit_sha: str) -> str:
        return parse_commit(read_object(repo_root, commit_sha)[1]).tree_sha

    if head_sha is None:
        # The current branch has no commit yet (DD Section 5.3): as in git, merging is a
        # fast-forward from nothing. The target's files are written (refused if they
        # would overwrite an untracked file or a staged change), then the branch is
        # created at the target's commit; it must still have none (expected_old_sha).
        target_tree = flatten_tree(repo_root, tree_of(target_sha))
        update_index(repo_root, lambda index: _fast_forward_worktree(repo_root, index, {}, target_tree,
                                                                     REFUSED_INTO_UNBORN))
        head.move(target_sha, expected_old_sha=None)
        return MergeResult(status=MergeStatus.FAST_FORWARD, head_sha=target_sha, target_sha=target_sha)

    # Build Commit DAG & Compute Merge Base (LCA)
    graph = load_commit_graph(repo_root, [head_sha, target_sha])
    try:
        merge_base = find_merge_base(graph, head_sha, target_sha)
    except NoMergeBaseError:
        raise MergeError("refusing to merge unrelated histories") from None
    except MultipleMergeBasesError:  # git would merge the bases first (recursive): not in the DD
        raise MergeError("multiple merge bases found") from None

    # Case 1: Already up to date
    if merge_base == target_sha:
        return MergeResult(
            status=MergeStatus.ALREADY_UP_TO_DATE,
            head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
        )

    ours_tree_sha = tree_of(head_sha)
    head_tree = flatten_tree(repo_root, ours_tree_sha)

    # Case 2: Fast-forward (merge_base == head_sha): not a merge, a switch to the target.
    # Staged and unstaged changes the target does not touch are carried over.
    if merge_base == head_sha:
        target_tree = flatten_tree(repo_root, tree_of(target_sha))
        update_index(repo_root, lambda index: _fast_forward_worktree(repo_root, index, head_tree, target_tree))
        head.move(target_sha, expected_old_sha=head_sha)
        return MergeResult(
            status=MergeStatus.FAST_FORWARD,
            head_sha=target_sha,
            old_head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
        )

    # Case 3: True 3-way merge: merge in memory, then update worktree + index under the lock
    res = merge_trees(
        repo_root=repo_root,
        base_tree_sha=tree_of(merge_base),
        ours_tree_sha=ours_tree_sha,
        theirs_tree_sha=tree_of(target_sha),
        ours_label="HEAD",
        theirs_label=branch_or_commit,
    )
    title = merge_title(branch_or_commit, matched_ref(repo_root, branch_or_commit), current_branch)
    if res.clean:
        merge_msg = message if message else f"{title}\n"
        # A clean merge commits at once: fail on a missing identity before writing
        # anything, not after the worktree has been updated (git checks it first too).
        resolve_identity(repo_root)
    else:
        title = message.strip() if message else title
        conflicts = "".join(_commented(f"\t{path}") for path in sorted(res.conflicts, key=names.to_bytes))
        merge_msg = f"{title}\n\n# Conflicts:\n{conflicts}"
    update_index(repo_root, lambda index: _apply_tree_merge(repo_root, index, head_tree, res, target_sha, merge_msg))

    if not res.clean:
        # MERGE_HEAD and MERGE_MSG are written: `commit` finishes the merge once the
        # conflicts are resolved, `merge --abort` undoes it.
        return MergeResult(
            status=MergeStatus.CONFLICT,
            head_sha=head_sha,
            target_sha=target_sha,
            merge_base=merge_base,
            conflicts=sorted(res.conflicts, key=names.to_bytes),
            messages=res.messages,
        )

    # Recorded by the same commit as `pygit commit` (DD 2.4): under index.lock it reads
    # the merged index, writes the two-parent commit, moves HEAD, and removes the merge
    # state last. The second parent and the HEAD merged into are passed, not read again
    # (DD 4.4): a command run since the index was written cannot change them, and if it
    # moved HEAD the commit refuses.
    commit_sha = commit_holding_head(
        head, message=merge_msg, merge=MergeParent(sha=target_sha, into_branch=current_branch, into_sha=head_sha),
    ).commit_sha
    return MergeResult(
        status=MergeStatus.CLEAN,
        head_sha=commit_sha,
        old_head_sha=head_sha,
        target_sha=target_sha,
        merge_base=merge_base,
        merge_commit_sha=commit_sha,
        messages=res.messages,
    )
