"""
The work of the DD Section 6.5 scenarios, counted instead of timed.

A time budget has to be generous for slow or busy machines, so it lets through a
slowdown of many times; a count is exact and the same on every machine, so it can be
bounded tightly. These tests are not marked `performance`: they run in a second or
two and belong to the default run (and so to mutation testing). The time budgets in
test_performance.py stay as smoke tests of the whole operation.
"""

import os
from pathlib import Path

import pytest

from pygit.algo.graph import find_merge_bases
from pygit.cli import main
from pygit.core.index import MODE_REGULAR, Index, IndexEntry
from workload import CountingGraph, branchy_history, count_bytecodes


def _count_fsyncs(monkeypatch: pytest.MonkeyPatch) -> list:
    """Make os.fsync count its calls in the returned list (one item per call)."""
    calls: list = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    return calls


@pytest.mark.parametrize("files", [10, 20])
def test_add_makes_two_fsyncs_per_new_object(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: int):
    """
    DD Section 4.1: an object is made durable with two fsyncs, its file and then its
    directory (after the rename); the index with two more, the same way. So `add .` of
    n new files makes 2n + 2 fsyncs: none per file is skipped (durability lost) and
    none is added (`add` of many files is mostly fsync time).
    """
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    for i in range(files):
        (tmp_path / f"f{i}.txt").write_text(f"file {i}\n")
    fsyncs = _count_fsyncs(monkeypatch)

    assert main(["add", "."]) == 0

    assert len(fsyncs) == 2 * files + 2


def test_add_writes_only_the_objects_of_changed_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Adding 20 files again after one changed writes one object (2 fsyncs) and the
    index (2 fsyncs): an unchanged file's object is already stored.
    """
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    for i in range(20):
        (tmp_path / f"f{i}.txt").write_text(f"file {i}\n")
    assert main(["add", "."]) == 0
    (tmp_path / "f7.txt").write_text("changed\n")
    fsyncs = _count_fsyncs(monkeypatch)

    assert main(["add", "."]) == 0

    assert len(fsyncs) == 2 + 2


def _index_add_instructions(n: int, limit: int) -> int:
    """Instructions of adding n entries, one by one, to an index (no path clashes)."""
    entries = [
        IndexEntry.for_conflict(f"dir{i % 100:02}/sub{i % 7}/file{i:06}.txt", "0" * 40, MODE_REGULAR, stage=0)
        for i in range(n)
    ]
    index = Index()

    def add_all() -> None:
        for entry in entries:
            index.add(entry)

    count = count_bytecodes(add_all, limit)
    assert sorted(index.entries) == sorted(e.path for e in entries)
    return count


def test_index_add_does_the_same_work_for_every_entry():
    """
    Index.add looks for a file/directory clash with one lookup per path component,
    not by scanning the index: every entry (the paths are of one length and depth)
    costs the same, so the second 500 entries cost exactly what the first 500 did,
    once the fixed cost of the loop (0 entries) is taken off. A scan per add would
    make the second 500 cost three times the first: n^2.
    """
    fixed = _index_add_instructions(0, limit=10**6)
    first = _index_add_instructions(500, limit=10**8) - fixed

    assert _index_add_instructions(1000, limit=fixed + 2 * first) - fixed == 2 * first


@pytest.mark.parametrize("seed", [3, 7, 11])
def test_find_merge_bases_reads_a_branchy_history_a_bounded_number_of_times(seed: int):
    """
    The 1,250-commit history of the performance tests (a shared chain, then two lines
    where one commit in three merges an earlier one): finding the fork reads at most
    4 parent lists per commit, the bound of test_graph's shapes. A filter that searches
    once per pair of candidates reads tens of thousands.
    """
    graph, tip_a, tip_b, fork = branchy_history(seed=seed, shared_count=500, line_count=375)
    counting = CountingGraph(graph)

    assert find_merge_bases(counting, tip_a, tip_b) == [fork]
    assert counting.lookups <= 4 * len(graph)
