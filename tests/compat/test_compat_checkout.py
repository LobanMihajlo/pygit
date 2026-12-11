"""
Compatibility tests for PyGit checkout against native Git (DD Section 3.5.2 & 7 M4).
Cross-validates that PyGit checkout generates states 100% compliant with native Git.
"""

import argparse
import os
from pathlib import Path
import subprocess
import pytest

from pygit.core.checkout import checkout
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.refs import get_head
from generators import draws, share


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
    CommitCommand.run(CommitOptions(message=message, author=None, date=None))
    sha = get_head(repo).commit
    assert sha is not None
    return sha


def test_checkout_back_and_forth_leaves_git_status_clean(compat_repo: Path):
    """After pygit switches branches both ways, git sees nothing to commit."""
    (compat_repo / "app.py").write_text("print('v1')", encoding="utf-8")
    _commit_pygit(compat_repo, "commit 1 on main")

    # Checkout new branch via PyGit
    checkout(compat_repo, "develop", create_branch_flag=True)
    (compat_repo / "feature.py").write_text("print('feat')", encoding="utf-8")
    _commit_pygit(compat_repo, "commit 2 on develop")

    # Switch back to main via PyGit
    checkout(compat_repo, "main")

    # Native git status must report clean working tree
    status_res = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status_res.stdout.strip() == ""


def test_compat_git_interoperability_bidirectional(compat_repo: Path):
    """pygit checks out a branch and a commit that git made; git then sees nothing to commit."""
    # Commit with PyGit on main
    (compat_repo / "readme.md").write_text("# PyGit", encoding="utf-8")
    _commit_pygit(compat_repo, "init readme")

    # Create branch using native git
    subprocess.run(["git", "checkout", "-b", "git-branch"], cwd=compat_repo, check=True)
    (compat_repo / "git_file.txt").write_text("created by git", encoding="utf-8")
    subprocess.run(["git", "add", "git_file.txt"], cwd=compat_repo, check=True)
    subprocess.run(["git", "commit", "-m", "commit by git"], cwd=compat_repo, check=True)

    subprocess.run(["git", "checkout", "-q", "main"], cwd=compat_repo, check=True)

    checkout(compat_repo, "git-branch")
    assert (compat_repo / "git_file.txt").read_text(encoding="utf-8") == "created by git"

    # Native git status should be clean
    status = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status.stdout.strip() == ""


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
    assert res.head.branch == "feat"
    assert (compat_repo / "f.txt").read_text(encoding="utf-8") == "v2"

    # Native git confirms clean status
    status = subprocess.run(["git", "status", "--porcelain"], cwd=compat_repo, capture_output=True, text=True)
    assert status.stdout.strip() == ""


def test_compat_detached_head_parity(compat_repo: Path):
    """git reads pygit's detached HEAD: no branch, HEAD at the commit checked out."""
    (compat_repo / "f.txt").write_text("v1", encoding="utf-8")
    c1 = _commit_pygit(compat_repo, "c1")

    (compat_repo / "f.txt").write_text("v2", encoding="utf-8")
    _commit_pygit(compat_repo, "c2")

    # Detached checkout via PyGit
    checkout(compat_repo, c1)

    assert subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=compat_repo).returncode == 1
    assert _git(compat_repo, "rev-parse", "HEAD").strip() == c1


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
# HEAD is main, main's commit detached, or a branch with no commit yet (unborn: HEAD's
# tree is empty, and the index holds whatever was staged before a first commit); the
# command is `checkout feat`, `checkout -b new` or `checkout -b new feat`.
# Git builds the repository; then `git checkout` and `pygit checkout` run on two
# copies and must agree: both refuse, or both succeed with the same index, HEAD and
# worktree. On refusal, both copies must be untouched.

import shutil
import stat
import tempfile

from hypothesis import HealthCheck, assume, example, given, settings
import hypothesis.strategies as st

from pygit.cli import main as pygit_main

PATHS = ["a", "b", "d", "d/x", "d/y", "é"]  # é: a name of two UTF-8 bytes, sorted after every ASCII name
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


# What repo_states must draw, with the least share of draws that has it (state = main,
# feat, index, disk; values index VERSIONS: 2 executable, 3 symlink).
REPO_STATE_REACH = {
    "non_ascii_path": (lambda s: any("é" in tree for tree in s), 0.05),
    "symlink": (lambda s: any(3 in tree.values() for tree in s), 0.05),
    "executable": (lambda s: any(2 in tree.values() for tree in s), 0.05),
    "file_in_one_branch_directory_in_the_other": (lambda s: not _valid({**s[0], **s[1]}), 0.02),
    "staged_change": (lambda s: s[2] != s[0], 0.05),
    "unstaged_change": (lambda s: s[3] != s[2], 0.05),
}


@pytest.mark.parametrize("feature", REPO_STATE_REACH)
def test_repo_states_reach(feature: str):
    has, least = REPO_STATE_REACH[feature]
    assert share(draws(repo_states()), has) >= least


def _git(repo: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, input=stdin, capture_output=True, text=True, check=True,
        env=env or DIFF_ENV,
    ).stdout


HEAD_STATES = ["branch", "detached", "unborn"]
COMMANDS = [["feat"], ["-b", "new"], ["-b", "new", "feat"]]


def _build_repo(repo: Path, main: dict, feat: dict, index: dict, disk: dict, head_state: str = "branch") -> None:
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
    if head_state == "detached":
        _git(repo, "update-ref", "--no-deref", "HEAD", _git(repo, "rev-parse", "main").strip())
    elif head_state == "unborn":
        _git(repo, "symbolic-ref", "HEAD", "refs/heads/fresh")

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
    """Everything a checkout can change: HEAD, the branches, the index (as git reads it), the worktree."""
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
        "branches": _git(repo, f"--git-dir={repo / git_dir}", "for-each-ref", "refs/heads"),
        "index": _git(repo, f"--git-dir={repo / git_dir}", "ls-files", "--stage"),
        "worktree": worktree,
    }


def _file_dir_clash(t1: dict, t2: dict) -> bool:
    """One tree has a file 'd' while the other has paths under 'd/'."""
    return ("d" in t1 and any(p.startswith("d/") for p in t2)) or (
        "d" in t2 and any(p.startswith("d/") for p in t1)
    )


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(state=repo_states(), force=st.booleans(), head_state=st.sampled_from(HEAD_STATES),
       command=st.sampled_from(COMMANDS))
# Cases this test found while pygit's planner was written (state = main, feat, index, disk):
@example(state=({"a": 0, "b": 0}, {}, {}, {"b": 0}), force=False, head_state="branch", command=["feat"])  # deletion lands on untracked b
@example(state=({"a": 0, "b": 0, "d": 0}, {}, {}, {"d/x": 0}), force=False, head_state="branch", command=["feat"])  # ... on untracked dir d/
@example(state=({"a": 0, "d/x": 0}, {}, {}, {"d": 0}), force=False, head_state="branch", command=["feat"])  # ... under untracked file d
@example(state=({"a": 0, "d/y": 0}, {}, {"d/y": 0}, {"d": 0}), force=False, head_state="branch", command=["feat"])  # d/y's parent became a file
# -f -b without a start point is a forced checkout of HEAD: the staged new file b goes
@example(state=({}, {}, {"b": 0}, {"b": 0}), force=True, head_state="branch", command=["-b", "new"])
# on a branch with no commit, -b only renames it (with -f too): staged and edited files stay
@example(state=({}, {"a": 0}, {"b": 0}, {"b": 1}), force=False, head_state="unborn", command=["-b", "new"])
@example(state=({}, {"a": 0}, {"b": 0}, {"b": 1}), force=True, head_state="unborn", command=["-b", "new"])
@example(state=({}, {"a": 0}, {}, {}), force=False, head_state="unborn", command=["-b", "fresh"])  # its own name
@example(state=({}, {"a": 0}, {}, {}), force=False, head_state="unborn", command=["-b", "feat"])  # exists: refused
@example(state=({}, {"a": 0}, {}, {}), force=False, head_state="unborn", command=["-b", "a..b"])  # invalid: refused
@example(state=({}, {"a": 0}, {"b": 0}, {"b": 0}), force=False, head_state="unborn", command=["-b", "new", "feat"])
def test_checkout_matches_native_git_on_generated_states(state, force, head_state, command, repository_check):
    main, feat, index, disk = state
    head = {} if head_state == "unborn" else main
    # Git silently drops a staged file that clashes (file vs dir) with HEAD or feat;
    # pygit refuses or keeps it instead (pinned by named tests in test_checkout.py).
    assume(not _file_dir_clash(index, head) and not _file_dir_clash(index, feat))
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "base"
        base.mkdir()
        _build_repo(base, main, feat, index, disk, head_state)
        with_git, with_pygit = Path(tmp) / "git", Path(tmp) / "pygit"
        shutil.copytree(base, with_git, symlinks=True)
        shutil.copytree(base, with_pygit, symlinks=True)
        (with_pygit / ".git").rename(with_pygit / ".pygit")

        args = ["checkout", *(["-f"] if force else []), *command]
        git_rc = subprocess.run(["git", *args], cwd=with_git, capture_output=True, env=DIFF_ENV).returncode
        cwd = os.getcwd()
        try:
            os.chdir(with_pygit)
            pygit_rc = pygit_main(args)
        finally:
            os.chdir(cwd)

        assert (pygit_rc == 0) == (git_rc == 0), f"git rc={git_rc}, pygit rc={pygit_rc}"
        assert _snapshot(with_pygit, ".pygit") == _snapshot(with_git, ".git")
        repository_check(with_pygit / ".pygit")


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
        ["checkout", "main", "nosuch.txt"],
        ["checkout", "-b", "nb", "main", "f.txt"],
    ],
    ids=["tree", "blob", "missing_sha", "unknown_name", "b_from_tree", "b_from_missing_sha", "b_from_unknown_name",
         "a_path_after_the_target", "b_with_a_path_after_the_start_point"],
)
def test_checkout_rejects_targets_that_are_not_commits_like_git(
    compat_repo: Path, args: list
):
    """Every way to name something that is not a commit is refused, as by git, before
    anything changes."""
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
    assert pygit_main(args) == git.returncode  # 128 (fatal), 1 for a name that matches nothing

    assert (compat_repo / ".pygit" / "HEAD").read_text() == head_before
    assert not (compat_repo / ".pygit" / "refs" / "heads" / "nb").exists()


@pytest.mark.parametrize(
    "existing, args",
    [
        ("x", ["-b", "x"]),
        ("x", ["-f", "-b", "x"]),
        (None, ["-b", "a..b"]),
        (None, ["-b", "x", "nowhere"]),
        ("a", ["-b", "a/b"]),
        ("a/b", ["-b", "a"]),
    ],
    ids=["name_exists", "name_exists_with_force", "invalid_name", "start_point_not_a_commit", "ref_a_in_the_way", "ref_a_b_in_the_way"],
)
def test_checkout_new_branch_refusals_match_git(
    tmp_path: Path, repo_with_commit: tuple[Path, str], existing, args: list[str]
):
    """git's errors creating the branch are fatal (exit 128) and leave the refs as they were."""
    repo, _ = repo_with_commit
    if existing:
        assert pygit_main(["branch", existing]) == 0
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)

    code = pygit_main(["checkout", *args])
    git = subprocess.run(
        ["git", "--git-dir", ".pygit", "--work-tree", ".", "checkout", *args], cwd=git_copy, capture_output=True
    )

    assert code == git.returncode == 128
    heads = Path(".pygit") / "refs" / "heads"
    assert sorted(p.relative_to(repo / heads).as_posix() for p in (repo / heads).rglob("*")) == sorted(
        p.relative_to(git_copy / heads).as_posix() for p in (git_copy / heads).rglob("*")
    )
