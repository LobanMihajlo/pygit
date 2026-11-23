"""
Unit tests for worktree <-> blob conversion helpers in pygit.core.worktree.
"""

import os
from pathlib import Path

from pygit.cli import main
from pygit.core.diff import diff_unstaged
from pygit.core.index import MODE_EXECUTABLE, MODE_REGULAR, MODE_SYMLINK, Index
from pygit.core.worktree import materialize_entry, read_worktree_blob
from pygit.storage.objects import hash_object, read_object

NON_UTF8_TARGET = b"caf\xe9"  # Latin-1 'café': not valid UTF-8


def test_read_worktree_blob_regular_file(tmp_path: Path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"data\n")
    os.chmod(f, 0o644)
    assert read_worktree_blob(f) == (MODE_REGULAR, b"data\n")


def test_read_worktree_blob_executable_file(tmp_path: Path):
    f = tmp_path / "run.sh"
    f.write_bytes(b"#!/bin/sh\n")
    os.chmod(f, 0o755)
    assert read_worktree_blob(f) == (MODE_EXECUTABLE, b"#!/bin/sh\n")


def test_read_worktree_blob_symlink_returns_target_not_content(tmp_path: Path):
    (tmp_path / "target.txt").write_bytes(b"target content\n")
    link = tmp_path / "link"
    link.symlink_to("target.txt")
    assert read_worktree_blob(link) == (MODE_SYMLINK, b"target.txt")


def test_read_worktree_blob_dangling_symlink(tmp_path: Path):
    link = tmp_path / "dangling"
    link.symlink_to("does-not-exist")
    assert read_worktree_blob(link) == (MODE_SYMLINK, b"does-not-exist")


def test_read_worktree_blob_non_utf8_symlink_target(tmp_path: Path):
    link = tmp_path / "link"
    os.symlink(NON_UTF8_TARGET, os.fsencode(link))
    assert read_worktree_blob(link) == (MODE_SYMLINK, NON_UTF8_TARGET)


def test_materialize_symlink_round_trips_non_utf8_target(tmp_path: Path):
    materialize_entry(tmp_path, "link", MODE_SYMLINK, NON_UTF8_TARGET)
    assert os.readlink(os.fsencode(tmp_path / "link")) == NON_UTF8_TARGET
    assert read_worktree_blob(tmp_path / "link") == (MODE_SYMLINK, NON_UTF8_TARGET)


def test_add_and_diff_symlink_with_non_utf8_target(repo: Path):
    """
    'add' stores the raw link bytes as the blob, and 'diff' then reports the
    symlink as unchanged (the stat/hash comparison sees the same bytes).
    """
    os.symlink(NON_UTF8_TARGET, os.fsencode(repo / "link"))

    assert main(["add", "link"]) == 0

    entry = Index.read_from(repo).entries["link"]
    assert entry.mode == MODE_SYMLINK
    assert entry.sha1 == hash_object("blob", NON_UTF8_TARGET)[0]
    assert read_object(repo, entry.sha1) == ("blob", NON_UTF8_TARGET)
    assert diff_unstaged(repo) == []
