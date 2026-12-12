"""
Unit tests for PyGit checkout engine and command (DD Section 4.4 & 7 M4).
"""

import argparse
import os
from pathlib import Path
import stat
import pytest

from pygit.cli import main
from pygit.core.branch import create_branch
import pygit.core.checkout as checkout_module
from pygit.core.checkout import CheckoutConflictError, CheckoutResult, CheckoutStatus, checkout
from pygit.core.commands.add import AddCommand
from pygit.core.index import Index
from pygit.core.refs import Detached, OnBranch, RefError, get_head, resolve_ref, write_merge_state
from pygit.core.worktree import remove_worktree_path
from helpers import commit_all, commit_file, commit_staged, fork, head_commit


def test_checkout_switch_branch_success(repo: Path):
    """Switching branches updates working tree files, index, and HEAD."""
    (repo / "file_a.txt").write_text("content A", encoding="utf-8")
    c1 = commit_all(repo, "commit 1 on main")
    checkout(repo, "feature", create_branch_flag=True)
    (repo / "file_b.txt").write_text("content B", encoding="utf-8")
    commit_all(repo, "commit 2 on feature")

    res = checkout(repo, "main")

    assert (res.status, res.head.branch) == (CheckoutStatus.SWITCHED, "main")
    assert get_head(repo) == ("main", c1)
    assert not (repo / "file_b.txt").exists()
    assert (repo / "file_a.txt").read_text(encoding="utf-8") == "content A"
    assert set(Index.read_from(repo).entries) == {"file_a.txt"}


def test_checkout_new_branch_flag_b(repo: Path):
    """Creating and switching to a new branch via -b."""
    (repo / "f.txt").write_text("initial", encoding="utf-8")
    c1 = commit_all(repo, "initial commit")

    res = checkout(repo, "topic", create_branch_flag=True)
    assert res.head.branch == "topic"
    assert res.status == CheckoutStatus.NEW_BRANCH

    head = get_head(repo)

    branch, head_sha = head.branch, head.commit
    assert branch == "topic"
    assert head_sha == c1


def test_checkout_new_branch_with_start_point(repo: Path, git_listing):
    """
    checkout -b <name> <start> creates the branch at the start point, not at HEAD:
    the ref, HEAD, the index and the worktree all end on the start commit. A branch made
    at HEAD would leave the files of the start commit staged as changes against it.
    """
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    c1 = commit_all(repo, "first commit")

    (repo / "f.txt").write_text("v2", encoding="utf-8")
    commit_all(repo, "second commit")

    res = checkout(repo, "from-c1", start_point=c1, create_branch_flag=True)
    assert res.head.commit == c1
    assert (repo / ".pygit" / "refs" / "heads" / "from-c1").read_text() == c1 + "\n"
    assert get_head(repo) == ("from-c1", c1)
    assert git_listing.staged(repo) == git_listing.tree(repo, c1)
    assert (repo / "f.txt").read_text(encoding="utf-8") == "v1"


def test_checkout_new_branch_already_exists_fails_without_force(repo: Path):
    """Cannot create branch that already exists unless force is True."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1")
    create_branch(repo, "existing-branch")

    with pytest.raises(RefError, match="already exists"):
        checkout(repo, "existing-branch", create_branch_flag=True, force=False)
    assert get_head(repo).branch == "main"


def test_checkout_force_new_branch_that_exists_is_refused(repo: Path):
    """--force does not let -b reset an existing branch (git's -B would): the branch keeps
    its own commit, and nothing else changes either."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    c1 = commit_all(repo, "c1")
    checkout(repo, "existing-branch", create_branch_flag=True)
    (repo / "f.txt").write_text("v2", encoding="utf-8")
    c2 = commit_all(repo, "c2")  # only existing-branch has it
    checkout(repo, "main")

    with pytest.raises(RefError, match="already exists"):
        checkout(repo, "existing-branch", create_branch_flag=True, force=True)

    assert get_head(repo) == ("main", c1)
    assert (repo / ".pygit" / "refs" / "heads" / "existing-branch").read_text() == f"{c2}\n"
    assert (repo / "f.txt").read_text(encoding="utf-8") == "v1"


@pytest.mark.parametrize(("status", "head"), [
    pytest.param(CheckoutStatus.DETACHED, OnBranch("main", "0" * 40), id="detached_status_on_a_branch"),
    pytest.param(CheckoutStatus.SWITCHED, Detached("0" * 40), id="switched_status_detached"),
    pytest.param(CheckoutStatus.ALREADY_ON, Detached("0" * 40), id="already_on_status_detached"),
])
def test_checkout_result_refuses_a_status_that_contradicts_head(status, head):
    """DETACHED goes with a Detached HEAD and with no other: the command prints its
    message from the status, so a result where the two disagree cannot be built."""
    with pytest.raises(ValueError, match=f"^checkout status {status} with HEAD "):
        CheckoutResult(status, head, files_updated=0, files_removed=0)


def test_checkout_detached_head(repo: Path):
    """Checking out a commit SHA directly puts repository into detached HEAD state."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    c1 = commit_all(repo, "commit 1")

    (repo / "f.txt").write_text("v2", encoding="utf-8")
    commit_all(repo, "commit 2")

    res = checkout(repo, c1)
    assert res.status == CheckoutStatus.DETACHED
    assert res.head == Detached(c1)

    head = get_head(repo)

    branch, head_sha = head.branch, head.commit
    assert branch is None
    assert head_sha == c1
    assert (repo / "f.txt").read_text(encoding="utf-8") == "v1"


def test_checkout_already_on_branch(repo: Path):
    """Checking out the currently active branch is a no-op."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1")

    res = checkout(repo, "main")
    assert res.status == CheckoutStatus.ALREADY_ON
    assert res.files_updated == 0
    assert res.files_removed == 0


def test_checkout_untracked_conflict_aborts(repo: Path):
    """Untracked file that would be overwritten by target checkout causes abort."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1 on main")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "extra.txt").write_text("feat extra", encoding="utf-8")
    commit_all(repo, "c2 on feat")

    checkout(repo, "main")

    # Create untracked extra.txt in working tree
    (repo / "extra.txt").write_text("untracked collision", encoding="utf-8")

    with pytest.raises(CheckoutConflictError) as exc_info:
        checkout(repo, "feat", force=False)

    assert "untracked working tree files would be overwritten" in str(exc_info.value)
    assert "extra.txt" in str(exc_info.value)

    # Ensure working tree file was not overwritten
    assert (repo / "extra.txt").read_text(encoding="utf-8") == "untracked collision"
    branch = get_head(repo).branch
    assert branch == "main"


def test_checkout_dirty_conflict_aborts(repo: Path):
    """Tracked file with local modifications that differ in target causes abort."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1 on main")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "f.txt").write_text("v2 on feat", encoding="utf-8")
    commit_all(repo, "c2 on feat")

    checkout(repo, "main")

    # Dirty local change
    (repo / "f.txt").write_text("local uncommitted changes", encoding="utf-8")

    with pytest.raises(CheckoutConflictError) as exc_info:
        checkout(repo, "feat", force=False)

    assert "Your local changes to the following files would be overwritten" in str(exc_info.value)
    assert "f.txt" in str(exc_info.value)
    assert (repo / "f.txt").read_text(encoding="utf-8") == "local uncommitted changes"
    branch = get_head(repo).branch
    assert branch == "main"


def test_checkout_deleted_file_conflict_aborts(repo: Path):
    """Tracked file with local changes that is deleted in target branch causes abort."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    (repo / "to_delete.txt").write_text("orig", encoding="utf-8")
    commit_all(repo, "c1 on main")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "to_delete.txt").unlink()
    # Stage deletion
    AddCommand.run(argparse.Namespace(paths=["to_delete.txt"]))
    commit_staged(repo, "c2 delete")

    checkout(repo, "main")
    # Modify to_delete.txt locally
    (repo / "to_delete.txt").write_text("modified locally", encoding="utf-8")

    with pytest.raises(CheckoutConflictError) as exc_info:
        checkout(repo, "feat", force=False)

    assert "Your local changes to the following files would be overwritten" in str(exc_info.value)
    assert (repo / "to_delete.txt").is_file()
    assert (repo / "to_delete.txt").read_text(encoding="utf-8") == "modified locally"


def test_checkout_force_overwrites_conflicts(repo: Path):
    """--force overrides both untracked and dirty conflicts."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1 on main")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "f.txt").write_text("v2 on feat", encoding="utf-8")
    (repo / "untracked.txt").write_text("from feat", encoding="utf-8")
    commit_all(repo, "c2 on feat")

    checkout(repo, "main")

    # Dirty file and untracked file
    (repo / "f.txt").write_text("dirty content", encoding="utf-8")
    (repo / "untracked.txt").write_text("untracked collision", encoding="utf-8")

    res = checkout(repo, "feat", force=True)
    assert res.head.branch == "feat"
    assert (repo / "f.txt").read_text(encoding="utf-8") == "v2 on feat"
    assert (repo / "untracked.txt").read_text(encoding="utf-8") == "from feat"

    idx = Index.read_from(repo)
    assert "f.txt" in idx.entries
    assert "untracked.txt" in idx.entries


def test_checkout_untracked_non_conflicting_preserved(repo: Path):
    """Untracked files not present in the target tree are preserved on disk."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1 on main")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "other.txt").write_text("other", encoding="utf-8")
    commit_all(repo, "c2 on feat")

    checkout(repo, "main")
    (repo / "notes.txt").write_text("my notes", encoding="utf-8")

    checkout(repo, "feat")
    assert (repo / "notes.txt").is_file()
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "my notes"


def test_checkout_preserves_dirty_when_file_unchanged(repo: Path):
    """Local modifications are kept if file is identical between source and target."""
    (repo / "common.txt").write_text("common base", encoding="utf-8")
    commit_all(repo, "c1 base")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "feat_only.txt").write_text("feat only", encoding="utf-8")
    commit_all(repo, "c2 feat")

    checkout(repo, "main")
    # Dirty common.txt
    (repo / "common.txt").write_text("dirty local edit", encoding="utf-8")

    # Checkout feat should succeed and carry over dirty local edit
    checkout(repo, "feat", force=False)
    branch = get_head(repo).branch
    assert branch == "feat"
    assert (repo / "common.txt").read_text(encoding="utf-8") == "dirty local edit"


def test_checkout_cleans_empty_parent_directories(repo: Path):
    """Removing files during checkout prunes empty parent directories."""
    deep_file = repo / "src" / "deep" / "nested" / "mod.py"
    deep_file.parent.mkdir(parents=True, exist_ok=True)
    deep_file.write_text("print('hello')", encoding="utf-8")
    commit_all(repo, "add nested file")

    checkout(repo, "empty-branch", create_branch_flag=True)
    deep_file.unlink()
    AddCommand.run(argparse.Namespace(paths=["src/deep/nested/mod.py"]))
    commit_staged(repo, "remove nested")

    checkout(repo, "main")

    checkout(repo, "empty-branch")
    assert not deep_file.exists()
    assert not (repo / "src" / "deep" / "nested").exists()
    assert not (repo / "src" / "deep").exists()
    assert not (repo / "src").exists()


def test_checkout_preserves_executable_mode(repo: Path):
    """Executable permissions (0o755) are restored on checkout."""
    script = repo / "build.sh"
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    script.chmod(0o755)
    commit_all(repo, "add executable script")

    checkout(repo, "feat", create_branch_flag=True)
    script.write_text("#!/bin/sh\necho updated\n", encoding="utf-8")
    commit_all(repo, "update script")

    checkout(repo, "main")

    assert (repo / "build.sh").read_text(encoding="utf-8") == "#!/bin/sh\necho ok\n"
    assert os.stat(repo / "build.sh").st_mode & stat.S_IXUSR


def test_checkout_index_stat_cache_freshness(repo: Path):
    """Index built by checkout contains accurate stat information."""
    (repo / "file1.txt").write_text("f1", encoding="utf-8")
    commit_all(repo, "c1")

    checkout(repo, "feat", create_branch_flag=True)
    (repo / "file2.txt").write_text("f2", encoding="utf-8")
    commit_all(repo, "c2")

    checkout(repo, "main")
    idx = Index.read_from(repo)
    entry = idx.get("file1.txt")
    assert entry is not None

    stat_res = os.lstat(repo / "file1.txt")
    assert entry.file_size == stat_res.st_size
    assert entry.mtime_s == int(stat_res.st_mtime) & 0xFFFFFFFF


def test_checkout_invalid_target_error(repo: Path):
    """Checking out a non-existent branch or ref raises RefError."""
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    commit_all(repo, "c1")

    with pytest.raises(RefError, match="did not match any file"):
        checkout(repo, "nonexistent-branch")


def test_checkout_detects_same_size_same_second_edit(repo: Path):
    """A same-size local edit within the same second as the index entry must block checkout."""
    f = repo / "f.txt"
    f.write_text("v1\n", encoding="utf-8")
    commit_all(repo, "c1")
    checkout(repo, "feat", create_branch_flag=True)
    f.write_text("v2\n", encoding="utf-8")
    commit_all(repo, "c2")
    checkout(repo, "main")

    sec = os.stat(f).st_mtime_ns // 1_000_000_000
    f.write_text("MY\n", encoding="utf-8")
    os.utime(f, ns=(sec * 10**9 + 123456789, sec * 10**9 + 123456789))

    with pytest.raises(CheckoutConflictError):
        checkout(repo, "feat")
    assert f.read_text(encoding="utf-8") == "MY\n"


def test_checkout_applies_mode_only_change(repo: Path):
    """Branches differ only in the executable bit: checkout must apply target mode to disk and index."""
    script = repo / "run.sh"
    script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    script.chmod(0o644)
    commit_all(repo, "non-exec")
    checkout(repo, "exec", create_branch_flag=True)
    script.chmod(0o755)
    commit_all(repo, "make exec")

    checkout(repo, "main")

    assert stat.S_IMODE(os.stat(script).st_mode) & 0o111 == 0
    assert Index.read_from(repo).get("run.sh").mode == 0o100644


def test_checkout_restores_symlink(repo: Path):
    """A committed symlink (mode 120000) must come back as a symlink after switching branches."""
    (repo / "target.txt").write_text("t\n", encoding="utf-8")
    os.symlink("target.txt", repo / "link")
    AddCommand.run(argparse.Namespace(paths=["target.txt", "link"]))
    commit_staged(repo, "with link")
    checkout(repo, "other", create_branch_flag=True)
    (repo / "link").unlink()
    AddCommand.run(argparse.Namespace(paths=["link"]))
    commit_staged(repo, "drop link")

    checkout(repo, "main")

    assert (repo / "link").is_symlink()
    assert os.readlink(repo / "link") == "target.txt"
    assert Index.read_from(repo).get("link").mode == 0o120000


def test_checkout_untracked_directory_blocks_before_any_write(repo: Path):
    """An untracked directory where target has a file must abort checkout before any write."""
    (repo / "a.txt").write_text("a1\n", encoding="utf-8")
    commit_all(repo, "c1")
    checkout(repo, "feat", create_branch_flag=True)
    (repo / "a.txt").write_text("a2\n", encoding="utf-8")
    (repo / "docs").write_text("docs as a file\n", encoding="utf-8")
    commit_all(repo, "c2")
    checkout(repo, "main")
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.txt").write_text("my notes\n", encoding="utf-8")

    with pytest.raises(CheckoutConflictError):
        checkout(repo, "feat")
    assert (repo / "a.txt").read_text(encoding="utf-8") == "a1\n"


def test_checkout_create_branch_with_start_point_enforces_conflicts(repo: Path):
    """Creating branch with start point must detect conflicts with dirty local edits."""
    (repo / "f.txt").write_text("initial\n", encoding="utf-8")
    c1 = commit_all(repo, "c1")
    (repo / "f.txt").write_text("updated\n", encoding="utf-8")
    commit_all(repo, "c2")

    # Dirty f.txt with local edits
    (repo / "f.txt").write_text("dirty\n", encoding="utf-8")

    with pytest.raises(CheckoutConflictError):
        checkout(repo, "new_branch", start_point=c1, create_branch_flag=True)
    assert (repo / "f.txt").read_text(encoding="utf-8") == "dirty\n"


def test_add_started_during_checkout_fails_and_checkout_is_kept(
    repo: Path, git_listing, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """
    'add new.txt' runs while 'checkout feat' holds index.lock (in the middle of the worktree
    update). Add must fail with "lock exists"; it must not report success and then be
    overwritten by checkout's index (an "exit 0 but not staged" lost update).
    """
    fork(repo, {"file1.txt": "initial version\n"}, {"file1.txt": "feat version\n", "feat.txt": "only on feat\n"})
    (repo / "new.txt").write_text("new\n")  # untracked
    capsys.readouterr()
    add_rc = []
    real_materialize = checkout_module.materialize_entry

    def materialize_then_run_add(*args, **kwargs):
        if not add_rc:
            add_rc.append(main(["add", "new.txt"]))
        return real_materialize(*args, **kwargs)

    monkeypatch.setattr(checkout_module, "materialize_entry", materialize_then_run_add)

    checkout(repo, "feat")

    assert add_rc == [128]  # index.lock is taken: fatal, as in git
    assert capsys.readouterr() == ("", (
        f"fatal: lock exists: {repo / '.pygit' / 'index.lock'}; if pygit is not running, delete the lock file.\n"))
    assert get_head(repo).branch == "feat"
    assert git_listing.staged(repo) == git_listing.tree(repo, "feat")
    assert (repo / "new.txt").read_text() == "new\n"  # still there, untracked


@pytest.mark.parametrize("second", [
    pytest.param(["checkout", "other"], id="checkout"),
    pytest.param(["commit", "-m", "sneaked in", "--author", "A <a@example.com>"], id="commit"),
    pytest.param(["merge", "other"], id="merge"),
    pytest.param(["branch", "-f", "feat", "other"], id="branch_force_the_target"),
    pytest.param(["branch", "-D", "feat"], id="branch_delete_the_target"),
])
@pytest.mark.parametrize("when", ["before", "after"])
def test_command_started_during_checkout_is_refused_and_all_end_on_one_branch(
    repo: Path, git_listing, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, when: str,
    second: list
):
    """
    A second command runs while 'checkout feat' is between reading HEAD and moving it:
    just before or just after feat's index and worktree are written (index.lock is free
    then). HEAD.lock is held for the whole checkout (DD Section 4.4), and every command
    that reads HEAD and changes what depends on it takes it too, so the second is
    refused with "lock exists" and the checkout ends with HEAD, the index and the
    worktree on feat. Without it: a checkout could leave HEAD on one branch and the
    files on the other, a commit could record feat's files on main, a merge could merge
    into the wrong state, and feat could be moved or deleted under the switch.
    """
    fork(repo, {"file1.txt": "initial version\n"}, {"file1.txt": "feat version\n", "feat.txt": "only on feat\n"})
    (repo / "new.txt").write_text("new\n")  # untracked
    capsys.readouterr()
    checkout(repo, "other", create_branch_flag=True)
    (repo / "other.txt").write_text("only on other\n", encoding="utf-8")
    assert main(["add", "other.txt"]) == 0
    assert main(["commit", "-m", "other", "--author", "A <a@example.com>", "--date", "1700000200 +0000"]) == 0
    checkout(repo, "main")
    main_tree = git_listing.tree(repo, "main")
    second_rc = []
    started = []
    real_update_index = checkout_module.update_index

    def second_checkout() -> None:
        if not started:  # once: the second checkout goes through this double too
            started.append(True)
            second_rc.append(main(second))

    def update_index_with_a_second_checkout(*args, **kwargs):
        if when == "before":
            second_checkout()
        result = real_update_index(*args, **kwargs)
        if when == "after":
            second_checkout()
        return result

    monkeypatch.setattr(checkout_module, "update_index", update_index_with_a_second_checkout)
    capsys.readouterr()

    checkout(repo, "feat")

    assert git_listing.staged(repo) == git_listing.tree(repo, "HEAD")  # HEAD and the index agree
    assert get_head(repo).branch == "feat"
    assert git_listing.staged(repo) == git_listing.tree(repo, "feat")
    assert set(git_listing.status(repo).splitlines()) == {"?? .pygit/", "?? new.txt"}
    assert git_listing.tree(repo, "main") == main_tree  # main did not move either
    assert second_rc == [128]
    assert capsys.readouterr().err == (
        f"fatal: lock exists: {(repo / '.pygit' / 'HEAD.lock').resolve()}; if pygit is not running, "
        "delete the lock file.\n")


@pytest.mark.parametrize("args", [pytest.param(["-b", "new"], id="at_HEAD"),
                                  pytest.param(["-b", "new", "feat"], id="from_a_start_point")])
def test_checkout_new_branch_moves_head_last(two_branches: Path, monkeypatch: pytest.MonkeyPatch, capsys, args):
    """
    Pointing HEAD at the new branch is checkout's last write: when the branch's ref
    cannot be written, HEAD still names main, and HEAD.lock is gone with the refusal.
    """
    repo = two_branches

    def ref_write_fails(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(checkout_module, "create_branch", ref_write_fails)
    capsys.readouterr()

    assert main(["checkout", *args]) == 128

    assert capsys.readouterr().err == "fatal: [Errno 28] No space left on device\n"

    assert get_head(repo).branch == "main"
    assert not (repo / ".pygit" / "HEAD.lock").exists()


# ---------------------------------------------------------------------------
# Two-tree switch rules: named regressions. The whole rule table is pinned against
# native git by test_compat_checkout.py::test_checkout_matches_native_git_on_generated_states.
# ---------------------------------------------------------------------------

def _branch(repo: Path, name: str, files: dict) -> None:
    """Create branch `name` from HEAD whose tree is exactly `files`, then switch back.
    files: path -> text, or path -> ("link", target) for a symlink."""
    back = get_head(repo).branch
    checkout(repo, name, create_branch_flag=True)
    for path in Index.read_from(repo).all_paths():
        remove_worktree_path(repo, path)
    for path, content in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, tuple):
            os.symlink(content[1], target)
        else:
            target.write_text(content, encoding="utf-8")
    assert main(["add", "."]) == 0
    assert main(["commit", "-m", name, "--author", "T <t@e.com>", "--date", "1700000100 +0000"]) == 0
    checkout(repo, back)


def test_checkout_keeps_a_staged_new_file_that_neither_branch_has(repo: Path):
    """A staged file neither branch has must be kept on disk and in the index (main == feat == absent)."""
    (repo / "a.txt").write_text("v1\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"a.txt": "v2\n"})
    (repo / "new.txt").write_text("mine\n", encoding="utf-8")
    assert main(["add", "new.txt"]) == 0
    staged = Index.read_from(repo).get("new.txt").sha1

    checkout(repo, "feat")

    assert (repo / "new.txt").read_text(encoding="utf-8") == "mine\n"
    assert Index.read_from(repo).get("new.txt").sha1 == staged
    assert (repo / "a.txt").read_text(encoding="utf-8") == "v2\n"


def test_checkout_refuses_when_feat_changes_a_file_with_a_staged_edit(repo: Path):
    """worktree == index, so a check comparing only disk with index would pass and lose the staged edit."""
    (repo / "f.txt").write_text("v1\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"f.txt": "v2\n"})
    (repo / "f.txt").write_text("mine\n", encoding="utf-8")
    assert main(["add", "f.txt"]) == 0

    with pytest.raises(CheckoutConflictError) as exc:
        checkout(repo, "feat")
    assert exc.value.dirty == ["f.txt"]
    assert (repo / "f.txt").read_text(encoding="utf-8") == "mine\n"
    assert get_head(repo).branch == "main"


def test_checkout_lists_the_files_it_refuses_for_in_the_order_of_their_bytes(repo: Path):
    """git's order. As Python strings the stand-in for the byte \\x80 (U+DC80) comes after
    é (U+00E9); by bytes \\x80 comes before é's \\xc3\\xa9."""
    names = ["\u00e9 one", "\udc80 two"]
    for name in names:
        (repo / name).write_text("v1\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {name: "v2\n" for name in names})
    for name in names:
        (repo / name).write_text("mine\n", encoding="utf-8")

    with pytest.raises(CheckoutConflictError) as exc:
        checkout(repo, "feat")
    assert exc.value.dirty == ["\udc80 two", "\u00e9 one"]


def test_checkout_replaces_a_clean_tracked_directory_with_a_file(repo: Path):
    """A directory holding only clean tracked files the switch removes is no obstacle (not untracked)."""
    (repo / "docs").mkdir()
    (repo / "docs" / "a.txt").write_text("a\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"docs": "now a file\n"})

    checkout(repo, "feat")

    assert (repo / "docs").read_text(encoding="utf-8") == "now a file\n"
    assert sorted(Index.read_from(repo).entries) == ["docs"]


def test_checkout_turns_a_file_into_a_symlink_with_the_same_blob(repo: Path):
    """Same blob, different mode (file -> symlink) must be written, not just chmod'ed."""
    (repo / "link").write_text("target", encoding="utf-8")  # blob "target", mode 100644
    commit_all(repo, "main")
    _branch(repo, "feat", {"link": ("link", "target")})  # blob "target", mode 120000

    checkout(repo, "feat")

    assert (repo / "link").is_symlink()
    assert os.readlink(repo / "link") == "target"


def test_checkout_restores_a_deleted_file_that_feat_changes(repo: Path):
    """A tracked file deleted from disk (not staged) holds nothing to lose: take feat's version."""
    (repo / "f.txt").write_text("v1\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"f.txt": "v2\n"})
    (repo / "f.txt").unlink()

    checkout(repo, "feat")

    assert (repo / "f.txt").read_text(encoding="utf-8") == "v2\n"


# Intentional divergence from git, which silently drops the staged file in the
# next three cases (it survives only as an unreachable blob). pygit keeps or refuses.

def test_checkout_keeps_staged_file_that_replaced_a_tracked_file(repo: Path):
    """main has file d; you replaced it with a staged d/x; feat has neither -> d/x stays staged."""
    (repo / "d").write_text("file\n", encoding="utf-8")
    (repo / "a").write_text("a\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"a": "a\n"})
    (repo / "d").unlink()
    (repo / "d").mkdir()
    (repo / "d" / "x").write_text("mine\n", encoding="utf-8")
    assert main(["add", "d"]) == 0

    checkout(repo, "feat")

    assert (repo / "d" / "x").read_text(encoding="utf-8") == "mine\n"
    assert "d/x" in Index.read_from(repo).entries


def test_checkout_refuses_to_replace_a_staged_directory_with_feats_file(repo: Path):
    """You staged a new d/x; feat adds a file d -> refuse (git replaces d/x with d)."""
    (repo / "a").write_text("a\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"a": "a\n", "d": "feat's file\n"})
    (repo / "d").mkdir()
    (repo / "d" / "x").write_text("mine\n", encoding="utf-8")
    assert main(["add", "d/x"]) == 0

    with pytest.raises(CheckoutConflictError) as exc:
        checkout(repo, "feat")
    assert exc.value.dirty == ["d/x"]
    assert (repo / "d" / "x").read_text(encoding="utf-8") == "mine\n"


def test_checkout_refuses_when_a_staged_file_missing_on_disk_clashes_with_feat(repo: Path):
    """Staged n, deleted from disk; feat adds n/x. Nothing on disk is in the way, but the
    new index cannot hold both n and n/x -> refuse instead of dropping the staged n."""
    (repo / "a").write_text("a\n", encoding="utf-8")
    commit_all(repo, "main")
    _branch(repo, "feat", {"a": "a\n", "n/x": "feat\n"})
    (repo / "n").write_text("mine\n", encoding="utf-8")
    assert main(["add", "n"]) == 0
    (repo / "n").unlink()

    with pytest.raises(CheckoutConflictError) as exc:
        checkout(repo, "feat")
    assert exc.value.dirty == ["n"]
    assert Index.read_from(repo).get("n") is not None


def _detached_message(sha: str) -> str:
    return f"Note: switching to '{sha}'.\n\nYou are in 'detached HEAD' state.\n\nHEAD is now at {sha[:7]}\n"


@pytest.mark.parametrize(("before", "argv", "expected"), [
    pytest.param([], ["checkout", "main"], lambda sha: "Already on 'main'\n", id="already_on"),
    pytest.param([], ["checkout", "other"], lambda sha: "Switched to branch 'other'\n", id="switched"),
    pytest.param([], ["checkout", "-b", "new"], lambda sha: "Switched to a new branch 'new'\n", id="new_branch"),
    pytest.param([], ["checkout", "{sha}"], _detached_message, id="detached"),
    pytest.param([["checkout", "{sha}"]], ["checkout", "{sha}"], _detached_message,
                 id="detached_at_the_same_commit"),  # was "Already on 'None'"
])
def test_checkout_reports_what_it_did(repo: Path, capsys: pytest.CaptureFixture, before, argv, expected):
    (repo / "f.txt").write_text("v1", encoding="utf-8")
    sha = commit_all(repo, "c1")
    assert main(["branch", "other"]) == 0
    for step in before:
        assert main([a.format(sha=sha) for a in step]) == 0
    capsys.readouterr()

    assert main([a.format(sha=sha) for a in argv]) == 0
    assert capsys.readouterr().err == expected(sha)


@pytest.mark.parametrize("command", [["checkout", "feat"], ["merge", "feat"]], ids=["checkout", "fast_forward"])
def test_switch_refuses_to_replace_an_untracked_symlink_over_a_tracked_dir(repo: Path, capsys, command: list[str]):
    """
    d/x is tracked, but d was replaced by a dangling symlink; the target changes d/x.
    Writing it means deleting the link, which is untracked data, so pygit refuses.
    (git deletes the link silently here: an intentional divergence, see CLAUDE.md.)
    """
    commit = ["commit", "--author", "A <a@example.com>", "--date", "1700000000 +0000", "-m"]
    (repo / "d").mkdir()
    (repo / "d" / "x").write_bytes(b"1\n")
    assert main(["add", "d"]) == 0 and main([*commit, "base"]) == 0
    assert main(["checkout", "-b", "feat"]) == 0
    (repo / "d" / "x").write_bytes(b"2\n")
    assert main(["add", "d"]) == 0 and main([*commit, "feat"]) == 0
    assert main(["checkout", "main"]) == 0
    main_sha = head_commit(repo)
    (repo / "d" / "x").unlink()
    (repo / "d").rmdir()
    os.symlink("nowhere", repo / "d")
    capsys.readouterr()

    assert main(command) == 1

    operation, action = ("checkout", "switch branches") if command[0] == "checkout" else ("merge", "merge")
    assert capsys.readouterr().err == (
        f"error: The following untracked working tree files would be overwritten by {operation}:\n"
        f"\td\nPlease move or remove them before you {action}.\nAborting\n")

    assert os.readlink(repo / "d") == "nowhere"
    assert get_head(repo) == ("main", main_sha)


@pytest.mark.parametrize("existing, new", [("a", "a/b"), ("a/b", "a")], ids=["a_exists", "a_b_exists"])
def test_checkout_new_branch_blocked_by_a_ref_changes_nothing(repo_with_commit, capsys, existing: str, new: str):
    """
    refs/heads/<new> cannot be created: a refusal before any write, so worktree, index,
    HEAD and merge state are as they were. (git switches the worktree and index first
    and fails afterwards: an intentional divergence, see CLAUDE.md.)
    """
    repo, first = repo_with_commit
    (repo / "file1.txt").write_text("second version\n", encoding="utf-8")
    assert main(["add", "file1.txt"]) == 0
    assert main(["commit", "--author", "A <a@example.com>", "--date", "1700000100 +0000", "-m", "second"]) == 0
    assert main(["branch", existing]) == 0
    write_merge_state(repo, first, "merge in progress\n")
    head, index_bytes = get_head(repo), (repo / ".pygit" / "index").read_bytes()
    capsys.readouterr()

    assert main(["checkout", "-b", new, first]) == 128

    assert capsys.readouterr().err == (
        f"fatal: cannot lock ref 'refs/heads/{new}': 'refs/heads/{existing}' exists; "
        f"cannot create 'refs/heads/{new}'\n")

    assert (repo / "file1.txt").read_text(encoding="utf-8") == "second version\n"
    assert (repo / ".pygit" / "index").read_bytes() == index_bytes
    assert get_head(repo) == head
    assert (repo / ".pygit" / "MERGE_HEAD").read_text() == f"{first}\n"


def test_checkout_force_refuses_a_corrupt_index_and_recovers_once_it_is_deleted(
    repo: Path, git_listing, capsys
):
    """
    An unreadable index is refused even with --force: pygit never guesses what it held
    (git rebuilds it from the target instead; an intentional divergence, see CLAUDE.md).
    The recovery is to delete .pygit/index; checkout --force then restores HEAD's files.
    """
    commit_file(repo, "file1.txt", "initial version\n", "Initial commit")
    (repo / "file1.txt").write_text("local edit\n", encoding="utf-8")
    index = repo / ".pygit" / "index"
    index.write_bytes(b"not an index")
    capsys.readouterr()

    assert main(["checkout", "--force", "main"]) == 128
    assert capsys.readouterr().err == (
        f"fatal: {index}: Index data truncated: size is 12 bytes, minimum required is 32\n")
    assert index.read_bytes() == b"not an index"
    assert (repo / "file1.txt").read_text(encoding="utf-8") == "local edit\n"

    index.unlink()
    assert main(["checkout", "--force", "main"]) == 0
    assert git_listing.staged(repo) == git_listing.tree(repo, "HEAD")
    assert (repo / "file1.txt").read_text(encoding="utf-8") == "initial version\n"


@pytest.mark.parametrize("by_sha", [False, True], ids=["branch", "sha"])
@pytest.mark.parametrize("new_branch", [False, True], ids=["switch", "dash_b"])
def test_checkout_of_a_corrupt_commit_reports_the_damage(
    two_branches: Path, corrupt_object, repo_state, capsys: pytest.CaptureFixture, by_sha: bool, new_branch: bool
):
    """A corrupt target commit is a damaged repository, not a bad name: like git, checkout
    says what is wrong with the object, exits 128 and changes nothing."""
    repo = two_branches
    feat = resolve_ref(repo, "feat")
    target = feat if by_sha else "feat"
    args = ["checkout", "-b", "x", target] if new_branch else ["checkout", target]
    before = repo_state(repo)
    capsys.readouterr()
    with corrupt_object(repo, feat) as message:
        assert main(args) == 128
    assert capsys.readouterr().err == f"fatal: {message}\n"
    assert repo_state(repo) == before


def test_checkout_new_branch_names_the_missing_commit_of_head(repo_with_commit, removed_object, repo_state, capsys):
    repo, sha = repo_with_commit
    before = repo_state(repo)  # git status needs the object: snapshots outside the damage
    with removed_object(repo, sha):
        capsys.readouterr()
        assert main(["checkout", "-b", "n"]) == 128
        assert capsys.readouterr().err == f"fatal: reference is not a tree: HEAD (object {sha} is missing)\n"
    assert repo_state(repo) == before


# A target that names no branch or commit is a path to git (restored from the index).
# pygit does not restore paths (DD 1.1); the refusal names the cause the path gives.

@pytest.fixture
def tracked_dir(repo_with_commit, capsys):
    """d/x tracked (committed), u untracked, besides the fixture's files."""
    repo, _ = repo_with_commit
    (repo / "d").mkdir()
    (repo / "d" / "x").write_text("x\n")
    assert main(["add", "d/x"]) == 0
    assert main(["commit", "-m", "d", "--author", "A <a@example.com>", "--date", "1700000000 +0000"]) == 0
    (repo / "u").write_text("u\n")
    capsys.readouterr()
    return repo


@pytest.mark.parametrize("target", [".", "d", "d/x", "./d/../d/x", "d/.."], ids=["root", "dir", "file", "dotted", "dir_up"])
def test_checkout_of_tracked_paths_says_paths_are_not_restored(tracked_dir: Path, repo_state, capsys, target: str):
    before = repo_state(tracked_dir)
    assert main(["checkout", target]) == 1
    assert capsys.readouterr().err == f"error: pygit checkout does not restore paths: '{target}'\n"
    assert repo_state(tracked_dir) == before


@pytest.mark.parametrize("target", ["d/*", "file?.txt", "[d]", "nomatch*", "d\\x"],
                         ids=["star", "question_mark", "brackets", "matching_nothing", "backslash_escape"])
def test_checkout_of_a_pattern_says_patterns_are_not_read(tracked_dir: Path, repo_state, capsys, target: str):
    """git restores every tracked file a pattern fits (exit 0), or says that it matched
    nothing (1). pygit reads no patterns (DD 3.5.4) and says so, whatever the pattern
    fits: "did not match" would name a wrong cause for 'd/*'."""
    before = repo_state(tracked_dir)
    assert main(["checkout", target]) == 1
    assert capsys.readouterr().err == (
        f"error: pygit checkout does not restore paths and reads no pathspec patterns: '{target}'\n")
    assert repo_state(tracked_dir) == before


@pytest.mark.parametrize("target", ["u", "nope", "d/y", "file1"],
                         ids=["untracked_file", "missing", "missing_in_dir", "beginning_of_a_tracked_name"])
def test_checkout_of_a_path_matching_no_tracked_file_did_not_match(tracked_dir: Path, repo_state, capsys, target: str):
    """As in git: a path is matched against the index, so an untracked file matches nothing,
    and a path names a file or a directory, not every name it begins (file1.txt is tracked)."""
    before = repo_state(tracked_dir)
    assert main(["checkout", target]) == 1
    assert capsys.readouterr().err == f"error: pathspec '{target}' did not match any file(s) known to git\n"
    assert repo_state(tracked_dir) == before


@pytest.mark.parametrize("target", ["/", ".."], ids=["root_dir", "parent"])
def test_checkout_of_a_path_outside_the_repository_is_fatal(tracked_dir: Path, repo_state, capsys, target: str):
    before = repo_state(tracked_dir)
    assert main(["checkout", target]) == 128
    assert capsys.readouterr().err == f"fatal: {target}: '{target}' is outside repository at '{tracked_dir}'\n"
    assert repo_state(tracked_dir) == before



def test_checkout_new_branch_on_a_branch_with_no_commit_renames_it(repo: Path, capsys):
    """
    Right after init, `checkout -b feature` names the unborn branch anew (DD Section
    5.3): HEAD names feature, no branch ref is written (there is no commit), and a
    staged file stays staged. A taken or invalid name is refused as for any new branch.
    """
    (repo / "staged.txt").write_text("s\n", encoding="utf-8")
    assert main(["add", "staged.txt"]) == 0
    capsys.readouterr()

    assert main(["checkout", "-b", "feature"]) == 0

    assert get_head(repo) == ("feature", None)
    assert not (repo / ".pygit" / "refs" / "heads" / "feature").exists()
    assert [e.path for e in Index.read_from(repo).all_entries()] == ["staged.txt"]
    assert capsys.readouterr().err == "Switched to a new branch 'feature'\n"


def test_checkout_new_branch_on_a_branch_with_no_commit_refuses_a_bad_name(repo: Path, capsys):
    capsys.readouterr()

    assert main(["checkout", "-b", "a..b"]) == 128

    assert get_head(repo) == ("main", None)
    assert capsys.readouterr().err == "fatal: 'a..b' is not a valid branch name\n"


def test_checkout_without_a_target_is_refused_before_the_first_commit(repo: Path, repo_state, capsys):
    """`checkout` alone checks out HEAD as it is; on a branch with no commit there is
    nothing to check out, and git refuses (128) without touching the staged file."""
    (repo / "a.txt").write_text("a\n")
    assert main(["add", "a.txt"]) == 0
    before = repo_state(repo)
    capsys.readouterr()
    assert (main(["checkout"]), capsys.readouterr().err) == (128, "fatal: You are on a branch yet to be born\n")
    assert repo_state(repo) == before


def test_checkout_of_the_current_branch_without_an_index_keeps_every_file(repo_with_commit, capsys):
    """
    DD 3.5.4: with the index file deleted, git takes a checkout for the first one and
    refuses (1), since the branch's files are in the worktree untracked. pygit reads the
    missing index as empty, as git reads it: it writes it empty and leaves every file as
    it is, the edit included.
    """
    repo, _ = repo_with_commit
    (repo / ".pygit" / "index").unlink()
    (repo / "file1.txt").write_text("edited\n")
    capsys.readouterr()

    assert main(["checkout", "main"]) == 0

    assert (repo / "file1.txt").read_text() == "edited\n"
    assert list(Index.read_from(repo).all_entries()) == []
    assert get_head(repo) == ("main", resolve_ref(repo, "main"))
