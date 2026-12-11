"""
Crash resistance and hard process termination test suite (DD Section 4.2 & Section 6.1).

Simulates violent process termination (SIGKILL / power loss via os._exit(137))
in isolated subprocesses where Python's 'finally' and '__exit__' blocks never run.
Verifies that:
1. Target state (refs, index) is never corrupted or left in an intermediate state.
2. Stale locks block subsequent state mutations with diagnostic messages.
3. Manual removal of stale locks restores full repository functionality.
4. 'git --git-dir=.pygit fsck --strict' returns exit code 0 after all crashes.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.commands.init import InitCommand
from pygit.core.index import Index
from pygit.core.refs import get_head


def run_git_fsck(repo_dir: Path) -> subprocess.CompletedProcess:
    """Run git --git-dir=.pygit fsck --strict to verify internal repository integrity."""
    return subprocess.run(
        ["git", f"--git-dir={repo_dir / '.pygit'}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )


def test_crash_before_ref_lock_replace_leaves_stale_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 6.1: Subprocess crashes via os._exit(137) right after main.lock is
    written and fsynced, but before os.replace(main.lock, refs/heads/main).

    Verifies:
    1. Process terminates with code 137 without running context manager rollback.
    2. Stale main.lock remains on disk, and HEAD.lock and index.lock too: commit holds
       them throughout.
    3. refs/heads/main retains its previous valid commit SHA (atomic protection).
    4. Subsequent commit attempt fails-fast with 'lock exists' diagnostic.
    5. Manual deletion of the stale locks cleanly unblocks subsequent commits.
    6. git fsck --strict returns 0.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)

    InitCommand.run(argparse.Namespace(directory="."))
    (repo / "file1.txt").write_text("v1\n")

    # Initial commit
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Initial commit",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )

    parent_sha = get_head(repo).commit
    assert parent_sha is not None

    # Stage changes for second commit
    (repo / "file1.txt").write_text("v2\n")
    (repo / "file2.txt").write_text("new file\n")
    AddCommand.run(argparse.Namespace(paths=["."]))

    # Subprocess interceptor: exit right before replacing main.lock into refs/heads/main
    runner_code = """
import os, sys
from pygit.cli import main

orig_replace = os.replace
def crash_before_replace(src, dst):
    if "main.lock" in str(src):
        os._exit(137)
    return orig_replace(src, dst)

os.replace = crash_before_replace
sys.exit(main(["commit", "-m", "Crashed commit", "--author", "Author <author@example.com>", "--date", "1700000001 +0000"]))
"""
    res = subprocess.run([sys.executable, "-c", runner_code], cwd=repo)
    assert res.returncode == 137, f"Child did not exit with SIGKILL 137, got {res.returncode}"

    # Invariant 1: Stale lock exists on disk because __exit__ could not run
    lock_file = repo / ".pygit" / "refs" / "heads" / "main.lock"
    index_lock = repo / ".pygit" / "index.lock"
    head_lock = repo / ".pygit" / "HEAD.lock"
    assert lock_file.is_file(), "Stale main.lock was not left on disk"
    assert index_lock.is_file(), "Stale index.lock was not left on disk"
    assert head_lock.is_file(), "Stale HEAD.lock was not left on disk"

    # Invariant 2: Ref is NOT modified (still at parent commit)
    current_sha = get_head(repo).commit
    assert current_sha == parent_sha, (
        f"HEAD was prematurely updated: expected {parent_sha}, got {current_sha}"
    )

    # Invariant 3: Next commit fails-fast with clear stale lock diagnostic
    retry_res = subprocess.run(
        [sys.executable, "-m", "pygit", "commit", "-m", "Retry commit", "--author", "Author <author@example.com>"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert retry_res.returncode != 0
    assert "lock exists" in retry_res.stderr

    # Invariant 4: User manually removes the stale locks -> subsequent commit succeeds
    lock_file.unlink()
    index_lock.unlink()
    head_lock.unlink()
    success_res = subprocess.run(
        [sys.executable, "-m", "pygit", "commit", "-m", "Success commit", "--author", "Author <author@example.com>", "--date", "1700000002 +0000"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert success_res.returncode == 0
    new_sha = get_head(repo).commit
    assert new_sha != parent_sha

    # Invariant 5: git fsck --strict returns 0
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0, f"git fsck failed:\n{fsck.stderr}"


def test_crash_after_ref_lock_replace_commits_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 6.1: Subprocess crashes via os._exit(137) immediately AFTER
    os.replace(main.lock, refs/heads/main) succeeds, but before directory fsync.

    Verifies:
    1. Single point of commit succeeded: refs/heads/main has the new commit SHA.
    2. No .lock file remains (it was atomically replaced into destination).
    3. git fsck --strict returns 0.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)

    InitCommand.run(argparse.Namespace(directory="."))
    (repo / "data.txt").write_text("first\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Commit 1",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )

    parent_sha = get_head(repo).commit

    (repo / "data.txt").write_text("second\n")
    AddCommand.run(argparse.Namespace(paths=["."]))

    # Subprocess interceptor: exit immediately AFTER os.replace completes
    runner_code = """
import os, sys
from pygit.cli import main

orig_replace = os.replace
def crash_after_replace(src, dst):
    res = orig_replace(src, dst)
    if "main.lock" in str(src):
        os._exit(137)
    return res

os.replace = crash_after_replace
sys.exit(main(["commit", "-m", "Commit 2", "--author", "Author <author@example.com>", "--date", "1700000001 +0000"]))
"""
    res = subprocess.run([sys.executable, "-c", runner_code], cwd=repo)
    assert res.returncode == 137

    # Invariant 1: No lockfile remains
    assert not (repo / ".pygit" / "refs" / "heads" / "main.lock").exists()

    # Invariant 2: Ref was updated atomically to new commit
    current_sha = get_head(repo).commit
    assert current_sha is not None
    assert current_sha != parent_sha
    assert len(current_sha) == 40

    # Invariant 3: git fsck --strict returns 0
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0, f"git fsck failed:\n{fsck.stderr}"


def test_crash_during_object_write_leaves_orphan_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 4.4 Row 1: Subprocess crashes while writing to tmp_obj_* before os.replace.
    
    Verifies:
    1. Final object file is NOT created.
    2. Orphaned tmp_obj_* file remains in objects directory.
    3. Visible state is unchanged (old HEAD).
    4. git fsck --strict returns 0 (ignores loose tmp files).
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)

    InitCommand.run(argparse.Namespace(directory="."))
    (repo / "doc.txt").write_text("initial\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Init",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )

    parent_sha = get_head(repo).commit

    (repo / "doc.txt").write_text("modified doc\n")
    AddCommand.run(argparse.Namespace(paths=["."]))

    # Subprocess interceptor: exit during os.write of object payload
    runner_code = """
import os, sys
from pygit.cli import main

orig_write = os.write
def crash_on_write(fd, data):
    orig_write(fd, data)
    os._exit(137)

os.write = crash_on_write
sys.exit(main(["commit", "-m", "Crashing commit", "--author", "Author <author@example.com>"]))
"""
    res = subprocess.run([sys.executable, "-c", runner_code], cwd=repo)
    assert res.returncode == 137

    # Invariant 1: An orphaned tmp_obj_* exists in .pygit/objects
    tmp_objs = list((repo / ".pygit" / "objects").glob("**/tmp_obj_*"))
    assert len(tmp_objs) >= 1, f"Expected orphaned tmp_obj_*, found none: {tmp_objs}"

    # Invariant 2: Ref is unchanged
    current_sha = get_head(repo).commit
    assert current_sha == parent_sha

    # Invariant 3: git fsck --strict is clean (unlinked tmp files do not corrupt repo)
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0, f"git fsck failed:\n{fsck.stderr}"


def test_crash_before_index_lock_replace_during_add(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 4.2 & 4.4: Subprocess crashes during 'pygit add' after index.lock
    is written, but before os.replace(index.lock, index).

    Verifies:
    1. index.lock remains on disk as a stale lock.
    2. Previous index is uncorrupted.
    3. Subsequent 'pygit add' fails with 'lock exists'.
    4. Removing index.lock allows add to succeed.
    5. git fsck --strict returns 0.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)

    InitCommand.run(argparse.Namespace(directory="."))
    (repo / "test1.txt").write_text("one\n")
    AddCommand.run(argparse.Namespace(paths=["."]))

    # Verify initial index exists
    index_path = repo / ".pygit" / "index"
    assert index_path.is_file()
    initial_index_bytes = index_path.read_bytes()

    (repo / "test2.txt").write_text("two\n")

    # Subprocess interceptor: exit right before replacing index.lock into index
    runner_code = """
import os, sys
from pygit.cli import main

orig_replace = os.replace
def crash_before_replace(src, dst):
    if "index.lock" in str(src):
        os._exit(137)
    return orig_replace(src, dst)

os.replace = crash_before_replace
sys.exit(main(["add", "."]))
"""
    res = subprocess.run([sys.executable, "-c", runner_code], cwd=repo)
    assert res.returncode == 137

    # Invariant 1: index.lock remains on disk
    index_lock = repo / ".pygit" / "index.lock"
    assert index_lock.is_file()

    # Invariant 2: Original index was NOT modified
    assert index_path.read_bytes() == initial_index_bytes

    # Invariant 3: Next add fails because lock exists
    retry_res = subprocess.run([sys.executable, "-m", "pygit", "add", "."], cwd=repo, capture_output=True, text=True)
    assert retry_res.returncode != 0
    assert "lock exists" in retry_res.stderr

    # Invariant 4: Deleting lock restores staging capability
    index_lock.unlink()
    success_res = subprocess.run([sys.executable, "-m", "pygit", "add", "."], cwd=repo)
    assert success_res.returncode == 0

    index = Index.read_from(repo)
    assert "test2.txt" in index.entries

    # Invariant 5: git fsck --strict is clean
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0


def _run_pygit_until(repo: Path, runner_patch: str, args: list) -> int:
    """Run pygit in a child process that installs runner_patch first (it calls os._exit(137))."""
    code = f"""
import os, sys
{runner_patch}
from pygit.cli import main
sys.exit(main({args!r}))
"""
    return subprocess.run([sys.executable, "-c", code], cwd=repo).returncode


def test_crash_in_the_middle_of_the_checkout_worktree_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout_template, git_listing
):
    """
    DD Section 4.4: killed after the first worktree file is written. The worktree is
    half updated, but index and HEAD are untouched. HEAD.lock (held for the whole
    checkout) and index.lock (held during the update) are left behind, and each one
    alone refuses a new checkout; the documented recovery works once both stale locks
    are removed: `checkout --force feat`.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    checkout_template(repo)
    index_before = (repo / ".pygit" / "index").read_bytes()

    patch = """
import pygit.core.worktree as worktree
real_write_file = worktree.write_file
calls = []
def write_then_die(*args, **kwargs):
    if calls:
        os._exit(137)
    calls.append(args)
    return real_write_file(*args, **kwargs)
worktree.write_file = write_then_die
"""
    assert _run_pygit_until(repo, patch, ["checkout", "feat"]) == 137

    assert (repo / "a.txt").read_text() == "a2\n"  # the first file was updated...
    assert (repo / "run.sh").read_text() == "echo run\n"  # ...later ones were not
    assert (repo / ".pygit" / "index").read_bytes() == index_before
    assert get_head(repo).branch == "main"
    assert (repo / ".pygit" / "index.lock").exists()
    assert (repo / ".pygit" / "HEAD.lock").exists()
    assert run_git_fsck(repo).returncode == 0

    def retry() -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "pygit", "checkout", "--force", "feat"],
                              cwd=repo, capture_output=True, text=True)
    refused = retry()
    assert refused.returncode == 128  # a stale lock: fatal, as in git
    assert "lock exists" in refused.stderr and "HEAD.lock" in refused.stderr  # HEAD.lock is taken first
    (repo / ".pygit" / "HEAD.lock").unlink()
    refused = retry()
    assert refused.returncode == 128 and "index.lock" in refused.stderr
    assert get_head(repo).branch == "main"

    (repo / ".pygit" / "index.lock").unlink()
    assert subprocess.run([sys.executable, "-m", "pygit", "checkout", "--force", "feat"],
                          cwd=repo, capture_output=True).returncode == 0
    assert get_head(repo).branch == "feat"
    assert git_listing.staged(repo) == git_listing.tree(repo, "feat")
    assert git_listing.status(repo) == ""


def test_crash_between_ending_the_merge_and_moving_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout_template, git_listing
):
    """
    Killed just before HEAD.lock replaces HEAD. Index and worktree are already feat,
    HEAD is still main, and the merge state must already be gone: checkout clears it
    before moving HEAD, so a crash can never leave MERGE_HEAD next to a HEAD on another
    branch (the next commit there would become a merge commit). Re-running the same
    checkout finishes the switch once the stale HEAD.lock is removed.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    checkout_template(repo)
    assert (repo / ".pygit" / "MERGE_HEAD").exists()

    patch = """
real_replace = os.replace
def replace_unless_head(src, dst):
    if str(dst).endswith(os.sep + os.path.join(".pygit", "HEAD")):
        os._exit(137)
    return real_replace(src, dst)
os.replace = replace_unless_head
"""
    assert _run_pygit_until(repo, patch, ["checkout", "feat"]) == 137

    assert get_head(repo).branch == "main"
    assert git_listing.staged(repo) == git_listing.tree(repo, "feat")
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()
    assert (repo / ".pygit" / "HEAD.lock").exists()
    assert run_git_fsck(repo).returncode == 0

    (repo / ".pygit" / "HEAD.lock").unlink()
    assert subprocess.run([sys.executable, "-m", "pygit", "checkout", "feat"],
                          cwd=repo, capture_output=True).returncode == 0
    assert get_head(repo).branch == "feat"
    assert git_listing.status(repo) == ""


def _pygit(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pygit", *args], cwd=repo, capture_output=True, text=True)


def test_crash_in_the_middle_of_the_merge_worktree_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing
):
    """
    DD Section 4.4: killed after the merge's first worktree file is written. MERGE_HEAD
    and MERGE_MSG are already there (they are written before any worktree file), so the
    interrupted merge is recognisable; index and HEAD are untouched, and HEAD.lock (held
    for the whole merge) and index.lock are left behind. The documented recovery: remove
    both locks, `checkout --force <branch>`, which also ends the merge.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    merge_template(repo)
    index_before = (repo / ".pygit" / "index").read_bytes()
    head_before = get_head(repo)
    feat_sha = (repo / ".pygit" / "refs" / "heads" / "feat").read_text().strip()

    patch = """
import pygit.core.worktree as worktree
real_write_file = worktree.write_file
calls = []
def write_then_die(*args, **kwargs):
    if calls:
        os._exit(137)
    calls.append(args)
    return real_write_file(*args, **kwargs)
worktree.write_file = write_then_die
"""
    assert _run_pygit_until(repo, patch, ["merge", "feat"]) == 137

    assert (repo / ".pygit" / "MERGE_HEAD").read_text() == f"{feat_sha}\n"
    assert (repo / ".pygit" / "MERGE_MSG").read_text() == "Merge branch 'feat'\n"
    assert (repo / "b.txt").read_text() == "b2\n"  # the first file was written...
    assert not (repo / "n.txt").exists()  # ...the second was not
    assert (repo / ".pygit" / "index").read_bytes() == index_before
    assert get_head(repo) == head_before
    assert (repo / ".pygit" / "index.lock").exists()
    assert (repo / ".pygit" / "HEAD.lock").exists()
    assert run_git_fsck(repo).returncode == 0

    (repo / ".pygit" / "index.lock").unlink()
    (repo / ".pygit" / "HEAD.lock").unlink()
    assert _pygit(repo, "checkout", "--force", "main").returncode == 0
    assert git_listing.status(repo) == ""
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()


@pytest.mark.parametrize("recovery", ["commit", "abort"])
def test_crash_between_the_merge_index_and_the_merge_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing, recovery: str
):
    """
    DD Section 4.4: a clean merge killed after the index and worktree hold the merge
    result, before the merge commit is written. MERGE_HEAD marks the merge as in
    progress, and HEAD.lock (held for the whole merge) is left behind. Once it is
    removed, both documented recoveries work: `commit` finishes the merge (two parents,
    the merged tree), `merge --abort` goes back to HEAD.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    merge_template(repo)
    main_sha = get_head(repo).commit
    feat_sha = (repo / ".pygit" / "refs" / "heads" / "feat").read_text().strip()
    merged_tree = subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", "merge-tree", "--write-tree", "main", "feat"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    patch = """
import pygit.core.merge as merge
def die(*args, **kwargs):
    os._exit(137)
merge.commit_holding_head = die
"""
    assert _run_pygit_until(repo, patch, ["merge", "feat"]) == 137

    assert (repo / ".pygit" / "MERGE_HEAD").read_text() == f"{feat_sha}\n"
    assert get_head(repo) == ("main", main_sha)
    assert git_listing.staged(repo) == git_listing.tree(repo, merged_tree)
    assert not (repo / ".pygit" / "index.lock").exists()
    assert run_git_fsck(repo).returncode == 0
    (repo / ".pygit" / "HEAD.lock").unlink()

    if recovery == "commit":
        assert _pygit(repo, "commit", "--author", "A <a@example.com>", "--date", "1700000300 +0000").returncode == 0
        git = ["git", f"--git-dir={repo / '.pygit'}"]
        parents = subprocess.run([*git, "rev-parse", "HEAD^@"], capture_output=True, text=True, check=True).stdout
        assert parents.split() == [main_sha, feat_sha]
        assert git_listing.tree(repo, "HEAD") == git_listing.tree(repo, merged_tree)
    else:
        assert _pygit(repo, "merge", "--abort").returncode == 0
        assert get_head(repo) == ("main", main_sha)
        assert git_listing.staged(repo) == git_listing.tree(repo, "main")
    assert git_listing.status(repo) == ""
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


@pytest.mark.parametrize("committed_by", ["merge", "commit"])
def test_crash_between_the_merge_commit_and_clearing_the_merge_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing, committed_by: str
):
    """
    DD Sections 2.4 and 4.4: the merge commit is in the history (the ref moved), then
    the process dies before MERGE_HEAD/MERGE_MSG are removed. The order is git's: the
    reverse would risk losing the second parent silently. The leftover is visible: a new
    `merge` refuses, and the next commit would get a second parent again. The
    documented recovery, `merge --abort`, only clears the merge state (the index equals
    HEAD), so the next commit has one parent. The commit dies holding HEAD.lock and
    index.lock (a clean merge records its commit with `commit` too), so the stale locks
    are removed first (as for any lock left by a crash).

    committed_by: the clean merge commits itself, or `commit` finishes an interrupted
    merge (state left by a crash just before the merge's own commit).
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    merge_template(repo)
    main_sha = get_head(repo).commit
    feat_sha = (repo / ".pygit" / "refs" / "heads" / "feat").read_text().strip()
    die_at = "os._exit(137)"

    if committed_by == "merge":
        patch = f"import pygit.core.commit as c\nc.clear_merge_state = lambda *a, **k: {die_at}\n"
        assert _run_pygit_until(repo, patch, ["merge", "feat"]) == 137
    else:
        patch = f"import pygit.core.merge as m\nm.commit_holding_head = lambda *a, **k: {die_at}\n"
        assert _run_pygit_until(repo, patch, ["merge", "feat"]) == 137
        (repo / ".pygit" / "HEAD.lock").unlink()  # the crash left it; the commit below needs it
        patch = f"import pygit.core.commit as c\nc.clear_merge_state = lambda *a, **k: {die_at}\n"
        args = ["commit", "--author", "A <a@example.com>", "--date", "1700000300 +0000"]
        assert _run_pygit_until(repo, patch, args) == 137

    git = ["git", f"--git-dir={repo / '.pygit'}"]
    head_sha = get_head(repo).commit
    parents = subprocess.run([*git, "rev-parse", "HEAD^@"], capture_output=True, text=True, check=True).stdout
    assert parents.split() == [main_sha, feat_sha]  # the merge commit is in the history
    assert (repo / ".pygit" / "MERGE_HEAD").read_text() == f"{feat_sha}\n"  # ...and the state survived
    assert run_git_fsck(repo).returncode == 0

    for lock in ("index.lock", "HEAD.lock"):
        assert (repo / ".pygit" / lock).exists()
        (repo / ".pygit" / lock).unlink()
    refused = _pygit(repo, "merge", "feat")
    assert refused.returncode == 128 and "lock" not in refused.stderr  # refused for MERGE_HEAD
    assert _pygit(repo, "merge", "--abort").returncode == 0
    assert get_head(repo).commit == head_sha
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()
    assert git_listing.status(repo) == ""

    (repo / "later.txt").write_text("later\n")
    assert _pygit(repo, "add", "later.txt").returncode == 0
    assert _pygit(repo, "commit", "-m", "later", "--author", "A <a@example.com>",
                  "--date", "1700000400 +0000").returncode == 0
    later_parents = subprocess.run([*git, "rev-parse", "HEAD^@"], capture_output=True, text=True, check=True).stdout
    assert later_parents.split() == [head_sha]


def test_crash_after_gc_sets_an_object_aside(tmp_path: Path):
    """
    DD Section 4.3: prune moves an expired object aside before its last age check, and
    is killed there. Meanwhile a command that freshened the object just before the move
    points a ref at it: the ref now names a missing object. The next gc (a dry run
    too) puts the object back before marking, so it sees the ref's history whole and
    the repository is complete again.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    author = ["--author", "A <a@example.com>", "--date", "1700000000 +0000"]
    assert _pygit(repo, "init").returncode == 0
    (repo / "a.txt").write_text("a\n")
    assert _pygit(repo, "add", "a.txt").returncode == 0
    assert _pygit(repo, "commit", "-m", "c1", *author).returncode == 0
    assert _pygit(repo, "checkout", "-b", "tmp").returncode == 0
    (repo / "a.txt").write_text("on tmp\n")
    assert _pygit(repo, "add", "a.txt").returncode == 0
    assert _pygit(repo, "commit", "-m", "on tmp", *author).returncode == 0
    tmp_sha = get_head(repo).commit
    assert _pygit(repo, "checkout", "main").returncode == 0
    assert _pygit(repo, "branch", "-D", "tmp").returncode == 0
    old = 1_600_000_000
    for path in (repo / ".pygit" / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))

    patch = f"""
real_rename = os.rename
def rename_then_die(src, dst):
    real_rename(src, dst)
    if str(dst).endswith("gc_pruning_{tmp_sha[2:]}"):
        os._exit(137)
os.rename = rename_then_die
"""
    assert _run_pygit_until(repo, patch, ["gc", "--prune"]) == 137
    obj = repo / ".pygit" / "objects" / tmp_sha[:2] / tmp_sha[2:]
    assert not obj.exists() and obj.with_name("gc_pruning_" + obj.name).exists()
    (repo / ".pygit" / "refs" / "heads" / "tmp").write_text(tmp_sha + "\n")  # the command that freshened it

    assert _pygit(repo, "gc").returncode == 0

    assert obj.exists() and not obj.with_name("gc_pruning_" + obj.name).exists()
    assert run_git_fsck(repo).returncode == 0
    assert _pygit(repo, "gc", "--prune").returncode == 0
    assert run_git_fsck(repo).returncode == 0


def test_crash_before_branch_force_renames_the_ref(tmp_path: Path):
    """
    DD Section 4.2: `branch -f side main` is killed after writing side.lock, before
    renaming it onto the ref. side keeps its old commit (the rename is the commit
    point); HEAD.lock and side.lock are left behind. Each stale lock alone refuses the
    next `branch -f`, and the message names the file to remove; with both removed the
    same command succeeds.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    author = ["--author", "A <a@example.com>"]
    assert _pygit(repo, "init").returncode == 0
    (repo / "f.txt").write_text("1\n")
    assert _pygit(repo, "add", "f.txt").returncode == 0
    assert _pygit(repo, "commit", "-m", "c1", *author, "--date", "1700000000 +0000").returncode == 0
    c1 = get_head(repo).commit
    assert _pygit(repo, "branch", "side").returncode == 0
    (repo / "f.txt").write_text("2\n")
    assert _pygit(repo, "add", "f.txt").returncode == 0
    assert _pygit(repo, "commit", "-m", "c2", *author, "--date", "1700000100 +0000").returncode == 0
    c2 = get_head(repo).commit
    side = repo / ".pygit" / "refs" / "heads" / "side"
    head_lock, side_lock = repo / ".pygit" / "HEAD.lock", side.with_name("side.lock")

    patch = """
real_replace = os.replace
def die_before_the_ref(src, dst, *args, **kwargs):
    if str(dst).endswith("refs/heads/side"):
        os._exit(137)
    return real_replace(src, dst, *args, **kwargs)
os.replace = die_before_the_ref
"""
    assert _run_pygit_until(repo, patch, ["branch", "-f", "side", "main"]) == 137

    assert side.read_text() == f"{c1}\n"
    assert side_lock.read_text() == f"{c2}\n" and head_lock.exists()
    assert run_git_fsck(repo).returncode == 0

    refused = _pygit(repo, "branch", "-f", "side", "main")
    assert (refused.returncode, refused.stderr) == (
        128, f"fatal: lock exists: {head_lock}; if pygit is not running, delete the lock file.\n")
    head_lock.unlink()
    refused = _pygit(repo, "branch", "-f", "side", "main")
    assert (refused.returncode, refused.stderr) == (
        128, f"fatal: lock exists: {side_lock}; if pygit is not running, delete the lock file.\n")
    assert side.read_text() == f"{c1}\n"

    side_lock.unlink()
    assert _pygit(repo, "branch", "-f", "side", "main").returncode == 0
    assert side.read_text() == f"{c2}\n"
    assert run_git_fsck(repo).returncode == 0
