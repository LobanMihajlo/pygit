"""
Compatibility cross-validation tests between PyGit and native Git.
Verifies SHA-1 parity with git hash-object and cat-file.
"""

import subprocess

import pytest

from pygit.storage.objects import hash_object, write_object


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


def test_native_git_cat_file_reads_pygit_objects(repo):
    """Ensure native Git can read objects written by PyGit storage."""
    data = b"Git compatibility validation payload\n"
    sha1 = write_object(repo, "blob", data)

    pygit_dir = str(repo / ".pygit")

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


