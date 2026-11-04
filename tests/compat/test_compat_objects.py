"""
Compatibility cross-validation tests between PyGit and native Git.
Verifies SHA-1 parity with git hash-object, cat-file, and git fsck --strict.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from pygit.cli import main
from pygit.storage.objects import hash_object, write_object


@pytest.fixture
def temp_repo():
    """Create a temporary directory with an initialized PyGit repository."""
    temp_dir = tempfile.mkdtemp()
    repo_path = Path(temp_dir)
    res = main(["init", str(repo_path)])
    assert res == 0
    yield repo_path
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"hello world\n",
        b"line 1\nline 2\nline 3\n",
        bytes(range(256)),  # binary payload with all byte values
        b"A" * 100000,      # larger payload
    ],
)
def test_blob_sha_matches_git_hash_object(payload):
    """Ensure PyGit hash_object produces identical SHA-1 digests to git hash-object."""
    pygit_sha, _ = hash_object("blob", payload)

    git_res = subprocess.run(
        ["git", "hash-object", "--stdin"],
        input=payload,
        capture_output=True,
        check=True,
    )
    git_sha = git_res.stdout.strip().decode("ascii")

    assert pygit_sha == git_sha


def test_native_git_cat_file_reads_pygit_objects(temp_repo):
    """Ensure native Git can read objects written by PyGit storage."""
    data = b"Git compatibility validation payload\n"
    sha1 = write_object(temp_repo, "blob", data)

    pygit_dir = str(temp_repo / ".pygit")

    # Verify type via git cat-file -t
    type_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "cat-file", "-t", sha1],
        capture_output=True,
        text=True,
        check=True,
    )
    assert type_res.stdout.strip() == "blob"

    # Verify content via git cat-file -p
    content_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "cat-file", "-p", sha1],
        capture_output=True,
        check=True,
    )
    assert content_res.stdout == data


def test_git_fsck_strict_passes_on_pygit_repo(temp_repo):
    """Ensure git fsck --strict returns exit code 0 on a repository populated with PyGit objects."""
    pygit_dir = str(temp_repo / ".pygit")

    # Write a blob object
    blob_sha = write_object(temp_repo, "blob", b"file in tree\n")

    # Write a valid Git tree object containing that blob
    # Format: "<mode> <name>\0<20-byte-raw-sha1>"
    raw_sha = bytes.fromhex(blob_sha)
    tree_entry = b"100644 file.txt\x00" + raw_sha
    tree_sha = write_object(temp_repo, "tree", tree_entry)

    # Run git fsck --strict
    fsck_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )

    # Note: fsck will output 'notice: HEAD points to an unborn branch (main)'
    # and 'dangling blob/tree' because no commit points to them yet, which is expected for M1,
    # but the exit code must be 0 (no corrupt or malformed objects).
    assert fsck_res.returncode == 0, f"git fsck failed: {fsck_res.stderr}\n{fsck_res.stdout}"
