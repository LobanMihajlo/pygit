"""
Cross-validation tests between PyGit Index v2 and native Git (DD Section 3.5.2, Level 2).
Verifies that native 'git ls-files --stage' reads PyGit index files without errors.
"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from pygit.cli import main


from pygit.core.index import MODE_REGULAR, Index, IndexEntry, Version
from pygit.storage.objects import hash_object, write_object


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
    idx.set_conflict("b.txt", {1: Version(MODE_REGULAR, sha_b_base), 2: Version(MODE_REGULAR, sha_b_ours), 3: Version(MODE_REGULAR, sha_b_theirs)})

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


# ---------------------------------------------------------------------------
# Indexes written by git with extensions. pygit skips optional ones (git's TREE cache)
# and refuses required ones it does not implement (git's split index, 'link').
# ---------------------------------------------------------------------------

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)


def test_pygit_reads_and_rewrites_an_index_with_git_tree_cache(compat_repo: Path, git_listing):
    (compat_repo / "a.txt").write_text("a\n")
    (compat_repo / "d").mkdir()
    (compat_repo / "d" / "b.txt").write_text("b\n")
    _git(compat_repo, "add", "a.txt", "d")
    _git(compat_repo, "write-tree")  # stores the TREE extension in the index
    assert b"TREE" in (compat_repo / ".pygit" / "index").read_bytes()
    listing = git_listing.staged(compat_repo)

    pygit_listing = [f"{e.mode:o} {e.sha1}\t{p}" for p, e in Index.read_from(compat_repo).entries.items()]
    assert sorted(pygit_listing) == sorted(listing)
    (compat_repo / "c.txt").write_text("c\n")
    assert main(["add", "c.txt"]) == 0
    assert sorted(git_listing.staged(compat_repo)) == sorted([*listing, f"100644 {_blob('c\n')}\tc.txt"])


def _blob(text: str) -> str:
    return hash_object("blob", text.encode())[0]


@pytest.mark.leaves_a_broken_repository  # pygit cannot read a split index, and refuses it
def test_pygit_refuses_a_split_index_written_by_git(compat_repo: Path):
    """A split index holds only changes to a shared index file; read alone, files would be missing."""
    (compat_repo / "a.txt").write_text("a\n")
    _git(compat_repo, "add", "a.txt")
    _git(compat_repo, "update-index", "--split-index")
    index_before = (compat_repo / ".pygit" / "index").read_bytes()
    assert b"link" in index_before

    assert main(["add", "a.txt"]) == 128
    assert (compat_repo / ".pygit" / "index").read_bytes() == index_before


def _with_unknown_required_extension(index_path: Path) -> None:
    """Append an extension git does not know either ('abcd'): git refuses it too."""
    raw = Index.from_bytes(index_path.read_bytes()).to_bytes()[:-20]
    body = raw + b"abcd" + (3).to_bytes(4, "big") + b"xyz"
    index_path.write_bytes(body + hashlib.sha1(body).digest())


@pytest.mark.parametrize("damage", [
    "unknown_required_extension",
    pytest.param("unreadable_file", marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")),
])
@pytest.mark.parametrize(
    "args",
    [["add", "f.txt"], ["commit", "-m", "x"], ["diff"], ["diff", "--cached"], ["checkout", "feat"], ["merge", "feat"], ["gc"]],
    ids=lambda args: "_".join(args[:2]).replace("-", ""),
)
def test_every_command_refuses_an_unusable_index_like_git(tmp_path: Path, repo: Path, repo_state, args, damage):
    """
    An index that cannot be used (a required extension neither tool knows, or a file
    that cannot be read): every command that needs it is fatal (128), as in git, and
    changes nothing: the damaged index stays as it was, and so does the rest. The
    repository has an identity, so commit cannot be refused for lack of one.
    """
    (repo / ".pygit" / "config").write_text("[user]\n\tname = A\n\temail = a@example.com\n")
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c", "--date", "1700000000 +0000"]) == 0
    assert main(["branch", "feat"]) == 0
    (repo / "f.txt").write_text("changed\n")  # something for add, diff and checkout to look at
    index = repo / ".pygit" / "index"
    usable = index.read_bytes()
    before = repo_state(repo)
    if damage == "unknown_required_extension":
        _with_unknown_required_extension(index)
    damaged = index.read_bytes()
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    (git_copy / ".pygit").rename(git_copy / ".git")
    if damage == "unreadable_file":
        index.chmod(0o000)
        (git_copy / ".git" / "index").chmod(0o000)

    git = subprocess.run(["git", *args], cwd=git_copy, capture_output=True)
    code = main(args)

    index.chmod(0o644)
    assert index.read_bytes() == damaged
    index.write_bytes(usable)  # git fsck (run on every test repo) cannot read it either
    assert code == git.returncode == 128
    assert repo_state(repo) == before


@pytest.mark.parametrize("cut", [0, 1, 2, 4], ids=lambda cut: f"padding_short_by_{cut}")
def test_the_last_entry_may_lack_padding_like_git(repo: Path, git_listing, cut: int):
    """
    An entry is padded with 1-8 NUL bytes after its path ("a.txt": 5); git reads the
    last entry whatever is left of its padding, as long as the NUL that ends its path
    is there. pygit reads it the same: the same entries, no refusal. Without that NUL
    git reads past the entry (bytes of its memory end up in the path); pygit refuses
    (tests/unit/test_index.py).
    """
    write_object(repo, "blob", b"a.txt")
    idx = Index()
    idx.add(IndexEntry.for_conflict("a.txt", hash_object("blob", b"a.txt")[0], stage=0))
    body = idx.to_bytes()[:-20]
    body = body[:len(body) - cut]
    (repo / ".pygit" / "index").write_bytes(body + hashlib.sha1(body).digest())

    pygit_listing = [f"{e.mode:o} {e.sha1}\t{p}" for p, e in Index.read_from(repo).entries.items()]

    assert pygit_listing == git_listing.staged(repo)


@pytest.mark.parametrize(
    "args",
    [["add", "f.txt"], ["commit", "-m", "x"], ["checkout", "feat"], ["checkout", "-b", "nb", "feat"]],
    ids=lambda args: "_".join(args[:2]).replace("-", ""),
)
def test_index_commands_refuse_a_taken_index_lock_like_git(tmp_path: Path, repo: Path, args: list[str]):
    """Another command holds index.lock: fatal in git (exit 128), and nothing changes."""
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c", "--author", "A <a@example.com>", "--date", "1700000000 +0000"]) == 0
    assert main(["checkout", "-b", "feat"]) == 0
    (repo / "f.txt").write_text("feat\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "feat", "--author", "A <a@example.com>", "--date", "1700000100 +0000"]) == 0
    assert main(["checkout", "main"]) == 0
    if args[0] in ("add", "commit"):  # something to stage, or a staged change to commit
        (repo / "f.txt").write_text("changed\n")
    if args[0] == "commit":
        assert main(["add", "f.txt"]) == 0
    lock = repo / ".pygit" / "index.lock"
    lock.write_text("held by another command\n")
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    (git_copy / ".pygit").rename(git_copy / ".git")
    before = {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()}

    git = subprocess.run(["git", *args], cwd=git_copy, capture_output=True)
    code = main(args)

    after = {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    lock.unlink()
    assert code == git.returncode == 128
    assert after == before
