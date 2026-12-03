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
from pygit.core.commands.commit import CommitCommand
from pygit.core.commands.merge import MergeCommand, MergeOptions
from pygit.core.commit import parse_commit
from pygit.core.index import Index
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
        argparse.Namespace(
            message=message,
            author="Tester <tester@example.com>",
            date=date,
        )
    )
    assert ret == 0
    _, sha = get_head(repo)
    assert sha is not None
    return sha


def test_merge_no_args(repo: Path, capsys):
    """Running merge without branch argument and without --abort fails with 128, like git."""
    code = MergeCommand.run(MergeOptions(branch=""))
    assert code == 128
    err = capsys.readouterr().err
    assert "fatal: No commit specified to merge." in err


def test_merge_unborn_head(repo: Path, capsys):
    """Merging when HEAD has no commits returns 1."""
    code = MergeCommand.run(MergeOptions(branch="main"))
    assert code == 1
    err = capsys.readouterr().err
    assert "not something we can merge" in err


def test_merge_nonexistent_branch(repo: Path, capsys):
    """Merging a nonexistent branch returns 1."""
    (repo / "f.txt").write_text("hello\n", encoding="utf-8")
    _commit_all(repo, "Initial commit")

    code = MergeCommand.run(MergeOptions(branch="nonexistent"))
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

    code = MergeCommand.run(MergeOptions(branch="feature"))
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

    code = MergeCommand.run(MergeOptions(branch="feature"))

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

    code = MergeCommand.run(MergeOptions(branch="feature"))
    assert code == 1
    err = capsys.readouterr().err
    assert "error: The following untracked working tree files would be overwritten by merge:" in err
    assert "collide.txt" in err

    # Verify state was untouched
    branch, head_sha = get_head(repo)
    assert branch == "main"
    assert head_sha == c1
    assert (repo / "collide.txt").read_text(encoding="utf-8") == "untracked data\n"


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

    # Perform 3-way merge
    code = MergeCommand.run(MergeOptions(branch="feature"))
    assert code == 0
    out = capsys.readouterr().out
    assert "Merge made by the '3way' strategy." in out

    # Verify new commit has 2 parents [c_main, c_feat]
    branch, merge_sha = get_head(repo)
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

    assert MergeCommand.run(MergeOptions(branch="feature")) == 2

    assert capsys.readouterr().err == (
        "error: Your local changes to the following files would be overwritten by merge:\n"
        "  a.txt n.txt\n"
    )


@pytest.mark.parametrize(("config", "error"), [
    pytest.param("", "fatal: Author identity unknown", id="no_user_section"),
    pytest.param("[user\nname = A\n", "fatal: bad config file '{config}': ", id="bad_config"),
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
        assert MergeCommand.run(MergeOptions(branch="feature")) == 128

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

    code = MergeCommand.run(MergeOptions(branch="feature", message="My custom merge!"))
    assert code == 0

    _, merge_sha = get_head(repo)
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

    assert MergeCommand.run(MergeOptions(branch="feature")) == 1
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

    assert MergeCommand.run(MergeOptions(branch="feature")) == 128
    assert "Merging is not possible because you have unmerged files" in capsys.readouterr().err
    assert (repo / ".pygit" / "MERGE_HEAD").read_text(encoding="utf-8") == f"{c_feat}\n"


def test_merge_abort_restores_the_pre_merge_state(conflicted: tuple[Path, str]):
    repo, _ = conflicted

    assert MergeCommand.run(MergeOptions(abort=True)) == 0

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

    code = MergeCommand.run(MergeOptions(abort=True))
    assert code == 128
    err = capsys.readouterr().err
    assert "fatal: There is no merge to abort (MERGE_HEAD missing)." in err


def test_merge_unrelated_histories(repo: Path, capsys):
    """Merging disconnected histories raises error and exits 1."""
    (repo / "f1.txt").write_text("root 1\n", encoding="utf-8")
    _commit_all(repo, "Root 1 on main")

    # Create orphan branch with unrelated root commit
    (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/orphan\n", encoding="utf-8")
    (repo / "f2.txt").write_text("root 2\n", encoding="utf-8")
    (repo / "f1.txt").unlink()
    Index().write_to(repo)
    _commit_all(repo, "Root 2 on orphan")

    checkout(repo, "main")
    code = MergeCommand.run(MergeOptions(branch="orphan"))
    assert code == 1
    err = capsys.readouterr().err
    assert "fatal: refusing to merge unrelated histories" in err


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
        code = MergeCommand.run(MergeOptions(branch="feature"))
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
    'fatal: multiple merge bases found' and returns 1.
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
    code_m1 = MergeCommand.run(MergeOptions(branch="branch_b"))
    assert code_m1 == 0
    _, c_cross_a = get_head(repo)

    # Merge A into B (merging original c_a into branch_b): creates cross commit B with parents [c_b, c_a]
    checkout(repo, "branch_b")
    code_m2 = MergeCommand.run(MergeOptions(branch=c_a))
    assert code_m2 == 0
    _, c_cross_b = get_head(repo)

    # Now attempt to merge branch_b (c_cross_b) into branch_a (c_cross_a) -> criss cross with 2 LCAs [c_a, c_b]!
    checkout(repo, "branch_a")
    code_criss = MergeCommand.run(MergeOptions(branch="branch_b"))
    assert code_criss == 1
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
