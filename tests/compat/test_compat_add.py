"""
Compatibility cross-validation tests for 'pygit add' (DD Section 3.5.2 Level 2).
Verifies that native Git 'ls-files --stage' reads repositories where files were
staged using 'pygit add' (git fsck --strict runs on every test repo at teardown).
"""

import os
from pathlib import Path
import shutil
import subprocess


import pytest

from pygit.cli import main
from pygit.storage.objects import hash_object


@pytest.mark.parametrize("perm", [0o644, 0o755, 0o700, 0o645, 0o654, 0o711, 0o600])
def test_add_mode_matches_native_git_for_permission_bits(repo: Path, tmp_path: Path, perm: int):
    """
    Differential check of the stat -> git mode rule: the same file with the same
    permission bits must be staged with the same mode by pygit and by native git.
    """
    native = tmp_path / "native"
    subprocess.run(["git", "init", "-q", str(native)], check=True)

    for root in (repo, native):
        f = root / "f.txt"
        f.write_bytes(b"content\n")
        os.chmod(f, perm)

    assert main(["add", "f.txt"]) == 0
    subprocess.run(["git", "add", "f.txt"], cwd=native, check=True)

    pygit_stage = subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", "ls-files", "--stage"],
        capture_output=True, text=True, check=True,
    ).stdout
    native_stage = subprocess.run(
        ["git", "ls-files", "--stage"], cwd=native, capture_output=True, text=True, check=True,
    ).stdout

    assert pygit_stage == native_stage


def test_native_git_ls_files_stage_matches_pygit_add(repo: Path):
    """
    DD Section 3.5.2 Level 2:
    Stage multiple files (regular, executable, nested, symlink) using 'pygit add .'
    and verify native 'git ls-files --stage' output is 100% identical.
    """
    pygit_dir = str(repo / ".pygit")

    # 1. Create working tree files
    readme_content = b"# PyGit Project\nLightweight Git implementation.\n"
    (repo / "README.md").write_bytes(readme_content)

    script_content = b"#!/usr/bin/env bash\necho 'PyGit running'\n"
    script_path = repo / "run.sh"
    script_path.write_bytes(script_content)
    os.chmod(script_path, 0o755)

    src_dir = repo / "src" / "pkg"
    src_dir.mkdir(parents=True)
    code_content = b"def hello():\n    return 'world'\n"
    (src_dir / "main.py").write_bytes(code_content)

    symlink_path = repo / "link_readme"
    symlink_path.symlink_to("README.md")

    # 2. Run pygit add .
    res = main(["add", "."])
    assert res == 0

    # 3. Call native Git: git --git-dir=.pygit ls-files --stage
    git_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "ls-files", "--stage"],
        capture_output=True,
        text=True,
        check=True,
    )

    lines = git_res.stdout.strip().splitlines()
    assert len(lines) == 4

    # Calculate expected SHA-1 hashes
    readme_sha, _ = hash_object("blob", readme_content)
    script_sha, _ = hash_object("blob", script_content)
    code_sha, _ = hash_object("blob", code_content)
    symlink_sha, _ = hash_object("blob", b"README.md")

    expected_entries = [
        f"100644 {readme_sha} 0\tREADME.md",
        f"120000 {symlink_sha} 0\tlink_readme",
        f"100755 {script_sha} 0\trun.sh",
        f"100644 {code_sha} 0\tsrc/pkg/main.py",
    ]

    assert lines == expected_entries


# ---------------------------------------------------------------------------
# A tracked d/x whose directory d was replaced by a symlink to a directory outside the
# repository: d/x is "beyond a symbolic link". git never follows a worktree symlink to
# reach a tracked path, so nothing outside the repository may be staged. The same
# command runs with git on a copy; exit code and index must match.
# ---------------------------------------------------------------------------

def _dir_replaced_by_symlink(repo: Path) -> None:
    (repo / "d").mkdir()
    (repo / "d" / "x").write_bytes(b"in the repo\n")
    assert main(["add", "d"]) == 0
    outside = repo.parent / "outside"
    outside.mkdir()
    (outside / "x").write_bytes(b"outside the repo\n")
    (repo / "d" / "x").unlink()
    (repo / "d").rmdir()
    os.symlink(outside, repo / "d")


@pytest.mark.parametrize("pathspec", ["d/x", "d", "."])
def test_add_of_a_path_beyond_a_symlink_matches_git(repo: Path, git_listing, pathspec: str):
    _dir_replaced_by_symlink(repo)
    with_git = repo.parent / "with_git"
    shutil.copytree(repo, with_git, symlinks=True)
    (with_git / ".pygit").rename(with_git / ".git")  # git's `add .` skips only .git

    code = main(["add", pathspec])
    git = subprocess.run(["git", "add", pathspec], cwd=with_git, capture_output=True)
    (with_git / ".git").rename(with_git / ".pygit")

    assert code == git.returncode
    assert git_listing.staged(repo) == git_listing.staged(with_git)
