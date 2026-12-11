"""
Contention tests (DD Section 4.2): six real pygit processes released together by a
barrier, for each group of commands that change the same state, several rounds each.

A deterministic interleaving test (tests/unit) runs a second command inside one known
window. These tests do not know where the windows are: they check the guarantee
itself, whatever order the processes ran in. After every round:
  - no command crashed (a traceback kills the child before it writes its result) and
    each exited 0, 1 (refused) or 128 (fatal, e.g. "lock exists");
  - no lock file is left behind;
  - `git fsck --strict` passes and the index is one pygit accepts;
  - the end state is one a serial order of the successful commands could produce:
    no staged file lost, every commit's tree is its parents' trees plus the files
    its command staged, HEAD names an existing branch, the index and the worktree
    agree with HEAD.

The window of a lock bug can be a few microseconds, so a round may pass with a bug;
the deterministic tests are the ones that catch a known window every time. Rounds
default to 10; set PYGIT_CONTENTION_ROUNDS for a longer run.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from pygit.cli import main
from pygit.storage.objects import write_object

ROUNDS = int(os.environ.get("PYGIT_CONTENTION_ROUNDS", "10"))
REPEAT = 4  # each program repeats its commands: more chances to meet another's window
AUTHOR = ["--author", "A <a@example.com>", "--date", "1700000000 +0000"]
EXIT_CODES = {0, 1, 128}

# A child: import pygit, say it is ready, wait for the barrier, run its commands in
# this process, write their exit codes. An exception escapes and no result is written.
_CHILD = """
import json, os, sys, time
from pygit.cli import main
repo, ready, barrier, result, commands = sys.argv[1:6]
os.chdir(repo)
open(ready, "w").close()
deadline = time.monotonic() + 60
while not os.path.exists(barrier):
    if time.monotonic() > deadline:
        sys.exit("barrier never came")
codes = [main(args) for args in json.loads(commands)]
with open(result, "w") as f:
    json.dump(codes, f)
"""


def _race(repo: Path, work: Path, programs: list[list[list[str]]]) -> list[list[int]]:
    """Run each program (a list of pygit command lines) in its own process, all
    released at once; returns each program's exit codes."""
    work.mkdir()
    barrier = work / "go"
    children = []
    for i, program in enumerate(programs):
        args = [str(repo), str(work / f"ready{i}"), str(barrier), str(work / f"result{i}"), json.dumps(program)]
        children.append(subprocess.Popen(
            [sys.executable, "-c", _CHILD, *args], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        ))
    deadline = time.monotonic() + 60
    while not all((work / f"ready{i}").exists() for i in range(len(programs))):
        assert time.monotonic() < deadline, "children did not start"
        assert all(c.poll() is None for c in children), [c.stderr.read() for c in children]
        time.sleep(0.001)
    barrier.touch()
    codes = []
    for i, child in enumerate(children):
        _, stderr = child.communicate(timeout=120)
        result = work / f"result{i}"
        assert result.exists(), f"program {programs[i]} crashed:\n{stderr}"
        codes.append(json.loads(result.read_text()))
    for program_codes in codes:
        assert set(program_codes) <= EXIT_CODES, codes
    return codes


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", f"--work-tree={repo}", *args],
        capture_output=True, text=True, check=True,
    ).stdout


def _files(repo: Path, rev: str) -> dict[str, str]:
    """path -> '<mode> <sha>' of a commit's tree."""
    out = {}
    for line in _git(repo, "ls-tree", "-r", rev).splitlines():
        info, path = line.split("\t", 1)
        mode, _, sha = info.split()
        out[path] = f"{mode} {sha}"
    return out


def _staged(repo: Path) -> dict[str, str]:
    """path -> '<mode> <sha>' of the index; every entry at stage 0."""
    out = {}
    for line in _git(repo, "ls-files", "--stage").splitlines():
        info, path = line.split("\t", 1)
        mode, sha, stage = info.split()
        assert stage == "0", line
        out[path] = f"{mode} {sha}"
    return out


def _assert_round_left_a_valid_repository(repo: Path, repository_check) -> None:
    locks = sorted(str(p.relative_to(repo)) for p in (repo / ".pygit").rglob("*.lock"))
    assert locks == []
    repository_check(repo / ".pygit")


def _commits(repo: Path) -> set[str]:
    return set(_git(repo, "rev-list", "--all").split())


def _assert_history_is_serial(repo: Path, before: set[str], new_files: set[str]) -> None:
    """
    Every commit made during the race is explained by its parents: its tree is the
    union of its parents' trees (the branches change disjoint files), plus files from
    `new_files` that some command staged. A commit that recorded another branch's
    files, or lost a file of its parent, breaks this.
    """
    for line in _git(repo, "rev-list", "--all", "--parents").splitlines():
        commit, *parents = line.split()
        if commit in before:
            continue
        expected: dict[str, str] = {}
        for parent in parents:
            expected.update(_files(repo, parent))
        tree = _files(repo, commit)
        added = {p: v for p, v in tree.items() if p not in expected}
        assert {p: v for p, v in tree.items() if p in expected} == expected, commit
        assert set(added) <= new_files, (commit, added)


def _assert_head_index_and_worktree_agree(repo: Path, new_files: set[str]) -> None:
    """HEAD names an existing branch; the index is HEAD's tree plus staged new files;
    the worktree holds what the index holds; no merge is left half done."""
    head = (repo / ".pygit" / "HEAD").read_text()
    assert head.startswith("ref: refs/heads/"), head
    assert (repo / ".pygit" / head[5:].strip()).is_file(), head
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    head_files, staged = _files(repo, "HEAD"), _staged(repo)
    assert {p: v for p, v in staged.items() if p in head_files} == head_files
    assert set(staged) - set(head_files) <= new_files
    assert _git(repo, "diff", "--name-only") == ""  # worktree vs index


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_concurrent_adds_lose_no_staged_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository_check, round_: int):
    """Six programs `add`ing different files: every add that succeeded is in the index
    with the file's content (a lost update would drop one written by a concurrent add)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    assert main(["init"]) == 0
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0
    for i in range(6):
        for k in range(REPEAT):
            (repo / f"f{i}_{k}.txt").write_text(f"file {i} {k}\n")
    programs = [[["add", f"f{i}_{k}.txt"] for k in range(REPEAT)] for i in range(6)]

    codes = _race(repo, tmp_path / "race", programs)

    _assert_round_left_a_valid_repository(repo, repository_check)
    added = {f"f{i}_{k}.txt" for i in range(6) for k in range(REPEAT) if codes[i][k] == 0}
    assert added, codes
    staged = _staged(repo)
    assert set(staged) == {"base.txt"} | added
    for path in added:
        assert staged[path] == "100644 " + _git(repo, "hash-object", path).strip()


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_concurrent_add_and_commit_keep_one_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository_check, round_: int):
    """
    Six programs, each repeating `add f<i>_<k>` then `commit`: one linear history, each
    successful commit in it once, holding its own file when its add succeeded; every
    added file is staged.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    assert main(["init"]) == 0
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0 and main(["commit", "-m", "base", *AUTHOR]) == 0
    names = [[f"f{i}_{k}" for k in range(REPEAT)] for i in range(6)]
    for name in sum(names, []):
        (repo / f"{name}.txt").write_text(f"{name}\n")
    programs = [[cmd for name in names[i] for cmd in (["add", f"{name}.txt"], ["commit", "-m", name, *AUTHOR])]
                for i in range(6)]
    results = {}  # name -> (add code, commit code)

    before = _commits(repo)

    codes = _race(repo, tmp_path / "race", programs)

    for i in range(6):
        for k, name in enumerate(names[i]):
            results[name] = (codes[i][2 * k], codes[i][2 * k + 1])
    _assert_round_left_a_valid_repository(repo, repository_check)
    new_files = {f"{name}.txt" for name in results}
    _assert_history_is_serial(repo, before, new_files)
    history = _git(repo, "rev-list", "--parents", "HEAD").splitlines()
    assert all(len(line.split()) <= 2 for line in history)  # linear
    messages = _git(repo, "log", "--format=%s").split()
    committed = [name for name, (_, commit_code) in results.items() if commit_code == 0]
    assert committed, codes
    assert sorted(messages) == sorted(committed + ["base"])
    head_files, staged = _files(repo, "HEAD"), _staged(repo)
    for name, (add_code, commit_code) in results.items():
        if add_code == 0 and commit_code == 0:  # (a commit after a refused add records others' files)
            assert f"{name}.txt" in head_files, name
        if add_code == 0:
            assert f"{name}.txt" in staged
    _assert_head_index_and_worktree_agree(repo, new_files)


def _three_branches(repo: Path) -> None:
    """main with base.txt; a and b each add their own file; HEAD on main; new<i>_<k>
    written, untracked."""
    assert main(["init"]) == 0
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0 and main(["commit", "-m", "base", *AUTHOR]) == 0
    for branch in ("a", "b"):
        assert main(["checkout", "-b", branch, "main"]) == 0
        (repo / f"{branch}.txt").write_text(f"on {branch}\n")
        assert main(["add", f"{branch}.txt"]) == 0 and main(["commit", "-m", branch, *AUTHOR]) == 0
    assert main(["checkout", "main"]) == 0
    for name in NEW_FILES:
        (repo / name).write_text(f"{name}\n")


NEW_FILES = {f"new{i}_{k}.txt" for i in range(6) for k in range(REPEAT)}


def _commits_of_new_files(i: int) -> list[list[str]]:
    return [cmd for k in range(REPEAT)
            for cmd in (["add", f"new{i}_{k}.txt"], ["commit", "-m", f"new{i}_{k}", *AUTHOR])]


def _checkouts(*branches: str) -> list[list[str]]:
    return [["checkout", b] for _ in range(REPEAT) for b in branches]


MIXES = {
    "checkouts": [_checkouts("a", "b", "main"), _checkouts("b", "main", "a"), _checkouts("main", "a", "b")] * 2,
    "checkouts_and_commits": [_checkouts("a", "b", "main"), _checkouts("b", "main", "a"), _checkouts("main", "a"),
                              _commits_of_new_files(3), _commits_of_new_files(4), _commits_of_new_files(5)],
    "merges": [[["merge", "a"], ["merge", "b"]] * REPEAT, _checkouts("b", "main"), _commits_of_new_files(2),
               _commits_of_new_files(3), [["merge", "b"], ["merge", "a"]] * REPEAT, _checkouts("a", "main")],
    "branch_changes": [_checkouts("a", "b", "main"), _checkouts("b", "main", "a"),
                       [["branch", "-D", "a"]] * REPEAT, [["branch", "-D", "b"]] * REPEAT,
                       [["branch", "-f", "a", "b"], ["branch", "-f", "b", "main"]] * REPEAT, _checkouts("main", "b")],
}


@pytest.mark.parametrize("round_", range(ROUNDS))
@pytest.mark.parametrize("mix", list(MIXES))
def test_concurrent_head_commands_end_in_a_serial_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository_check, mix: str, round_: int):
    """
    checkout, commit, merge and branch -D/-f, six at once (each holds HEAD.lock, DD
    Section 4.2): HEAD ends on an existing branch with the index and worktree on its
    tree, and no commit holds files of a branch it does not descend from.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    _three_branches(repo)
    before = _commits(repo)

    codes = _race(repo, tmp_path / "race", MIXES[mix])

    assert any(0 in program_codes for program_codes in codes), codes
    _assert_round_left_a_valid_repository(repo, repository_check)
    _assert_history_is_serial(repo, before, NEW_FILES)
    _assert_head_index_and_worktree_agree(repo, NEW_FILES)


@pytest.mark.parametrize("round_", range(ROUNDS))
def test_gc_during_adds_and_commits_removes_nothing_they_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository_check, round_: int):
    """
    Three `gc --prune` while three programs stage and commit files whose blobs exist
    already as old garbage (DD Section 4.3): every object the index and the history
    use is still there (git fsck), whichever gc ran when.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    assert main(["init"]) == 0
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0 and main(["commit", "-m", "base", *AUTHOR]) == 0
    for i in range(3):
        for k in range(REPEAT):
            write_object(repo, "blob", f"reused {i} {k}\n".encode())  # unreachable
            (repo / f"w{i}_{k}.txt").write_text(f"reused {i} {k}\n")
    old = time.time() - 30 * 24 * 3600
    for path in (repo / ".pygit" / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))
    programs = [[cmd for k in range(REPEAT) for cmd in (["add", f"w{i}_{k}.txt"], ["commit", "-m", f"w{i}_{k}", *AUTHOR])]
                for i in range(3)]
    programs += [[["gc", "--prune"]] * REPEAT for _ in range(3)]

    codes = _race(repo, tmp_path / "race", programs)

    assert any(0 in c for c in codes[:3]), codes
    _assert_round_left_a_valid_repository(repo, repository_check)
    staged = _staged(repo)
    for i in range(3):
        for k in range(REPEAT):
            if codes[i][2 * k] == 0:
                assert f"w{i}_{k}.txt" in staged
    assert list((repo / ".pygit" / "objects").rglob("gc_pruning_*")) == []
