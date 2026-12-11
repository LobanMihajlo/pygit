"""
Unit tests for 3-way line merge (merge3) algorithm, tree-level merge, and high-level merge command.
Validates Design Document Section 5.1, Section 5.2, Section 5.3, and Section 7 (M5).
"""

import argparse
import os
from pathlib import Path
import pytest

from pygit.algo.merge import merge3
from pygit.cli import main
from pygit.core.checkout import checkout
from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.commit import parse_commit
from pygit.core.index import Index
from pygit.core.merge import plan_tree_merge
from pygit.core.refs import get_head, resolve_ref
from pygit.storage.objects import read_object


BIN_BASE = b"\x00base_binary\x01\x02"
BIN_OURS = b"\x00ours_binary\x01\x02"
BIN_THEIRS = b"\x00theirs_binary\x01\x02"


TEXT_BASE, TEXT_OURS, TEXT_THEIRS = b"base\n", b"ours\n", b"theirs\n"


@pytest.mark.parametrize(("base", "ours", "theirs", "content", "conflict"), [
    pytest.param(BIN_BASE, BIN_OURS, BIN_THEIRS, BIN_OURS, True, id="both_changed_conflict_keeps_ours"),
    pytest.param(BIN_BASE, BIN_OURS, BIN_BASE, BIN_OURS, False, id="only_ours_changed"),
    pytest.param(BIN_BASE, BIN_BASE, BIN_THEIRS, BIN_THEIRS, False, id="only_theirs_changed"),
    pytest.param(BIN_BASE, BIN_OURS, BIN_OURS, BIN_OURS, False, id="same_change_on_both_sides"),
    pytest.param(BIN_BASE, TEXT_OURS, TEXT_THEIRS, TEXT_OURS, True, id="only_base_binary"),
    pytest.param(TEXT_BASE, BIN_OURS, TEXT_THEIRS, BIN_OURS, True, id="only_ours_binary"),
    pytest.param(TEXT_BASE, TEXT_OURS, BIN_THEIRS, TEXT_OURS, True, id="only_theirs_binary"),
])
def test_merge3_binary_files(base: bytes, ours: bytes, theirs: bytes, content: bytes, conflict: bool):
    """A NUL byte in any of the three versions makes the file binary: merged whole-file,
    never line by line (no conflict markers); on a conflict the worktree keeps ours
    (git does the same)."""
    res = merge3(base, ours, theirs, "HEAD", "feature")

    assert (res.is_binary, res.is_conflict, res.conflict_count, res.content) == (True, conflict, int(conflict), content)


def test_merge3_custom_labels():
    """Verify custom branch labels in conflict markers."""
    base = b"hello\n"
    ours = b"hello ours\n"
    theirs = b"hello theirs\n"

    res = merge3(base, ours, theirs, ours_label="main", theirs_label="feat/auth")
    assert res.is_conflict
    assert b"<<<<<<< main\n" in res.content
    assert b">>>>>>> feat/auth\n" in res.content


# ==============================================================================
# High-Level Merge & CLI Command Tests (DD Section 5.2, 5.3, 7 M5)
# ==============================================================================


def _setup_repo_user(repo: Path):
    """Ensure user identity is configured in .pygit/config."""
    cfg = repo / ".pygit" / "config"
    cfg.write_text("[user]\nname = Tester\nemail = tester@example.com\n", encoding="utf-8")


def _commit_all(repo: Path, message: str, date: str = "1700000000 +0000") -> str:
    """Helper to stage all files and commit."""
    _setup_repo_user(repo)
    files = []
    for root, _, filenames in os.walk(repo):
        if ".pygit" in root or ".git" in root:
            continue
        for f in filenames:
            rel = Path(root, f).relative_to(repo).as_posix()
            files.append(rel)
    if files:
        AddCommand.run(argparse.Namespace(paths=files))
    ret = CommitCommand.run(
        CommitOptions(
            message=message,
            author="Tester <tester@example.com>",
            date=date,
        )
    )
    assert ret == 0
    sha = get_head(repo).commit
    assert sha is not None
    return sha


def test_merge_no_args(repo: Path, capsys):
    """Running merge without branch argument and without --abort fails with 128, like git."""
    code = main(["merge"])
    assert code == 128
    err = capsys.readouterr().err
    assert "fatal: No commit specified to merge." in err


def test_merge_unborn_head(repo: Path, capsys):
    """Merging when HEAD has no commits returns 1."""
    code = main(["merge", "main"])
    assert code == 1
    err = capsys.readouterr().err
    assert "not something we can merge" in err


def test_merge_nonexistent_branch(repo: Path, capsys):
    """Merging a nonexistent branch returns 1."""
    (repo / "f.txt").write_text("hello\n", encoding="utf-8")
    _commit_all(repo, "Initial commit")

    code = main(["merge", "nonexistent"])
    assert code == 1
    err = capsys.readouterr().err
    assert "merge: nonexistent - not something we can merge" in err


def test_merge_already_up_to_date(repo: Path, capsys):
    """Merging a branch that is already an ancestor of HEAD outputs 'Already up to date.'."""
    (repo / "f.txt").write_text("v1\n", encoding="utf-8")
    c1 = _commit_all(repo, "Commit 1")

    # Create feature branch pointing to c1
    branch_ref = repo / ".pygit" / "refs" / "heads" / "feature"
    branch_ref.write_text(f"{c1}\n", encoding="ascii")

    code = main(["merge", "feature"])
    assert code == 0
    out = capsys.readouterr().out
    assert "Already up to date." in out


def test_merge_fast_forward(repo: Path, capsys):
    """
    Fast-forward merge updates branch ref, working tree, and index
    without creating a new commit.
    """
    (repo / "common.txt").write_text("base\n", encoding="utf-8")
    c1 = _commit_all(repo, "Commit 1 on main")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "feature.txt").write_text("feature content\n", encoding="utf-8")
    (repo / "common.txt").write_text("base modified\n", encoding="utf-8")
    c2 = _commit_all(repo, "Commit 2 on feature", date="1700000100 +0000")
    checkout(repo, "main")
    capsys.readouterr()

    code = main(["merge", "feature"])

    assert code == 0
    assert capsys.readouterr().out == f"Updating {c1[:7]}..{c2[:7]}\nFast-forward\n"
    assert get_head(repo) == ("main", c2)
    assert (repo / "feature.txt").read_text(encoding="utf-8") == "feature content\n"
    assert (repo / "common.txt").read_text(encoding="utf-8") == "base modified\n"
    index = Index.read_from(repo)
    assert set(index.entries) == {"common.txt", "feature.txt"}
    assert not index.has_conflicts()


def test_merge_fast_forward_untracked_collision(repo: Path, capsys):
    """
    Fast-forward merge aborts if an untracked file would be overwritten.
    """
    (repo / "common.txt").write_text("base\n", encoding="utf-8")
    c1 = _commit_all(repo, "Commit 1 on main")

    checkout(repo, "feature", create_branch_flag=True)
    (repo / "collide.txt").write_text("feature file\n", encoding="utf-8")
    _commit_all(repo, "Commit 2 on feature")

    checkout(repo, "main")
    # Create untracked file colliding with feature's collide.txt
    (repo / "collide.txt").write_text("untracked data\n", encoding="utf-8")

    code = main(["merge", "feature"])
    assert code == 1
    err = capsys.readouterr().err
    assert "error: The following untracked working tree files would be overwritten by merge:" in err
    assert "collide.txt" in err

    # Verify state was untouched
    head = get_head(repo)
    branch, head_sha = head.branch, head.commit
    assert branch == "main"
    assert head_sha == c1
    assert (repo / "collide.txt").read_text(encoding="utf-8") == "untracked data\n"


def test_clean_merge_names_each_file_it_merged_line_by_line(repo: Path, capsys):
    """
    Both branches change f.txt, on different lines: the merge is clean, and as git does,
    it first prints "Auto-merging f.txt" for the file whose lines it merged. The file
    only one branch changed (g.txt) is taken whole, with no note.
    """
    (repo / "f.txt").write_text("1\n2\n3\n4\n5\n", encoding="utf-8")
    (repo / "g.txt").write_text("g\n", encoding="utf-8")
    _commit_all(repo, "base")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "f.txt").write_text("one\n2\n3\n4\n5\n", encoding="utf-8")
    (repo / "g.txt").write_text("g changed\n", encoding="utf-8")
    _commit_all(repo, "feature edits line 1", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "f.txt").write_text("1\n2\n3\n4\nfive\n", encoding="utf-8")
    _commit_all(repo, "main edits line 5", date="1700000200 +0000")
    capsys.readouterr()

    assert main(["merge", "feature"]) == 0

    assert capsys.readouterr().out == "Auto-merging f.txt\nMerge made by the '3way' strategy.\n"
    assert (repo / "f.txt").read_text(encoding="utf-8") == "one\n2\n3\n4\nfive\n"


def test_merge_3way_clean(repo: Path, capsys):
    """
    Clean 3-way merge creates an automatic 2-parent merge commit
    with parents [HEAD, target].
    """
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _commit_all(repo, "Base commit")

    # Feature branch: add feat.txt
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "feat.txt").write_text("feat content\n", encoding="utf-8")
    c_feat = _commit_all(repo, "Feat commit", date="1700000100 +0000")

    # Main branch: add main.txt
    checkout(repo, "main")
    (repo / "main.txt").write_text("main content\n", encoding="utf-8")
    c_main = _commit_all(repo, "Main commit", date="1700000200 +0000")

    capsys.readouterr()

    # Perform 3-way merge
    code = main(["merge", "feature"])
    assert code == 0
    assert capsys.readouterr().out == "Merge made by the '3way' strategy.\n"

    # Verify new commit has 2 parents [c_main, c_feat]
    head = get_head(repo)
    branch, merge_sha = head.branch, head.commit
    assert branch == "main"
    assert merge_sha not in (c_main, c_feat)

    _, commit_payload = read_object(repo, merge_sha)
    commit = parse_commit(commit_payload)
    assert commit.parent_shas == [c_main, c_feat]
    assert commit.message == "Merge branch 'feature'\n"

    # Verify working tree and index
    assert (repo / "base.txt").exists()
    assert (repo / "feat.txt").read_text(encoding="utf-8") == "feat content\n"
    assert (repo / "main.txt").read_text(encoding="utf-8") == "main content\n"
    index = Index.read_from(repo)
    assert not index.has_conflicts()
    assert "feat.txt" in index.entries
    assert "main.txt" in index.entries
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


def test_merge_refusal_lists_every_staged_path(repo: Path, capsys):
    """git's message: sorted paths on one line, separated by spaces."""
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _commit_all(repo, "Base commit")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _commit_all(repo, "Feat commit", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    _commit_all(repo, "Main commit", date="1700000200 +0000")
    (repo / "n.txt").write_text("new\n", encoding="utf-8")
    (repo / "a.txt").write_text("a staged\n", encoding="utf-8")
    AddCommand.run(argparse.Namespace(paths=["n.txt", "a.txt"]))
    capsys.readouterr()

    assert main(["merge", "feature"]) == 2

    assert capsys.readouterr().err == (
        "error: Your local changes to the following files would be overwritten by merge:\n"
        "  a.txt n.txt\n"
    )


@pytest.mark.parametrize(("config", "error"), [
    pytest.param("", "fatal: Author identity unknown", id="no_user_section"),
    pytest.param("[user\nname = A\n", "fatal: bad config line 1 in file {config}\n", id="bad_config"),
])
def test_clean_merge_without_an_identity_changes_nothing(
        repo: Path, monkeypatch: pytest.MonkeyPatch, capsys, config: str, error: str):
    """
    A clean merge commits at once, so a missing author identity must stop it before
    anything is written: no MERGE_HEAD, index, worktree and HEAD as before (git checks
    the identity first too, and exits 128). Checked late, it would leave a half-finished merge.
    """
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _commit_all(repo, "Base commit")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "feat.txt").write_text("feat content\n", encoding="utf-8")
    _commit_all(repo, "Feat commit", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "main.txt").write_text("main content\n", encoding="utf-8")
    _commit_all(repo, "Main commit", date="1700000200 +0000")
    config_path = repo / ".pygit" / "config"
    config_path.write_text(config, encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: repo / "no_home")  # and no ~/.pygitconfig
    index_before = (repo / ".pygit" / "index").read_bytes()
    head_before = get_head(repo)
    capsys.readouterr()
    try:
        assert main(["merge", "feature"]) == 128

        assert capsys.readouterr().err.startswith(error.format(config=config_path))
        assert get_head(repo) == head_before
        assert (repo / ".pygit" / "index").read_bytes() == index_before
        assert not (repo / "feat.txt").exists()
        assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    finally:
        config_path.write_text("", encoding="utf-8")  # git fsck (run on every test repo) refuses a bad config


def test_merge_3way_clean_with_custom_message(repo: Path, capsys):
    """Clean 3-way merge respects -m / --message option."""
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _commit_all(repo, "Base commit")

    checkout(repo, "feature", create_branch_flag=True)
    (repo / "feat.txt").write_text("feat\n", encoding="utf-8")
    _commit_all(repo, "Feat")

    checkout(repo, "main")
    (repo / "main.txt").write_text("main\n", encoding="utf-8")
    _commit_all(repo, "Main")

    code = main(["merge", "-m", "My custom merge!", "feature"])
    assert code == 0

    merge_sha = get_head(repo).commit
    _, payload = read_object(repo, merge_sha)
    commit = parse_commit(payload)
    assert commit.message == "My custom merge!\n"


@pytest.fixture
def conflicted(repo: Path, capsys) -> tuple[Path, str]:
    """main and feature edit conflict.txt differently; `merge feature` has just conflicted.
    Returns (repo, feature's SHA); the merge's output is left in capsys."""
    (repo / "conflict.txt").write_text("base line\n", encoding="utf-8")
    _commit_all(repo, "Base commit")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "conflict.txt").write_text("feature line\n", encoding="utf-8")
    c_feat = _commit_all(repo, "Feature edit", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "conflict.txt").write_text("main line\n", encoding="utf-8")
    _commit_all(repo, "Main edit", date="1700000200 +0000")
    capsys.readouterr()

    assert main(["merge", "feature"]) == 1
    return repo, c_feat


def test_merge_3way_conflict_records_the_merge_state(conflicted: tuple[Path, str], capsys):
    """Stages 1-3 in the index, conflict markers on disk, MERGE_HEAD and MERGE_MSG written."""
    repo, c_feat = conflicted

    assert capsys.readouterr().out == (
        "Auto-merging conflict.txt\n"
        "CONFLICT (content): Merge conflict in conflict.txt\n"
        "Automatic merge failed; fix conflicts and then commit the result.\n"
    )
    assert (repo / ".pygit" / "MERGE_HEAD").read_text(encoding="utf-8") == f"{c_feat}\n"
    msg = (repo / ".pygit" / "MERGE_MSG").read_text(encoding="utf-8")
    assert msg.startswith("Merge branch 'feature'\n")
    assert "#\tconflict.txt\n" in msg
    assert (repo / "conflict.txt").read_text(encoding="utf-8") == (
        "<<<<<<< HEAD\nmain line\n=======\nfeature line\n>>>>>>> feature\n"
    )
    index = Index.read_from(repo)
    assert set(index.conflicts()) == {"conflict.txt"}
    assert set(index.conflicts()["conflict.txt"]) == {1, 2, 3}


def test_merge_during_a_conflicted_merge_is_refused(conflicted: tuple[Path, str], capsys):
    repo, c_feat = conflicted
    capsys.readouterr()

    assert main(["merge", "feature"]) == 128
    assert "Merging is not possible because you have unmerged files" in capsys.readouterr().err
    assert (repo / ".pygit" / "MERGE_HEAD").read_text(encoding="utf-8") == f"{c_feat}\n"


def test_merge_abort_restores_the_pre_merge_state(conflicted: tuple[Path, str]):
    repo, _ = conflicted

    assert main(["merge", "--abort"]) == 0

    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()
    assert (repo / "conflict.txt").read_text(encoding="utf-8") == "main line\n"
    index = Index.read_from(repo)
    assert not index.has_conflicts()
    assert set(index.entries) == {"conflict.txt"}


def test_merge_abort_without_active_merge(repo: Path, capsys):
    """Running merge --abort when no merge is in progress returns 128."""
    (repo / "f.txt").write_text("f\n", encoding="utf-8")
    _commit_all(repo, "c1")

    code = main(["merge", "--abort"])
    assert code == 128
    err = capsys.readouterr().err
    assert "fatal: There is no merge to abort (MERGE_HEAD missing)." in err


def test_merge_unrelated_histories(repo: Path, capsys):
    """Merging disconnected histories is refused like git: fatal, exit 128."""
    (repo / "f1.txt").write_text("root 1\n", encoding="utf-8")
    _commit_all(repo, "Root 1 on main")

    # Create orphan branch with unrelated root commit
    (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/orphan\n", encoding="utf-8")
    (repo / "f2.txt").write_text("root 2\n", encoding="utf-8")
    (repo / "f1.txt").unlink()
    Index().write_to(repo)
    _commit_all(repo, "Root 2 on orphan")

    checkout(repo, "main")
    code = main(["merge", "orphan"])
    assert (code, capsys.readouterr().err) == (128, "fatal: refusing to merge unrelated histories\n")


def test_merge_with_an_unreadable_history_fails_and_changes_nothing(repo: Path, capsys):
    """
    A missing commit object must stop the merge (git exits 128): read as a root it would
    give a different merge base, or none, and so a different merge result.
    """
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    base_sha = _commit_all(repo, "Base commit")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "feat.txt").write_text("feat content\n", encoding="utf-8")
    _commit_all(repo, "Feat commit", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "main.txt").write_text("main content\n", encoding="utf-8")
    main_sha = _commit_all(repo, "Main commit", date="1700000200 +0000")
    index_before = (repo / ".pygit" / "index").read_bytes()
    obj = repo / ".pygit" / "objects" / base_sha[:2] / base_sha[2:]
    saved, mode = obj.read_bytes(), obj.stat().st_mode
    obj.unlink()
    capsys.readouterr()
    try:
        code = main(["merge", "feature"])
    finally:
        obj.write_bytes(saved)
        os.chmod(obj, mode)

    assert code == 128
    assert capsys.readouterr().err == f"fatal: cannot read {base_sha}, a parent of commit {main_sha}\n"
    assert get_head(repo) == ("main", main_sha)
    assert (repo / ".pygit" / "index").read_bytes() == index_before
    assert not (repo / "feat.txt").exists()
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


def test_merge_multiple_merge_bases_criss_cross(repo: Path, capsys):
    """
    Merging branches with multiple merge bases (criss-cross) outputs
    'fatal: multiple merge bases found' and exits 128 (a fatal refusal: git would merge
    the bases first, which the DD does not include).
    """
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _commit_all(repo, "Base commit")

    # Branch A from base
    checkout(repo, "branch_a", create_branch_flag=True)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    c_a = _commit_all(repo, "Commit A", date="1700000100 +0000")

    # Branch B from base
    checkout(repo, "main")
    checkout(repo, "branch_b", create_branch_flag=True)
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _commit_all(repo, "Commit B", date="1700000200 +0000")

    # Merge B into A: creates cross commit A with parents [c_a, c_b]
    checkout(repo, "branch_a")
    code_m1 = main(["merge", "branch_b"])
    assert code_m1 == 0

    # Merge A into B (merging original c_a into branch_b): creates cross commit B with parents [c_b, c_a]
    checkout(repo, "branch_b")
    code_m2 = main(["merge", c_a])
    assert code_m2 == 0

    # Now attempt to merge branch_b (c_cross_b) into branch_a (c_cross_a) -> criss cross with 2 LCAs [c_a, c_b]!
    checkout(repo, "branch_a")
    code_criss = main(["merge", "branch_b"])
    assert code_criss == 128
    err = capsys.readouterr().err
    assert "fatal: multiple merge bases found" in err






def _state(repo: Path):
    merge_head = repo / ".pygit" / "MERGE_HEAD"
    return get_head(repo), (repo / ".pygit" / "index").read_bytes(), merge_head.exists()


def _refused_while_index_locked(repo: Path, args: list[str]) -> None:
    """Another command holds index.lock: a fatal error (exit 128), and nothing changes."""
    before = _state(repo)
    lock = repo / ".pygit" / "index.lock"
    lock.write_text("held by another command\n")
    try:
        assert main(args) == 128
        assert _state(repo) == before
    finally:
        lock.unlink()


def test_merge_refuses_while_index_lock_is_taken(repo: Path):
    (repo / "f.txt").write_text("base\n", encoding="utf-8")
    _commit_all(repo, "Base commit")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "f.txt").write_text("feature\n", encoding="utf-8")
    _commit_all(repo, "Feature edit", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "g.txt").write_text("main\n", encoding="utf-8")
    _commit_all(repo, "Main edit", date="1700000200 +0000")
    _refused_while_index_locked(repo, ["merge", "feature"])


def test_merge_abort_refuses_while_index_lock_is_taken(conflicted: tuple[Path, str]):
    repo, _ = conflicted
    _refused_while_index_locked(repo, ["merge", "--abort"])


def test_merge_of_a_corrupt_commit_reports_the_damage(
    two_branches: Path, corrupt_object, repo_state, capsys: pytest.CaptureFixture
):
    """A corrupt target commit is a damaged repository, not something that cannot be
    merged: like git, merge says what is wrong with the object, exits 128 (not 1) and
    writes no merge state."""
    repo = two_branches
    feat = resolve_ref(repo, "feat")
    before = repo_state(repo)
    capsys.readouterr()
    with corrupt_object(repo, feat) as message:
        assert main(["merge", "feat"]) == 128
    assert capsys.readouterr().err == f"fatal: {message}\n"
    assert repo_state(repo) == before


def test_merge3_conflict_markers_of_a_crlf_file_end_with_crlf():
    """
    In a file whose lines end with CRLF, the marker lines end with CRLF too, so the file
    keeps one line-end style (DD Section 5.3; the bytes git merge writes).
    """
    res = merge3(b"a\r\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", ours_label="HEAD", theirs_label="feature")

    assert res.content == b"a\r\n<<<<<<< HEAD\r\nX\r\n=======\r\nY\r\n>>>>>>> feature\r\nc\r\n"


def test_merge3_line_break_added_before_a_crlf_marker_is_crlf():
    """A side whose last line has no break gets one before the next marker: CRLF when
    the markers end with CRLF."""
    res = merge3(b"a\r\nb", b"a\r\nX", b"a\r\nY", ours_label="HEAD", theirs_label="feature")

    assert res.content == b"a\r\n<<<<<<< HEAD\r\nX\r\n=======\r\nY\r\n>>>>>>> feature\r\n"


# Two conflicts (lines 2 and 7) apart by 4 lines: the second one's line before is
# found only by counting the first conflict's 6 lines on ours' side.
_SEVEN_CRLF = b"1\r\n2\r\n3\r\n4\r\n5\r\n6\r\n7\r\n"


@pytest.mark.parametrize(("base", "ours", "theirs", "eol"), [
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", b"\n", id="ours_line_before_lf"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\nY\r\nc\r\n", b"\n", id="theirs_line_before_lf"),
    pytest.param(b"a\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", b"\n", id="base_first_line_lf"),
    pytest.param(b"", b"X\r\n", b"Y\r\n", b"\n", id="empty_base_cannot_tell_so_lf"),
    pytest.param(b"b\r\nc", b"X\r\nc", b"Y\r\nc", b"\r\n", id="base_first_line_decides_without_a_final_break"),
    pytest.param(b"a\r\nb\r\n", b"a", b"a\r\nY\r\n", b"\r\n", id="ours_cannot_tell_theirs_and_base_decide"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"N1\nN2\nN3\na\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", b"\r\n",
                 id="ours_lines_inserted_before_count"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"N1\nN2\nN3\na\r\nY\r\nc\r\n", b"\r\n",
                 id="theirs_lines_inserted_before_count"),
    pytest.param(_SEVEN_CRLF, b"1\r\nA\nB\nC\nD\nE\nF\n3\r\n4\r\n5\r\n6\r\nX\r\n", b"1\r\nZ\r\n3\r\n4\r\n5\r\n6\r\nY\r\n",
                 b"\r\n", id="an_earlier_conflicts_lines_count"),
    pytest.param(_SEVEN_CRLF, b"1\r\nZ\r\n3\r\n4\r\n5\r\n6\r\nX\r\n", b"1\r\nA\nB\nC\nD\nE\nF\n3\r\n4\r\n5\r\n6\r\nY\r\n",
                 b"\r\n", id="an_earlier_conflicts_lines_count_on_theirs_side"),
])
def test_merge3_marker_line_end_follows_gits_rule(base: bytes, ours: bytes, theirs: bytes, eol: bytes):
    """
    git's rule for the marker lines (DD Section 5.3): CRLF only when ours' and theirs'
    line before the conflict do not end in LF only and base's first line ends in CRLF;
    a file that cannot tell (empty, or one line without a break) leaves it to the
    next. Each expected end was checked with git merge-file.
    """
    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")

    markers = [line for line in res.content.splitlines(keepends=True) if line[:7] in (b"<<<<<<<", b"=======", b">>>>>>>")]
    assert markers and len(markers) % 3 == 0
    assert all(line.endswith(eol) and not line.endswith(b"\r" + eol) for line in markers)


_FILE = (0o100644, "1" * 40)
_OTHER = (0o100644, "2" * 40)


@pytest.mark.parametrize(("ours", "theirs", "moved_to"), [
    pytest.param({"d": _FILE}, {"d/x": _OTHER}, "d~HEAD", id="free_name"),
    pytest.param({"d": _FILE, "d~HEAD": _OTHER}, {"d/x": _OTHER}, "d~HEAD_0", id="name_of_a_file_taken"),
    pytest.param({"d": _FILE, "d~HEAD/keep": _OTHER}, {"d/x": _OTHER}, "d~HEAD_0", id="name_of_an_ours_directory_taken"),
    pytest.param({"d": _FILE}, {"d/x": _OTHER, "d~HEAD/keep": _OTHER}, "d~HEAD_0", id="name_of_a_theirs_directory_taken"),
    pytest.param({"d": _FILE}, {"d/x": _OTHER, "d~HEAD/a/b": _OTHER}, "d~HEAD_0", id="name_of_an_outer_directory_taken"),
    pytest.param({"d": _FILE, "d~HEAD_0/k": _OTHER}, {"d/x": _OTHER, "d~HEAD/k": _OTHER}, "d~HEAD_1",
                 id="suffixed_name_of_a_directory_taken"),
    pytest.param({"p/d": _FILE, "p/d~HEAD/keep": _OTHER}, {"p/d/x": _OTHER}, "p/d~HEAD_0",
                 id="name_of_a_nested_directory_taken"),
])
def test_plan_tree_merge_moves_a_file_to_a_name_no_path_or_directory_has(ours, theirs, moved_to):
    """
    A file d that meets a directory d/ is moved to d~<side>, then d~<side>_0, _1, ...:
    the first name that is no path and no directory of the three trees (git's rule);
    every other path keeps its place.
    """
    plans = plan_tree_merge({}, ours, theirs, "HEAD", "feature")

    moved = [(p.moved_from, p.path) for p in plans if p.moved_from is not None]
    moved_from = moved_to.split("~")[0]
    assert moved == [(moved_from, moved_to)]
    assert {p.path for p in plans} == (set(ours) | set(theirs) | {moved_to}) - {moved_from}


@pytest.fixture
def diverged(repo: Path) -> tuple[str, str]:
    """main adds main.txt, feature adds feat.txt (a clean 3-way merge); branch other is
    at main's commit. Returns (main's SHA, feature's SHA); main is checked out."""
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _commit_all(repo, "Base commit")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "feat.txt").write_text("feat\n", encoding="utf-8")
    c_feat = _commit_all(repo, "Feat", date="1700000100 +0000")
    checkout(repo, "main")
    (repo / "main.txt").write_text("main\n", encoding="utf-8")
    c_main = _commit_all(repo, "Main", date="1700000200 +0000")
    assert main(["branch", "other"]) == 0
    return c_main, c_feat


def _between_the_lock_sections(monkeypatch: pytest.MonkeyPatch, second_command) -> None:
    """
    A test double for the moment between merge's two index.lock sections: the merged
    index is written and index.lock is free, the commit not yet recorded (HEAD.lock is
    still held). second_command runs exactly there, as another process could.
    """
    import pygit.core.merge as merge_module
    real_commit = merge_module.commit_holding_head

    def commit_after_the_second_command(*args, **kwargs):
        second_command()
        return real_commit(*args, **kwargs)
    monkeypatch.setattr(merge_module, "commit_holding_head", commit_after_the_second_command)


@pytest.mark.parametrize("second_command", [
    pytest.param(lambda: None, id="nothing"),
    pytest.param(lambda: (Path(".pygit") / "MERGE_HEAD").unlink(), id="MERGE_HEAD_deleted"),
    pytest.param(lambda: (Path(".pygit") / "MERGE_HEAD").write_text(resolve_ref(Path("."), "main") + "\n"),
                 id="MERGE_HEAD_naming_another_commit"),
])
def test_clean_merge_commits_the_second_parent_it_decided(repo: Path, diverged, monkeypatch, second_command):
    """
    The merge commit's second parent is the commit merge decided to merge, passed to
    commit() (DD Section 4.4): not read again from MERGE_HEAD, which something else can
    have removed or changed by then.
    """
    c_main, c_feat = diverged
    _between_the_lock_sections(monkeypatch, second_command)

    assert main(["merge", "feature"]) == 0

    head = get_head(repo)

    branch, merge_sha = head.branch, head.commit
    assert branch == "main"
    assert parse_commit(read_object(repo, merge_sha)[1]).parent_shas == [c_main, c_feat]
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


@pytest.mark.parametrize("args", [
    pytest.param(["checkout", "other"], id="checkout_of_a_branch_at_the_same_commit"),
    pytest.param(["checkout", "{main}"], id="checkout_detaching_at_the_same_commit"),
    pytest.param(["commit", "-m", "by commit", "--author", "A <a@example.com>"], id="commit_of_the_merged_index"),
    pytest.param(["merge", "--abort"], id="merge_abort"),
    pytest.param(["branch", "-d", "other"], id="branch_delete"),
    pytest.param(["branch", "-f", "other", "feature"], id="branch_force"),
])
def test_commands_run_during_a_clean_merge_are_refused_and_the_merge_commits(
    repo: Path, diverged, monkeypatch, capsys, args
):
    """
    merge holds HEAD.lock from reading HEAD to recording its commit (DD Section 4.4):
    a command that reads HEAD and changes what depends on it, run while the merge is
    between writing the index and committing, is refused ("lock exists", 128) and
    changes nothing; the merge then records its two-parent commit on main.
    """
    c_main, c_feat = diverged
    second_rc = []
    args = [a.format(main=c_main) for a in args]
    _between_the_lock_sections(monkeypatch, lambda: (second_rc.append(main(args)), capsys.readouterr()))
    capsys.readouterr()

    assert main(["merge", "feature"]) == 0

    assert second_rc == [128]
    head = get_head(repo)
    branch, merge_sha = head.branch, head.commit
    assert branch == "main"
    assert parse_commit(read_object(repo, merge_sha)[1]).parent_shas == [c_main, c_feat]
    assert resolve_ref(repo, "other") == c_main
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


@pytest.mark.parametrize(("head_file", "head_after", "now"), [
    pytest.param("ref: refs/heads/other\n", "other", "other", id="HEAD_naming_a_branch_at_the_same_commit"),
    pytest.param("{main}\n", None, "detached HEAD", id="HEAD_detached_at_the_same_commit"),
])
def test_clean_merge_refuses_to_commit_when_head_was_changed_by_hand(
    repo: Path, diverged, monkeypatch, capsys, head_file, head_after, now
):
    """
    A clean merge records its commit only on the branch and commit it merged into. A
    pygit command cannot move HEAD in between (HEAD.lock), but a write that bypasses the
    lock can (another tool, an edit by hand): then merge refuses (128) and commits
    nothing, even when HEAD now names a branch or a detached HEAD at the same commit.
    """
    c_main, _ = diverged
    content = head_file.format(main=c_main)
    _between_the_lock_sections(monkeypatch, lambda: (repo / ".pygit" / "HEAD").write_text(content))
    capsys.readouterr()

    assert main(["merge", "feature"]) == 128

    head = get_head(repo)
    assert (head.branch, head.commit) == (head_after, c_main)
    assert (resolve_ref(repo, "main"), resolve_ref(repo, "other")) == (c_main, c_main)
    assert capsys.readouterr().err == (
        f"fatal: HEAD moved during the merge (merged into main at {c_main[:7]}, now {now} at {c_main[:7]}): "
        "nothing committed\n")


def test_clean_merge_refuses_when_the_branch_lost_its_commit(repo: Path, diverged, monkeypatch, capsys):
    """HEAD still names main, but main's ref was removed by hand in between (main has
    no commit now): that is not where the merge was made either, so merge refuses."""
    c_main, _ = diverged
    _between_the_lock_sections(monkeypatch, lambda: (repo / ".pygit" / "refs" / "heads" / "main").unlink())
    capsys.readouterr()

    assert main(["merge", "feature"]) == 128

    assert get_head(repo) == ("main", None)
    assert capsys.readouterr().err == (
        f"fatal: HEAD moved during the merge (merged into main at {c_main[:7]}, now main (no commits)): "
        "nothing committed\n")


@pytest.fixture
def unborn_fresh(repo: Path) -> str:
    """main has a commit with a.txt; HEAD names fresh, a branch with no commit yet, and
    the index and worktree are empty. Returns main's SHA."""
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    c_main = _commit_all(repo, "Main")
    (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/fresh\n")
    (repo / ".pygit" / "index").unlink()
    (repo / "a.txt").unlink()
    return c_main


def test_merge_into_a_branch_with_no_commit_fast_forwards(repo: Path, unborn_fresh: str, capsys):
    """DD Section 5.3: the branch is created at the target's commit and its files are
    written; there is no old commit to print an 'Updating' line for."""
    capsys.readouterr()

    assert main(["merge", "main"]) == 0

    assert get_head(repo) == ("fresh", unborn_fresh)
    assert (repo / "a.txt").read_text() == "a\n"
    assert [e.path for e in Index.read_from(repo).all_entries()] == ["a.txt"]
    assert capsys.readouterr().out == "Fast-forward\n"


def test_merge_into_a_branch_with_no_commit_refuses_over_an_untracked_file(repo: Path, unborn_fresh: str, capsys):
    """An untracked file where the target has one is refused even with the same content
    (git dies: exit 128); nothing changes and the branch stays without a commit."""
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    capsys.readouterr()

    assert main(["merge", "main"]) == 128

    assert get_head(repo) == ("fresh", None)
    assert (repo / "a.txt").read_text() == "a\n"
    assert capsys.readouterr().err == (
        "fatal: The following untracked working tree files would be overwritten by merge:\n"
        "\ta.txt\n"
        "Please move or remove them before you merge.\n"
        "Aborting\n")
