"""
Compatibility tests for PyGit checkout against native Git (DD Section 3.5.2 & 7 M4).
Cross-validates that PyGit checkout generates states 100% compliant with native Git.
"""

import argparse
import os
from pathlib import Path
import subprocess
import pytest

from pygit.core.checkout import CheckoutConflictError, checkout
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand
from pygit.core.refs import get_head


def _commit_pygit(repo: Path, message: str) -> str:
    """Stage and commit all modified files using PyGit."""
    files = []
    for root, _, filenames in os.walk(repo):
        if ".pygit" in root or ".git" in root:
            continue
        for f in filenames:
            rel = Path(root, f).relative_to(repo).as_posix()
            files.append(rel)
    if files:
        AddCommand.run(argparse.Namespace(paths=files))
    CommitCommand.run(argparse.Namespace(message=message, author=None, date=None))
    _, sha = get_head(repo)
    assert sha is not None
    return sha


def test_compat_pygit_checkout_git_fsck(compat_repo: Path):
    """git fsck --strict returns 0 after pygit checkout operations."""
    (compat_repo / "app.py").write_text("print('v1')", encoding="utf-8")
    _commit_pygit(compat_repo, "commit 1 on main")

    # Checkout new branch via PyGit
    checkout(compat_repo, "develop", create_branch_flag=True)
    (compat_repo / "feature.py").write_text("print('feat')", encoding="utf-8")
    _commit_pygit(compat_repo, "commit 2 on develop")

    # Switch back to main via PyGit
    checkout(compat_repo, "main")

    # Run git fsck --strict
    res = subprocess.run(["git", "fsck", "--strict"], cwd=compat_repo, capture_output=True, text=True)
    assert res.returncode == 0, f"git fsck failed: {res.stderr}"

    # Native git status must report clean working tree
    status_res = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status_res.stdout.strip() == ""


def test_compat_git_interoperability_bidirectional(compat_repo: Path):
    """Native git and PyGit can alternate checkouts seamlessly."""
    # Commit with PyGit on main
    (compat_repo / "readme.md").write_text("# PyGit", encoding="utf-8")
    _commit_pygit(compat_repo, "init readme")

    # Create branch using native git
    subprocess.run(["git", "checkout", "-b", "git-branch"], cwd=compat_repo, check=True)
    (compat_repo / "git_file.txt").write_text("created by git", encoding="utf-8")
    subprocess.run(["git", "add", "git_file.txt"], cwd=compat_repo, check=True)
    subprocess.run(["git", "commit", "-m", "commit by git"], cwd=compat_repo, check=True)

    # Switch to main using PyGit
    checkout(compat_repo, "main")
    assert not (compat_repo / "git_file.txt").exists()
    assert (compat_repo / "readme.md").is_file()

    # Switch back to git-branch using PyGit
    checkout(compat_repo, "git-branch")
    assert (compat_repo / "git_file.txt").read_text(encoding="utf-8") == "created by git"

    # Native git status should be clean
    status = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status.stdout.strip() == ""


def test_compat_checkout_conflict_parity_untracked(compat_repo: Path):
    """PyGit and Git have parity in rejecting checkouts over untracked files."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    _commit_pygit(compat_repo, "c1 on main")

    checkout(compat_repo, "feat", create_branch_flag=True)
    (compat_repo / "conflict.txt").write_text("from feat", encoding="utf-8")
    _commit_pygit(compat_repo, "c2 on feat")

    checkout(compat_repo, "main")

    # Add untracked conflict.txt
    (compat_repo / "conflict.txt").write_text("untracked in worktree", encoding="utf-8")

    # 1. PyGit checkout aborts
    with pytest.raises(CheckoutConflictError) as exc_info:
        checkout(compat_repo, "feat", force=False)
    assert "The following untracked working tree files would be overwritten" in str(exc_info.value)

    # 2. Native git checkout also aborts with exit code 1
    git_res = subprocess.run(["git", "checkout", "feat"], cwd=compat_repo, capture_output=True, text=True)
    assert git_res.returncode != 0
    assert "error: The following untracked working tree files would be overwritten by checkout:" in git_res.stderr


def test_compat_checkout_force_parity(compat_repo: Path):
    """PyGit checkout --force leaves the repository in a clean state matching Git."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    _commit_pygit(compat_repo, "c1 on main")

    checkout(compat_repo, "feat", create_branch_flag=True)
    (compat_repo / "f.txt").write_text("v2", encoding="utf-8")
    _commit_pygit(compat_repo, "c2 on feat")

    checkout(compat_repo, "main")

    # Dirty local change
    (compat_repo / "f.txt").write_text("dirty local change", encoding="utf-8")

    # Force checkout with PyGit
    res = checkout(compat_repo, "feat", force=True)
    assert res.branch_name == "feat"
    assert (compat_repo / "f.txt").read_text(encoding="utf-8") == "v2"

    # Native git confirms clean status
    status = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status.stdout.strip() == ""

    # Native git fsck confirms strict validity
    fsck = subprocess.run(["git", "fsck", "--strict"], cwd=compat_repo, capture_output=True, text=True)
    assert fsck.returncode == 0


def test_compat_detached_head_parity(compat_repo: Path):
    """PyGit detached HEAD is fully recognized by native git."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    c1 = _commit_pygit(compat_repo, "c1")

    (compat_repo / "f.txt").write_text("v2", encoding="utf-8")
    _commit_pygit(compat_repo, "c2")

    # Detached checkout via PyGit
    checkout(compat_repo, c1)

    # Native git status must report detached HEAD
    res = subprocess.run(["git", "status"], cwd=compat_repo, capture_output=True, text=True)
    assert (
        "HEAD detached at" in res.stdout
        or "HEAD detached from" in res.stdout
        or "Not currently on any branch" in res.stdout
    )

    fsck = subprocess.run(["git", "fsck", "--strict"], cwd=compat_repo, capture_output=True, text=True)
    assert fsck.returncode == 0


@pytest.mark.parametrize("umask", [0o022, 0o077, 0o002], ids=lambda m: f"umask{m:03o}")
def test_checkout_file_permissions_match_native_git_under_umask(repo: Path, tmp_path: Path, umask: int):
    """
    pygit and git both create worktree files as 0o666/0o777 filtered by the umask.
    Oracle: `git clone` (which checks the branch out) of the same repository,
    run under the same umask.
    """
    from pygit.cli import main

    date = ["--author", "A <a@example.com>", "--date", "1700000000 +0000"]
    (repo / "a.txt").write_bytes(b"data\n")
    (repo / "run.sh").write_bytes(b"#!/bin/sh\n")
    os.chmod(repo / "run.sh", 0o755)
    assert main(["add", "a.txt", "run.sh"]) == 0
    assert main(["commit", "-m", "files", *date]) == 0
    assert main(["checkout", "-b", "empty"]) == 0
    (repo / "a.txt").unlink()
    (repo / "run.sh").unlink()
    assert main(["add", "a.txt", "run.sh"]) == 0  # stages both deletions
    assert main(["commit", "-m", "empty", *date]) == 0

    old_umask = os.umask(umask)
    try:
        assert main(["checkout", "main"]) == 0  # pygit creates both files
    finally:
        os.umask(old_umask)

    native = tmp_path / "native"
    subprocess.run(
        ["git", "clone", "-q", "--branch", "main", str(repo / ".pygit"), str(native)],
        check=True, umask=umask,
    )

    for name in ("a.txt", "run.sh"):
        pygit_perms = oct(os.lstat(repo / name).st_mode & 0o777)
        git_perms = oct(os.lstat(native / name).st_mode & 0o777)
        assert pygit_perms == git_perms, name


# ---------------------------------------------------------------------------
# Differential test: pygit checkout vs git checkout on generated repositories
# ---------------------------------------------------------------------------
#
# A repository state is four "trees" over a tiny path set that contains a
# file/directory clash ("d" vs "d/x", "d/y"):
#   main  = HEAD's commit, feat = the target commit,
#   index = what is staged, disk = what is in the worktree.
# Each maps path -> version (an index into VERSIONS). index is derived from main and
# disk from index by random edits, so that most paths are unchanged (like real work)
# and the interesting mixes (staged + dirty + untracked + file/dir swaps) all occur.
# Git builds the repository; then `git checkout` and `pygit checkout` run on two
# copies and must agree: both refuse, or both succeed with the same index, HEAD and
# worktree. On refusal, both copies must be untouched.

import shutil
import stat
import tempfile

from hypothesis import HealthCheck, assume, example, given, settings
import hypothesis.strategies as st

from pygit.cli import main as pygit_main

PATHS = ["a", "b", "d", "d/x", "d/y"]
VERSIONS = [  # (git mode, blob content)
    (0o100644, b"1\n"),
    (0o100644, b"2\n"),
    (0o100755, b"1\n"),
    (0o120000, b"1"),  # symlink whose target is "1" (dangling is fine)
]
DIFF_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_AUTHOR_DATE": "1700000000 +0000",
    "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": "1700000000 +0000",
}


def _valid(tree: dict) -> bool:
    """A tree cannot hold a file 'd' and a directory 'd/' at once."""
    return not ("d" in tree and any(p.startswith("d/") for p in tree))


def _edited(draw, base: dict) -> dict:
    """base with each path changed (new version or removed) with probability 1/3."""
    out = dict(base)
    for path in PATHS:
        if draw(st.integers(0, 2)) == 0:
            version = draw(st.sampled_from([None, *range(len(VERSIONS))]))
            if version is None:
                out.pop(path, None)
            else:
                out[path] = version
    if not _valid(out):  # resolve a file/dir clash the edits created
        out.pop("d")
    return out


@st.composite
def repo_states(draw):
    tree = st.dictionaries(st.sampled_from(PATHS), st.integers(0, len(VERSIONS) - 1), max_size=4)
    main = draw(tree.filter(_valid))
    feat = draw(tree.filter(_valid))
    index = _edited(draw, main)
    disk = _edited(draw, index)
    return main, feat, index, disk


def _git(repo: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, input=stdin, capture_output=True, text=True, check=True,
        env=env or DIFF_ENV,
    ).stdout


def _build_repo(repo: Path, main: dict, feat: dict, index: dict, disk: dict) -> None:
    _git(repo, "init", "-q", "-b", "main")
    shas = [
        subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=content,
                       capture_output=True, check=True).stdout.decode().strip()
        for _, content in VERSIONS
    ]
    # git treats the empty tree as built in and never writes it; pygit needs the object
    subprocess.run(["git", "hash-object", "-w", "-t", "tree", "--stdin"], cwd=repo, input=b"",
                   capture_output=True, check=True)

    def index_info(tree: dict) -> str:
        return "".join(f"{VERSIONS[v][0]:o} {shas[v]}\t{p}\n" for p, v in sorted(tree.items()))

    def load_index(tree: dict, env: dict) -> None:
        _git(repo, "read-tree", "--empty", env=env)
        _git(repo, "update-index", "--index-info", stdin=index_info(tree), env=env)

    scratch_env = {**DIFF_ENV, "GIT_INDEX_FILE": str(repo / ".git" / "scratch-index")}
    for branch, tree in (("main", main), ("feat", feat)):
        load_index(tree, scratch_env)
        tree_sha = _git(repo, "write-tree", env=scratch_env).strip()
        commit_sha = _git(repo, "commit-tree", tree_sha, "-m", branch).strip()
        _git(repo, "update-ref", f"refs/heads/{branch}", commit_sha)
    (repo / ".git" / "scratch-index").unlink()

    load_index(index, DIFF_ENV)
    for path, v in sorted(disk.items()):
        mode, content = VERSIONS[v]
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == 0o120000:
            os.symlink(content, target)
        else:
            target.write_bytes(content)
            target.chmod(0o755 if mode == 0o100755 else 0o644)


def _snapshot(repo: Path, git_dir: str) -> dict:
    """Everything a checkout can change: HEAD, the index (as git reads it), the worktree."""
    worktree = {}
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in (".git", ".pygit")]
        rel_root = Path(root).relative_to(repo)
        for name in dirs + files:
            p = Path(root) / name
            rel = (rel_root / name).as_posix()
            if p.is_symlink():
                worktree[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                worktree[rel] = ("dir",)
            else:
                worktree[rel] = ("file", p.read_bytes(), bool(p.stat().st_mode & stat.S_IXUSR))
    return {
        "HEAD": (repo / git_dir / "HEAD").read_text(),
        "index": _git(repo, f"--git-dir={repo / git_dir}", "ls-files", "--stage"),
        "worktree": worktree,
    }


def _file_dir_clash(t1: dict, t2: dict) -> bool:
    """One tree has a file 'd' while the other has paths under 'd/'."""
    return ("d" in t1 and any(p.startswith("d/") for p in t2)) or (
        "d" in t2 and any(p.startswith("d/") for p in t1)
    )


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(state=repo_states(), force=st.booleans())
# Cases this test found while pygit's planner was written (state = main, feat, index, disk):
@example(state=({"a": 0, "b": 0}, {}, {}, {"b": 0}), force=False)  # deletion lands on untracked b
@example(state=({"a": 0, "b": 0, "d": 0}, {}, {}, {"d/x": 0}), force=False)  # ... on untracked dir d/
@example(state=({"a": 0, "d/x": 0}, {}, {}, {"d": 0}), force=False)  # ... under untracked file d
@example(state=({"a": 0, "d/y": 0}, {}, {"d/y": 0}, {"d": 0}), force=False)  # d/y's parent became a file
def test_checkout_matches_native_git_on_generated_states(state, force):
    main, feat, index, disk = state
    # Git silently drops a staged file that clashes (file vs dir) with main or feat;
    # pygit refuses or keeps it instead (pinned by named tests in test_checkout.py).
    assume(not _file_dir_clash(index, main) and not _file_dir_clash(index, feat))
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base"
        base.mkdir()
        _build_repo(base, main, feat, index, disk)
        with_git, with_pygit = Path(tmp) / "git", Path(tmp) / "pygit"
        shutil.copytree(base, with_git, symlinks=True)
        shutil.copytree(base, with_pygit, symlinks=True)
        (with_pygit / ".git").rename(with_pygit / ".pygit")

        args = ["checkout", *(["-f"] if force else []), "feat"]
        git_rc = subprocess.run(["git", *args], cwd=with_git, capture_output=True, env=DIFF_ENV).returncode
        cwd = os.getcwd()
        try:
            os.chdir(with_pygit)
            pygit_rc = pygit_main(args)
        finally:
            os.chdir(cwd)

        assert (pygit_rc == 0) == (git_rc == 0), f"git rc={git_rc}, pygit rc={pygit_rc}"
        assert _snapshot(with_pygit, ".pygit") == _snapshot(with_git, ".git")


@pytest.mark.parametrize(
    "state",
    [
        ({"b": 0}, {"b": 1}, {}, {"b": 0}),  # staged deletion of b, feat changes b
        ({}, {"a": 0}, {}, {"a": 0}),  # untracked a where feat adds a
        ({"a": 0, "b": 0}, {}, {}, {"b": 0}),  # untracked b where feat's deletion lands
    ],
    ids=["local_changes", "untracked_overwritten", "untracked_removed"],
)
def test_checkout_refusal_message_matches_native_git(state, tmp_path: Path, capsys: pytest.CaptureFixture):
    base, with_git = tmp_path / "base", tmp_path / "git"
    base.mkdir()
    _build_repo(base, *state)
    shutil.copytree(base, with_git, symlinks=True)
    (base / ".git").rename(base / ".pygit")
    git = subprocess.run(["git", "checkout", "feat"], cwd=with_git, capture_output=True, text=True, env=DIFF_ENV)

    cwd = os.getcwd()
    try:
        os.chdir(base)
        assert pygit_main(["checkout", "feat"]) == 1
    finally:
        os.chdir(cwd)
    assert git.returncode == 1
    assert capsys.readouterr().err == git.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["checkout", "{tree}"],
        ["checkout", "{blob}"],
        ["checkout", "{missing}"],
        ["checkout", "nosuch"],
        ["checkout", "-b", "nb", "{tree}"],
        ["checkout", "-b", "nb", "{missing}"],
        ["checkout", "-b", "nb", "nosuch"],
    ],
    ids=["tree", "blob", "missing_sha", "unknown_name", "b_from_tree", "b_from_missing_sha", "b_from_unknown_name"],
)
def test_checkout_rejects_targets_that_are_not_commits_like_git(
    compat_repo: Path, capsys: pytest.CaptureFixture, args: list
):
    """Every way to name something that is not a commit fails before anything changes,
    with git's message (no internal 'Object not found at /path' errors)."""
    (compat_repo / "f.txt").write_text("f\n", encoding="utf-8")
    _commit_pygit(compat_repo, "c1")
    names = {
        "tree": _git(compat_repo, "rev-parse", "HEAD^{tree}").strip(),
        "blob": _git(compat_repo, "rev-parse", "HEAD:f.txt").strip(),
        "missing": "0123456789012345678901234567890123456789",
    }
    args = [a.format(**names) for a in args]
    head_before = (compat_repo / ".pygit" / "HEAD").read_text()

    git = subprocess.run(["git", *args], cwd=compat_repo, capture_output=True, text=True, env=DIFF_ENV)
    capsys.readouterr()
    assert pygit_main(args) == 1

    assert git.returncode != 0
    assert capsys.readouterr().err == git.stderr
    assert (compat_repo / ".pygit" / "HEAD").read_text() == head_before
    assert not (compat_repo / ".pygit" / "refs" / "heads" / "nb").exists()
