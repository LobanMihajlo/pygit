"""
Unit tests for Git Tree object formatting and hierarchical builder (DD Section 3.4).
"""

from pathlib import Path
import re

import pytest

from pygit.cli import main
from pygit.core.index import MODE_REGULAR, Index, IndexEntry, Version
from pygit.core.refs import resolve_ref
from pygit.core.tree import (
    InvalidIndexObjectError,
    TreeCorruptError,
    TreeEntry,
    build_tree_from_index,
    parse_tree,
    serialize_tree,
)
from pygit.storage.objects import read_object, write_object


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
    blob = write_object(repo, "blob", b"test\n")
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
            sha1=blob,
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
    assert entries[0].sha1 == blob


def test_build_tree_hierarchical(repo: Path):
    idx = Index()
    dummy_sha = write_object(repo, "blob", b"same content in every file\n")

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


def test_build_tree_refuses_an_entry_whose_blob_is_missing(repo: Path):
    """
    git: "invalid object ... Error building trees" (error, exit 1). A tree naming a blob
    that is not stored would make a commit whose content cannot be read back; the check
    comes before any tree is written.
    """
    present = write_object(repo, "blob", b"here\n")
    missing = "ab" * 20
    idx = Index()
    for path, sha in [("a.txt", present), ("sub/b.txt", missing)]:
        idx.add(IndexEntry(ctime_s=0, ctime_ns=0, mtime_s=0, mtime_ns=0, dev=0, ino=0, mode=0o100644,
                           uid=0, gid=0, file_size=0, sha1=sha, flags=len(path), path=path))
    objects_before = sorted((repo / ".pygit" / "objects").rglob("*"))

    with pytest.raises(InvalidIndexObjectError) as exc_info:
        build_tree_from_index(repo, idx)

    assert (exc_info.value.exit_code, exc_info.value.report()) == (
        1, f"error: invalid object 100644 {missing} for 'sub/b.txt'\nerror: Error building trees")
    assert sorted((repo / ".pygit" / "objects").rglob("*")) == objects_before


_SHA20 = b"\x11" * 20


@pytest.mark.parametrize(("payload", "error"), [
    pytest.param(b"100644filename\x00" + _SHA20, "missing space", id="no_space"),
    pytest.param(b"100644 filename_without_any_null_bytes", "missing null byte", id="no_null"),
    pytest.param(b"100644 filename\x00short_sha", "truncated SHA-1", id="short_sha"),
    pytest.param(b"10x644 f\x00" + _SHA20, "bad mode", id="mode_not_octal"),
    pytest.param(b"40000 ..\x00" + _SHA20, "unsafe entry name '..'", id="dotdot"),
    pytest.param(b"40000 .\x00" + _SHA20, "unsafe entry name '.'", id="dot"),
    pytest.param(b"100644 \x00" + _SHA20, "unsafe entry name ''", id="empty_name"),
    pytest.param(b"100644 a/b\x00" + _SHA20, "unsafe entry name 'a/b'", id="slash_in_name"),
    pytest.param(b"40000 .pygit\x00" + _SHA20, "unsafe entry name '.pygit'", id="pygit_dir"),
    pytest.param(b"40000 .GIT\x00" + _SHA20, "unsafe entry name '.GIT'", id="git_dir_any_case"),
])
def test_parse_tree_refuses_a_corrupt_or_unsafe_tree(payload: bytes, error: str):
    with pytest.raises(TreeCorruptError, match=re.escape(error)):
        parse_tree(payload)


def test_parse_tree_reads_a_name_that_is_not_utf8_without_loss():
    """git allows any bytes in a name (DD 3.4): parsed, then written back unchanged."""
    payload = b"100644 caf\xe9\x00" + _SHA20
    entries = parse_tree(payload)
    assert [e.name for e in entries] == ["caf\udce9"]
    assert b"".join(e.to_bytes() for e in entries) == payload


def _commit_with_dotdot_entry(repo: Path) -> list[Path]:
    """Branch 'evil' (child of HEAD) whose tree has a directory named '..' holding
    escaped.txt: checked out, it would land next to the repository. Returns the files to
    remove afterwards (git fsck, run on every test repo, rejects the tree)."""
    from pygit.core.commit import Commit, serialize_commit
    from pygit.core.refs import resolve_ref
    from pygit.storage.objects import get_object_path, write_object

    blob = write_object(repo, "blob", b"pwned\n")
    inner = write_object(repo, "tree", b"100644 escaped.txt\x00" + bytes.fromhex(blob))
    evil_tree = write_object(repo, "tree", b"40000 ..\x00" + bytes.fromhex(inner))
    commit = write_object(repo, "commit", serialize_commit(Commit(
        tree_sha=evil_tree, parent_shas=[resolve_ref(repo, "HEAD")],
        author_name="A", author_email="a@x", author_time=1700000000, author_tz="+0000",
        committer_name="A", committer_email="a@x", committer_time=1700000000, committer_tz="+0000",
        message="evil\n",
    )))
    ref = repo / ".pygit" / "refs" / "heads" / "evil"
    ref.write_text(commit + "\n")
    return [ref] + [get_object_path(repo, sha) for sha in (inner, evil_tree, commit)]


@pytest.mark.parametrize("argv", [
    pytest.param(["checkout", "evil"], id="checkout"),
    pytest.param(["merge", "evil"], id="merge_fast_forward"),
    pytest.param(["diff", "main", "evil"], id="diff"),
])
def test_a_tree_entry_named_dotdot_is_refused_everywhere(repo: Path, capsys: pytest.CaptureFixture, argv):
    """A crafted tree must not make pygit write outside the repository (git refuses
    such trees too): the command fails and nothing changes, inside or outside."""
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0
    assert main(["commit", "-m", "base", "--author", "A <a@x>", "--date", "1700000000 +0000"]) == 0
    crafted = _commit_with_dotdot_entry(repo)
    head_before = (repo / ".pygit" / "HEAD").read_text(), resolve_ref(repo, "HEAD")
    index_before = (repo / ".pygit" / "index").read_bytes()
    capsys.readouterr()
    try:
        code = main(argv)

        assert (code, *capsys.readouterr()) == (128, "", "fatal: Corrupt tree: unsafe entry name '..'\n")
        assert not (repo.parent / "escaped.txt").exists()
        assert ((repo / ".pygit" / "HEAD").read_text(), resolve_ref(repo, "HEAD")) == head_before
        assert (repo / ".pygit" / "index").read_bytes() == index_before
        assert sorted(p.name for p in repo.iterdir()) == [".pygit", "base.txt"]
    finally:
        for path in crafted:
            path.unlink()


def test_build_tree_raises_on_conflict(tmp_path: Path):
    """An unmerged path has no single blob to put in a tree."""
    idx = Index()
    idx.set_conflict("conflict.txt", {2: Version(MODE_REGULAR, "1" * 40), 3: Version(MODE_REGULAR, "2" * 40)})
    with pytest.raises(ValueError, match="unmerged index entries"):
        build_tree_from_index(tmp_path, idx)
