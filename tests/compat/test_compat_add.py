"""
Compatibility cross-validation tests for 'pygit add' (DD Section 3.5.2 Level 2).
Verifies that native Git 'ls-files --stage' and 'fsck --strict' read repositories
where files were staged using 'pygit add'.
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from pygit.cli import main
from pygit.storage.objects import hash_object


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch):
    temp_dir = tempfile.mkdtemp()
    repo_path = Path(temp_dir)
    res = main(["init", str(repo_path)])
    assert res == 0
    monkeypatch.chdir(repo_path)
    yield repo_path
    shutil.rmtree(temp_dir, ignore_errors=True)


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
