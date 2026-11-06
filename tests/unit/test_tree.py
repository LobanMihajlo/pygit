"""
Unit tests for Git Tree object formatting and hierarchical builder (DD Section 3.4).
"""

from pathlib import Path
import pytest

from pygit.cli import main
from pygit.core.index import Index, IndexEntry
from pygit.core.tree import (
    TreeEntry,
    build_tree_from_index,
    parse_tree,
    serialize_tree,
)
from pygit.storage.objects import read_object


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo_dir = tmp_path / "repo"
    res = main(["init", str(repo_dir)])
    assert res == 0
    return repo_dir


def test_empty_tree_build(repo: Path):
    idx = Index()
    root_sha = build_tree_from_index(repo, idx)

    # Git's universal empty tree hash
    assert root_sha == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

    obj_type, data = read_object(repo, root_sha)
    assert obj_type == "tree"
    assert data == b""


def test_tree_entry_roundtrip():
    entries = [
        TreeEntry(mode=0o100644, name="file.txt", sha1="11" * 20),
        TreeEntry(mode=0o100755, name="run.sh", sha1="22" * 20),
        TreeEntry(mode=0o120000, name="link", sha1="33" * 20),
        TreeEntry(mode=0o040000, name="src", sha1="44" * 20),
    ]

    serialized = serialize_tree(entries)
    parsed = parse_tree(serialized)

    assert len(parsed) == len(entries)
    parsed_by_name = {e.name: e for e in parsed}
    for orig in entries:
        retrieved = parsed_by_name[orig.name]
        assert retrieved.mode == orig.mode
        assert retrieved.name == orig.name
        assert retrieved.sha1 == orig.sha1


def test_canonical_git_tree_sorting():
    """
    DD Section 3.4:
    Verify that directory entries compare as if their names end in '/'.
    In ASCII:
      '-' is 45, '.' is 46, '/' is 47.
    Therefore:
      'foo-bar.txt' < 'foo.txt' < 'foo/'
    Without the slash, 'foo' (dir) would mistakenly sort before 'foo-bar.txt'.
    """
    entries = [
        TreeEntry(mode=0o040000, name="foo", sha1="11" * 20),        # directory
        TreeEntry(mode=0o100644, name="foo-bar.txt", sha1="22" * 20), # file
        TreeEntry(mode=0o100644, name="foo.txt", sha1="33" * 20),     # file
    ]

    serialized = serialize_tree(entries)
    parsed = parse_tree(serialized)

    expected_names = ["foo-bar.txt", "foo.txt", "foo"]
    assert [e.name for e in parsed] == expected_names


def test_build_tree_single_file(repo: Path):
    idx = Index()
    idx.add(
        IndexEntry(
            ctime_s=0,
            ctime_ns=0,
            mtime_s=0,
            mtime_ns=0,
            dev=0,
            ino=0,
            mode=0o100644,
            uid=0,
            gid=0,
            file_size=5,
            sha1="4b825dc642cb6eb9a060e54bf8d69288fbee4904",
            flags=len("test.txt"),
            path="test.txt",
        )
    )

    root_sha = build_tree_from_index(repo, idx)
    assert len(root_sha) == 40

    obj_type, data = read_object(repo, root_sha)
    assert obj_type == "tree"
    entries = parse_tree(data)
    assert len(entries) == 1
    assert entries[0].name == "test.txt"
    assert entries[0].mode == 0o100644
    assert entries[0].sha1 == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def test_build_tree_hierarchical(repo: Path):
    idx = Index()
    dummy_sha = "aa" * 20

    idx.add(
        IndexEntry(
            ctime_s=0, ctime_ns=0, mtime_s=0, mtime_ns=0, dev=0, ino=0,
            mode=0o100644, uid=0, gid=0, file_size=0, sha1=dummy_sha,
            flags=len("README.md"), path="README.md"
        )
    )
    idx.add(
        IndexEntry(
            ctime_s=0, ctime_ns=0, mtime_s=0, mtime_ns=0, dev=0, ino=0,
            mode=0o100644, uid=0, gid=0, file_size=0, sha1=dummy_sha,
            flags=len("src/app.py"), path="src/app.py"
        )
    )
    idx.add(
        IndexEntry(
            ctime_s=0, ctime_ns=0, mtime_s=0, mtime_ns=0, dev=0, ino=0,
            mode=0o100644, uid=0, gid=0, file_size=0, sha1=dummy_sha,
            flags=len("src/utils/math.py"), path="src/utils/math.py"
        )
    )

    root_sha = build_tree_from_index(repo, idx)

    # 1. Inspect root tree
    _, root_data = read_object(repo, root_sha)
    root_entries = parse_tree(root_data)
    assert len(root_entries) == 2
    assert root_entries[0].name == "README.md"
    assert root_entries[0].mode == 0o100644
    assert root_entries[1].name == "src"
    assert root_entries[1].mode == 0o040000

    # 2. Inspect src tree
    src_sha = root_entries[1].sha1
    _, src_data = read_object(repo, src_sha)
    src_entries = parse_tree(src_data)
    assert len(src_entries) == 2
    assert src_entries[0].name == "app.py"
    assert src_entries[1].name == "utils"
    assert src_entries[1].mode == 0o040000

    # 3. Inspect utils tree
    utils_sha = src_entries[1].sha1
    _, utils_data = read_object(repo, utils_sha)
    utils_entries = parse_tree(utils_data)
    assert len(utils_entries) == 1
    assert utils_entries[0].name == "math.py"
    assert utils_entries[0].sha1 == dummy_sha


def test_parse_tree_corrupt():
    with pytest.raises(ValueError, match="missing space"):
        parse_tree(b"100644filename\x00" + b"\x00" * 20)

    with pytest.raises(ValueError, match="missing null byte"):
        parse_tree(b"100644 filename_without_any_null_bytes")

    with pytest.raises(ValueError, match="truncated SHA-1"):
        parse_tree(b"100644 filename\x00short_sha")
