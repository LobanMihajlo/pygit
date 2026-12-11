"""
Shared Hypothesis input for file contents, and the helper that measures what a
generator reaches.

A generator only tests what it draws. FILE_PIECES builds files from a few short
pieces, so that the inputs a line-based algorithm treats specially are common rather
than lucky: repeated lines, blank lines, CRLF and a lone CR, NUL (binary), bytes that
are not UTF-8, and a last line without a line break. The reach tests next to each
generator count, with `draws`, how often it produces each of these, so a narrowed
generator fails a test instead of passing silently.
"""

from typing import Callable, Dict, List, Tuple, TypeVar

from hypothesis import HealthCheck, given, settings, strategies as st

T = TypeVar("T")

FILE_PIECES = [b"a", b"b", b"c", b"  ", b"\n", b"\n", b"\r\n", b"\r", b"\x00", b"\xff", "é".encode()]

# Files of up to 40 pieces: a few lines each, with every kind of line end and byte above.
files = st.lists(st.sampled_from(FILE_PIECES), max_size=40).map(b"".join)


_drawn: Dict[Tuple[str, int], list] = {}


def draws(strategy: st.SearchStrategy[T], count: int = 500) -> List[T]:
    """
    `count` values of `strategy`, the same ones on every run (a fixed seed): a reach
    test then asserts on the share of draws that have a feature. Kept by the
    strategy's description (such as "histories()"), so the cases of one reach test
    draw once.
    """
    key = (repr(strategy), count)
    if key not in _drawn:
        _drawn[key] = _draw(strategy, count)
    return _drawn[key]


def _draw(strategy: st.SearchStrategy[T], count: int) -> List[T]:
    seen: List[T] = []

    @settings(max_examples=count, derandomize=True, database=None, deadline=None,
              suppress_health_check=list(HealthCheck))
    @given(strategy)
    def collect(value: T) -> None:
        seen.append(value)

    collect()
    return seen


def share(values: List[T], feature: Callable[[T], bool]) -> float:
    """The fraction of `values` that have `feature`."""
    return sum(1 for v in values if feature(v)) / len(values)
