"""
Compatibility cross-validation tests for 'pygit add' (DD Section 3.5.2 Level 2).
Verifies that native Git 'ls-files --stage' and 'fsck --strict' read repositories
where files were staged using 'pygit add'.
"""

import os
from pathlib import Path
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

    # 4. Run git fsck --strict on repository
    fsck_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )
    assert fsck_res.returncode == 0, f"git fsck failed: {fsck_res.stderr}\n{fsck_res.stdout}"


@pytest.mark.parametrize("where", [".", "sub"])
def test_add_of_a_path_outside_the_repository_fails_like_git(
        repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, where: str):
    """Same message and exit code (128) as git, whichever directory the path is given from."""
    (repo / "sub").mkdir()
    outside = "../.." if where == "sub" else str(repo.parent)
    monkeypatch.chdir(repo / where)

    code = main(["add", outside])

    git = subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", f"--work-tree={repo}", "add", outside],
        cwd=repo / where, capture_output=True, text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
    )
    assert (code, capsys.readouterr().err) == (git.returncode, git.stderr)
