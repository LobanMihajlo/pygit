"""
Names as git stores them (DD Section 3.4): a branch name, a file path or a commit
message is bytes in git, and any bytes but the few git forbids are allowed, including
bytes that are not valid UTF-8. pygit holds such a name as a str: valid UTF-8 decodes
to its letters, and every other byte to a stand-in character ("surrogateescape", the
way Python itself reads file names and command-line arguments). Encoding the str gives
back the same bytes, so a name read from disk, from the command line or from git's
files is written back unchanged.

Every conversion between a name and its bytes goes through these two functions, so
no command can encode a name another way (e.g. as ASCII) and fail halfway, or write
other bytes than git would.
"""

from typing import Optional
import unicodedata


# The special characters of git's pathspecs: to git, a path holding a wildcard is a
# pattern, matched against every path, and '\' escapes the next character of one
# ('a\b' matches the file 'ab'). pygit reads no patterns (DD 3.5.4).
PATHSPEC_WILDCARDS = "*?[\\"


def is_pathspec_pattern(path: str) -> bool:
    """Whether git reads path as more than the name it spells: a glob (a wildcard or an
    escape), or "magic" (a leading ':', as in ':/f' from the root, ':!f' for all but f)."""
    return path.startswith(":") or any(c in path for c in PATHSPEC_WILDCARDS)


def to_bytes(name: str) -> bytes:
    return name.encode("utf-8", "surrogateescape")


def from_bytes(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


# The bytes git writes with a C escape when it quotes a name; any other byte it quotes
# is written in octal (\377).
_C_ESCAPES = {0x07: "a", 0x08: "b", 0x09: "t", 0x0A: "n", 0x0B: "v", 0x0C: "f", 0x0D: "r",
              0x22: '"', 0x5C: "\\"}


def quote(name: str) -> str:
    """
    A name as git prints it in diff output (git's default, core.quotePath): unchanged if
    every byte is printable ASCII other than '"' and '\\'; otherwise in double quotes,
    with a C escape (\\t, \\n, \\", \\\\) or an octal one (\\303\\274 for ü) for each such
    byte. Quoted, a name with a newline or a tab cannot break the line it is on, and
    one that is not UTF-8 is still printed as ASCII.
    """
    raw = to_bytes(name)
    if all(0x20 <= b < 0x7F and b not in _C_ESCAPES for b in raw):
        return name
    out = []
    for b in raw:
        if b in _C_ESCAPES:
            out.append("\\" + _C_ESCAPES[b])
        elif 0x20 <= b < 0x7F:
            out.append(chr(b))
        else:
            out.append(f"\\{b:03o}")
    return '"' + "".join(out) + '"'


def char_width(c: str) -> Optional[int]:
    """
    The columns one character takes in a terminal, as git counts them (its utf8_width):
    two for a wide letter (CJK, most emoji), none for a combining mark, a format
    character or a Hangul vowel or final consonant (they join the syllable before them),
    one for any other. None where git cannot measure: a control character, a byte that
    is not UTF-8 (see from_bytes), and U+FFFE and U+FFFF, which git does not read as UTF-8.
    """
    cp = ord(c)
    if cp < 0x20 or 0x7F <= cp < 0xA0 or 0xDC80 <= cp <= 0xDCFF or cp in (0xFFFE, 0xFFFF):
        return None
    if 0x1160 <= cp <= 0x11FF:
        return 0
    if cp == 0xAD:  # the soft hyphen is shown, though Unicode calls it a format character
        return 1
    if unicodedata.category(c) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(c) in ("W", "F"):
        return 2
    return 1


def utf8_prefix_length(raw: bytes) -> int:
    """
    How many leading bytes of raw are UTF-8 as git reads it where it measures or cuts
    text (its utf8.c): what Python's strict decoder accepts (no surrogates, overlong
    forms or code points past U+10FFFF), except U+FFFE and U+FFFF, which git does not
    read as UTF-8 (as in char_width). git's check of a new commit is stricter (see
    commit.utf8_like_git).
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        text = raw[:e.start].decode("utf-8")
    for i, ch in enumerate(text):
        if ch in "\ufffe\uffff":
            text = text[:i]
            break
    return len(text.encode("utf-8"))


def display_width(name: str) -> int:
    """
    The columns name takes in a terminal, as git counts them to align a listing
    (`branch -v`): char_width of each character, and one for a byte that is not UTF-8.
    """
    return sum(1 if (w := char_width(c)) is None else w for c in name)
