"""
Unit tests for 3-way line merge (merge3) algorithm.
Validates Design Document Section 5.1 and Section 5.3.
"""

import os
from pathlib import Path
import pytest

from pygit.algo.merge import merge3
from pygit.core.index import Index, IndexEntry
from pygit.core.merge import WorkingTreeCollisionError, merge_trees
from pygit.core.tree import build_tree_from_index
from pygit.storage.objects import write_object


def test_merge3_clean_identical():
    """Both sides make the exact same change."""
    base = b"line1\nline2\nline3\n"
    ours = b"line1\nline2_both\nline3\n"
    theirs = b"line1\nline2_both\nline3\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"line1\nline2_both\nline3\n"


def test_merge3_clean_unilateral_ours():
    """Only ours makes a change."""
    base = b"line1\nline2\nline3\n"
    ours = b"line1\nline2_ours\nline3\n"
    theirs = b"line1\nline2\nline3\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"line1\nline2_ours\nline3\n"


def test_merge3_clean_unilateral_theirs():
    """Only theirs makes a change."""
    base = b"line1\nline2\nline3\n"
    ours = b"line1\nline2\nline3\n"
    theirs = b"line1\nline2_theirs\nline3\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"line1\nline2_theirs\nline3\n"


def test_merge3_clean_disjoint_edits():
    """Ours modifies line 1, theirs modifies line 3 (line 2 untouched in between)."""
    base = b"line1\nline2\nline3\n"
    ours = b"line1_ours\nline2\nline3\n"
    theirs = b"line1\nline2\nline3_theirs\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"line1_ours\nline2\nline3_theirs\n"


def test_merge3_clean_insert_different_locations():
    """Ours inserts at top, theirs inserts at bottom."""
    base = b"line1\nline2\n"
    ours = b"top_ours\nline1\nline2\n"
    theirs = b"line1\nline2\nbottom_theirs\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"top_ours\nline1\nline2\nbottom_theirs\n"


def test_merge3_clean_delete_different_locations():
    """Ours deletes line 1, theirs deletes line 3."""
    base = b"line1\nline2\nline3\nline4\n"
    ours = b"line2\nline3\nline4\n"
    theirs = b"line1\nline2\nline4\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"line2\nline4\n"


def test_merge3_clean_both_insert_same():
    """Both sides insert the exact same line at the same position."""
    base = b"line1\nline2\n"
    ours = b"top_same\nline1\nline2\n"
    theirs = b"top_same\nline1\nline2\n"

    res = merge3(base, ours, theirs)
    assert not res.is_conflict
    assert res.conflict_count == 0
    assert res.content == b"top_same\nline1\nline2\n"


def test_merge3_conflict_overlapping_modifications():
    """Both sides modify the same line differently."""
    base = b"line1\nline2\nline3\n"
    ours = b"line1\nline2_ours\nline3\n"
    theirs = b"line1\nline2_theirs\nline3\n"

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert res.is_conflict
    assert res.conflict_count == 1
    expected = (
        b"line1\n"
        b"<<<<<<< HEAD\n"
        b"line2_ours\n"
        b"=======\n"
        b"line2_theirs\n"
        b">>>>>>> feature\n"
        b"line3\n"
    )
    assert res.content == expected


def test_merge3_conflict_modify_delete():
    """Ours deletes line 2, theirs modifies line 2."""
    base = b"line1\nline2\nline3\n"
    ours = b"line1\nline3\n"
    theirs = b"line1\nline2_mod\nline3\n"

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert res.is_conflict
    assert res.conflict_count == 1
    expected = (
        b"line1\n"
        b"<<<<<<< HEAD\n"
        b"=======\n"
        b"line2_mod\n"
        b">>>>>>> feature\n"
        b"line3\n"
    )
    assert res.content == expected


def test_merge3_conflict_both_insert_different():
    """Both sides insert different lines at the same position."""
    base = b"line1\n"
    ours = b"top_ours\nline1\n"
    theirs = b"top_theirs\nline1\n"

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert res.is_conflict
    assert res.conflict_count == 1
    expected = (
        b"<<<<<<< HEAD\n"
        b"top_ours\n"
        b"=======\n"
        b"top_theirs\n"
        b">>>>>>> feature\n"
        b"line1\n"
    )
    assert res.content == expected


def test_merge3_multiple_conflicts():
    """File with two independent conflict blocks."""
    base = b"A\nB\nC\nD\nE\n"
    ours = b"A_ours\nB\nC\nD_ours\nE\n"
    theirs = b"A_theirs\nB\nC\nD_theirs\nE\n"

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert res.is_conflict
    assert res.conflict_count == 2
    assert b"<<<<<<< HEAD\nA_ours\n=======\nA_theirs\n>>>>>>> feature\n" in res.content
    assert b"B\nC\n" in res.content
    assert b"<<<<<<< HEAD\nD_ours\n=======\nD_theirs\n>>>>>>> feature\n" in res.content


def test_merge3_empty_base():
    """Merging two new files starting from empty base (add/add)."""
    base = b""
    ours = b"hello\nworld\n"
    theirs = b"hello\nthere\n"

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="branch")
    assert res.is_conflict
    assert res.conflict_count == 1
    assert b"<<<<<<< HEAD\nhello\nworld\n=======\nhello\nthere\n>>>>>>> branch\n" == res.content


def test_merge3_no_trailing_newlines():
    """Ensure conflict markers format correctly when lines lack trailing newlines."""
    base = b"base"
    ours = b"ours"
    theirs = b"theirs"

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert res.is_conflict
    assert res.conflict_count == 1
    expected = (
        b"<<<<<<< HEAD\n"
        b"ours\n"
        b"=======\n"
        b"theirs\n"
        b">>>>>>> feature\n"
    )
    assert res.content == expected


def test_merge3_binary_files():
    """Binary files containing NUL byte trigger whole-file binary conflict."""
    base = b"\x00base_binary\x01\x02"
    ours = b"\x00ours_binary\x01\x02"
    theirs = b"\x00theirs_binary\x01\x02"

    res = merge3(base, ours, theirs)
    assert res.is_binary is True
    assert res.is_conflict is True
    assert res.conflict_count == 1
    assert res.content == ours  # By convention, keeps ours in working tree on binary conflict

    # Clean binary merge: only ours changed
    res_clean = merge3(base, ours, base)
    assert res_clean.is_binary is True
    assert res_clean.is_conflict is False
    assert res_clean.content == ours

    # Clean binary merge: both made identical binary change
    res_same = merge3(base, ours, ours)
    assert res_same.is_binary is True
    assert res_same.is_conflict is False
    assert res_same.content == ours


def test_merge3_custom_labels():
    """Verify custom branch labels in conflict markers."""
    base = b"hello\n"
    ours = b"hello ours\n"
    theirs = b"hello theirs\n"

    res = merge3(base, ours, theirs, ours_label="main", theirs_label="feat/auth")
    assert res.is_conflict
    assert b"<<<<<<< main\n" in res.content
    assert b">>>>>>> feat/auth\n" in res.content


# ---------------------------------------------------------------------------
# Tree-Level 3-Way Merge Tests
# ---------------------------------------------------------------------------

def _create_tree(repo: Path, files: dict[str, bytes | tuple[int, bytes]]) -> str:
    """Helper to store blobs and return a root tree SHA using Index builder."""
    idx = Index()
    for path, val in files.items():
        if isinstance(val, tuple):
            mode, content = val
        else:
            mode, content = 0o100644, val
        sha = write_object(repo, "blob", content)
        entry = IndexEntry(
            ctime_s=1700000000,
            ctime_ns=0,
            mtime_s=1700000000,
            mtime_ns=0,
            dev=1,
            ino=1,
            mode=mode,
            uid=1000,
            gid=1000,
            file_size=len(content),
            sha1=sha,
            flags=len(path),
            path=path,
        )
        idx.add(entry)
    return build_tree_from_index(repo, idx)


def test_merge_trees_clean_fast_paths(repo: Path):
    """
    Verify clean tree merge:
      - file1.txt: modified at disjoint line locations on ours and theirs.
      - file2.txt: untouched.
      - file3.txt: added on theirs only.
      - file4.txt: deleted on theirs only.
    """
    base_t = _create_tree(
        repo,
        {
            "file1.txt": b"line1\nline2\nline3\n",
            "file2.txt": b"stable content\n",
            "file4.txt": b"to be deleted\n",
        },
    )
    ours_t = _create_tree(
        repo,
        {
            "file1.txt": b"line1_ours\nline2\nline3\n",
            "file2.txt": b"stable content\n",
            "file4.txt": b"to be deleted\n",
        },
    )
    theirs_t = _create_tree(
        repo,
        {
            "file1.txt": b"line1\nline2\nline3_theirs\n",
            "file2.txt": b"stable content\n",
            "file3.txt": b"new file from feature\n",
        },
    )

    # Initialize working tree and index matching ours_t
    (repo / "file1.txt").write_bytes(b"line1_ours\nline2\nline3\n")
    (repo / "file2.txt").write_bytes(b"stable content\n")
    (repo / "file4.txt").write_bytes(b"to be deleted\n")
    idx = Index()
    for p in ("file1.txt", "file2.txt", "file4.txt"):
        idx.add(IndexEntry.from_stat(p, write_object(repo, "blob", (repo / p).read_bytes()), (repo / p).stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_tree_sha=base_t, ours_tree_sha=ours_t, theirs_tree_sha=theirs_t)

    assert res.clean is True
    assert res.tree_sha is not None
    assert len(res.conflicts) == 0

    # Verify working tree files
    assert (repo / "file1.txt").read_bytes() == b"line1_ours\nline2\nline3_theirs\n"
    assert (repo / "file2.txt").read_bytes() == b"stable content\n"
    assert (repo / "file3.txt").read_bytes() == b"new file from feature\n"
    assert not (repo / "file4.txt").exists()

    # Verify index contains all stage 0 entries
    read_idx = Index.read_from(repo)
    assert not read_idx.has_conflicts()
    assert set(read_idx.entries.keys()) == {"file1.txt", "file2.txt", "file3.txt"}


def test_merge_trees_content_conflict(repo: Path):
    """Verify content conflict writes markers and sets stages 1, 2, 3 in index."""
    base_t = _create_tree(repo, {"f.txt": b"start\nbase line\nend\n"})
    ours_t = _create_tree(repo, {"f.txt": b"start\nours line\nend\n"})
    theirs_t = _create_tree(repo, {"f.txt": b"start\ntheirs line\nend\n"})

    (repo / "f.txt").write_bytes(b"start\nours line\nend\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("f.txt", write_object(repo, "blob", (repo / "f.txt").read_bytes()), (repo / "f.txt").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t, ours_label="HEAD", theirs_label="feature")

    assert res.clean is False
    assert res.tree_sha is None
    assert res.conflicts == ["f.txt"]

    # Verify conflict markers on disk
    disk_content = (repo / "f.txt").read_bytes()
    assert b"<<<<<<< HEAD\n" in disk_content
    assert b"ours line\n" in disk_content
    assert b"=======\n" in disk_content
    assert b"theirs line\n" in disk_content
    assert b">>>>>>> feature\n" in disk_content

    # Verify multi-stage index
    final_idx = Index.read_from(repo)
    assert final_idx.has_conflicts()
    assert set(final_idx.conflicts()["f.txt"].keys()) == {1, 2, 3}


def test_merge_trees_modify_delete_ours_modified(repo: Path):
    """Ours modified f.txt, theirs deleted it -> conflict, ours version kept in worktree."""
    base_t = _create_tree(repo, {"f.txt": b"base content\n"})
    ours_t = _create_tree(repo, {"f.txt": b"ours modified content\n"})
    theirs_t = _create_tree(repo, {})

    (repo / "f.txt").write_bytes(b"ours modified content\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("f.txt", write_object(repo, "blob", b"ours modified content\n"), (repo / "f.txt").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t)

    assert res.clean is False
    assert res.conflicts == ["f.txt"]
    assert (repo / "f.txt").read_bytes() == b"ours modified content\n"

    final_idx = Index.read_from(repo)
    assert final_idx.has_conflicts()
    assert set(final_idx.conflicts()["f.txt"].keys()) == {1, 2}


def test_merge_trees_modify_delete_theirs_modified(repo: Path):
    """Ours deleted f.txt, theirs modified it -> conflict, theirs version materialized in worktree."""
    base_t = _create_tree(repo, {"f.txt": b"base content\n"})
    ours_t = _create_tree(repo, {})
    theirs_t = _create_tree(repo, {"f.txt": b"theirs modified content\n"})

    idx = Index()
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t)

    assert res.clean is False
    assert res.conflicts == ["f.txt"]
    assert (repo / "f.txt").read_bytes() == b"theirs modified content\n"

    final_idx = Index.read_from(repo)
    assert final_idx.has_conflicts()
    assert set(final_idx.conflicts()["f.txt"].keys()) == {1, 3}


def test_merge_trees_add_add_conflict(repo: Path):
    """Both added different file with same name -> conflict, stages 2 and 3 recorded."""
    base_t = _create_tree(repo, {})
    ours_t = _create_tree(repo, {"both.txt": b"alpha\n"})
    theirs_t = _create_tree(repo, {"both.txt": b"omega\n"})

    (repo / "both.txt").write_bytes(b"alpha\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("both.txt", write_object(repo, "blob", b"alpha\n"), (repo / "both.txt").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t)

    assert res.clean is False
    assert res.conflicts == ["both.txt"]

    final_idx = Index.read_from(repo)
    assert final_idx.has_conflicts()
    assert set(final_idx.conflicts()["both.txt"].keys()) == {2, 3}


def test_merge_trees_df_conflict(repo: Path):
    """Ours has file 'dir', theirs has 'dir/sub.txt' -> D/F conflict."""
    base_t = _create_tree(repo, {})
    ours_t = _create_tree(repo, {"component": b"file content\n"})
    theirs_t = _create_tree(repo, {"component/sub.txt": b"sub content\n"})

    (repo / "component").write_bytes(b"file content\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("component", write_object(repo, "blob", b"file content\n"), (repo / "component").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t, ours_label="HEAD", theirs_label="feature")

    assert res.clean is False
    assert "component" in res.conflicts

    # Verify component~HEAD was created and component/sub.txt exists as directory/file
    assert (repo / "component~HEAD").read_bytes() == b"file content\n"
    assert (repo / "component" / "sub.txt").read_bytes() == b"sub content\n"


def test_merge_trees_untracked_collision_aborts(repo: Path):
    """Untracked file on disk that would be overwritten by merge aborts before any write."""
    base_t = _create_tree(repo, {})
    ours_t = _create_tree(repo, {})
    theirs_t = _create_tree(repo, {"colliding.txt": b"from feature\n"})

    Index().write_to(repo)

    # Create untracked file on disk
    (repo / "colliding.txt").write_bytes(b"precious untracked data\n")

    with pytest.raises(WorkingTreeCollisionError, match="untracked working tree files"):
        merge_trees(repo, base_t, ours_t, theirs_t)

    # Disk must be untouched
    assert (repo / "colliding.txt").read_bytes() == b"precious untracked data\n"


def test_merge_trees_dirty_worktree_collision_aborts(repo: Path):
    """Locally modified tracked file that would be overwritten by merge aborts."""
    base_t = _create_tree(repo, {"f.txt": b"base\n"})
    ours_t = _create_tree(repo, {"f.txt": b"base\n"})
    theirs_t = _create_tree(repo, {"f.txt": b"feature modified\n"})

    (repo / "f.txt").write_bytes(b"base\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("f.txt", write_object(repo, "blob", b"base\n"), (repo / "f.txt").stat()))
    idx.write_to(repo)

    # Dirty edit in worktree
    (repo / "f.txt").write_bytes(b"uncommitted dirty edit\n")

    with pytest.raises(WorkingTreeCollisionError, match="local changes to the following files"):
        merge_trees(repo, base_t, ours_t, theirs_t)

    # Dirty edit must be preserved
    assert (repo / "f.txt").read_bytes() == b"uncommitted dirty edit\n"


def test_merge_trees_identical_edits_and_additions(repo: Path):
    """
    Both branches independently make the exact same edits and additions.
    Reconciles cleanly without conflicts.
    """
    base_t = _create_tree(repo, {"common.txt": b"base\n"})
    ours_t = _create_tree(repo, {"common.txt": b"identical change\n", "same_add.txt": b"added on both\n"})
    theirs_t = _create_tree(repo, {"common.txt": b"identical change\n", "same_add.txt": b"added on both\n"})

    (repo / "common.txt").write_bytes(b"identical change\n")
    (repo / "same_add.txt").write_bytes(b"added on both\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("common.txt", write_object(repo, "blob", b"identical change\n"), (repo / "common.txt").stat()))
    idx.add(IndexEntry.from_stat("same_add.txt", write_object(repo, "blob", b"added on both\n"), (repo / "same_add.txt").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t)

    assert res.clean is True
    assert res.tree_sha is not None
    assert len(res.conflicts) == 0


def test_merge_trees_df_conflict_theirs_file_ours_dir(repo: Path):
    """Ours has directory 'dir/nested.txt', theirs has regular file 'dir' -> D/F conflict."""
    base_t = _create_tree(repo, {})
    ours_t = _create_tree(repo, {"dir/nested.txt": b"nested file content\n"})
    theirs_t = _create_tree(repo, {"dir": b"file content on theirs\n"})

    (repo / "dir").mkdir()
    (repo / "dir" / "nested.txt").write_bytes(b"nested file content\n")
    idx = Index()
    idx.add(IndexEntry.from_stat("dir/nested.txt", write_object(repo, "blob", b"nested file content\n"), (repo / "dir" / "nested.txt").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t, ours_label="HEAD", theirs_label="feature")

    assert res.clean is False
    assert "dir" in res.conflicts

    # Verify theirs file was saved to dir~feature with stage 3, while ours dir/nested.txt is kept
    assert (repo / "dir~feature").read_bytes() == b"file content on theirs\n"
    assert (repo / "dir" / "nested.txt").read_bytes() == b"nested file content\n"
    final_idx = Index.read_from(repo)
    assert final_idx.get_stage("dir~feature", 3) is not None


def test_merge_trees_mode_change_propagation(repo: Path):
    """Theirs changes file mode to executable (100755), ours keeps it non-executable -> mode changes to 100755."""
    base_t = _create_tree(repo, {"script.sh": (0o100644, b"#!/bin/sh\necho ok\n")})
    ours_t = _create_tree(repo, {"script.sh": (0o100644, b"#!/bin/sh\necho ok\n")})
    theirs_t = _create_tree(repo, {"script.sh": (0o100755, b"#!/bin/sh\necho ok\n")})

    (repo / "script.sh").write_bytes(b"#!/bin/sh\necho ok\n")
    os.chmod(repo / "script.sh", 0o644)
    idx = Index()
    idx.add(IndexEntry.from_stat("script.sh", write_object(repo, "blob", b"#!/bin/sh\necho ok\n"), (repo / "script.sh").stat()))
    idx.write_to(repo)

    res = merge_trees(repo, base_t, ours_t, theirs_t)

    assert res.clean is True
    # Disk mode is now executable
    assert bool((repo / "script.sh").stat().st_mode & 0o111)
    # Index mode is 0o100755
    final_idx = Index.read_from(repo)
    assert final_idx.get("script.sh").mode == 0o100755


def test_merge_trees_parent_directory_untracked_collision(repo: Path):
    """Untracked file 'sub' on disk blocks merge when incoming branch adds 'sub/file.txt'."""
    base_t = _create_tree(repo, {})
    ours_t = _create_tree(repo, {})
    theirs_t = _create_tree(repo, {"sub/file.txt": b"nested file\n"})

    Index().write_to(repo)

    # Create untracked regular file named 'sub'
    (repo / "sub").write_bytes(b"I am a file, not a directory!\n")

    with pytest.raises(WorkingTreeCollisionError, match="untracked working tree files"):
        merge_trees(repo, base_t, ours_t, theirs_t)

    # Disk must be untouched
    assert (repo / "sub").is_file()
    assert (repo / "sub").read_bytes() == b"I am a file, not a directory!\n"


