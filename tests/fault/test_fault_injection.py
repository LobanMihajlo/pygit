"""
Systematic Fault Injection Engine and Crash Resilience Test Suite (DD Section 6.1).

Tests systematic failure across all I/O syscalls (os.read, os.write, os.replace, os.fsync)
during state mutations (pygit commit, pygit add) and verifies repository consistency:
1. No partial or corrupted files left in mutable state (refs, HEAD, index).
2. Lock files are cleanly unlinked by LockFile.__exit__ on catchable exceptions.
3. Target references either remain at their previous valid state or commit atomically.
4. 'git --git-dir=.pygit fsck --strict' returns exit code 0 after every single failure.
5. Simulated disk full (ENOSPC) and I/O error (EIO) scenarios are handled gracefully.
6. Read-path failures terminate with controlled domain exceptions (ObjectError, RefError)
   without mutating repository state.
"""

import errno
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from pygit.core.commands.add import AddCommand
from pygit.core.commands.commit import CommitCommand, CommitOptions
from pygit.core.commands.init import InitCommand
from pygit.core.index import Index
from pygit.core.refs import RefError, get_head
from pygit.storage.lockfile import LockFile
from pygit.storage.objects import ObjectReadError, read_object, write_object
import argparse


class SyscallFaultInjector:
    """
    Context manager intercepting low-level OS syscalls on paths and file descriptors
    within a target repository directory.

    Supports:
    - Recording/Tracing mode: counts and logs all syscalls targeting the repository.
    - Systematic Injection mode: raises a specified OSError on the N-th tracked call.
    - Pattern-targeted mode: raises an error when a path matches a specific pattern.
    """

    def __init__(
        self,
        repo_dir: Path,
        fail_on_count: Optional[int] = None,
        fail_on_pattern: Optional[str] = None,
        error_to_raise: Optional[Exception] = None,
        track_reads: bool = False,
    ):
        self.repo_dir = str(Path(repo_dir).resolve())
        self.fail_on_count = fail_on_count
        self.fail_on_pattern = fail_on_pattern
        self.error_to_raise = error_to_raise or OSError(
            errno.EIO, f"Simulated I/O failure on call #{fail_on_count}"
        )
        self.track_reads = track_reads

        self.calls: List[Tuple[str, str, Any]] = []
        self.tracked_fds: Dict[int, str] = {}
        self.call_count = 0
        self.fault_injected = False

        # Store originals
        self._orig_open = os.open
        self._orig_close = os.close
        self._orig_write = os.write
        self._orig_read = os.read
        self._orig_fsync = os.fsync
        self._orig_replace = os.replace

    def _is_repo_path(self, path: Any) -> bool:
        try:
            resolved = str(Path(path).resolve())
            return resolved.startswith(self.repo_dir)
        except Exception:
            return False

    def _should_fail(self, op_name: str, path_or_info: str) -> bool:
        if self.fail_on_pattern and self.fail_on_pattern in path_or_info:
            return True
        if self.fail_on_count is not None and self.call_count == self.fail_on_count:
            return True
        return False

    def __enter__(self) -> "SyscallFaultInjector":
        injector = self

        def hooked_open(path, flags, *args, **kwargs):
            fd = injector._orig_open(path, flags, *args, **kwargs)
            if injector._is_repo_path(path):
                resolved = str(Path(path).resolve())
                injector.tracked_fds[fd] = resolved
            return fd

        def hooked_close(fd):
            injector.tracked_fds.pop(fd, None)
            return injector._orig_close(fd)

        def hooked_write(fd, data):
            if fd in injector.tracked_fds:
                path = injector.tracked_fds[fd]
                injector.call_count += 1
                injector.calls.append(("write", path, len(data)))
                if injector._should_fail("write", path):
                    injector.fault_injected = True
                    raise injector.error_to_raise
            return injector._orig_write(fd, data)

        def hooked_fsync(fd):
            if fd in injector.tracked_fds:
                path = injector.tracked_fds[fd]
                injector.call_count += 1
                injector.calls.append(("fsync", path, None))
                if injector._should_fail("fsync", path):
                    injector.fault_injected = True
                    raise injector.error_to_raise
            return injector._orig_fsync(fd)

        def hooked_replace(src, dst):
            src_str = str(src)
            dst_str = str(dst)
            if injector._is_repo_path(src) or injector._is_repo_path(dst):
                injector.call_count += 1
                injector.calls.append(("replace", f"{src_str} -> {dst_str}", None))
                if injector._should_fail("replace", f"{src_str} -> {dst_str}"):
                    injector.fault_injected = True
                    raise injector.error_to_raise
            return injector._orig_replace(src, dst)

        def hooked_read(fd, n):
            if injector.track_reads and fd in injector.tracked_fds:
                path = injector.tracked_fds[fd]
                injector.call_count += 1
                injector.calls.append(("read", path, n))
                if injector._should_fail("read", path):
                    injector.fault_injected = True
                    raise injector.error_to_raise
            return injector._orig_read(fd, n)

        os.open = hooked_open
        os.close = hooked_close
        os.write = hooked_write
        os.fsync = hooked_fsync
        os.replace = hooked_replace
        if self.track_reads:
            os.read = hooked_read

        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        os.open = self._orig_open
        os.close = self._orig_close
        os.write = self._orig_write
        os.read = self._orig_read
        os.fsync = self._orig_fsync
        os.replace = self._orig_replace


def assert_durable_replaces(calls: List[Tuple[str, str, Any]]) -> None:
    """
    DD Sections 4.1 and 4.2, read from a trace: every rename that publishes a file
    (object tmp -> object, X.lock -> X) is preceded by an fsync of that file after its
    last write, and immediately followed by an fsync of the target's directory, which
    makes the rename itself durable. Without them a power cut could leave the new name
    pointing at empty or missing data.
    """
    replaces = [i for i, (op, _, _) in enumerate(calls) if op == "replace"]
    assert replaces, "the traced command renamed nothing"
    for i in replaces:
        src, dst = (str(Path(p).resolve()) for p in calls[i][1].split(" -> "))
        on_src = [op for op, path, _ in calls[:i] if path == src]
        assert on_src and on_src[-1] == "fsync", f"{src} was not fsynced after its last write: {on_src}"
        after = calls[i + 1][:2] if i + 1 < len(calls) else None
        assert after == ("fsync", str(Path(dst).parent)), f"no directory fsync right after renaming to {dst}: {after}"


def run_git_fsck(repo_dir: Path) -> subprocess.CompletedProcess:
    """Run git --git-dir=.pygit fsck --strict to verify internal repository integrity."""
    return subprocess.run(
        ["git", f"--git-dir={repo_dir / '.pygit'}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )


# ---------------------------------------------------------------------------
# Test Scenarios
# ---------------------------------------------------------------------------

def test_systematic_commit_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 6.1: Count K I/O calls in a successful multi-file commit, then
    systematically inject an OSError at each call 1..K.
    
    Verifies that after every failure:
    1. Lock file is cleanly unlinked.
    2. HEAD is exactly the parent if the failure came before or at the rename of the
       branch's lock (the commit point), exactly the new commit after it.
    3. The index is byte for byte as before: commit never writes it.
    4. git fsck --strict returns 0.
    """
    # 1. Prepare base repository template with an initial commit and staged changes
    template_dir = tmp_path / "template"
    template_dir.mkdir()
    monkeypatch.chdir(template_dir)

    InitCommand.run(argparse.Namespace(directory="."))
    (template_dir / "file1.txt").write_text("initial file1\n")
    (template_dir / "nested").mkdir()
    (template_dir / "nested" / "inner.txt").write_text("initial inner\n")
    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Initial commit",
            author="Author <author@example.com>",
            date="1700000000 +0000",
        )
    )

    # Resolve parent commit sha
    _, parent_sha = get_head(template_dir)
    assert parent_sha is not None

    # Stage second commit changes: modify file1, modify inner, add new file2
    (template_dir / "file1.txt").write_text("modified file1\n")
    (template_dir / "nested" / "inner.txt").write_text("modified inner\n")
    (template_dir / "file2.txt").write_text("new file2\n")
    AddCommand.run(argparse.Namespace(paths=["."]))

    # 2. Trace phase: count total write/replace/fsync calls during the second commit
    trace_dir = tmp_path / "trace_run"
    shutil.copytree(template_dir, trace_dir)
    monkeypatch.chdir(trace_dir)

    with SyscallFaultInjector(trace_dir) as tracer:
        res = CommitCommand.run(
            CommitOptions(
                message="Second commit",
                author="Author <author@example.com>",
                date="1700000001 +0000",
            )
        )
        assert res == 0

    K = tracer.call_count
    assert_durable_replaces(tracer.calls)
    assert K > 0, "Tracer must record at least 1 I/O operation during commit"
    new_sha = get_head(trace_dir)[1]
    ref = str((trace_dir / ".pygit" / "refs" / "heads" / "main").resolve())
    commit_point = next(
        i for i, (op, path, _) in enumerate(tracer.calls, 1) if op == "replace" and path.endswith(f" -> {ref}")
    )
    index_before = (template_dir / ".pygit" / "index").read_bytes()

    # 3. Exhaustive Systematic Injection: iterate 1..K
    for fail_i in range(1, K + 1):
        test_run_dir = tmp_path / f"run_commit_fail_{fail_i}"
        shutil.copytree(template_dir, test_run_dir)
        monkeypatch.chdir(test_run_dir)

        injector = SyscallFaultInjector(test_run_dir, fail_on_count=fail_i)
        rc = None
        with injector:
            try:
                rc = CommitCommand.run(
                    CommitOptions(
                        message="Second commit",
                        author="Author <author@example.com>",
                        date="1700000001 +0000",
                    )
                )
            except OSError:
                pass

        assert injector.fault_injected, f"Fault injector was not triggered on call #{fail_i}"
        # An I/O failure must never be reported as success (rc is None if it raised)
        assert rc != 0, f"Failure #{fail_i} was reported as success"

        # Invariant 1: No leftover .lock files anywhere in .pygit
        locks = list((test_run_dir / ".pygit").glob("**/*.lock"))
        assert locks == [], f"Found orphaned lock files after failure #{fail_i}: {locks}"

        # Invariant 2: the index is untouched
        assert (test_run_dir / ".pygit" / "index").read_bytes() == index_before, f"index changed on failure #{fail_i}"

        # Invariant 3: HEAD moves exactly at the commit point
        expected = parent_sha if fail_i <= commit_point else new_sha
        assert get_head(test_run_dir) == ("main", expected), f"wrong HEAD after failure #{fail_i} of {K}"

        # Invariant 4: git fsck --strict returns 0
        fsck = run_git_fsck(test_run_dir)
        assert fsck.returncode == 0, (
            f"git fsck failed on fault #{fail_i}:\nSTDOUT: {fsck.stdout}\nSTDERR: {fsck.stderr}"
        )


def test_systematic_add_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 6.1: Count M I/O calls in 'pygit add' across multiple files and
    subdirectories, then systematically inject an OSError at each call 1..M.
    
    Verifies that after every failure:
    1. Lock file (index.lock) is cleanly unlinked.
    2. Any existing index remains valid.
    3. git fsck --strict returns 0.
    """
    # 1. Base repo
    base_dir = tmp_path / "add_template"
    base_dir.mkdir()
    monkeypatch.chdir(base_dir)

    InitCommand.run(argparse.Namespace(directory="."))
    (base_dir / "alpha.txt").write_text("content alpha\n")
    (base_dir / "subdir").mkdir()
    (base_dir / "subdir" / "beta.txt").write_text("content beta\n")

    # 2. Trace add
    trace_dir = tmp_path / "trace_add"
    shutil.copytree(base_dir, trace_dir)
    monkeypatch.chdir(trace_dir)

    with SyscallFaultInjector(trace_dir) as tracer:
        res = AddCommand.run(argparse.Namespace(paths=["."]))
        assert res == 0

    M = tracer.call_count
    assert_durable_replaces(tracer.calls)
    assert M > 0, "Tracer must record at least 1 I/O operation during add"

    # 3. Exhaustive loop 1..M
    for fail_i in range(1, M + 1):
        run_dir = tmp_path / f"run_add_fail_{fail_i}"
        shutil.copytree(base_dir, run_dir)
        monkeypatch.chdir(run_dir)

        injector = SyscallFaultInjector(run_dir, fail_on_count=fail_i)
        rc = None
        with injector:
            try:
                rc = AddCommand.run(argparse.Namespace(paths=["."]))
            except OSError:
                pass

        assert injector.fault_injected, f"Fault injector was not triggered on call #{fail_i}"
        # An I/O failure must never be reported as success (rc is None if it raised)
        assert rc != 0, f"Failure #{fail_i} was reported as success"

        # Invariant 1: No index.lock left behind
        assert not (run_dir / ".pygit" / "index.lock").exists()

        # Invariant 2: If index exists, it must be parseable
        if (run_dir / ".pygit" / "index").exists():
            index = Index.read_from(run_dir)
            assert isinstance(index, Index)

        # Invariant 3: git fsck --strict is clean
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, (
            f"git fsck failed on add fault #{fail_i}:\nSTDOUT: {fsck.stdout}\nSTDERR: {fsck.stderr}"
        )


def test_disk_full_enospc_during_lockfile(tmp_path: Path):
    """
    Verify that an out-of-disk-space error (ENOSPC) during lockfile write or fsync
    cleanly rolls back without leaving stale lockfiles or corrupting target.
    """
    target = tmp_path / "state_file"
    target.write_text("original valid state\n")

    lock = LockFile(target)
    with pytest.raises(OSError) as exc_info:
        with lock:
            lock.write(b"new state data")
            # Simulate disk full during fsync
            raise OSError(errno.ENOSPC, "No space left on device")

    assert exc_info.value.errno == errno.ENOSPC
    assert not lock.lock_path.exists(), "Lockfile was not unlinked on ENOSPC"
    assert target.read_text() == "original valid state\n", "Target file was modified on failure"


def test_disk_full_enospc_during_write_object(tmp_path: Path):
    """
    Verify that an out-of-disk-space error (ENOSPC) during write_object cleans up
    the temporary file and leaves no corrupt half-written object.
    """
    repo = tmp_path / "repo"
    InitCommand.run(argparse.Namespace(directory=str(repo)))

    with SyscallFaultInjector(
        repo,
        fail_on_pattern="tmp_obj_",
        error_to_raise=OSError(errno.ENOSPC, "No space left on device"),
    ):
        with pytest.raises(OSError) as exc_info:
            write_object(repo, "blob", b"heavy payload that fills disk")

    assert exc_info.value.errno == errno.ENOSPC

    # Verify no tmp_obj files remain
    tmp_objs = list((repo / ".pygit" / "objects").glob("**/tmp_obj_*"))
    assert tmp_objs == [], f"Temporary files were not unlinked on ENOSPC: {tmp_objs}"

    # Verify git fsck returns 0
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0


def test_atomic_replace_failure_rolls_back_lock(tmp_path: Path):
    """
    Verify that if os.replace fails (e.g. permission error or filesystem failure),
    LockFile.__exit__ cleans up the lock file and leaves target untouched.
    """
    target = tmp_path / "ref_file"
    target.write_text("old_sha_1234567890\n")

    with SyscallFaultInjector(
        tmp_path,
        fail_on_pattern="ref_file",
        error_to_raise=OSError(errno.EIO, "Filesystem pointer swap failed"),
    ):
        lock = LockFile(target)
        with pytest.raises(OSError) as exc_info:
            with lock:
                lock.write(b"new_sha_0987654321\n")
                lock.commit()

    assert str(exc_info.value) == "[Errno 5] Filesystem pointer swap failed"  # the injected error, not another

    assert not lock.lock_path.exists(), "Lockfile remained after replace failure"
    assert target.read_text() == "old_sha_1234567890\n"


def test_read_fault_injection_object(tmp_path: Path):
    """
    DD Section 6.1: Inject OSError on os.read when reading an object.
    Verify operation terminates with a controlled domain exception without state mutation.
    """
    repo = tmp_path / "repo"
    InitCommand.run(argparse.Namespace(directory=str(repo)))
    sha = write_object(repo, "blob", b"confidential content\n")

    with SyscallFaultInjector(
        repo,
        fail_on_pattern=sha[2:],
        error_to_raise=OSError(errno.EIO, "Simulated bad disk sector read"),
        track_reads=True,
    ):
        # An I/O error is not corruption: the object itself may be fine.
        with pytest.raises(ObjectReadError, match=f"^Cannot read object {sha}: "):
            read_object(repo, sha)

    # State of repo remains fully intact
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0


def test_read_fault_injection_ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    DD Section 6.1: Inject OSError when reading a reference.
    Verify controlled RefError is raised and repository is unmodified.
    """
    repo = tmp_path / "repo"
    InitCommand.run(argparse.Namespace(directory=str(repo)))
    (repo / "file.txt").write_text("hello\n")
    monkeypatch.chdir(repo)

    AddCommand.run(argparse.Namespace(paths=["."]))
    CommitCommand.run(
        CommitOptions(
            message="Commit",
            author="User <user@example.com>",
            date="1700000000 +0000",
        )
    )

    with SyscallFaultInjector(
        repo,
        fail_on_pattern="refs/heads/main",
        error_to_raise=OSError(errno.EIO, "Read error on ref file"),
        track_reads=True,
    ):
        with pytest.raises(RefError) as exc_info:
            get_head(repo)

    assert str(exc_info.value) == f"cannot read {repo / '.pygit' / 'refs' / 'heads' / 'main'}: [Errno 5] Read error on ref file"

    # Ensure git fsck is clean
    fsck = run_git_fsck(repo)
    assert fsck.returncode == 0


def test_systematic_checkout_fault_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout_template, git_listing
):
    """
    DD Sections 4.4 (row 4) and 6.1: fail each of the K I/O calls of a checkout in turn.
    After every failure: checkout reports it; no lock is left; HEAD is the old or the new
    branch; the index parses; HEAD never sits on the new branch while MERGE_HEAD still
    exists (the next commit would become a merge commit); fsck passes; and the documented recovery,
    `checkout --force <branch>`, leaves exactly feat's tree in the index and worktree.
    """
    from pygit.cli import main

    template = tmp_path / "template"
    template.mkdir()
    monkeypatch.chdir(template)
    checkout_template(template)

    trace_dir = tmp_path / "trace"
    shutil.copytree(template, trace_dir, symlinks=True)
    monkeypatch.chdir(trace_dir)
    with SyscallFaultInjector(trace_dir, track_reads=True) as tracer:
        assert main(["checkout", "feat"]) == 0
    K = tracer.call_count
    assert_durable_replaces(tracer.calls)
    # Every file checkout writes must be an injection point (worktree files go through
    # storage.fs, so os.write sees them). Not visible to the injector: os.symlink and
    # unlink/rmdir (the 'link' retarget, removing gone.txt, clearing MERGE_HEAD); the
    # MERGE_HEAD/HEAD window is covered by a crash test in test_crash_resistance.py.
    root = str(trace_dir.resolve())
    written = {path[len(root) + 1:] for op, path, _ in tracer.calls if op == "write"}
    assert written == {
        "a.txt", "d/x", "new/deep/n.txt", "run.sh", ".pygit/index.lock", ".pygit/HEAD.lock",
    }
    feat_tree = git_listing.tree(trace_dir, "feat")

    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_checkout_fail_{fail_i}"
        shutil.copytree(template, run_dir, symlinks=True)
        monkeypatch.chdir(run_dir)

        with SyscallFaultInjector(run_dir, fail_on_count=fail_i, track_reads=True) as injector:
            rc = main(["checkout", "feat"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        assert injector.fault_injected, where
        assert rc != 0, f"{where}: an I/O failure was reported as success"
        assert list((run_dir / ".pygit").glob("**/*.lock")) == [], where
        branch, _ = get_head(run_dir)
        assert branch in ("main", "feat"), where
        Index.read_from(run_dir)  # must parse
        if branch == "feat":
            assert not (run_dir / ".pygit" / "MERGE_HEAD").exists(), f"{where}: MERGE_HEAD survived on the new branch"
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}: {fsck.stderr}"

        # Recovery documented in DD 4.4: checkout --force <branch>
        assert main(["checkout", "--force", "feat"]) == 0, where
        assert get_head(run_dir)[0] == "feat", where
        assert git_listing.staged(run_dir) == feat_tree, where
        assert git_listing.status(run_dir) == "", where


def test_systematic_merge_fault_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing
):
    """
    DD Sections 4.4 and 6.1: fail each of the K I/O calls of a clean 3-way merge in turn.
    After every failure: merge reports it; no lock is left; fsck passes; and the
    repository is in one of the states DD 4.4 describes, whose documented recovery then
    leaves HEAD's tree in the index and a clean worktree:
      before    - failed before MERGE_HEAD was written: nothing changed
      worktree  - MERGE_HEAD written, the index still HEAD's: `checkout --force`; a file
                  the merge was adding may be left behind as untracked (checkout --force
                  never deletes untracked files, in git either)
      merged    - the index holds the merge result, HEAD not moved: `merge --abort`
      committed - HEAD is the merge commit, MERGE_HEAD not yet removed: `merge --abort`
    Every one of the four states must occur, so no window goes untested.
    """
    from pygit.cli import main

    template = tmp_path / "template"
    template.mkdir()
    monkeypatch.chdir(template)
    merge_template(template)
    main_sha = get_head(template)[1]
    feat_sha = (template / ".pygit" / "refs" / "heads" / "feat").read_text().strip()
    main_tree = git_listing.tree(template, "main")
    added_by_feat = {line.split("\t")[1] for line in git_listing.tree(template, "feat")} - {
        line.split("\t")[1] for line in main_tree
    }

    trace_dir = tmp_path / "trace"
    shutil.copytree(template, trace_dir, symlinks=True)
    monkeypatch.chdir(trace_dir)
    with SyscallFaultInjector(trace_dir, track_reads=True) as tracer:
        assert main(["merge", "feat"]) == 0
    K = tracer.call_count
    assert_durable_replaces(tracer.calls)
    root = str(trace_dir.resolve())
    written = {path[len(root) + 1:] for op, path, _ in tracer.calls if op == "write"}
    assert {"b.txt", "n.txt"} <= written  # worktree writes are injection points too

    seen = set()
    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_merge_fail_{fail_i}"
        shutil.copytree(template, run_dir, symlinks=True)
        monkeypatch.chdir(run_dir)

        with SyscallFaultInjector(run_dir, fail_on_count=fail_i, track_reads=True) as injector:
            rc = main(["merge", "feat"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        assert injector.fault_injected, where
        assert rc != 0, f"{where}: an I/O failure was reported as success"
        assert list((run_dir / ".pygit").glob("**/*.lock")) == [], where
        assert list((run_dir / ".pygit").glob("tmp_*")) == [], where  # atomic_write cleans up
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}: {fsck.stderr}"

        head_sha = get_head(run_dir)[1]
        merging = (run_dir / ".pygit" / "MERGE_HEAD").exists()
        if not merging:
            seen.add("before")
            assert head_sha == main_sha, where
            assert git_listing.staged(run_dir) == main_tree, where
            assert git_listing.status(run_dir) == "", where
            continue
        assert (run_dir / ".pygit" / "MERGE_HEAD").read_text() == f"{feat_sha}\n", where
        if head_sha != main_sha:
            state = "committed"
            parents = subprocess.run(
                ["git", f"--git-dir={run_dir / '.pygit'}", "rev-parse", "HEAD^@"],
                capture_output=True, text=True, check=True,
            ).stdout.split()
            assert parents == [main_sha, feat_sha], where
            assert main(["merge", "--abort"]) == 0, where
        elif git_listing.staged(run_dir) == main_tree:
            state = "worktree"
            assert main(["checkout", "--force", "main"]) == 0, where
        else:
            state = "merged"
            assert main(["merge", "--abort"]) == 0, where
        seen.add(state)

        assert get_head(run_dir)[1] == head_sha, f"{where} ({state}): recovery moved HEAD"
        assert git_listing.staged(run_dir) == git_listing.tree(run_dir, "HEAD"), f"{where} ({state})"
        leftovers = {f"?? {p}" for p in added_by_feat} if state == "worktree" else set()
        assert set(git_listing.status(run_dir).splitlines()) <= leftovers, f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_HEAD").exists(), f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_MSG").exists(), f"{where} ({state})"

    assert seen == {"before", "worktree", "merged", "committed"}, seen


def test_systematic_merge_abort_fault_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing
):
    """
    DD Section 4.4: fail each of the K I/O calls of `merge --abort` in turn. The merge
    conflicts on b.txt and adds n.txt. After every failure: the abort reports it, no
    lock is left, fsck passes, and the documented recovery ends in HEAD's tree with a
    clean worktree and no merge state. The abort writes the index first and removes the
    merge state last (git's order), so every failure leaves MERGE_HEAD, and the
    recovery is always the same: `merge --abort` again. A file the merge added that the
    failed abort already removed does not block it.
    """
    from pygit.cli import main

    template = tmp_path / "template"
    template.mkdir()
    monkeypatch.chdir(template)
    merge_template(template)
    (template / "b.txt").write_text("b3\n")  # main changes b.txt too: a conflict
    assert main(["add", "b.txt"]) == 0
    assert main(["commit", "-m", "main2", "--author", "A <a@example.com>", "--date", "1700000300 +0000"]) == 0
    assert main(["merge", "feat"]) == 1
    head_sha = get_head(template)[1]
    head_tree = git_listing.tree(template, "HEAD")

    trace_dir = tmp_path / "trace"
    shutil.copytree(template, trace_dir, symlinks=True)
    monkeypatch.chdir(trace_dir)
    with SyscallFaultInjector(trace_dir, track_reads=True) as tracer:
        assert main(["merge", "--abort"]) == 0
    K = tracer.call_count

    seen = set()
    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_abort_fail_{fail_i}"
        shutil.copytree(template, run_dir, symlinks=True)
        monkeypatch.chdir(run_dir)

        with SyscallFaultInjector(run_dir, fail_on_count=fail_i, track_reads=True) as injector:
            rc = main(["merge", "--abort"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        assert injector.fault_injected, where
        assert rc != 0, f"{where}: an I/O failure was reported as success"
        assert list((run_dir / ".pygit").glob("**/*.lock")) == [], where
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}: {fsck.stderr}"

        assert (run_dir / ".pygit" / "MERGE_HEAD").exists(), where
        state = "merging_after_removal" if not (run_dir / "n.txt").exists() else "merging"
        assert main(["merge", "--abort"]) == 0, where
        seen.add(state)

        assert get_head(run_dir) == ("main", head_sha), f"{where} ({state})"
        assert git_listing.staged(run_dir) == head_tree, f"{where} ({state})"
        assert git_listing.status(run_dir) == "", f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_HEAD").exists(), f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_MSG").exists(), f"{where} ({state})"

    # merging_after_removal is Bug 33 through a crash: the abort removed n.txt, then failed
    assert seen == {"merging", "merging_after_removal"}, seen


BRANCH_CHANGES = [
    pytest.param(["branch", "new"], "new", None, "c2", id="create"),
    pytest.param(["branch", "-f", "side", "main"], "side", "c1", "c2", id="force_move"),
    pytest.param(["branch", "-d", "merged"], "merged", "c1", None, id="delete"),
]


@pytest.mark.parametrize(("args", "ref", "old", "new"), BRANCH_CHANGES)
def test_systematic_branch_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args, ref, old, new):
    """
    DD Section 6.1 for branch: trace every I/O call of creating, moving (-f) and
    deleting a branch, then fail each in turn. After every failure the command reports
    it (exit 128, nothing swallowed), the branch holds its old or its new value and
    nothing else (the ref is written through its lock: all or nothing), no lock file
    is left (HEAD.lock, the ref's lock), HEAD is untouched, and git fsck --strict passes.
    The deletion itself (an unlink) is not a failure point of this injector.
    """
    from pygit.cli import main
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.chdir(base)
    author = ["--author", "A <a@example.com>"]
    assert main(["init"]) == 0
    (base / "f.txt").write_text("1\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "c1", *author, "--date", "1700000000 +0000"]) == 0
    shas = {"c1": get_head(base)[1], None: None}
    assert main(["branch", "merged"]) == 0 and main(["branch", "side"]) == 0
    (base / "f.txt").write_text("2\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "c2", *author, "--date", "1700000100 +0000"]) == 0
    shas["c2"] = get_head(base)[1]
    head_before = (base / ".pygit" / "HEAD").read_bytes()
    ref_path = Path(".pygit") / "refs" / "heads" / ref

    def value(repo: Path) -> Optional[str]:
        return (repo / ref_path).read_text().strip() if (repo / ref_path).exists() else None

    trace_dir = tmp_path / "trace"
    shutil.copytree(base, trace_dir)
    monkeypatch.chdir(trace_dir)
    with SyscallFaultInjector(trace_dir) as tracer:
        assert main(args) == 0
    assert value(trace_dir) == shas[new]
    points = tracer.call_count
    assert points > 0

    for fail_i in range(1, points + 1):
        run_dir = tmp_path / f"fail_{fail_i}"
        shutil.copytree(base, run_dir)
        monkeypatch.chdir(run_dir)
        injector = SyscallFaultInjector(run_dir, fail_on_count=fail_i)
        with injector:
            code = main(args)

        assert injector.fault_injected, f"call #{fail_i} was never made"
        assert code == 128, f"failure at call #{fail_i} ({injector.calls[-1][:2]}) was not reported"
        assert value(run_dir) in (shas[old], shas[new]), f"call #{fail_i}"
        assert sorted(str(p.relative_to(run_dir)) for p in (run_dir / ".pygit").rglob("*.lock")) == []
        assert (run_dir / ".pygit" / "HEAD").read_bytes() == head_before
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"git fsck after failure #{fail_i}:\n{fsck.stdout}{fsck.stderr}"
