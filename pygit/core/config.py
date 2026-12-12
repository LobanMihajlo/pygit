"""
Config files in git's syntax (DD Section 3.4): `.pygit/config` and `~/.pygitconfig`,
read for the identity. The same file must give pygit the value git gives, or the commit
gets another author than git would write; so pygit reads what git reads and refuses
what git refuses ("bad config line N"), never a guess in between.

The syntax, as git reads it:
- `[section]`, or `[section "subsection"]` (in quotes, '\\' takes the next character as
  it is); section and key names are ASCII letters, digits and '-' (and '.' in a section
  name), compared without case. `[user "x"]` is the section user.x, not user.
- `key = value` on its own line or after a header; a key alone has no value (None),
  and only its line end may follow it (no comment).
  A key before any section is read as 'key', with no section.
- In a value: '#' or ';' outside quotes starts a comment; whitespace outside quotes is
  dropped at both ends, and inside kept as it is (a tab stays a tab); `"..."` keeps its
  text as it is; the escapes are \\t, \\n, \\b, \\\\ and \\" (any other is an error);
  '\\' at the end of a line joins the next line. A quote left open is an error.
- A value ends at a NUL byte (git uses it as a C string).
- '#' or ';' at the start of a line is a comment; "\\r\\n" is read as "\\n", and a UTF-8
  byte order mark at the start of the file is skipped.
"""

from pathlib import Path
from typing import Dict, Optional

from pygit import names
from pygit.errors import PygitError

_SPACE = b" \t\n\v\f\r"  # C's isspace, as git tests it
_ESCAPES = {ord("t"): ord("\t"), ord("n"): ord("\n"), ord("b"): ord("\b"), ord("\\"): ord("\\"), ord('"'): ord('"')}


class ConfigError(PygitError):
    """A config file git refuses too: no value is taken from it."""


def _is_letter(c: int) -> bool:
    return ord("a") <= c | 0x20 <= ord("z")  # | 0x20: the lower case of an ASCII letter


def _is_name_char(c: int) -> bool:
    return _is_letter(c) or ord("0") <= c <= ord("9") or c == ord("-")


def read_config(path: Path) -> Dict[str, Optional[str]]:
    """Every value of the file by 'section.key' or 'section.subsection.key' (section and
    key in lower case), as `git config --list` names them; a key given twice has its last
    value, as in git."""
    return _Reader(path).values()


class _Reader:
    def __init__(self, path: Path):
        self.path = path
        data = path.read_bytes().replace(b"\r\n", b"\n")
        self.data = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
        self.pos = 0
        self.line = 1

    def _bad(self) -> ConfigError:
        return ConfigError(f"bad config line {self.line} in file {self.path}")

    def _peek(self) -> int:
        """The next byte; the end of the file reads as a line end."""
        return self.data[self.pos] if self.pos < len(self.data) else ord("\n")

    def _next(self) -> int:
        c = self._peek()
        self.pos += 1
        return c

    def values(self) -> Dict[str, Optional[str]]:
        values: Dict[str, Optional[str]] = {}
        section = None
        while self.pos < len(self.data):
            c = self._next()
            if c == ord("\n"):
                self.line += 1
            elif c in _SPACE:
                continue
            elif c in b"#;":
                self._skip_comment()
            elif c == ord("["):
                section = self._section()
            elif _is_letter(c):
                key, value = self._key_and_value(c)
                values[key if section is None else f"{section}.{key}"] = value
            else:
                raise self._bad()
        return values

    def _skip_comment(self) -> None:
        while self._peek() != ord("\n"):
            self.pos += 1

    def _section(self) -> str:
        """The section after '[': 'name' or 'name.subsection'; the ']' is consumed."""
        start = self.pos
        while _is_name_char(self._peek()) or self._peek() == ord("."):
            self.pos += 1
        name = self.data[start:self.pos].decode("ascii").lower()
        c = self._next()
        if name and c == ord("]"):
            return name
        if not name or c not in b" \t":
            raise self._bad()
        while self._peek() in b" \t":
            self.pos += 1
        if self._next() != ord('"'):
            raise self._bad()
        sub = bytearray()
        while (c := self._next()) != ord('"'):
            if c == ord("\\"):
                c = self._next()
            if c == ord("\n"):
                raise self._bad()
            sub.append(c)
        if self._next() != ord("]"):  # nothing, not even a space, between '"' and ']'
            raise self._bad()
        return f"{name}.{names.from_bytes(bytes(sub))}"

    def _key_and_value(self, first: int) -> tuple[str, Optional[str]]:
        key = bytearray([first])
        while _is_name_char(self._peek()):
            key.append(self._next())
        while self._peek() in b" \t":
            self.pos += 1
        c = self._peek()
        if c == ord("\n"):
            # A key alone (true, for a yes/no key); the line end is read by the caller.
            # Only a line end may follow it: git refuses a comment there ('key ;c').
            value = None
        elif c == ord("="):
            self.pos += 1
            value = self._value()
        else:
            raise self._bad()
        return key.decode("ascii").lower(), value

    def _value(self) -> str:
        """The value after '=', up to and including its line end."""
        out = bytearray()
        quoted = comment = False
        trim_at = None  # where trailing whitespace outside quotes starts, if the value ends now
        while True:
            c = self._next()
            if c == ord("\n"):
                if quoted:
                    raise self._bad()
                self.line += 1
                # git keeps the value as a C string: it ends at the first NUL byte
                return names.from_bytes(bytes(out[:trim_at]).split(b"\0")[0])
            if comment:
                continue
            if c in _SPACE and not quoted:
                if out:  # whitespace before the value is dropped; inside it, kept as it is
                    trim_at = len(out) if trim_at is None else trim_at
                    out.append(c)
                continue
            if not quoted and c in b"#;":
                comment = True
                continue
            trim_at = None
            if c == ord("\\"):
                c = self._next()
                if c == ord("\n"):  # the value goes on on the next line
                    self.line += 1
                    continue
                if c not in _ESCAPES:
                    raise self._bad()
                out.append(_ESCAPES[c])
            elif c == ord('"'):
                quoted = not quoted
            else:
                out.append(c)
