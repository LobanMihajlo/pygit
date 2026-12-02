"""
Property test for the index (DD Section 6.3): after any sequence of operations, Index
holds exactly the entries a plain reference model holds. The reference is the obvious
rule, checked by scanning every path; Index finds the same entries with per-directory
counters instead, so this checks that the counters never drift from the entries.
"""

from typing import Dict, List, Tuple

from hypothesis import given, settings
import hypothesis.strategies as st

from pygit.core.index import MODE_REGULAR, Index, IndexEntry

# Paths that clash as file vs directory in every way: 'a' vs 'a/b', 'a/b' vs 'a/b/c'.
PATHS = ["a", "b", "a/b", "a/c", "a/b/c", "a/b/d", "b/a", "c"]
SHAS = ["1" * 40, "2" * 40]


class ReferenceIndex:
    """The rules of Index.add, written as plainly as possible: scan every path."""

    def __init__(self) -> None:
        self.entries: Dict[Tuple[str, int], str] = {}

    def remove(self, path: str) -> None:
        for stage in (0, 1, 2, 3):
            self.entries.pop((path, stage), None)

    def add(self, path: str, stage: int, sha: str) -> None:
        paths = {p for (p, _) in self.entries}
        for p in paths:
            if path.startswith(p + "/") or p.startswith(path + "/"):
                self.remove(p)  # a file where a parent directory must be, or the reverse
        if stage == 0:
            for conflict_stage in (1, 2, 3):
                self.entries.pop((path, conflict_stage), None)
        else:
            self.entries.pop((path, 0), None)
        self.entries[(path, stage)] = sha


def _state(index: Index) -> List[Tuple[str, int, str]]:
    return [(e.path, e.stage, e.sha1) for e in index.all_entries()]


operations = st.lists(
    st.one_of(
        st.tuples(st.just("add"), st.sampled_from(PATHS), st.integers(0, 3), st.sampled_from(SHAS)),
        st.tuples(st.just("remove"), st.sampled_from(PATHS)),
        st.tuples(st.just("reread")),  # to_bytes + from_bytes: from_bytes fills the counters
        st.tuples(st.just("copy")),  # replace_with: the copy takes the counters along
    ),
    max_size=40,
)


@settings(max_examples=300)
@given(ops=operations)
def test_index_matches_the_reference_after_any_operations(ops):
    index, reference = Index(), ReferenceIndex()
    for op in ops:
        if op[0] == "add":
            _, path, stage, sha = op
            index.add(IndexEntry.for_conflict(path, sha, MODE_REGULAR, stage=stage))
            reference.add(path, stage, sha)
        elif op[0] == "remove":
            index.remove(op[1])
            reference.remove(op[1])
        elif op[0] == "reread":
            index = Index.from_bytes(index.to_bytes())
        else:
            copy = Index()
            copy.replace_with(index)
            index = copy
        expected = sorted((p, s, sha) for (p, s), sha in reference.entries.items())
        assert sorted(_state(index)) == expected
