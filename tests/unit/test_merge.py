"""
Unit tests for 3-way line merge (merge3) algorithm.
Validates Design Document Section 5.1 and Section 5.3.
"""

from pygit.algo.merge import merge3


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
