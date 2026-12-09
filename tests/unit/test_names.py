"""
Unit tests for pygit.names: how a name is quoted in diff output. The expected texts are
git's own, for files with these names.
"""

import pytest

from pygit import names


@pytest.mark.parametrize("name, quoted", [
    ("plain.txt", "plain.txt"),
    ("sp ace", "sp ace"),             # a space is printable: no quotes (diff adds a tab instead)
    ("tilde~", "tilde~"),             # the last printable byte, 0x7e
    ("файл", '"\\321\\204\\320\\260\\320\\271\\320\\273"'),  # each UTF-8 byte in octal
    ("bad\udcff", '"bad\\377"'),       # a byte that is not UTF-8
    ("del\x7f", '"del\\177"'),         # DEL, the first byte after the printable ones
    ("us\x1f", '"us\\037"'),           # the last control byte before the space
    ("esc\x1b", '"esc\\033"'),
    ("so\x0e", '"so\\016"'),           # the first control byte after \r
    ("bell\x07", '"bell\\a"'),
    ("bs\x08", '"bs\\b"'),
    ("t\tab", '"t\\tab"'),
    ("nl\nx", '"nl\\nx"'),
    ("vt\x0b", '"vt\\v"'),
    ("ff\x0c", '"ff\\f"'),
    ("cr\r", '"cr\\r"'),
    ('q"uote', '"q\\"uote"'),
    ("back\\slash", '"back\\\\slash"'),
    ("a/ü b", '"a/\\303\\274 b"'),     # a quoted name keeps its spaces as they are
])
def test_quote_writes_a_name_as_git_does_in_diff_output(name: str, quoted: str):
    assert names.quote(name) == quoted
