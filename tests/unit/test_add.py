"""
Unit tests for worktree scanning and 'pygit add' command (DD Section 2.3 & 3.5.2).
"""

import os
import subprocess
from pathlib import Path

import pytest

from pygit.cli import main
import pygit.core.add as add_module
from pygit.core.index import Index
from pygit.core.refs import get_head
from pygit.core.worktree import WorktreeError, find_repo_root
from pygit.storage.objects import read_object


def test_add_single_file(repo: Path):
    file_path = repo / "hello.txt"
    file_path.write_bytes(b"hello world\n")

    res = main(["add", "hello.txt"])
    assert res == 0

    idx = Index.read_from(repo)
    assert "hello.txt" in idx.entries
    entry = idx.entries["hello.txt"]
    assert entry.mode == 0o100644
    assert entry.file_size == len(b"hello world\n")

    # Verify blob in object database
    obj_type, data = read_object(repo, entry.sha1)
    assert obj_type == "blob"
    assert data == b"hello world\n"


def test_add_directory_recursive(repo: Path):
    src_dir = repo / "src" / "sub"
    src_dir.mkdir(parents=True)
    (src_dir / "app.py").write_bytes(b"print('app')\n")
    (repo / "src" / "util.py").write_bytes(b"print('util')\n")

    res = main(["add", "src"])
    assert res == 0

    idx = Index.read_from(repo)
    assert "src/sub/app.py" in idx.entries
    assert "src/util.py" in idx.entries


def test_add_current_directory_dot(repo: Path):
    (repo / "a.txt").write_bytes(b"a")
    (repo / "b.txt").write_bytes(b"b")

    res = main(["add", "."])
    assert res == 0

    idx = Index.read_from(repo)
    assert "a.txt" in idx.entries
    assert "b.txt" in idx.entries


def test_add_ignores_pygit_directory(repo: Path):
    (repo / "valid.txt").write_bytes(b"valid")
    res = main(["add", "."])
    assert res == 0

    idx = Index.read_from(repo)
    assert "valid.txt" in idx.entries
    # Ensure no .pygit internal files got staged
    for path in idx.entries:
        assert not path.startswith(".pygit")
        assert not path.startswith(".git")


def test_add_updates_modified_file(repo: Path):
    file_path = repo / "data.txt"
    file_path.write_bytes(b"version 1")
    main(["add", "data.txt"])

    idx1 = Index.read_from(repo)
    sha1 = idx1.entries["data.txt"].sha1

    # Modify file
    file_path.write_bytes(b"version 2 updated")
    res = main(["add", "data.txt"])
    assert res == 0

    idx2 = Index.read_from(repo)
    sha2 = idx2.entries["data.txt"].sha1
    assert sha1 != sha2


def test_add_deleted_tracked_file_stages_deletion(repo: Path):
    file_path = repo / "to_delete.txt"
    file_path.write_bytes(b"temp")
    main(["add", "to_delete.txt"])

    idx1 = Index.read_from(repo)
    assert "to_delete.txt" in idx1.entries

    # Remove from disk and stage
    file_path.unlink()
    res = main(["add", "to_delete.txt"])
    assert res == 0

    idx2 = Index.read_from(repo)
    assert "to_delete.txt" not in idx2.entries


def test_add_executable_file_mode(repo: Path):
    script_path = repo / "run.sh"
    script_path.write_bytes(b"#!/bin/sh\necho running\n")
    os.chmod(script_path, 0o755)

    res = main(["add", "run.sh"])
    assert res == 0

    idx = Index.read_from(repo)
    assert idx.entries["run.sh"].mode == 0o100755


def test_add_symlink(repo: Path):
    target_path = repo / "target.txt"
    target_path.write_bytes(b"content")
    link_path = repo / "my_link"
    link_path.symlink_to("target.txt")

    res = main(["add", "my_link"])
    assert res == 0

    idx = Index.read_from(repo)
    entry = idx.entries["my_link"]
    assert entry.mode == 0o120000

    # Blob content of symlink must be the target path text
    _, content = read_object(repo, entry.sha1)
    assert content == b"target.txt"


def test_add_nonexistent_path_fails(repo: Path):
    res = main(["add", "nonexistent.txt"])
    assert res != 0


def test_add_outside_repo_fails(repo: Path, tmp_path: Path):
    outside_file = tmp_path / "outside.txt"
    outside_file.write_bytes(b"outside")

    res = main(["add", str(outside_file)])
    assert res != 0


def test_find_repo_root_from_nested_subdir(repo: Path, monkeypatch: pytest.MonkeyPatch):
    sub = repo / "deep" / "nested" / "dir"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)

    root = find_repo_root()
    assert root.resolve() == repo.resolve()


def test_find_repo_root_outside_repo_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    non_repo = tmp_path / "no_git_here"
    non_repo.mkdir()
    monkeypatch.chdir(non_repo)

    with pytest.raises(WorktreeError, match="not a pygit repository"):
        find_repo_root()


def test_add_keeps_entry_staged_concurrently(repo: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Another 'add' finishes just before ours takes index.lock: ours must read the index only
    after locking it, so the other command's entry is kept.
    """
    import pygit.core.index as index_module
    from pygit.storage.lockfile import LockFile

    (repo / "a.txt").write_text("a\n")
    (repo / "b.txt").write_text("b\n")

    class OtherAddLandsFirst(LockFile):
        def __enter__(self):
            monkeypatch.setattr(index_module, "LockFile", LockFile)  # interleave only once
            main(["add", "b.txt"])
            return super().__enter__()

    monkeypatch.setattr(index_module, "LockFile", OtherAddLandsFirst)

    assert main(["add", "a.txt"]) == 0
    assert sorted(Index.read_from(repo).entries) == ["a.txt", "b.txt"]


def test_checkout_started_during_add_fails_and_add_is_kept(
    two_branches: Path, git_listing, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """
    'checkout feat' runs while 'add new.txt' holds index.lock (between add's read and write).
    Checkout must fail before changing anything; add must stage new.txt on top of main's index.
    Without the lock around the whole read-modify-write, both succeed and the index mixes
    feat's checkout with add's stale copy of main's index.
    """
    repo = two_branches
    # main's tree plus new.txt; ls-files lists paths in sorted order
    expected = sorted(
        git_listing.tree(repo, "main") + [git_listing.worktree_file(repo, "new.txt")],
        key=lambda line: line.split("\t")[1],
    )
    checkout_rc = []
    real_write_object = add_module.write_object

    def write_object_then_run_checkout(*args, **kwargs):
        if not checkout_rc:
            checkout_rc.append(main(["checkout", "feat"]))
        return real_write_object(*args, **kwargs)

    monkeypatch.setattr(add_module, "write_object", write_object_then_run_checkout)

    assert main(["add", "new.txt"]) == 0
    assert checkout_rc == [1]
    assert "lock exists" in capsys.readouterr().err
    assert get_head(repo)[0] == "main"
    assert (repo / "file1.txt").read_text() == "initial version\n"
    assert not (repo / "feat.txt").exists()
    assert git_listing.staged(repo) == expected


def test_add_fails_cleanly_when_index_locked(repo: Path, capsys: pytest.CaptureFixture):
    """
    When index.lock exists, pygit add must fail cleanly with exit code 1 and error message.
    """
    (repo / "file.txt").write_text("content\n")
    lock_path = repo / ".pygit" / "index.lock"
    lock_path.write_text("stale lock\n")

    res = main(["add", "file.txt"])
    assert res == 1
    captured = capsys.readouterr()
    assert "fatal:" in captured.err
    assert "lock exists" in captured.err


def test_add_dot_stages_deletion_inside_directory(repo_with_commit: tuple[Path, str]):
    """Staging with '.' must stage deletions of tracked files under subdirectories."""
    repo, _ = repo_with_commit
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("a\n")
    (repo / "src" / "b.py").write_text("b\n")
    main(["add", "."])
    (repo / "src" / "b.py").unlink()

    main(["add", "."])

    assert sorted(Index.read_from(repo).entries) == ["file1.txt", "src/a.py"]


def test_add_file_replaced_by_directory(repo_with_commit: tuple[Path, str]):
    """Tracked file replaced by directory must remove the file entry from index."""
    repo, _ = repo_with_commit
    (repo / "lib").write_text("old\n")
    main(["add", "lib"])
    (repo / "lib").unlink()
    (repo / "lib").mkdir()
    (repo / "lib" / "mod.py").write_text("new\n")

    main(["add", "lib"])

    assert sorted(Index.read_from(repo).entries) == ["file1.txt", "lib/mod.py"]


def test_add_symlink_to_directory(repo: Path):
    """A symlink pointing to a directory is staged as a mode 120000 entry."""
    (repo / "real").mkdir()
    (repo / "real" / "r.txt").write_text("r\n")
    os.symlink("real", repo / "alias")
    main(["add", "."])
    entry = Index.read_from(repo).get("alias")
    assert entry is not None
    assert entry.mode == 0o120000


def test_edit_while_add_reads_the_file_stays_visible(
    repo_with_commit: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
):
    """
    The file is edited while 'add' reads it: add stages the content it read, and the edit
    must still show up as an unstaged change. Native git, reading pygit's index, is the
    oracle: it trusts the stored stat too, so it only sees the edit if that stat is honest.
    """
    repo, _ = repo_with_commit
    f = repo / "file1.txt"
    f.write_text("staged version\n", encoding="utf-8")
    real_read = add_module.read_worktree_blob

    def read_then_edit(path, *args, **kwargs):
        blob = real_read(path, *args, **kwargs)
        f.write_text("edited during add, longer\n", encoding="utf-8")
        os.utime(f, ns=(1_600_000_000 * 10**9, 1_600_000_000 * 10**9))  # old mtime: not racy
        return blob

    monkeypatch.setattr(add_module, "read_worktree_blob", read_then_edit)

    assert main(["add", "file1.txt"]) == 0
    git = ["git", "--git-dir", str(repo / ".pygit"), "--work-tree", str(repo)]
    staged = subprocess.run(git + ["show", ":file1.txt"], capture_output=True, text=True, check=True)
    unstaged = subprocess.run(git + ["diff", "--name-only"], capture_output=True, text=True, check=True)
    assert staged.stdout == "staged version\n"
    assert unstaged.stdout == "file1.txt\n"
