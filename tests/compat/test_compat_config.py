"""
Config files read like git (DD Section 3.4): `read_config` must give every value that
`git config -f <file> --list` gives, under the same name, or refuse the file on the line
where git refuses it ("bad config line N"). The identity in a commit comes from these
values: a file read another way gives the commit another author than git would write.
"""

from pathlib import Path
import re
import subprocess

from hypothesis import example, given, settings, strategies as st
import pytest

from pygit.core.config import ConfigError, read_config


def _git_config(path: Path) -> dict[str, str | None] | int:
    """git's values by name (the last of a repeated key; None for a key alone), or the
    line it refuses."""
    res = subprocess.run(["git", "config", "-f", str(path), "--list", "-z"], capture_output=True)
    if res.returncode != 0:
        match = re.search(rb"bad config line (\d+)", res.stderr)
        assert match, res.stderr
        return int(match.group(1))
    values = {}
    for entry in res.stdout.split(b"\0")[:-1]:
        name, newline, value = entry.partition(b"\n")  # a key alone has no newline
        values[name.decode()] = value.decode("utf-8", "surrogateescape") if newline else None
    return values


def _pygit_config(path: Path) -> dict[str, str | None] | int:
    try:
        return read_config(path)
    except ConfigError as e:
        return int(re.search(r"bad config line (\d+)", str(e)).group(1))


def _assert_read_like_git(tmp_path: Path, text: bytes) -> None:
    path = tmp_path / "config"
    path.write_bytes(text)
    assert _pygit_config(path) == _git_config(path)


CONFIG_FILES = [
    pytest.param(b"[user]\n\tname = Ivan Petrenko\n\temail = ivan@example.com\n", id="plain"),
    pytest.param(b'[user]\nname = "Ivan Petrenko"\n', id="quoted_value_without_its_quotes"),
    pytest.param(b"[user]\nname = Ivan ; comment\nemail = e # comment\n", id="comments_after_values"),
    pytest.param(b'[user]\nname = "Ivan ; not # a comment"\n', id="comment_characters_in_quotes"),
    pytest.param(b"[User]\nNAME = Ivan\n", id="names_without_case"),
    pytest.param(b"[user]\nname=Ivan\n", id="no_spaces_around_equals"),
    pytest.param(b"[user]\nname =   Ivan \t  Petrenko   \n", id="whitespace_at_the_ends_dropped_inside_kept"),
    pytest.param(b'[user]\nname = " a  b "\n', id="whitespace_in_quotes_kept"),
    pytest.param(b'[user]\nname = "a" b "c"\n', id="quoted_and_bare_parts_joined"),
    pytest.param(b'[user]\nname = a\\"b\\\\c\\td\\ne\\bf\n', id="the_five_escapes"),
    pytest.param(b"[user]\nname = a\\qb\n", id="unknown_escape_refused"),
    pytest.param(b"[user]\nname = a\\ \n", id="escaped_space_refused"),
    pytest.param(b'[user]\nname = "open\n', id="open_quote_refused"),
    pytest.param(b"[user]\nname = a \\\n  b\n", id="continuation"),
    pytest.param(b'[user]\nname = "a\\\n  b"\n', id="continuation_in_quotes"),
    pytest.param(b"[user]\nname\nemail =\n", id="key_alone_and_empty_value"),
    pytest.param(b"[user]\nname = one\nname = two\n", id="last_value_wins"),
    pytest.param(b"[user] name = same line\n", id="key_after_the_header"),
    pytest.param(b'[user "x"]\nname = sub\n', id="subsection_is_not_user"),
    pytest.param(b'[User "X"]\nname = sub\n', id="subsection_keeps_its_case"),
    pytest.param(b'[user "a\\"b\\\\c\\d"]\nname = x\n', id="escapes_in_a_subsection"),
    pytest.param(b"[user.X]\nname = legacy\n", id="dotted_section"),
    pytest.param(b'[remote "origin"]\n\turl = x\n[branch "main"]\n\tremote = origin\n[user]\nname = y\n',
                 id="sections_git_writes_for_a_clone"),
    pytest.param(b"# top\n; top\n[user] ; c\nname = Ivan\n", id="comment_lines"),
    pytest.param(b"#abc\n[user]\n;x\nname = Ivan\n", id="comments_of_odd_length"),
    pytest.param(b"top = 1\n[user]\nname = x\n", id="key_before_any_section"),
    pytest.param(b"[user]\r\nname = Ivan\r\n", id="crlf_line_ends"),
    pytest.param(b"[user]\nname = a\rb\n", id="lone_cr_is_whitespace"),
    pytest.param(b"\xef\xbb\xbf[user]\nname = Ivan\n", id="byte_order_mark"),
    pytest.param(b"[user]\nname = \xff\xfe\n", id="value_that_is_not_utf8"),
    pytest.param(b"[user]\nname = x", id="no_line_end_at_the_end"),
    pytest.param(b'[user]\nname = x\0y z\nemail = "a\0b" c\n', id="value_ends_at_a_nul"),
    pytest.param(b"[ user ]\nname = x\n", id="space_in_brackets_refused"),
    pytest.param(b"[]\nname = x\n", id="empty_section_refused"),
    pytest.param(b"[user\nname = x\n", id="unclosed_header_refused"),
    pytest.param(b'[user "x]\nname = x\n', id="unclosed_subsection_refused"),
    pytest.param(b'[user "x" ]\nname = x\n', id="space_before_closing_bracket_refused"),
    pytest.param(b"[user]\nna_me = x\n", id="underscore_in_key_refused"),
    pytest.param(b"[user]\n1name = x\n", id="key_starting_with_a_digit_refused"),
    pytest.param(b"[user]\nXname = aXb\n[userX]\nname = X\n", id="capital_x_in_names_and_values"),
    pytest.param(b"[size09]\nzip0 = 9\n[Zz9]\nZ0 = z\n", id="z_0_and_9_in_names"),
    pytest.param(b'[user   "x"]\nname = s\n[user  "y"]\nname = t\n', id="several_spaces_before_a_subsection"),
    pytest.param(b"[user]\nname X= v\n", id="letter_before_equals_refused"),
    pytest.param(b"[user]\nname X\n", id="second_word_after_a_key_refused"),
    pytest.param(b"[user]\nname ;c\n", id="semicolon_comment_after_a_key_alone_refused"),
    pytest.param(b"[user]\nname#c\n", id="hash_comment_after_a_key_alone_refused"),
    pytest.param(b'[user X"x"]\nname = v\n', id="letter_before_a_subsection_refused"),
    pytest.param(b'[user;"x"]\nname = v\n', id="punctuation_before_a_subsection_refused"),
    pytest.param(b"[user]\n@name = x\n", id="key_starting_with_at_refused"),
    pytest.param(b"[user]\n`name = x\n", id="key_starting_with_backquote_refused"),
    pytest.param(b"[user]\nname = x\n\n\n[core\n", id="line_number_counts_every_line"),
    pytest.param(b"[user]\nname = a \\\n b\n[x\n", id="line_number_counts_continued_lines"),
]


@pytest.mark.parametrize("text", CONFIG_FILES)
def test_config_file_is_read_like_git(tmp_path: Path, text: bytes):
    _assert_read_like_git(tmp_path, text)


# Generated files: lines drawn from pieces that hit every rule above, joined into
# combinations no hand-written case has. A file draws about 20 pieces; one that breaks
# it (git refuses the file) is drawn one time in 64, so about a quarter of the files are
# refused, and most of the others define user.name.
HEADERS = ([b"[user]", b"[User]", b'[user "x"]', b'[User "X"]', b'[user "a\\"b"]', b"[user.x]", b"[core]", b"[us-er]",
            b"[user] name = h"],
           [b"[ user ]", b"[]", b"[user", b'[user "x" ]'])
KEYS = ([b"name", b"NAME", b"name", b"email", b"my-name"], [b"na_me", b"1name"])
EQUALS = [b" = ", b"=", b" \t=  ", b""]
VALUE_PIECES = ([b"Ivan", b" ", b"\t", b'" q ; t "', b"a b", b"\\t", b"\\n", b"\\\\", b'\\"', b";c", b"#c",
                 b"\\\n", b"\xff", b"\r", b"\0"],
                [b"\\q", b'"'])  # an unknown escape; a quote that may be left open
LINE_ENDS = [b"\n", b"\r\n"]


def _mostly(draw, pieces: tuple[list[bytes], list[bytes]]) -> bytes:
    good, bad = pieces
    return draw(st.sampled_from(bad if draw(st.integers(0, 63)) == 0 else good))


@st.composite
def config_files(draw) -> bytes:
    lines = [_mostly(draw, HEADERS) + b"\n"]  # most keys then have a section
    for _ in range(draw(st.integers(0, 6))):
        kind = draw(st.sampled_from(["header", "key", "key", "key", "comment", "blank"]))
        if kind == "header":
            line = _mostly(draw, HEADERS)
        elif kind == "key":
            value = b"".join(_mostly(draw, VALUE_PIECES) for _ in range(draw(st.integers(0, 5))))
            equals = draw(st.sampled_from(EQUALS))
            line = _mostly(draw, KEYS) + equals + (value if equals else b"")
        elif kind == "comment":
            line = draw(st.sampled_from([b"# c", b"; c", b"  # c", b"#c"]))
        else:
            line = b""
        lines.append(line + draw(st.sampled_from(LINE_ENDS)))
    return b"".join(lines)


@settings(max_examples=400, deadline=None)
@given(text=config_files())
@example(text=b'[user]\nname = "a" \\\n "b"\n')
@example(text=b"[user]\nname = ;c\\q\\\nIvan;c\n")  # a comment ends at its line: then 'key;c'
def test_generated_config_file_is_read_like_git(tmp_path_factory, text: bytes):
    _assert_read_like_git(tmp_path_factory.mktemp("config"), text)
