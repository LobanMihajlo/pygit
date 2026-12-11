"""
Inputs and counters for the tests of how much work an operation does (DD Section 6.5).

A time measures the machine as much as the code; a count of the work does not. The
counters here are exact and deterministic, so a test can bound them tightly:
- CountingGraph counts the parent lists a graph search reads;
- count_bytecodes counts the Python instructions a call executes (sys.monitoring).
"""

import random
import sys
from collections.abc import Iterator, Mapping
from typing import Callable, Dict, List, Tuple


class CountingGraph(Mapping):
    """A commit graph that counts the parent lists read from it: the work of a search."""

    def __init__(self, parents: dict[str, list[str]]):
        self._parents = parents
        self.lookups = 0

    def __getitem__(self, sha: str) -> list[str]:
        self.lookups += 1
        return self._parents[sha]

    def __iter__(self) -> Iterator[str]:
        return iter(self._parents)

    def __len__(self) -> int:
        return len(self._parents)


class TooMuchWork(Exception):
    """count_bytecodes stopped a call that executed more instructions than its limit."""


def count_bytecodes(run: Callable[[], object], limit: int) -> int:
    """
    The number of Python bytecode instructions that run() executes, in every Python
    function it calls (the work inside C code, such as a dict lookup, counts as one
    instruction). sys.monitoring (Python 3.12) reports each instruction to a callback;
    the count is the same on every run and every machine. Stops run() with
    TooMuchWork once the count passes `limit`, so a quadratic sabotage fails at once
    instead of being counted for minutes; the callback switches the events off before
    it raises, or it would fire again on the code that handles its exception.
    """
    monitoring = sys.monitoring
    tool = monitoring.PROFILER_ID
    count = 0

    def on_instruction(code, offset):
        nonlocal count
        count += 1
        if count > limit:
            monitoring.set_events(tool, 0)
            raise TooMuchWork(f"more than {limit} instructions")

    monitoring.use_tool_id(tool, "count_bytecodes")  # ValueError if a profiler holds it
    try:
        monitoring.register_callback(tool, monitoring.events.INSTRUCTION, on_instruction)
        monitoring.set_events(tool, monitoring.events.INSTRUCTION)
        try:
            run()
        finally:
            monitoring.set_events(tool, 0)
    finally:
        monitoring.register_callback(tool, monitoring.events.INSTRUCTION, None)
        monitoring.free_tool_id(tool)
    return count


def branchy_history(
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
