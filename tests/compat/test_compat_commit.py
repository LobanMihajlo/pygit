"""
Compatibility cross-validation tests for PyGit commit against native Git (DD Section 3.4 & 3.5.2).
Verifies that:
1. 'pygit commit' produces the exact same commit SHA-1 as 'git commit-tree' under identical metadata.
2. Native 'git log' can traverse and read PyGit-generated commit graphs.
3. Native 'git fsck --strict' passes with 0 errors on repositories with PyGit commits.
"""

from pathlib import Path
import shutil
import subprocess
import tempfile
import pytest

from pygit.cli import main
from pygit.core.refs import get_head
from pygit.storage.objects import read_object
from pygit.core.commit import parse_commit


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch):
    temp_dir = tempfile.mkdtemp()
    repo_path = Path(temp_dir)
    res = main(["init", str(repo_path)])
    assert res == 0
    monkeypatch.chdir(repo_path)
    yield repo_path
    shutil.rmtree(temp_dir, ignore_errors=True)


def test_commit_sha_parity_with_git_commit_tree(repo: Path):
    """
    DD Section 3.4 & 3.5.2 Level 2:
    Verify that PyGit's serialized commit produces an identical SHA-1 hash to native 'git commit-tree'.
    """
    pygit_dir = str(repo / ".pygit")

    # 1. Create files and stage them with PyGit
    (repo / "README.md").write_bytes(b"# Test Repo\nHello world.\n")
    (repo / "main.py").write_bytes(b"print('ok')\n")
    assert main(["add", "."]) == 0

    fixed_author = "Alice Smith <alice@example.com>"
    fixed_date = "1700000000 +0000"

    # 2. Commit with PyGit
    res1 = main([
        "commit",
        "-m", "feat: initial commit",
        "--author", fixed_author,
        "--date", fixed_date,
    ])
    assert res1 == 0

    _, pygit_commit1_sha = get_head(repo)
    assert pygit_commit1_sha is not None

    # Retrieve tree SHA from PyGit commit
    _, commit1_payload = read_object(repo, pygit_commit1_sha)
    commit1_parsed = parse_commit(commit1_payload)
    tree1_sha = commit1_parsed.tree_sha

    # 3. Compute commit using native Git: git commit-tree
    git_env = {
        "GIT_AUTHOR_NAME": "Alice Smith",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_AUTHOR_DATE": fixed_date,
        "GIT_COMMITTER_NAME": "Alice Smith",
        "GIT_COMMITTER_EMAIL": "alice@example.com",
        "GIT_COMMITTER_DATE": fixed_date,
    }

    git_res1 = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "commit-tree", tree1_sha, "-m", "feat: initial commit"],
        capture_output=True,
        text=True,
        check=True,
        env=git_env,
    )
    git_commit1_sha = git_res1.stdout.strip()

    # The SHA-1 digests must be 100% bit-for-bit identical!
    assert pygit_commit1_sha == git_commit1_sha

    # 4. Now create a child commit and verify parent chaining parity
    (repo / "new_file.txt").write_bytes(b"another file\n")
    assert main(["add", "new_file.txt"]) == 0

    fixed_date2 = "1700000100 +0000"
    res2 = main([
        "commit",
        "-m", "feat: child commit",
        "--author", fixed_author,
        "--date", fixed_date2,
    ])
    assert res2 == 0

    _, pygit_commit2_sha = get_head(repo)
    _, commit2_payload = read_object(repo, pygit_commit2_sha)
    commit2_parsed = parse_commit(commit2_payload)
    tree2_sha = commit2_parsed.tree_sha

    git_env2 = {
        "GIT_AUTHOR_NAME": "Alice Smith",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_AUTHOR_DATE": fixed_date2,
        "GIT_COMMITTER_NAME": "Alice Smith",
        "GIT_COMMITTER_EMAIL": "alice@example.com",
        "GIT_COMMITTER_DATE": fixed_date2,
    }

    git_res2 = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "commit-tree", tree2_sha, "-p", git_commit1_sha, "-m", "feat: child commit"],
        capture_output=True,
        text=True,
        check=True,
        env=git_env2,
    )
    git_commit2_sha = git_res2.stdout.strip()

    assert pygit_commit2_sha == git_commit2_sha


def test_native_git_log_reads_pygit_commits(repo: Path):
    """
    Verify that native Git's 'git log' traverses PyGit commit history seamlessly.
    """
    pygit_dir = str(repo / ".pygit")

    (repo / "app.txt").write_bytes(b"v1\n")
    main(["add", "app.txt"])
    main(["commit", "-m", "commit one", "--author", "Dev <dev@ex.com>", "--date", "1700000000 +0000"])

    (repo / "app.txt").write_bytes(b"v2\n")
    main(["add", "app.txt"])
    main(["commit", "-m", "commit two", "--author", "Dev <dev@ex.com>", "--date", "1700000100 +0000"])

    _, head_sha = get_head(repo)

    # Native Git log formatted as: "%H %s"
    git_log_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "log", "--format=%H %s"],
        capture_output=True,
        text=True,
        check=True,
    )
    lines = git_log_res.stdout.strip().split("\n")
    assert len(lines) == 2
    assert lines[0].startswith(head_sha)
    assert lines[0].endswith("commit two")
    assert lines[1].endswith("commit one")


def test_native_git_fsck_strict_passes_after_commit(repo: Path):
    """
    Ensure 'git fsck --strict' passes with exit code 0 and no errors or warnings
    on a repository containing PyGit commits.
    """
    pygit_dir = str(repo / ".pygit")

    (repo / "data.csv").write_bytes(b"id,name\n1,test\n")
    main(["add", "data.csv"])
    main(["commit", "-m", "add dataset", "--author", "DataEng <de@ex.com>"])

    fsck_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )
    assert fsck_res.returncode == 0, f"git fsck failed:\nSTDOUT: {fsck_res.stdout}\nSTDERR: {fsck_res.stderr}"
    assert "dangling" not in fsck_res.stdout  # Since HEAD points to the commit, objects are reachable!
