"""
gc's mark phase against native git (DD Section 4.3): the objects pygit keeps must be
exactly the objects git considers reachable from the same roots.

Oracle: `git rev-list --objects --all --indexed-objects`, which lists every object
reachable from HEAD and all refs plus every blob the index names. Like git's prune,
neither counts MERGE_HEAD as a root.
"""

import os
from pathlib import Path
import subprocess
import time

import pytest

from pygit.cli import main
from pygit.core.gc import find_reachable
from pygit.core.refs import get_head

GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
_tick = [1700000000]


def _commit(message: str) -> str:
    """Commit with a deterministic identity and a new date each time; returns the SHA."""
    _tick[0] += 1
    args = ["commit", "-m", message, "--author", "T <t@example.com>", "--date", f"{_tick[0]} +0000"]
    assert main(args) == 0
    sha = get_head(Path(".")).commit
    return sha


def _git_reachable(repo: Path) -> set[str]:
    out = subprocess.run(
        ["git", "--git-dir", ".pygit", "rev-list", "--objects", "--all", "--indexed-objects"],
        cwd=repo, env=GIT_ENV, capture_output=True, text=True, check=True,
    ).stdout
    return {line.split()[0] for line in out.splitlines()}


def _all_objects(repo: Path) -> set[str]:
    objects = repo / ".pygit" / "objects"
    return {d.name + f.name for d in objects.iterdir() if len(d.name) == 2 for f in d.iterdir()}


# --- repository states --------------------------------------------------------------

def _history_with_garbage(repo: Path) -> None:
    """Two commits over files, a directory, a symlink and an executable; a staged version
    replaced before committing (dangling blob); a deleted unmerged branch (dangling commit,
    tree and blob)."""
    (repo / "dir").mkdir()
    (repo / "dir" / "b.txt").write_text("b\n")
    (repo / "a.txt").write_text("a1\n")
    (repo / "run.sh").write_text("echo run\n")
    (repo / "run.sh").chmod(0o755)
    os.symlink("a.txt", repo / "link")
    assert main(["add", "."]) == 0
    _commit("c1")
    (repo / "a.txt").write_text("staged, then replaced\n")
    assert main(["add", "a.txt"]) == 0
    (repo / "a.txt").write_text("a2\n")
    assert main(["add", "a.txt"]) == 0
    _commit("c2")
    assert main(["checkout", "-b", "tmp"]) == 0
    (repo / "tmp.txt").write_text("only on tmp\n")
    assert main(["add", "tmp.txt"]) == 0
    _commit("on tmp")
    assert main(["checkout", "main"]) == 0
    assert main(["branch", "-D", "tmp"]) == 0


def _detached_head_commit(repo: Path) -> None:
    """A commit made on a detached HEAD: no ref names it, only HEAD."""
    (repo / "a.txt").write_text("a1\n")
    assert main(["add", "a.txt"]) == 0
    first = _commit("c1")
    assert main(["checkout", first]) == 0
    (repo / "a.txt").write_text("detached\n")
    assert main(["add", "a.txt"]) == 0
    _commit("on detached HEAD")


def _conflicted_merge_of_a_deleted_branch(repo: Path) -> None:
    """A conflicted merge of a commit whose branch was deleted: no root names that commit
    (MERGE_HEAD is not one), so its theirs blob is kept only by the index's stage 3."""
    (repo / "f.txt").write_text("base\n")
    assert main(["add", "f.txt"]) == 0
    _commit("base")
    assert main(["checkout", "-b", "side"]) == 0
    (repo / "f.txt").write_text("theirs\n")
    assert main(["add", "f.txt"]) == 0
    side = _commit("theirs")
    assert main(["checkout", "main"]) == 0
    assert main(["branch", "-D", "side"]) == 0
    (repo / "f.txt").write_text("ours\n")
    assert main(["add", "f.txt"]) == 0
    _commit("ours")
    assert main(["merge", side]) == 1  # conflict


def _staged_only(repo: Path) -> None:
    """No commit yet: the staged blob is reachable only through the index."""
    (repo / "a.txt").write_text("staged\n")
    assert main(["add", "a.txt"]) == 0


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_history_with_garbage, id="history_with_garbage"),
        pytest.param(_detached_head_commit, id="detached_head_commit"),
        pytest.param(_conflicted_merge_of_a_deleted_branch, id="conflicted_merge_of_a_deleted_branch"),
        pytest.param(_staged_only, id="staged_only"),
    ],
)
def test_reachable_objects_match_git(repo: Path, build):
    build(repo)
    assert find_reachable(repo) == _git_reachable(repo)


def test_unreachable_objects_are_exactly_what_git_leaves_out(repo: Path):
    """The state really has garbage, and pygit's reachable set leaves out the same objects."""
    _history_with_garbage(repo)
    unreachable = _all_objects(repo) - find_reachable(repo)
    assert len(unreachable) == 4  # replaced blob; tmp's commit, tree and blob
    assert unreachable == _all_objects(repo) - _git_reachable(repo)


def test_prune_leaves_exactly_the_objects_git_needs(repo: Path):
    """
    With every object past the grace period, `gc --prune` removes all the garbage and
    nothing else: what remains is exactly what git reaches (and conftest's
    `git fsck --strict` then finds nothing missing).
    """
    _history_with_garbage(repo)
    old = time.time() - 30 * 24 * 3600
    for path in (repo / ".pygit" / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))

    assert main(["gc", "--prune"]) == 0

    assert _all_objects(repo) == _git_reachable(repo)


def _git_would_prune(repo: Path) -> set[str]:
    """The objects `git prune --dry-run` with git's default grace period would remove."""
    out = subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", "prune", "--dry-run", "--expire=2.weeks.ago"],
        capture_output=True, text=True, check=True,
    ).stdout
    return {line.split()[0] for line in out.splitlines()}


@pytest.mark.parametrize("recent_on_top", [False, True], ids=["old_garbage_only", "recent_commit_on_old_garbage"])
def test_prune_removes_what_git_prune_removes(repo: Path, recent_on_top: bool):
    """
    With the history's garbage past the grace period, pygit removes exactly what git's
    prune removes. A recent commit written on top of the deleted branch's commit keeps
    that commit, its tree and blob in both (recent objects are roots, DD Section 4.3).
    """
    _history_with_garbage(repo)
    old = time.time() - 30 * 24 * 3600
    for path in (repo / ".pygit" / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))
    if recent_on_top:
        dangling = subprocess.run(
            ["git", f"--git-dir={repo / '.pygit'}", "fsck", "--no-reflogs", "--unreachable"],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        tmp_commit = dangling[dangling.index("commit") + 1]
        subprocess.run(
            ["git", f"--git-dir={repo / '.pygit'}", "commit-tree", f"{tmp_commit}^{{tree}}", "-p", tmp_commit,
             "-m", "recent"],
            capture_output=True, text=True, check=True,
            env={**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.com"},
        )
    before = _all_objects(repo)
    git_removes = _git_would_prune(repo)

    assert main(["gc", "--prune"]) == 0

    assert before - _all_objects(repo) == git_removes
    assert len(git_removes) == (1 if recent_on_top else 4)
