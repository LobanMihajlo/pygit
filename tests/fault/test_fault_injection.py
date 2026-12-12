"""
Systematic fault injection (DD Section 6.1): every call of a command that changes the
repository is traced, then failed, cut short or turned into the death of the process,
one at a time.

The injector replaces the calls on file descriptors (open, write, read, fsync, close)
and os.replace, and sees every other change (remove, rename, mkdir, rmdir, symlink,
link, utime, chmod) through an audit hook. Each traced run checks that the injector saw
every file the command changed, so no change escapes the loops. After a failure:
1. it is reported: a non-zero exit, or, when only a removal after the complete change
   failed, a warning naming the file that stayed (assert_reported);
2. no lock file is left but a warned one;
3. state files hold their old or their new content, never a part;
4. 'git --git-dir=.pygit fsck --strict' passes;
5. the documented recovery ends exactly where the command ends without a fault.
"""

import errno
import os
import shutil
import subprocess
import sys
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
from helpers import head_commit


# The calls that change the file system without a file descriptor, by the name of their
# audit event (PEP 578): os.unlink and Path.unlink raise "os.remove", Path.rename
# "os.rename", and so on. The injector replaces the fd calls (open, write, read, fsync,
# close) and os.replace itself, since those raise no audit event or, for os.replace,
# the event of a rename; the audit hook sees the rest, pathlib's calls included.
# shutil.rmtree is left out: it removes through os.remove and os.rmdir, seen one by one.
_AUDITED = {"os.remove": "remove", "os.rmdir": "rmdir", "os.mkdir": "mkdir", "os.rename": "rename",
            "os.symlink": "symlink", "os.link": "link", "os.utime": "utime", "os.chmod": "chmod"}
_active_injector: Optional["SyscallFaultInjector"] = None


def _audit_hook(event: str, args: tuple) -> None:
    """Installed once (an audit hook cannot be removed); acts only inside an injector."""
    if _active_injector is not None and event in _AUDITED:
        _active_injector._audited(_AUDITED[event], args)


sys.addaudithook(_audit_hook)


class SyscallFaultInjector:
    """
    Context manager intercepting the OS calls that touch a repository directory: every
    call that changes it (write, fsync, replace, and through the audit hook remove,
    rename, mkdir, rmdir, symlink, link, utime, chmod) is counted, and reads too with
    track_reads.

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
        crash_on_count: Optional[int] = None,
        short_write_on_count: Optional[int] = None,
    ):
        self.repo_dir = str(Path(repo_dir).resolve())
        self.fail_on_count = fail_on_count
        self.fail_on_pattern = fail_on_pattern
        self.error_to_raise = error_to_raise or OSError(
            errno.EIO, f"Simulated I/O failure on call #{fail_on_count}"
        )
        self.track_reads = track_reads
        # crash_on_count: the process dies (os._exit(137), no cleanup runs) just before
        # that call; one past the last call is a death just after the command's last change.
        self.crash_on_count = crash_on_count
        # short_write_on_count: that call, a write, writes half its bytes (at least one)
        # and returns the count, as a write to a full pipe or disk may; nothing fails.
        self.short_write_on_count = short_write_on_count
        self.failed_call: Optional[Tuple[str, str, Any]] = None

        self.calls: List[Tuple[str, str, Any]] = []
        self.tracked_fds: Dict[int, str] = {}
        self.call_count = 0
        self.fault_injected = False
        self._in_replace = False  # os.replace raises an "os.rename" event: not a second call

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

    def _audited(self, op: str, args: tuple) -> None:
        """A call seen by the audit hook: counted, and failed, like the replaced ones."""
        if self._in_replace:
            return
        paths = [os.fsdecode(a) for a in args[:2] if isinstance(a, (str, bytes, os.PathLike))]
        if op != "rename":
            paths = paths[:1]
        if op in ("symlink", "link"):
            paths = [os.fsdecode(args[1])]  # the new name is what changes
        # not resolve(): a symlink is the thing removed, not its target
        paths = [os.path.abspath(p) for p in paths]
        if not any(p == self.repo_dir or p.startswith(self.repo_dir + os.sep) for p in paths):
            return
        # A call that cannot change anything is no failure point: Path.mkdir(exist_ok=True)
        # of an existing directory, or removing (renaming, touching) a missing file.
        if os.path.lexists(paths[0]) == (op in ("mkdir", "symlink", "link")):
            return
        info = " -> ".join(paths)
        self._count(op, info, None)

    def _count(self, op: str, info: str, detail: Any) -> None:
        """One counted call: recorded, then crashed or failed if it is the chosen one."""
        self.call_count += 1
        self.calls.append((op, info, detail))
        if self.crash_on_count == self.call_count:
            os._exit(137)
        if self._should_fail(op, info):
            self.fault_injected = True
            self.failed_call = (op, info, detail)
            raise self.error_to_raise

    def _should_fail(self, op_name: str, path_or_info: str) -> bool:
        # One fault per run: the first call on a matching path fails, and the cleanup
        # that follows it (removing a temporary or lock file) runs, as on a full disk.
        if self.fail_on_pattern and self.fail_on_pattern in path_or_info and not self.fault_injected:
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
                injector._count("write", injector.tracked_fds[fd], len(data))
                if injector.short_write_on_count == injector.call_count and len(data) > 1:
                    injector.fault_injected = True
                    return injector._orig_write(fd, bytes(data[:len(data) // 2]))
            return injector._orig_write(fd, data)

        def hooked_fsync(fd):
            if fd in injector.tracked_fds:
                injector._count("fsync", injector.tracked_fds[fd], None)
            return injector._orig_fsync(fd)

        def hooked_replace(src, dst):
            src_str = str(src)
            dst_str = str(dst)
            if injector._is_repo_path(src) or injector._is_repo_path(dst):
                injector._count("replace", f"{src_str} -> {dst_str}", None)
            injector._in_replace = True
            try:
                return injector._orig_replace(src, dst)
            finally:
                injector._in_replace = False

        def hooked_read(fd, n):
            if injector.track_reads and fd in injector.tracked_fds:
                injector._count("read", injector.tracked_fds[fd], n)
            return injector._orig_read(fd, n)

        os.open = hooked_open
        os.close = hooked_close
        os.write = hooked_write
        os.fsync = hooked_fsync
        os.replace = hooked_replace
        if self.track_reads:
            os.read = hooked_read

        global _active_injector
        _active_injector = self
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        global _active_injector
        _active_injector = None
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


def assert_reported(code: Optional[int], err: str, injector: SyscallFaultInjector, where: str) -> Optional[str]:
    """
    No failure is silent. Either the command failed (a non-zero exit, or an OSError
    raised to the caller: code None), or its change was complete and only a removal
    after it failed: then stderr has a warning naming the file that stayed, next to
    the command's usual output, and no error. Returns that file, or None.
    """
    assert injector.fault_injected, f"{where}: the chosen call was never made"
    if code != 0:
        return None
    op, path, _ = injector.failed_call
    assert op == "remove", f"{where}: a failed {op} was reported as success"
    warning = f"warning: unable to remove '{path}': {injector.error_to_raise.strerror}"
    lines = err.splitlines()
    assert warning in lines, f"{where}: {err!r}"
    assert not [line for line in lines if line.startswith(("fatal:", "error:"))], f"{where}: {err!r}"
    return path


def leftover_locks(repo: Path) -> List[str]:
    return sorted(str(p.resolve()) for p in (repo / ".pygit").rglob("*.lock"))


def snapshot(root: Path) -> Dict[str, Tuple]:
    """Every path below root: a directory, a symlink and its target, or a file's bytes,
    mode and modification time (a utime changes only the time)."""
    found: Dict[str, Tuple] = {}
    for path in [root, *root.rglob("*")]:
        st = path.lstat()
        if path.is_symlink():
            found[str(path)] = ("link", os.readlink(path))
        elif path.is_dir():
            found[str(path)] = ("dir",)
        else:
            found[str(path)] = ("file", path.read_bytes(), st.st_mode, st.st_mtime_ns)
    return found


def assert_every_change_was_seen(before: Dict[str, Tuple], after: Dict[str, Tuple],
                                 calls: List[Tuple[str, str, Any]]) -> None:
    """
    What the command changed against what the injector saw: every path that appeared,
    disappeared or changed is the path of a counted call. A change made through a call
    the injector does not count would be a change it can never fail.
    """
    seen = {os.path.abspath(p) for _, info, _ in calls for p in info.split(" -> ")}
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    unseen = sorted(os.path.abspath(p) for p in changed if os.path.abspath(p) not in seen)
    assert unseen == [], f"changed through calls the injector does not count: {unseen}"


def traced(repo: Path, run, track_reads: bool = False) -> SyscallFaultInjector:
    """Run a command once without a fault, recording its calls, and check that the
    injector saw every change it made."""
    before = snapshot(repo)
    with SyscallFaultInjector(repo, track_reads=track_reads) as tracer:
        run()
    assert_every_change_was_seen(before, snapshot(repo), tracer.calls)
    return tracer


# ---------------------------------------------------------------------------
# Test Scenarios
# ---------------------------------------------------------------------------

COMMIT = ["commit", "-m", "Second commit", "--author", "Author <author@example.com>", "--date", "1700000001 +0000"]


def _commit_template(template_dir: Path) -> str:
    """A repository with one commit and a second one staged (two changed files, one
    new file in a subdirectory). Returns the first commit."""
    from pygit.cli import main
    assert main(["init"]) == 0
    (template_dir / "file1.txt").write_text("initial file1\n")
    (template_dir / "nested").mkdir()
    (template_dir / "nested" / "inner.txt").write_text("initial inner\n")
    assert main(["add", "."]) == 0
    assert main(["commit", "-m", "Initial commit", "--author", "Author <author@example.com>",
                 "--date", "1700000000 +0000"]) == 0
    (template_dir / "file1.txt").write_text("modified file1\n")
    (template_dir / "nested" / "inner.txt").write_text("modified inner\n")
    (template_dir / "file2.txt").write_text("new file2\n")
    assert main(["add", "."]) == 0
    return head_commit(template_dir)


def test_systematic_commit_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """
    DD Section 6.1: trace every call of a commit that changes the repository, then fail
    each in turn. After every failure:
    1. it is reported (assert_reported): a non-zero exit, or, when only the removal of
       a lock after the commit failed, exit 0 and a warning naming that lock;
    2. no lock file is left, but the one a warning names;
    3. the index is byte for byte as before: commit never writes it;
    4. HEAD is exactly the parent up to the rename of the branch's lock (the commit
       point), exactly the new commit after it;
    5. git fsck --strict passes;
    6. recovery: with the warned lock deleted, as its message says, running the commit
       again (if HEAD did not move) makes exactly the commit of the run without faults.
    """
    from pygit.cli import main
    template_dir = tmp_path / "template"
    template_dir.mkdir()
    monkeypatch.chdir(template_dir)
    parent_sha = _commit_template(template_dir)

    trace_dir = tmp_path / "trace_run"
    shutil.copytree(template_dir, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(COMMIT))
    K = tracer.call_count
    assert_durable_replaces(tracer.calls)
    new_sha = head_commit(trace_dir)
    assert new_sha != parent_sha
    ref = str((trace_dir / ".pygit" / "refs" / "heads" / "main").resolve())
    commit_point = next(
        i for i, (op, path, _) in enumerate(tracer.calls, 1) if op == "replace" and path.endswith(f" -> {ref}")
    )
    index_before = (template_dir / ".pygit" / "index").read_bytes()
    capsys.readouterr()

    outcomes = set()
    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_commit_fail_{fail_i}"
        shutil.copytree(template_dir, run_dir)
        monkeypatch.chdir(run_dir)
        with SyscallFaultInjector(run_dir, fail_on_count=fail_i) as injector:
            code = main(COMMIT)
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        warned = assert_reported(code, capsys.readouterr().err, injector, where)
        outcomes.add("warned" if warned else "failed")
        assert leftover_locks(run_dir) == ([warned] if warned else []), where
        assert (run_dir / ".pygit" / "index").read_bytes() == index_before, where
        expected = parent_sha if fail_i <= commit_point else new_sha
        assert get_head(run_dir) == ("main", expected), where
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}:\nSTDOUT: {fsck.stdout}\nSTDERR: {fsck.stderr}"

        if warned:
            os.unlink(warned)
        if expected == parent_sha:
            assert main(COMMIT) == 0, where
        assert get_head(run_dir) == ("main", new_sha), where
        capsys.readouterr()

    # the last call releases HEAD.lock, which the commit read but did not write
    assert outcomes == {"failed", "warned"}, outcomes


def _add_template(base_dir: Path) -> None:
    """A new repository with two files to add, one in a subdirectory."""
    from pygit.cli import main
    assert main(["init"]) == 0
    (base_dir / "alpha.txt").write_text("content alpha\n")
    (base_dir / "subdir").mkdir()
    (base_dir / "subdir" / "beta.txt").write_text("content beta\n")


def test_systematic_add_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, git_listing):
    """
    DD Section 6.1: trace every call of `add .` (two files, one in a new subdirectory)
    that changes the repository, then fail each in turn. After every failure it is
    reported (assert_reported), no lock is left but a warned one, any index parses,
    git fsck --strict passes, and running `add .` again stages exactly what the run
    without faults staged.
    """
    from pygit.cli import main
    base_dir = tmp_path / "add_template"
    base_dir.mkdir()
    monkeypatch.chdir(base_dir)
    _add_template(base_dir)

    trace_dir = tmp_path / "trace_add"
    shutil.copytree(base_dir, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(["add", "."]))
    M = tracer.call_count
    assert_durable_replaces(tracer.calls)
    staged = git_listing.staged(trace_dir)
    capsys.readouterr()

    for fail_i in range(1, M + 1):
        run_dir = tmp_path / f"run_add_fail_{fail_i}"
        shutil.copytree(base_dir, run_dir)
        monkeypatch.chdir(run_dir)
        with SyscallFaultInjector(run_dir, fail_on_count=fail_i) as injector:
            code = main(["add", "."])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        warned = assert_reported(code, capsys.readouterr().err, injector, where)
        assert leftover_locks(run_dir) == ([warned] if warned else []), where
        if (run_dir / ".pygit" / "index").exists():
            Index.read_from(run_dir)  # must parse
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}:\nSTDOUT: {fsck.stdout}\nSTDERR: {fsck.stderr}"

        if warned:
            os.unlink(warned)
        assert main(["add", "."]) == 0, where
        assert git_listing.staged(run_dir) == staged, where
        capsys.readouterr()


def test_disk_full_during_a_commit_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """
    The disk fills up (ENOSPC) at the first write of the branch's lock file, the
    commit's last step: the commit is refused with the system's message, its lock is
    gone, and HEAD and the index are as before; the objects it already wrote are
    unreachable garbage, which fsck accepts.
    """
    from pygit.cli import main
    monkeypatch.chdir(tmp_path)
    parent = _commit_template(tmp_path)
    index_before = (tmp_path / ".pygit" / "index").read_bytes()
    capsys.readouterr()

    with SyscallFaultInjector(tmp_path, fail_on_pattern="refs/heads/main.lock",
                              error_to_raise=OSError(errno.ENOSPC, "No space left on device")) as injector:
        assert main(COMMIT) == 128

    assert injector.failed_call[0] == "write"
    assert capsys.readouterr().err == "fatal: [Errno 28] No space left on device\n"
    assert leftover_locks(tmp_path) == []
    assert get_head(tmp_path) == ("main", parent)
    assert (tmp_path / ".pygit" / "index").read_bytes() == index_before
    assert run_git_fsck(tmp_path).returncode == 0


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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkout_template, git_listing, capsys
):
    """
    DD Sections 4.4 (row 4) and 6.1: fail each of the K I/O calls of a checkout in turn.
    After every failure: it is reported (assert_reported); no lock is left but a warned
    one; HEAD is the old or the new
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
    tracer = traced(trace_dir, lambda: main(["checkout", "feat"]), track_reads=True)
    K = tracer.call_count
    assert_durable_replaces(tracer.calls)
    # Every file checkout writes is an injection point (worktree files go through
    # storage.fs, so os.write sees them), and so is every removal, symlink and directory
    # (the 'link' retarget, removing gone.txt, d becoming d/x, clearing MERGE_HEAD).
    root = str(trace_dir.resolve())
    written = {path[len(root) + 1:] for op, path, _ in tracer.calls if op == "write"}
    assert written == {
        "a.txt", "d/x", "new/deep/n.txt", "run.sh", ".pygit/index.lock", ".pygit/HEAD.lock",
    }
    changed_otherwise = {(op, path[len(root) + 1:]) for op, path, _ in tracer.calls if op not in ("write", "fsync", "read", "replace")}
    assert {("remove", "gone.txt"), ("remove", "link"), ("symlink", "link"), ("remove", "d"), ("mkdir", "d"),
            ("remove", ".pygit/MERGE_HEAD"), ("remove", ".pygit/MERGE_MSG")} <= changed_otherwise, changed_otherwise
    feat_tree = git_listing.tree(trace_dir, "feat")
    capsys.readouterr()

    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_checkout_fail_{fail_i}"
        shutil.copytree(template, run_dir, symlinks=True)
        monkeypatch.chdir(run_dir)

        with SyscallFaultInjector(run_dir, fail_on_count=fail_i, track_reads=True) as injector:
            rc = main(["checkout", "feat"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        warned = assert_reported(rc, capsys.readouterr().err, injector, where)
        assert leftover_locks(run_dir) == ([warned] if warned and warned.endswith(".lock") else []), where
        if warned and warned.endswith(".lock"):
            os.unlink(warned)
        branch = get_head(run_dir).branch
        assert branch in ("main", "feat"), where
        Index.read_from(run_dir)  # must parse
        if branch == "feat":
            assert not (run_dir / ".pygit" / "MERGE_HEAD").exists(), f"{where}: MERGE_HEAD survived on the new branch"
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}: {fsck.stderr}"

        # Recovery documented in DD 4.4: checkout --force <branch>
        assert main(["checkout", "--force", "feat"]) == 0, where
        assert get_head(run_dir).branch == "feat", where
        assert git_listing.staged(run_dir) == feat_tree, where
        assert git_listing.status(run_dir) == "", where
        capsys.readouterr()


def test_systematic_merge_fault_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing, capsys
):
    """
    DD Sections 4.4 and 6.1: fail each of the K I/O calls of a clean 3-way merge in turn.
    After every failure: it is reported (assert_reported); no lock is left but a warned
    one; fsck passes; and the repository is in one of the states DD 4.4 describes, whose
    documented recovery then leaves HEAD's tree in the index and a clean worktree:
      before    - failed before MERGE_HEAD was written: nothing changed
      worktree  - MERGE_HEAD written, the index still HEAD's: `checkout --force`; a file
                  the merge was adding may be left behind as untracked (checkout --force
                  never deletes untracked files, in git either)
      merged    - the index holds the merge result, HEAD not moved: `merge --abort`
      committed - HEAD is the merge commit, MERGE_HEAD not yet removed: `merge --abort`
      done      - the merge is complete and MERGE_HEAD gone; only a removal failed
                  (exit 0 and a warning): MERGE_MSG, which nothing reads without
                  MERGE_HEAD, or a lock, which is deleted as its message says
    Every one of the five states must occur, so no window goes untested.
    """
    from pygit.cli import main
    import pygit.core.commit as commit_module

    # The merge commit is dated by the clock (merge has no --date). A run in another
    # second would write another commit, whose objects/<2 hex> directory may already
    # exist: one mkdir fewer, and every later call number shifts. A fixed date makes
    # every run make the calls the traced one made.
    resolve_timestamp = commit_module.resolve_timestamp
    monkeypatch.setattr(commit_module, "resolve_timestamp", lambda date: resolve_timestamp(date or "1700000300 +0000"))

    template = tmp_path / "template"
    template.mkdir()
    monkeypatch.chdir(template)
    merge_template(template)
    main_sha = head_commit(template)
    feat_sha = (template / ".pygit" / "refs" / "heads" / "feat").read_text().strip()
    main_tree = git_listing.tree(template, "main")
    added_by_feat = {line.split("\t")[1] for line in git_listing.tree(template, "feat")} - {
        line.split("\t")[1] for line in main_tree
    }

    trace_dir = tmp_path / "trace"
    shutil.copytree(template, trace_dir, symlinks=True)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(["merge", "feat"]), track_reads=True)
    K = tracer.call_count
    assert_durable_replaces(tracer.calls)
    root = str(trace_dir.resolve())
    written = {path[len(root) + 1:] for op, path, _ in tracer.calls if op == "write"}
    assert {"b.txt", "n.txt"} <= written  # worktree writes are injection points too
    capsys.readouterr()

    def parents(repo: Path) -> List[str]:
        return subprocess.run(["git", f"--git-dir={repo / '.pygit'}", "rev-parse", "HEAD^@"],
                              capture_output=True, text=True, check=True).stdout.split()

    seen = set()
    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_merge_fail_{fail_i}"
        shutil.copytree(template, run_dir, symlinks=True)
        monkeypatch.chdir(run_dir)

        with SyscallFaultInjector(run_dir, fail_on_count=fail_i, track_reads=True) as injector:
            rc = main(["merge", "feat"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        warned = assert_reported(rc, capsys.readouterr().err, injector, where)
        assert leftover_locks(run_dir) == ([warned] if warned and warned.endswith(".lock") else []), where
        assert list((run_dir / ".pygit").glob("tmp_*")) == [], where  # atomic_write cleans up
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}: {fsck.stderr}"

        head_sha = head_commit(run_dir)
        merging = (run_dir / ".pygit" / "MERGE_HEAD").exists()
        if not merging and head_sha != main_sha:
            seen.add("done")
            assert parents(run_dir) == [main_sha, feat_sha], where
            assert warned is not None, where  # MERGE_MSG, or index.lock or HEAD.lock, read but not written
            if warned.endswith(".lock"):
                os.unlink(warned)
            assert git_listing.staged(run_dir) == git_listing.tree(run_dir, "HEAD"), where
            assert git_listing.status(run_dir) == "", where
            capsys.readouterr()
            continue
        if not merging:
            seen.add("before")
            assert head_sha == main_sha, where
            assert git_listing.staged(run_dir) == main_tree, where
            assert git_listing.status(run_dir) == "", where
            continue
        assert (run_dir / ".pygit" / "MERGE_HEAD").read_text() == f"{feat_sha}\n", where
        if head_sha != main_sha:
            state = "committed"
            assert parents(run_dir) == [main_sha, feat_sha], where
            assert main(["merge", "--abort"]) == 0, where
        elif git_listing.staged(run_dir) == main_tree:
            state = "worktree"
            assert main(["checkout", "--force", "main"]) == 0, where
        else:
            state = "merged"
            assert main(["merge", "--abort"]) == 0, where
        seen.add(state)

        assert head_commit(run_dir) == head_sha, f"{where} ({state}): recovery moved HEAD"
        assert git_listing.staged(run_dir) == git_listing.tree(run_dir, "HEAD"), f"{where} ({state})"
        leftovers = {f"?? {p}" for p in added_by_feat} if state == "worktree" else set()
        assert set(git_listing.status(run_dir).splitlines()) <= leftovers, f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_HEAD").exists(), f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_MSG").exists(), f"{where} ({state})"
        capsys.readouterr()

    assert seen == {"before", "worktree", "merged", "committed", "done"}, seen


def test_systematic_merge_abort_fault_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, merge_template, git_listing, capsys
):
    """
    DD Section 4.4: fail each of the K I/O calls of `merge --abort` in turn. The merge
    conflicts on b.txt and adds n.txt. After every failure: it is reported
    (assert_reported), no lock is left but a warned one, fsck passes, and the documented
    recovery ends in HEAD's tree with a clean worktree and no merge state. The abort
    writes the index first and removes the merge state last (git's order), MERGE_HEAD
    before MERGE_MSG: so every failure but the last leaves MERGE_HEAD, and the recovery is
    `merge --abort` again. A file the merge added that the failed abort already removed
    does not block it. The last call, removing MERGE_MSG, fails after the abort is
    complete: exit 0, a warning, and nothing to recover.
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
    head_sha = head_commit(template)
    head_tree = git_listing.tree(template, "HEAD")

    trace_dir = tmp_path / "trace"
    shutil.copytree(template, trace_dir, symlinks=True)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(["merge", "--abort"]), track_reads=True)
    K = tracer.call_count
    capsys.readouterr()

    seen = set()
    for fail_i in range(1, K + 1):
        run_dir = tmp_path / f"run_abort_fail_{fail_i}"
        shutil.copytree(template, run_dir, symlinks=True)
        monkeypatch.chdir(run_dir)

        with SyscallFaultInjector(run_dir, fail_on_count=fail_i, track_reads=True) as injector:
            rc = main(["merge", "--abort"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        warned = assert_reported(rc, capsys.readouterr().err, injector, where)
        assert leftover_locks(run_dir) == ([warned] if warned and warned.endswith(".lock") else []), where
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}: {fsck.stderr}"

        if not (run_dir / ".pygit" / "MERGE_HEAD").exists():
            state = "aborted"  # complete: only the removal of MERGE_MSG or HEAD.lock failed
            assert warned is not None, where
            if warned.endswith(".lock"):
                os.unlink(warned)
        else:
            assert (run_dir / ".pygit" / "MERGE_HEAD").exists(), where
            state = "merging_after_removal" if not (run_dir / "n.txt").exists() else "merging"
            if warned:
                os.unlink(warned)
            assert main(["merge", "--abort"]) == 0, where
        seen.add(state)

        assert get_head(run_dir) == ("main", head_sha), f"{where} ({state})"
        assert git_listing.staged(run_dir) == head_tree, f"{where} ({state})"
        assert git_listing.status(run_dir) == "", f"{where} ({state})"
        assert not (run_dir / ".pygit" / "MERGE_HEAD").exists(), f"{where} ({state})"
        if state != "aborted":
            assert not (run_dir / ".pygit" / "MERGE_MSG").exists(), f"{where} ({state})"
        capsys.readouterr()

    # merging_after_removal is Bug 33 through a crash: the abort removed n.txt, then failed
    assert seen == {"merging", "merging_after_removal", "aborted"}, seen


def _object_files(repo: Path) -> List[str]:
    return sorted(str(p.relative_to(repo / ".pygit" / "objects")) for p in (repo / ".pygit" / "objects").rglob("*")
                  if p.is_file())


def _gc_template(base: Path) -> None:
    """One commit; two unreachable objects older than gc's grace period, one younger,
    and a stale temporary file of an object write."""
    import time
    from pygit.cli import main
    from pygit.storage.objects import OBJECT_TMP_PREFIX, get_object_path
    assert main(["init"]) == 0
    (base / "f.txt").write_text("kept\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c", "--author", "A <a@example.com>", "--date", "1700000000 +0000"]) == 0
    month_ago = time.time() - 30 * 24 * 60 * 60
    for content in (b"old garbage 1\n", b"old garbage 2\n"):
        os.utime(get_object_path(base, write_object(base, "blob", content)), (month_ago, month_ago))
    write_object(base, "blob", b"young garbage\n")
    stale = base / ".pygit" / "objects" / "ab" / f"{OBJECT_TMP_PREFIX}leftover"
    stale.parent.mkdir(exist_ok=True)
    stale.write_bytes(b"half an object")
    os.utime(stale, (month_ago, month_ago))


def test_systematic_gc_prune_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """
    DD Sections 4.3 and 6.1 for `gc --prune`: two unreachable objects older than the
    grace period, one younger (kept), and a stale temporary file. Trace every call that
    changes the repository (setting an object aside, removing it, removing the
    temporary file), then fail each in turn. After every failure it is reported (exit
    128), every reachable object is in place (git fsck --strict), and running
    `gc --prune` again ends in exactly the objects of the run without faults, with no
    set-aside file left (a leftover is put back, then pruned again).
    """
    from pygit.cli import main
    from pygit.core.gc import SET_ASIDE_PREFIX

    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.chdir(base)
    _gc_template(base)

    trace_dir = tmp_path / "trace"
    shutil.copytree(base, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(["gc", "--prune"]))
    assert [op for op, _, _ in tracer.calls] == ["rename", "remove", "rename", "remove", "remove"]
    objects_after = _object_files(trace_dir)
    assert len(objects_after) == len(_object_files(base)) - 3
    capsys.readouterr()

    for fail_i in range(1, tracer.call_count + 1):
        run_dir = tmp_path / f"fail_{fail_i}"
        shutil.copytree(base, run_dir)
        monkeypatch.chdir(run_dir)
        with SyscallFaultInjector(run_dir, fail_on_count=fail_i) as injector:
            code = main(["gc", "--prune"])
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        assert assert_reported(code, capsys.readouterr().err, injector, where) is None
        assert code == 128, where
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}:\n{fsck.stdout}{fsck.stderr}"

        assert main(["gc", "--prune"]) == 0, where
        assert _object_files(run_dir) == objects_after, where
        assert not [p for p in (run_dir / ".pygit" / "objects").rglob(f"{SET_ASIDE_PREFIX}*")], where
        capsys.readouterr()


def _branch_template(base: Path) -> Dict[str, str]:
    """c1 -> c2 on main; branches 'merged' and 'side' at c1. Returns the two commits."""
    from pygit.cli import main
    author = ["--author", "A <a@example.com>"]
    assert main(["init"]) == 0
    (base / "f.txt").write_text("1\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "c1", *author, "--date", "1700000000 +0000"]) == 0
    c1 = head_commit(base)
    assert main(["branch", "merged"]) == 0 and main(["branch", "side"]) == 0
    (base / "f.txt").write_text("2\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "c2", *author, "--date", "1700000100 +0000"]) == 0
    return {"c1": c1, "c2": head_commit(base)}


BRANCH_CHANGES = [
    pytest.param(["branch", "new"], "new", None, "c2", id="create"),
    pytest.param(["branch", "-f", "side", "main"], "side", "c1", "c2", id="force_move"),
    pytest.param(["branch", "-d", "merged"], "merged", "c1", None, id="delete"),
]


@pytest.mark.parametrize(("args", "ref", "old", "new"), BRANCH_CHANGES)
def test_systematic_branch_fault_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
                                           args, ref, old, new):
    """
    DD Section 6.1 for branch: trace every call of creating, moving (-f) and deleting
    a branch that changes the repository (the removal of the ref included), then fail
    each in turn. After every failure it is reported: exit 128, or, when only the
    release of a lock that was not written failed, exit 0 and a warning naming it
    (assert_reported). The branch holds its old or its new value and nothing else (the
    ref is written through its lock and removed in one call: all or nothing), no lock
    file is left but a warned one, HEAD is untouched, and git fsck --strict passes.
    """
    from pygit.cli import main
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.chdir(base)
    shas = {**_branch_template(base), None: None}
    head_before = (base / ".pygit" / "HEAD").read_bytes()
    ref_path = Path(".pygit") / "refs" / "heads" / ref

    def value(repo: Path) -> Optional[str]:
        return (repo / ref_path).read_text().strip() if (repo / ref_path).exists() else None

    trace_dir = tmp_path / "trace"
    shutil.copytree(base, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(args))
    assert value(trace_dir) == shas[new]
    points = tracer.call_count
    if new is None:  # the deletion is a failure point
        assert ("remove", str((trace_dir / ref_path).resolve()), None) in tracer.calls
    capsys.readouterr()

    for fail_i in range(1, points + 1):
        run_dir = tmp_path / f"fail_{fail_i}"
        shutil.copytree(base, run_dir)
        monkeypatch.chdir(run_dir)
        with SyscallFaultInjector(run_dir, fail_on_count=fail_i) as injector:
            code = main(args)
        where = f"failure #{fail_i} {tracer.calls[fail_i - 1][:2]}"

        warned = assert_reported(code, capsys.readouterr().err, injector, where)
        assert code in (0, 128), where
        assert value(run_dir) in (shas[old], shas[new]), where
        if warned:
            assert value(run_dir) == shas[new], where  # warned only once the change is made
        assert leftover_locks(run_dir) == ([warned] if warned else []), where
        assert (run_dir / ".pygit" / "HEAD").read_bytes() == head_before
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"git fsck after failure #{fail_i}:\n{fsck.stdout}{fsck.stderr}"


def _settled(repo: Path) -> Tuple:
    """What a command leaves for good: HEAD, every ref, the index as git lists it, and
    the object files (a temporary file of an object write is garbage gc removes)."""
    from pygit.storage.objects import OBJECT_TMP_PREFIX
    pygit_dir = repo / ".pygit"
    refs = {str(p.relative_to(pygit_dir)): p.read_text() for p in (pygit_dir / "refs").rglob("*") if p.is_file()}
    staged = subprocess.run(["git", f"--git-dir={pygit_dir}", "ls-files", "--stage"], capture_output=True,
                            text=True, check=True).stdout if (pygit_dir / "index").exists() else None
    objects = [name for name in _object_files(repo) if OBJECT_TMP_PREFIX not in name]
    return (pygit_dir / "HEAD").read_text(), refs, staged, objects


def _killed_at(repo: Path, args: List[str], count: int) -> int:
    """Run the command in a child process that dies (os._exit(137): no finally, no
    __exit__) just before the count-th call that changes the repository. Returns the
    child's exit status: 137, or the command's own if it made fewer calls."""
    from pygit.cli import main
    pid = os.fork()
    if pid == 0:  # the child: never returns into pytest
        code = 1
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, 1)
            os.dup2(devnull, 2)
            os.chdir(repo)
            with SyscallFaultInjector(repo, crash_on_count=count):
                code = main(args)
        finally:
            os._exit(code)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def _detached_commit_template(template_dir: Path) -> str:
    """_commit_template with HEAD detached at the first commit: the commit then moves
    HEAD itself, through HEAD.lock, instead of a branch."""
    from pygit.cli import main
    parent = _commit_template(template_dir)
    assert main(["checkout", parent]) == 0  # the same commit: the staged changes stay
    return parent


def _assert_locked_files_unchanged(base: Path, run_dir: Path, where: str) -> None:
    """
    git's lock protocol: a file is changed only by renaming its lock over it, so a lock
    left by a dead command means the file it guards is as it was. (A ref is deleted while
    its lock is held, as git does: a guarded file may be gone.) A write past the lock,
    or a lock renamed before it is complete, would leave the lock and a changed file.
    """
    for lock in leftover_locks(run_dir):
        guarded = Path(lock[:-len(".lock")])
        before = base / guarded.relative_to(run_dir.resolve())
        now = guarded.read_bytes() if guarded.exists() else None
        assert now in (before.read_bytes() if before.exists() else None, None), f"{where}: {lock} left, file changed"


KILLED_COMMANDS = [
    pytest.param(_commit_template, COMMIT, id="commit"),
    pytest.param(_detached_commit_template, COMMIT, id="commit_on_a_detached_head"),
    pytest.param(_add_template, ["add", "."], id="add"),
    pytest.param(_branch_template, ["branch", "new"], id="branch"),
    pytest.param(_branch_template, ["branch", "-f", "side", "main"], id="branch_force"),
    pytest.param(_branch_template, ["branch", "-d", "merged"], id="branch_delete"),
    pytest.param(_gc_template, ["gc", "--prune"], id="gc_prune"),
]


@pytest.mark.parametrize(("build", "args"), KILLED_COMMANDS)
def test_kill_at_every_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, build, args):
    """
    DD Sections 4.1-4.3 and 6.1: the process dies before each call that changes the
    repository in turn (dying just after a call is dying before the next one; after the
    last, the command is done). After every death git fsck --strict passes; then the
    recovery the messages give (delete the lock files a dead command left, run the
    command again) ends exactly where the command ends without a death.
    """
    from pygit.cli import main
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.chdir(base)
    build(base)

    trace_dir = tmp_path / "trace"
    shutil.copytree(base, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(args))
    done = _settled(trace_dir)
    assert done != _settled(base)
    capsys.readouterr()

    for count in range(1, tracer.call_count + 1):
        run_dir = tmp_path / f"killed_{count}"
        shutil.copytree(base, run_dir)
        where = f"death before call #{count} {tracer.calls[count - 1][:2]}"
        assert _killed_at(run_dir, args, count) == 137, where
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}:\n{fsck.stdout}{fsck.stderr}"
        _assert_locked_files_unchanged(base, run_dir, where)

        for lock in leftover_locks(run_dir):
            os.unlink(lock)
        monkeypatch.chdir(run_dir)
        main(args)  # 0, or the answer to work already done ("nothing to commit", "already exists")
        assert _settled(run_dir) == done, where
        capsys.readouterr()


@pytest.mark.parametrize(("build", "args"), KILLED_COMMANDS)
def test_ctrl_c_at_every_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, build, args):
    """
    Ctrl-C raises KeyboardInterrupt wherever the command is; here before each call that
    changes the repository in turn. Every time the command exits 130 (DD Section 2.5),
    and no lock is left: they are released on any exception, Ctrl-C included, except
    the one whose removal was the interrupted call. Then, as after a death, the
    recovery (delete that lock, run the command again) ends where the command ends.
    """
    from pygit.cli import main
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.chdir(base)
    build(base)

    trace_dir = tmp_path / "trace"
    shutil.copytree(base, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(args))
    done = _settled(trace_dir)
    capsys.readouterr()

    for count in range(1, tracer.call_count + 1):
        run_dir = tmp_path / f"interrupted_{count}"
        shutil.copytree(base, run_dir)
        monkeypatch.chdir(run_dir)
        where = f"Ctrl-C before call #{count} {tracer.calls[count - 1][:2]}"
        with SyscallFaultInjector(run_dir, fail_on_count=count, error_to_raise=KeyboardInterrupt()) as injector:
            code = main(args)
        assert injector.fault_injected, where
        assert (code, capsys.readouterr().err.endswith("\nOperation aborted by user\n")) == (130, True), where
        op, info, _ = injector.failed_call
        interrupted_removal = [str(Path(info).resolve())] if op == "remove" and info.endswith(".lock") else []
        assert leftover_locks(run_dir) == interrupted_removal, where
        fsck = run_git_fsck(run_dir)
        assert fsck.returncode == 0, f"{where}:\n{fsck.stdout}{fsck.stderr}"

        for lock in leftover_locks(run_dir):
            os.unlink(lock)
        main(args)
        assert _settled(run_dir) == done, where
        capsys.readouterr()


@pytest.mark.parametrize(("build", "args"), [pytest.param(_commit_template, COMMIT, id="commit"),
                                             pytest.param(_add_template, ["add", "."], id="add")])
def test_short_write_at_every_write_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build, args):
    """
    POSIX lets write() write fewer bytes than asked, without an error. Each write of the
    command in turn writes only half: storage.fs.write_all must write the rest, so the
    command succeeds and ends exactly where it ends without a short write.
    """
    from pygit.cli import main
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.chdir(base)
    build(base)
    trace_dir = tmp_path / "trace"
    shutil.copytree(base, trace_dir)
    monkeypatch.chdir(trace_dir)
    tracer = traced(trace_dir, lambda: main(args))
    done = _settled(trace_dir)
    writes = [i for i, (op, _, size) in enumerate(tracer.calls, 1) if op == "write" and size > 1]
    assert len(writes) >= 3

    for count in writes:
        run_dir = tmp_path / f"short_{count}"
        shutil.copytree(base, run_dir)
        monkeypatch.chdir(run_dir)
        with SyscallFaultInjector(run_dir, short_write_on_count=count) as injector:
            assert main(args) == 0, f"short write #{count}"
        assert injector.fault_injected, f"short write #{count}"
        assert _settled(run_dir) == done, f"short write #{count} {tracer.calls[count - 1][:2]}"

