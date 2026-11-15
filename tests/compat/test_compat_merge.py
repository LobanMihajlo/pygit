"""
Native Git compatibility cross-validation for merge-base / Lowest Common Ancestor (LCA).
Implements Design Document Section 5.2, 6.2, and Section 7 (M5).
"""

import subprocess
from pathlib import Path

from pygit.algo.graph import (
    find_merge_base,
    find_merge_bases,
    is_ancestor,
    load_commit_graph,
)
from pygit.core.refs import resolve_ref


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """Run native git command in the test repository."""
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_compat_merge_base_linear(compat_repo: Path):
    """Verify merge-base on linear history matches native git merge-base."""
    (compat_repo / "file.txt").write_text("v1\n", encoding="utf-8")
    _run_git(compat_repo, "add", "file.txt")
    _run_git(compat_repo, "commit", "-m", "Commit 1")
    sha1 = resolve_ref(compat_repo, "HEAD")

    (compat_repo / "file.txt").write_text("v2\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Commit 2")
    sha2 = resolve_ref(compat_repo, "HEAD")

    (compat_repo / "file.txt").write_text("v3\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Commit 3")
    sha3 = resolve_ref(compat_repo, "HEAD")

    graph = load_commit_graph(compat_repo, [sha1, sha2, sha3])

    # Oracle 1: git merge-base sha1 sha3
    git_mb = _run_git(compat_repo, "merge-base", sha1, sha3).stdout.strip()
    pygit_mb = find_merge_base(graph, sha1, sha3)
    assert pygit_mb == git_mb == sha1

    # Oracle 2: git merge-base sha2 sha3
    git_mb2 = _run_git(compat_repo, "merge-base", sha2, sha3).stdout.strip()
    pygit_mb2 = find_merge_base(graph, sha2, sha3)
    assert pygit_mb2 == git_mb2 == sha2


def test_compat_merge_base_diverged_branches(compat_repo: Path):
    """Verify merge-base on diverged feature branch matches native git merge-base."""
    # Root commit
    (compat_repo / "common.txt").write_text("base\n", encoding="utf-8")
    _run_git(compat_repo, "add", "common.txt")
    _run_git(compat_repo, "commit", "-m", "Root commit")
    sha_base = resolve_ref(compat_repo, "HEAD")

    # Create feature branch
    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    _run_git(compat_repo, "add", "feature.txt")
    _run_git(compat_repo, "commit", "-m", "Feature commit")
    sha_feature = resolve_ref(compat_repo, "HEAD")

    # Main branch diverged
    _run_git(compat_repo, "checkout", "main")
    (compat_repo / "main.txt").write_text("main\n", encoding="utf-8")
    _run_git(compat_repo, "add", "main.txt")
    _run_git(compat_repo, "commit", "-m", "Main commit")
    sha_main = resolve_ref(compat_repo, "HEAD")

    graph = load_commit_graph(compat_repo, [sha_main, sha_feature])

    git_mb = _run_git(compat_repo, "merge-base", "main", "feature").stdout.strip()
    pygit_mb = find_merge_base(graph, sha_main, sha_feature)
    assert pygit_mb == git_mb == sha_base


def test_compat_merge_base_criss_cross(compat_repo: Path):
    """
    Verify multi-base detection on real criss-cross merge against git merge-base --all.
    """
    # 1. Base commit
    (compat_repo / "file.txt").write_text("base\n", encoding="utf-8")
    _run_git(compat_repo, "add", "file.txt")
    _run_git(compat_repo, "commit", "-m", "Base commit")

    # 2. Branch A from base
    _run_git(compat_repo, "checkout", "-b", "branch_a")
    (compat_repo / "a.txt").write_text("a\n", encoding="utf-8")
    _run_git(compat_repo, "add", "a.txt")
    _run_git(compat_repo, "commit", "-m", "Commit A")
    sha_a = resolve_ref(compat_repo, "HEAD")

    # 3. Branch B from base
    _run_git(compat_repo, "checkout", "main")
    _run_git(compat_repo, "checkout", "-b", "branch_b")
    (compat_repo / "b.txt").write_text("b\n", encoding="utf-8")
    _run_git(compat_repo, "add", "b.txt")
    _run_git(compat_repo, "commit", "-m", "Commit B")
    sha_b = resolve_ref(compat_repo, "HEAD")

    # 4. Cross merge: merge B into branch A
    _run_git(compat_repo, "checkout", "branch_a")
    _run_git(compat_repo, "merge", "--no-ff", "-m", "Merge B into A", "branch_b")
    sha_cross_a = resolve_ref(compat_repo, "HEAD")

    # 5. Cross merge: merge A into branch B
    _run_git(compat_repo, "checkout", "branch_b")
    _run_git(compat_repo, "merge", "--no-ff", "-m", "Merge A into B", sha_a)
    sha_cross_b = resolve_ref(compat_repo, "HEAD")

    # Native Git oracle: git merge-base --all
    git_bases = sorted(
        _run_git(compat_repo, "merge-base", "--all", sha_cross_a, sha_cross_b).stdout.strip().split()
    )
    expected_bases = sorted([sha_a, sha_b])
    assert git_bases == expected_bases

    # PyGit graph algorithm
    graph = load_commit_graph(compat_repo, [sha_cross_a, sha_cross_b])
    pygit_bases = find_merge_bases(graph, sha_cross_a, sha_cross_b)

    assert pygit_bases == git_bases == expected_bases


def test_compat_is_ancestor(compat_repo: Path):
    """Verify is_ancestor matches native git merge-base --is-ancestor exit codes."""
    (compat_repo / "f.txt").write_text("1\n", encoding="utf-8")
    _run_git(compat_repo, "add", "f.txt")
    _run_git(compat_repo, "commit", "-m", "C1")
    sha1 = resolve_ref(compat_repo, "HEAD")

    (compat_repo / "f.txt").write_text("2\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "C2")
    sha2 = resolve_ref(compat_repo, "HEAD")

    graph = load_commit_graph(compat_repo, [sha1, sha2])

    # Native git returns 0 if ancestor
    res_git_1_2 = subprocess.run(["git", "merge-base", "--is-ancestor", sha1, sha2], cwd=compat_repo)
    assert res_git_1_2.returncode == 0
    assert is_ancestor(graph, sha1, sha2) is True

    # Native git returns 1 if not ancestor
    res_git_2_1 = subprocess.run(["git", "merge-base", "--is-ancestor", sha2, sha1], cwd=compat_repo)
    assert res_git_2_1.returncode == 1
    assert is_ancestor(graph, sha2, sha1) is False
