"""
Who made a commit, and when (DD Section 3.4): the author identity and the timestamp
written into commit objects.
"""

import configparser
from pathlib import Path
import re
import time
from typing import Optional, Tuple

from pygit.errors import PygitError

# Timezone offset as git writes it in commit headers: sign and four ASCII digits.
# [0-9], not \d: \d also matches non-ASCII digits, which git fsck rejects as a bad time zone.
TZ_OFFSET = r"[+-][0-9]{4}"

_AUTHOR = re.compile(r"\s*([^<]+?)\s*<\s*([^>]+?)\s*>\s*")
# Written into the commit header as "name <email>": '<' or '>' would end a field early
# and a line break would start a new header line; git fsck rejects such a commit.
_UNSAFE_IN_IDENTITY = re.compile(r"[<>\n]")
# '<epoch>' or '<epoch> <tz>'. No sign on the epoch: git fsck rejects a negative date.
_DATE = re.compile(rf"([0-9]+)(?:\s+({TZ_OFFSET}))?")
# git fsck rejects a later time (badDateOverflow): git keeps dates in a signed 64-bit integer.
MAX_EPOCH = 2**63 - 1


def offset_seconds(tz: str) -> int:
    """A '+-HHMM' offset in seconds, for any HH and MM (another tool can write +2400)."""
    sign = -1 if tz[0] == "-" else 1
    return sign * (int(tz[1:3]) * 3600 + int(tz[3:5]) * 60)


class IdentityError(PygitError):
    """The author identity cannot be resolved from the flag or the config files."""
    pass


class InvalidDateError(PygitError):
    """A --date value is not '<epoch>' or '<epoch> <[+-]HHMM>', or out of range."""
    pass


def resolve_identity(
    repo_root: Path,
    author_override: Optional[str] = None,
    global_config_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    Resolve (name, email) for commit metadata strictly according to:
    1. author_override argument ('Name <email>')
    2. .pygit/config in repository root ([user] section)
    3. ~/.pygitconfig in user home directory ([user] section)
    4. Raises IdentityError if unresolved.

    Zero dependency on environment variables or external Git configuration.
    Config files are plain INI (Python's configparser), not git's config syntax: quoting,
    inline comments and case-insensitive section names are not supported. A config file
    that exists but cannot be read or parsed is an error, not "no identity".
    """
    if author_override is not None:  # '' is given, and invalid; only None means not given
        match = _AUTHOR.fullmatch(author_override)
        if match and match.group(1).strip() and match.group(2).strip():
            return _checked(match.group(1).strip(), match.group(2).strip())
        raise IdentityError(f"Invalid author format '{author_override}'. Expected 'Name <email>'")

    local_cfg = repo_root / ".pygit" / "config"
    global_cfg = global_config_path or (Path.home() / ".pygitconfig")
    # Not strict: like git, a repeated key or section is allowed and the last value wins.
    # The local file is read last, so it overrides the global one.
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    for path in (global_cfg, local_cfg):
        if not path.is_file():
            continue
        try:
            with open(path, encoding="utf-8") as f:
                cp.read_file(f, source=str(path))
        except (OSError, UnicodeDecodeError, configparser.Error) as e:
            raise IdentityError(f"bad config file '{path}': {e}") from e

    name = cp.get("user", "name", fallback="").strip()
    email = cp.get("user", "email", fallback="").strip()
    if name and email:
        return _checked(name, email)
    raise IdentityError(
        "Author identity unknown.\n"
        "Please configure your name and email in .pygit/config or ~/.pygitconfig:\n"
        "  [user]\n"
        "  name = Your Name\n"
        "  email = your@email.com\n"
        "Or pass --author \"Your Name <your@email.com>\""
    )


def _checked(name: str, email: str) -> Tuple[str, str]:
    """The identity, if it can be written into a commit header (from the flag or a
    config file: a config value can span lines)."""
    if _UNSAFE_IN_IDENTITY.search(name) or _UNSAFE_IN_IDENTITY.search(email):
        raise IdentityError(
            f"Invalid identity {name!r} <{email!r}>: a name or email cannot contain '<', '>' or a line break"
        )
    return name, email


def _local_offset(epoch: int) -> str:
    """The local timezone offset in force at `epoch` (it differs across DST), as git
    uses for a date given without a timezone."""
    tz = time.strftime("%z", time.localtime(epoch))
    return tz if re.fullmatch(TZ_OFFSET, tz) else "+0000"


def resolve_timestamp(date_override: Optional[str] = None) -> Tuple[int, str]:
    """
    Resolve (epoch_seconds, timezone_offset) for commit metadata.
    1. date_override: "1700000000 +0000", or "1700000000" with the local offset of that moment.
    2. Otherwise the system clock and the current local offset.
    """
    if date_override is None:  # '' is given, and invalid; only None means not given
        epoch = int(time.time())
        return epoch, _local_offset(epoch)
    match = _DATE.fullmatch(date_override.strip())
    if match is None:
        raise InvalidDateError(
            f"Invalid date format '{date_override}'. Expected '<epoch> <tz_offset>' with timezone '[+-]HHMM' or '<epoch>'"
        )
    # The range (DD Section 3.4): what git fsck accepts, and git log can show.
    epoch = int(match.group(1))
    if epoch > MAX_EPOCH:  # checked first: the local offset of a later time cannot be computed
        raise InvalidDateError(f"Invalid date '{date_override}': the time is after {MAX_EPOCH} (2^63 - 1)")
    tz = match.group(2) or _local_offset(epoch)
    if int(tz[1:3]) > 23 or int(tz[3:5]) > 59:  # git fsck: badTimezone
        raise InvalidDateError(
            f"Invalid date '{date_override}': time zone {tz} is out of range (hours 00-23, minutes 00-59)")
    if epoch + offset_seconds(tz) < 0:  # git log stops at such a commit: "Timestamp before Unix epoch"
        raise InvalidDateError(f"Invalid date '{date_override}': it is before 1970-01-01 00:00:00 in its time zone")
    return epoch, tz
