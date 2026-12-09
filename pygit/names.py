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
