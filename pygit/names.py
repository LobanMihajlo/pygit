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

import unicodedata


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


def display_width(name: str) -> int:
    """
    The columns name takes in a terminal, as git counts them to align a listing
    (`branch -v`): two for a wide letter (CJK, most emoji), none for a combining mark
    or a format character, one for any other letter and for a byte that is not UTF-8.
    """
    width = 0
    for c in name:
        if 0xDC80 <= ord(c) <= 0xDCFF:  # a byte that is not UTF-8 (see from_bytes)
            width += 1
        elif unicodedata.category(c) in ("Mn", "Me", "Cf"):
            continue
        elif unicodedata.east_asian_width(c) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width
