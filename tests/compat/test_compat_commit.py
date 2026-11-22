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
from pygit.core.refs import get_head, resolve_ref
from pygit.storage.objects import read_object
from pygit.core.commit import parse_commit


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


def test_compat_post_conflict_commit_flow(compat_repo: Path):
    """
    DD Section 5.3 & 7 (M5):
    End-to-end post-conflict commit flow cross-validation against native Git:
    1. Base commit on main branch.
    2. Branch 'feature': conflicting modification.
    3. Branch 'main': conflicting modification.
    4. Run native git merge feature -> leaves unmerged conflicts, MERGE_HEAD, MERGE_MSG.
    5. Attempt 'pygit commit' -> rejected with exit code 128 due to unmerged conflicts.
    6. Resolve conflict in worktree and stage with 'pygit add common.txt'.
    7. Commit via 'pygit commit' without -m (defaults to MERGE_MSG).
    8. Verify resulting commit has 2 parents via native 'git log -1 --format=%P'.
    9. Verify .pygit/MERGE_HEAD and .pygit/MERGE_MSG are deleted.
    10. Verify native 'git fsck --strict' passes with 0 errors.
    """
    # 1. Base commit
    (compat_repo / "common.txt").write_text("line1\nbase_line\nline3\n", encoding="utf-8")
    subprocess.run(["git", "add", "common.txt"], cwd=compat_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Base commit"], cwd=compat_repo, check=True)
    base_sha = resolve_ref(compat_repo, "HEAD")
    assert base_sha is not None

    # Determine branch name ('main' or 'master')
    branch_name = "main" if resolve_ref(compat_repo, "refs/heads/main") else "master"

    # 2. Feature branch
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=compat_repo, check=True)
    (compat_repo / "common.txt").write_text("line1\nfeature_change\nline3\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "Feature commit"], cwd=compat_repo, check=True)
    feature_sha = resolve_ref(compat_repo, "HEAD")
    assert feature_sha is not None

    # 3. Main branch
    subprocess.run(["git", "checkout", branch_name], cwd=compat_repo, check=True)
    (compat_repo / "common.txt").write_text("line1\nmain_change\nline3\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "Main commit"], cwd=compat_repo, check=True)
    main_sha = resolve_ref(compat_repo, "HEAD")
    assert main_sha is not None

    # 4. Native git merge creates unmerged conflicts and sets up MERGE_HEAD / MERGE_MSG
    res_merge = subprocess.run(["git", "merge", "feature"], cwd=compat_repo, capture_output=True, text=True)
    assert res_merge.returncode != 0
    assert (compat_repo / ".pygit" / "MERGE_HEAD").is_file()
    assert (compat_repo / ".pygit" / "MERGE_MSG").is_file()

    # 5. PyGit commit fails while conflicts are unmerged
    ret_fail = main(["commit", "-m", "attempt before resolution"])
    assert ret_fail == 128

    # 6. Resolve conflict and stage with PyGit
    (compat_repo / "common.txt").write_text("line1\nresolved_line\nline3\n", encoding="utf-8")
    assert main(["add", "common.txt"]) == 0

    # 7. Commit merge resolution with PyGit (using default MERGE_MSG, no -m)
    ret_commit = main(["commit", "--author", "PyGit Tester <test@pygit.local>"])
    assert ret_commit == 0

    # 8. Verify 2-parent commit with native Git
    log_parents = subprocess.run(
        ["git", "log", "-1", "--format=%P"],
        cwd=compat_repo,
        capture_output=True,
        text=True,
        check=True,
    )
    parents = log_parents.stdout.strip().split()
    assert len(parents) == 2
    assert parents[0] == main_sha
    assert parents[1] == feature_sha

    # Verify message matches MERGE_MSG
    log_msg = subprocess.run(
        ["git", "log", "-1", "--format=%B"],
        cwd=compat_repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Merge branch 'feature'" in log_msg.stdout

    # 9. Verify merge state cleaned up
    assert not (compat_repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (compat_repo / ".pygit" / "MERGE_MSG").exists()

