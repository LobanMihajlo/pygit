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



@pytest.mark.parametrize(("raw", "length"), [
    pytest.param(b"", 0, id="empty"),
    pytest.param("aé€😀".encode(), 10, id="valid_utf8"),
    pytest.param(b"ab\xffcd", 2, id="invalid_byte"),
    pytest.param(b"x\xe2\x82", 1, id="cut_character"),
    pytest.param(b"x\xc0\x80y", 1, id="overlong_form"),
    pytest.param(b"x\xed\xa0\x80y", 1, id="surrogate"),
    pytest.param(b"x\xf4\x90\x80\x80y", 1, id="beyond_u_10ffff"),
    pytest.param("x\ufffey".encode(), 1, id="u_fffe"),
    pytest.param("x\uffffy".encode(), 1, id="u_ffff"),
    pytest.param("x\U0001fffey".encode(), 6, id="u_1fffe_valid"),
    pytest.param("x\ufdd0y".encode(), 5, id="u_fdd0_valid"),
])
def test_utf8_prefix_length_reads_utf8_as_git_does(raw: bytes, length: int):
    """
    How much of raw git reads as UTF-8 where it cuts text (a hunk header's function
    context): strict UTF-8 except U+FFFE and U+FFFF; the noncharacters of other planes
    and U+FDD0..U+FDEF are UTF-8 there (checked against git diff).
    """
    assert names.utf8_prefix_length(raw) == length
