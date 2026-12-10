"""
Performance tests (DD Section 6.5): the five scenarios, plus building a large index,
each against a time budget.

These are deselected by default (pyproject.toml); run them with
    .venv/bin/python -m pytest -m performance

Each budget is several times the time measured on the development machine, so
that slower hardware does not make the tests flaky. The tests catch an operation
that has become asymptotically slower (quadratic instead of linear, say), not a
few percent of regression. Only the operation itself is timed; building the
inputs and checking the result are not.

Every test also checks that the result is right, against an oracle that does not
depend on the code under test: a fast wrong answer must fail too.
"""

import gc
import random
import subprocess
import time
import tracemalloc
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from pygit.algo.diff import apply_patch, compute_numstat, myers_diff
from pygit.algo.graph import find_merge_base
from pygit.algo.merge import merge3
from pygit.cli import main
from pygit.core.index import MODE_REGULAR, Index, IndexEntry
from pygit.storage.objects import read_object, write_object

pytestmark = pytest.mark.performance


def _timed(fn, *args):
    """(result, seconds) of one call."""
    start = time.perf_counter()
    result = fn(*args)
    return result, time.perf_counter() - start


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


# ---------------------------------------------------------------------------
# Bulk I/O: add and commit 2,000 small files
# ---------------------------------------------------------------------------

def test_add_and_commit_of_2000_small_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Hashing, compressing and writing 2,000 blobs, building an index of 2,000 entries,
    and building 41 trees (the root and 40 directories of 50 files). Oracle: git
    builds the tree of the same files on its own, and the SHA-1s must match.
    """
    repo = tmp_path / "repo"
    for d in range(40):
        for f in range(50):
            path = repo / f"dir{d:02}" / f"file{f:02}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"directory {d}, file {f}\n".encode() * (1 + f % 5))
    monkeypatch.chdir(repo)
    assert main(["init", "."]) == 0

    add_status, add_seconds = _timed(main, ["add", "."])
    commit_status, commit_seconds = _timed(
        main, ["commit", "-m", "bulk", "--author", "A <a@example.com>", "--date", "1700000000 +0000"]
    )

    assert (add_status, commit_status) == (0, 0)
    oracle = tmp_path / "oracle.git"
    git_env = ["--git-dir", str(oracle), "--work-tree", str(repo)]
    _git(tmp_path, "init", "-q", "--bare", str(oracle))
    _git(tmp_path, *git_env, "add", "-A", "--", ".", ":!.pygit")
    expected_tree = _git(tmp_path, *git_env, "write-tree").strip()
    assert _git(repo, "--git-dir=.pygit", "rev-parse", "HEAD^{tree}").strip() == expected_tree
    assert add_seconds < 30.0  # mostly fsync: two per new object (DD 4.1)
    assert commit_seconds < 2.0


# ---------------------------------------------------------------------------
# Index: 50,000 entries added one by one (in memory, no I/O)
# ---------------------------------------------------------------------------

def test_index_add_of_50000_entries():
    """
    Each add must not scan the whole index for a file/directory clash: one by one,
    that made adding n files O(n^2) (50,000 entries took minutes). Oracle: the paths
    are distinct and never clash, so all 50,000 must be there, each once.
    """
    entries = [
        IndexEntry.for_conflict(f"dir{i % 100:02}/sub{i % 7}/file{i:05}.txt", "0" * 40, MODE_REGULAR, stage=0)
        for i in range(50_000)
    ]
    index = Index()

    _, seconds = _timed(lambda: [index.add(e) for e in entries])

    assert sorted(index.entries) == sorted(e.path for e in entries)
    assert seconds < 2.0  # linear: about 0.2 s here


# ---------------------------------------------------------------------------
# Myers diff: 20,000 lines (about 1 MB) with 400 scattered changes
# ---------------------------------------------------------------------------

def _scattered_changes(lines: int, changes: int, seed: int) -> Tuple[List[bytes], List[bytes], int, int]:
    """
    Two versions of a file: every line is distinct, and b is a with `changes` edits
    at random places: a line replaced, deleted, or inserted. Returns
    (a, b, inserted, deleted), the line counts of the shortest edit script: as no
    line repeats, the lines the two have in common are exactly the untouched lines
    of a, in order.
    """
    rng = random.Random(seed)
    a = [f"line {i:05} of the original file, padded {i * 7919 % 10007:05}\n".encode()
         for i in range(lines)]
    positions = set(rng.sample(range(lines), changes))
    b: List[bytes] = []
    inserted = deleted = 0
    for i, line in enumerate(a):
        if i not in positions:
            b.append(line)
            continue
        kind = rng.choice(["replace", "delete", "insert"])
        if kind == "replace":
            b.append(f"replacement of line {i}\n".encode())
            inserted += 1
            deleted += 1
        elif kind == "delete":
            deleted += 1
        else:
            b.extend([f"inserted before line {i}\n".encode(), line])
            inserted += 1
    return a, b, inserted, deleted


def test_hunks_of_a_large_file_with_many_changes_and_no_function_line():
    """
    Each hunk header looks back for its function context (DD Section 5.1). With no line
    that gives one, a search back to the file's start for every hunk would cost
    O(lines x hunks); looking only at the lines since the previous hunk keeps it linear.
    100,000 lines with a change every 10 lines: 10,000 hunks, budget < 2 s.
    """
    from pygit.algo.diff import generate_unified_hunks

    a = [f"{i}\n".encode() for i in range(100_000)]
    b = [b"changed\n" if i % 10 == 5 else line for i, line in enumerate(a)]
    edits = myers_diff(a, b)

    hunks, seconds = _timed(generate_unified_hunks, edits)

    assert len(hunks) == 10_000
    assert all(h.function == b"" for h in hunks)
    assert seconds < 2.0


def test_myers_diff_of_a_1mb_file_with_400_changes():
    """
    Time and memory. Oracle: applying the edit script to a gives b, and its size is
    the shortest one (known by construction).
    """
    a, b, inserted, deleted = _scattered_changes(lines=20_000, changes=400, seed=1)
    assert 900_000 < sum(map(len, a)) < 1_100_000

    edits, seconds = _timed(myers_diff, a, b)

    assert apply_patch(a, edits) == b"".join(b)
    assert compute_numstat(edits) == (inserted, deleted)
    assert seconds < 2.0


def _peak_memory_of_myers(a: List[bytes], b: List[bytes]) -> int:
    """The peak memory (bytes) tracemalloc sees while myers_diff runs. tracemalloc slows
    Python down, so times are measured in other tests."""
    tracemalloc.start()
    try:
        myers_diff(a, b)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_myers_diff_of_a_1mb_file_stays_within_its_memory_budget():
    """The search keeps no frontier of an earlier step (DD 5.1: linear space), so 400
    scattered changes in 1 MB need little more than the lines themselves."""
    a, b, _, _ = _scattered_changes(lines=20_000, changes=400, seed=1)

    assert _peak_memory_of_myers(a, b) < 150 * 1024 * 1024


def _rewritten(lines: int) -> tuple[List[bytes], List[bytes]]:
    """A file of about 0.5 MB for 10,000 lines, and the same number of other lines."""
    return ([f"old line {i}: {i * 7919 % 10007:05d} of the first version\n".encode() for i in range(lines)],
            [f"new line {i}: {i * 7907 % 10007:05d} of the second one\n".encode() for i in range(lines)])


def test_myers_diff_of_a_rewritten_file():
    """
    Bug 30: a file rewritten as a whole (D = N + M). The old search kept every step's
    frontier, memory O(D^2), and ran out of memory here. Oracle: all lines deleted
    and inserted; time and memory within budget.
    """
    a, b = _rewritten(10_000)

    edits, seconds = _timed(myers_diff, a, b)

    assert compute_numstat(edits) == (10_000, 10_000)
    assert seconds < 2.0
    assert _peak_memory_of_myers(a, b) < 150 * 1024 * 1024


def test_myers_diff_of_a_rewritten_block_in_a_large_file():
    """Bug 30: 3,000 consecutive lines of 40,000 replaced (the old search needed 1.3 GB)."""
    a = [f"line {i}\n".encode() for i in range(40_000)]
    b = a[:20_000] + [f"replaced {i}\n".encode() for i in range(3_000)] + a[23_000:]

    edits, seconds = _timed(myers_diff, a, b)

    assert apply_patch(a, edits) == b"".join(b)
    assert compute_numstat(edits) == (3_000, 3_000)
    assert seconds < 2.0
    assert _peak_memory_of_myers(a, b) < 150 * 1024 * 1024


def test_myers_diff_of_lines_that_all_match_somewhere():
    """
    No line can be left out of the search (each occurs in the other file), so the
    search itself does all the work, with D in the thousands. Oracle: the script turns
    a into b, and its size equals git's `--minimal` diff of the same input (its count
    is fixed by the seed); memory stays linear.
    """
    rng = random.Random(1)
    a = [rng.choice([b"x\n", b"y\n", b"z\n"]) for _ in range(4_000)]
    b = [rng.choice([b"x\n", b"y\n", b"z\n"]) for _ in range(4_000)]

    edits, seconds = _timed(myers_diff, a, b)

    assert apply_patch(a, edits) == b"".join(b)
    assert compute_numstat(edits) == (1_137, 1_137)
    assert seconds < 3.0
    assert _peak_memory_of_myers(a, b) < 20 * 1024 * 1024


# ---------------------------------------------------------------------------
# merge3: 10,000 lines with scattered clean and conflicting changes
# ---------------------------------------------------------------------------

def test_merge3_of_10000_lines_with_scattered_changes(tmp_path: Path):
    """
    Each side edits 300 lines, and 60 of those spots are edited by both sides,
    differently. Edits are at least 10 lines apart so none touch or join. Every line
    is distinct and holds letters: the diffs have a single best alignment and
    `git merge-file` merges exactly as `git merge` does (see the merge3 tests
    against git). Oracle: git merge-file gives the same bytes and conflict count.
    """
    rng = random.Random(2)
    base = [f"base line {i:05}\n".encode() for i in range(10_000)]
    spots = rng.sample(range(0, 10_000, 10), 540)
    both, ours_only, theirs_only = spots[:60], spots[60:300], spots[300:]
    ours, theirs = list(base), list(base)
    for i in both + ours_only:
        ours[i] = f"ours changed line {i}\n".encode()
    for i in both + theirs_only:
        theirs[i] = f"theirs changed line {i}\n".encode()
    base_b, ours_b, theirs_b = b"".join(base), b"".join(ours), b"".join(theirs)

    result, seconds = _timed(merge3, base_b, ours_b, theirs_b, "HEAD", "feature")

    for name, content in (("base", base_b), ("ours", ours_b), ("theirs", theirs_b)):
        (tmp_path / name).write_bytes(content)
    git = subprocess.run(
        ["git", "merge-file", "-p", "-L", "HEAD", "-L", "base", "-L", "feature", "ours", "base", "theirs"],
        cwd=tmp_path, capture_output=True,
    )
    assert (result.content, result.conflict_count) == (git.stdout, git.returncode) == (git.stdout, 60)
    assert seconds < 2.0


# ---------------------------------------------------------------------------
# Merge base: a DAG of 5,000 commits with many merges
# ---------------------------------------------------------------------------

def _branchy_history(
    seed: int, shared_count: int = 2_000, line_count: int = 1_500
) -> Tuple[Dict[str, List[str]], str, str, str]:
    """
    A commit graph (commit -> parents) of 5,000 commits by default: 2,000 shared
    commits, then two lines of 1,500 commits each. Every commit has the previous commit of its
    line as first parent, and one in three is a merge whose second parent is a
    random earlier commit of its own line or of the shared history.

    Returns (graph, tip_a, tip_b, fork). The merge base of the tips is the fork,
    the last shared commit: every shared commit is an ancestor of it (the shared
    history is a chain), and no commit of one line is an ancestor of the other.
    """
    rng = random.Random(seed)
    graph: Dict[str, List[str]] = {}
    counter = iter(range(10**9))

    def grow(first_parent: str | None, count: int, merge_from: List[str]) -> List[str]:
        line: List[str] = []
        for _ in range(count):
            sha = f"{next(counter):040x}"
            parents = [first_parent] if first_parent else []
            if parents and rng.random() < 1 / 3:
                # A random earlier commit of either list, without building their concatenation
                # (that copy per merge made generating a large history quadratic).
                pick = rng.randrange(len(merge_from) + len(line))
                second = merge_from[pick] if pick < len(merge_from) else line[pick - len(merge_from)]
                if second != first_parent:
                    parents.append(second)
            graph[sha] = parents
            line.append(sha)
            first_parent = sha
        return line

    shared = grow(None, shared_count, [])
    fork = shared[-1]
    line_a = grow(fork, line_count, shared)
    line_b = grow(fork, line_count, shared)
    assert len(graph) == shared_count + 2 * line_count
    return graph, line_a[-1], line_b[-1], fork


def test_merge_base_in_a_5000_commit_dag():
    """DD 6.5's example budget: under 2 s for 5,000 commits."""
    graph, tip_a, tip_b, fork = _branchy_history(seed=3)

    base, seconds = _timed(find_merge_base, graph, tip_a, tip_b)

    assert base == fork
    assert seconds < 2.0


# ---------------------------------------------------------------------------
# Reading: 1,000 objects one after another
# ---------------------------------------------------------------------------

def test_reading_1000_objects(tmp_path: Path):
    """zlib decompression, SHA-1 check and header parsing of 1,000 blobs of 8-32 KB."""
    rng = random.Random(4)
    assert main(["init", str(tmp_path)]) == 0
    contents = [rng.randbytes(rng.randint(4096, 16384)).hex().encode() for _ in range(1_000)]
    shas = [write_object(tmp_path, "blob", content) for content in contents]

    def read_all() -> List[Tuple[str, bytes]]:
        return [read_object(tmp_path, sha) for sha in shas]

    objects, seconds = _timed(read_all)

    assert objects == [("blob", content) for content in contents]
    assert seconds < 2.0


# ---------------------------------------------------------------------------
# Scaling (DD 6.5): doubling the input of a linear step at most ~2.5x the time
# ---------------------------------------------------------------------------
# A budget alone can miss an O(n^2) step whose input is still small. Each step runs
# on an input of size n and of size 2n: linear work takes about twice as long,
# quadratic work four times, so the ratio must stay under 2.5. Each time is the best
# of five runs, and n is large enough for the small run to take about 0.1 s or
# more, so timer noise does not decide the result. End-to-end add + commit
# is left out: its time is mostly fsync, which varies too much for a ratio; its
# algorithmic part, Index.add, is measured here.

def _best_seconds(run, repeats: int = 5) -> float:
    """
    The best of `repeats` runs, with Python's cyclic garbage collector off (as
    timeit does): a full collection walks every live object, so with a larger input
    its cost grows faster than the work measured, and the ratio would then measure
    the collector rather than the algorithm.
    """
    gc.collect()
    gc.disable()
    try:
        return min(_timed(run)[1] for _ in range(repeats))
    finally:
        gc.enable()


def _index_add_input(n: int):
    entries = [
        IndexEntry.for_conflict(f"dir{i % 100:02}/sub{i % 7}/file{i:06}.txt", "0" * 40, MODE_REGULAR, stage=0)
        for i in range(n)
    ]

    def run():
        index = Index()
        for entry in entries:
            index.add(entry)
        assert len(index.entries) == n

    return run


def _myers_input(n: int):
    a, b, inserted, deleted = _scattered_changes(lines=n, changes=100, seed=5)
    return lambda: compute_numstat(myers_diff(a, b)) == (inserted, deleted) or pytest.fail("wrong diff")


def _merge3_input(n: int):
    rng = random.Random(6)
    base = [f"base line {i:06}\n".encode() for i in range(n)]
    spots = rng.sample(range(0, n, 10), 200)
    ours, theirs = list(base), list(base)
    for i in spots[:100]:
        ours[i] = f"ours changed line {i}\n".encode()
    for i in spots[100:]:
        theirs[i] = f"theirs changed line {i}\n".encode()
    base_b, ours_b, theirs_b = b"".join(base), b"".join(ours), b"".join(theirs)
    return lambda: merge3(base_b, ours_b, theirs_b, "HEAD", "feature").conflict_count == 0 or pytest.fail("conflict")


def _merge_base_input(n: int):
    """
    80 searches per run: one takes only a millisecond or so at this size, too short to
    time reliably. n stays small on purpose: with tens of thousands of commits and more,
    even a plain BFS slows down more than 2x when its input doubles, because its sets
    and dicts outgrow the CPU caches; the ratio would measure the hardware.
    """
    graph, tip_a, tip_b, fork = _branchy_history(seed=7, shared_count=2 * n // 5, line_count=3 * n // 10)

    def run():
        for _ in range(80):
            if find_merge_base(graph, tip_a, tip_b) != fork:
                pytest.fail("wrong merge base")

    return run


def _reading_input(tmp_path: Path):
    rng = random.Random(8)
    assert main(["init", str(tmp_path)]) == 0

    def make(n: int):
        contents = [rng.randbytes(4096).hex().encode() for _ in range(n)]
        shas = [write_object(tmp_path, "blob", content) for content in contents]
        return lambda: [read_object(tmp_path, sha)[1] for sha in shas] == contents or pytest.fail("wrong content")

    return make


@pytest.mark.parametrize(
    "step, n",
    [("index_add", 40_000), ("myers_diff", 160_000), ("merge3", 80_000), ("merge_base", 5_000), ("reading", 400)],
)
def test_linear_steps_scale_linearly(tmp_path: Path, step: str, n: int):
    make = {
        "index_add": _index_add_input,
        "myers_diff": _myers_input,
        "merge3": _merge3_input,
        "merge_base": _merge_base_input,
        "reading": _reading_input(tmp_path) if step == "reading" else None,
    }[step]
    small, large = make(n), make(2 * n)

    t_small, t_large = _best_seconds(small), _best_seconds(large)

    assert t_large / t_small < 2.5, f"{step}: {t_small:.3f} s at n={n}, {t_large:.3f} s at 2n"
