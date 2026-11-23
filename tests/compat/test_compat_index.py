"""
Cross-validation tests between PyGit Index v2 and native Git (DD Section 3.5.2, Level 2).
Verifies that native 'git ls-files --stage' reads PyGit index files without errors.
"""

from pathlib import Path
import subprocess


from pygit.core.index import Index, IndexEntry
from pygit.storage.objects import write_object


def test_native_git_ls_files_stage_reads_pygit_index(repo: Path):
    """
    DD Section 3.5.2 Level 2:
    Verify that native Git reads our generated index v2 file via 'git ls-files --stage'.
    """
    pygit_dir = str(repo / ".pygit")

    # 1. Create blobs in object store
    content1 = b"regular file content\n"
    sha1 = write_object(repo, "blob", content1)

    content2 = b"#!/bin/sh\necho running\n"
    sha2 = write_object(repo, "blob", content2)

    content3 = b"nested module code\n"
    sha3 = write_object(repo, "blob", content3)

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
    idx.write_to(repo)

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


def test_native_git_ls_files_stage_reads_conflicted_index(repo: Path):
    """
    Verify that native Git reads multi-stage conflict entries (stages 1, 2, 3)
    created by PyGit and verifies them without error.
    """
    pygit_dir = str(repo / ".pygit")

    sha_base = write_object(repo, "blob", b"base content\n")
    sha_ours = write_object(repo, "blob", b"ours content\n")
    sha_theirs = write_object(repo, "blob", b"theirs content\n")

    idx = Index()
    idx.set_conflict("conflict.txt", base_sha=sha_base, ours_sha=sha_ours, theirs_sha=sha_theirs)
    idx.write_to(repo)

    res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "ls-files", "--stage"],
        capture_output=True,
        text=True,
        check=True,
    )

    lines = res.stdout.strip().splitlines()
    assert len(lines) == 3
    assert lines[0] == f"100644 {sha_base} 1\tconflict.txt"
    assert lines[1] == f"100644 {sha_ours} 2\tconflict.txt"
    assert lines[2] == f"100644 {sha_theirs} 3\tconflict.txt"


def test_native_git_ls_files_stage_reads_mixed_clean_and_conflicted_index(repo: Path):
    """
    Verify that native Git reads an index containing both clean stage 0 entries
    and multi-stage conflict entries, with proper deterministic byte-sorting.
    """
    pygit_dir = str(repo / ".pygit")

    sha_a = write_object(repo, "blob", b"alpha content\n")
    sha_b_base = write_object(repo, "blob", b"beta base content\n")
    sha_b_ours = write_object(repo, "blob", b"beta ours content\n")
    sha_b_theirs = write_object(repo, "blob", b"beta theirs content\n")
    sha_c = write_object(repo, "blob", b"gamma content\n")

    idx = Index()
    # 1. Clean file "a.txt" (stage 0)
    idx.add(
        IndexEntry(
            ctime_s=1700000000,
            ctime_ns=0,
            mtime_s=1700000000,
            mtime_ns=0,
            dev=1,
            ino=1,
            mode=0o100644,
            uid=1000,
            gid=1000,
            file_size=len(b"alpha content\n"),
            sha1=sha_a,
            flags=len("a.txt"),
            path="a.txt",
        )
    )

    # 2. Conflicted file "b.txt" (stages 1, 2, 3)
    idx.set_conflict("b.txt", base_sha=sha_b_base, ours_sha=sha_b_ours, theirs_sha=sha_b_theirs)

    # 3. Clean file "c.txt" (stage 0)
    idx.add(
        IndexEntry(
            ctime_s=1700000000,
            ctime_ns=0,
            mtime_s=1700000000,
            mtime_ns=0,
            dev=1,
            ino=3,
            mode=0o100644,
            uid=1000,
            gid=1000,
            file_size=len(b"gamma content\n"),
            sha1=sha_c,
            flags=len("c.txt"),
            path="c.txt",
        )
    )

    idx.write_to(repo)

    # Verify via native git ls-files --stage
    res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "ls-files", "--stage"],
        capture_output=True,
        text=True,
        check=True,
    )

    lines = res.stdout.strip().splitlines()
    assert len(lines) == 5
    assert lines[0] == f"100644 {sha_a} 0\ta.txt"
    assert lines[1] == f"100644 {sha_b_base} 1\tb.txt"
    assert lines[2] == f"100644 {sha_b_ours} 2\tb.txt"
    assert lines[3] == f"100644 {sha_b_theirs} 3\tb.txt"
    assert lines[4] == f"100644 {sha_c} 0\tc.txt"


def test_pygit_reads_index_written_by_native_git_during_a_conflict(tmp_path: Path):
    """
    Reverse direction of the tests above: an index written by native git (merge
    conflict with stages 1/2/3, a clean entry, possibly extensions after the entries)
    must pass pygit's strict parser and contain exactly what `git ls-files --stage` lists.
    """
    native = tmp_path / "native"

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", *args],
            cwd=native, check=True, capture_output=True, text=True,
        ).stdout

    native.mkdir()
    git("init", "-q", "-b", "main")
    (native / "c.txt").write_text("base\n")
    (native / "ok.txt").write_text("clean\n")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "feature")
    (native / "c.txt").write_text("theirs\n")
    git("commit", "-q", "-am", "feature")
    git("checkout", "-q", "main")
    (native / "c.txt").write_text("ours\n")
    git("commit", "-q", "-am", "main")
    merge = subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@e", "merge", "feature"],
        cwd=native, capture_output=True, text=True,
    )
    assert merge.returncode == 1 and "CONFLICT" in merge.stdout  # the conflict really happened

    parsed = Index.from_bytes((native / ".git" / "index").read_bytes())

    pygit_listing = "".join(f"{e.mode:o} {e.sha1} {e.stage}\t{e.path}\n" for e in parsed.all_entries())
    assert pygit_listing == git("ls-files", "--stage")
    assert parsed.unmerged_paths() == ["c.txt"]
    assert set(parsed.entries) == {"ok.txt"}
