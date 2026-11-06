"""
Compatibility cross-validation tests for Tree Builder against native Git (DD Section 3.4 & 3.5.2).
Verifies that 'build_tree_from_index' produces the exact same root tree SHA-1 as 'git write-tree'.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from pygit.cli import main
from pygit.core.index import Index
from pygit.core.tree import build_tree_from_index


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch):
    temp_dir = tempfile.mkdtemp()
    repo_path = Path(temp_dir)
    res = main(["init", str(repo_path)])
    assert res == 0
    monkeypatch.chdir(repo_path)
    yield repo_path
    shutil.rmtree(temp_dir, ignore_errors=True)


def test_tree_hash_matches_native_git_write_tree(repo: Path):
    """
    DD Section 3.4:
    Verify that PyGit's tree builder generates the exact same SHA-1 digest
    as native 'git write-tree' on identical index contents, including sorting edge cases.
    """
    pygit_dir = str(repo / ".pygit")

    # 1. Create a rich working tree with various modes and sorting edge cases
    (repo / "README.md").write_bytes(b"# Project\n")

    script = repo / "build.sh"
    script.write_bytes(b"#!/bin/sh\necho building\n")
    os.chmod(script, 0o755)

    # Edge cases for tree sorting rule: 'foo' (dir), 'foo-bar.txt', 'foo.txt'
    (repo / "foo-bar.txt").write_bytes(b"foo bar content\n")
    (repo / "foo.txt").write_bytes(b"foo content\n")

    foo_dir = repo / "foo"
    foo_dir.mkdir()
    (foo_dir / "inside.txt").write_bytes(b"inside foo\n")

    nested = repo / "src" / "pkg"
    nested.mkdir(parents=True)
    (nested / "app.py").write_bytes(b"print('hello')\n")
    (repo / "src" / "lib.py").write_bytes(b"LIB = 1\n")

    # 2. Stage all files using pygit add .
    res = main(["add", "."])
    assert res == 0

    # 3. Build tree using PyGit
    index = Index.read_from(repo)
    pygit_tree_sha = build_tree_from_index(repo, index)

    # 4. Compute tree using native Git: git write-tree
    git_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "write-tree"],
        capture_output=True,
        text=True,
        check=True,
    )
    git_tree_sha = git_res.stdout.strip()

    # The SHA-1 digests must be 100% identical!
    assert pygit_tree_sha == git_tree_sha

    # 5. Check integrity with native git fsck --strict
    fsck_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )
    assert fsck_res.returncode == 0, f"git fsck failed: {fsck_res.stderr}\n{fsck_res.stdout}"


def test_empty_tree_matches_native_git_write_tree(repo: Path):
    """
    Verify that on an empty index, both PyGit and native git produce
    the universal Git empty tree hash '4b825dc642cb6eb9a060e54bf8d69288fbee4904'.
    """
    pygit_dir = str(repo / ".pygit")
    index = Index.read_from(repo)
    pygit_tree_sha = build_tree_from_index(repo, index)

    git_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "write-tree"],
        capture_output=True,
        text=True,
        check=True,
    )
    git_tree_sha = git_res.stdout.strip()

    assert pygit_tree_sha == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    assert git_tree_sha == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    assert pygit_tree_sha == git_tree_sha
