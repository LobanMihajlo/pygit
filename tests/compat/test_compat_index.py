"""
Cross-validation tests between PyGit Index v2 and native Git (DD Section 3.5.2, Level 2).
Verifies that native 'git ls-files --stage' reads PyGit index files without errors.
"""

from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from pygit.cli import main
from pygit.core.index import Index, IndexEntry
from pygit.storage.objects import write_object


@pytest.fixture
def temp_repo():
    temp_dir = tempfile.mkdtemp()
    repo_path = Path(temp_dir)
    res = main(["init", str(repo_path)])
    assert res == 0
    yield repo_path
    shutil.rmtree(temp_dir, ignore_errors=True)


def test_native_git_ls_files_stage_reads_pygit_index(temp_repo: Path):
    """
    DD Section 3.5.2 Level 2:
    Verify that native Git reads our generated index v2 file via 'git ls-files --stage'.
    """
    pygit_dir = str(temp_repo / ".pygit")

    # 1. Create blobs in object store
    content1 = b"regular file content\n"
    sha1 = write_object(temp_repo, "blob", content1)

    content2 = b"#!/bin/sh\necho running\n"
    sha2 = write_object(temp_repo, "blob", content2)

    content3 = b"nested module code\n"
    sha3 = write_object(temp_repo, "blob", content3)

    # 2. Create index entries
    idx = Index()
    idx.add(
        IndexEntry(
            ctime_s=1700000000,
            ctime_ns=0,
            mtime_s=1700000000,
            mtime_ns=0,
            dev=1,
            ino=100,
            mode=0o100644,
            uid=1000,
            gid=1000,
            file_size=len(content1),
            sha1=sha1,
            flags=len("file.txt"),
            path="file.txt",
        )
    )
    idx.add(
        IndexEntry(
            ctime_s=1700000000,
            ctime_ns=0,
            mtime_s=1700000000,
            mtime_ns=0,
            dev=1,
            ino=101,
            mode=0o100755,  # executable
            uid=1000,
            gid=1000,
            file_size=len(content2),
            sha1=sha2,
            flags=len("run.sh"),
            path="run.sh",
        )
    )
    idx.add(
        IndexEntry(
            ctime_s=1700000000,
            ctime_ns=0,
            mtime_s=1700000000,
            mtime_ns=0,
            dev=1,
            ino=102,
            mode=0o100644,
            uid=1000,
            gid=1000,
            file_size=len(content3),
            sha1=sha3,
            flags=len("src/module.py"),
            path="src/module.py",
        )
    )

    # 3. Write index to .pygit/index
    idx.write_to(temp_repo)

    # 4. Invoke native Git command: git --git-dir=.pygit ls-files --stage
    res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "ls-files", "--stage"],
        capture_output=True,
        text=True,
        check=True,
    )

    lines = res.stdout.strip().splitlines()
    assert len(lines) == 3

    # Expected native Git output format:
    # "<mode> <sha1> <stage>\t<path>"
    assert lines[0] == f"100644 {sha1} 0\tfile.txt"
    assert lines[1] == f"100755 {sha2} 0\trun.sh"
    assert lines[2] == f"100644 {sha3} 0\tsrc/module.py"
