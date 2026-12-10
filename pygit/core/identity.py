"""
Who made a commit, and when (DD Section 3.4): the author and committer identities and
the timestamp written into commit objects.
"""

from pathlib import Path
import re
import time
from typing import Dict, Optional, Tuple

from pygit.core.config import read_config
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


# What git trims from both ends of a name or an email ("crud"): control characters, the
# space, and , : ; < > " \ '. Not '.': "Ivan Jr." keeps its dot.
_CRUD = "".join(chr(c) for c in range(33)) + ",:;<>\"\\'"


def config_identity(repo_root: Path, global_config_path: Optional[Path] = None) -> Optional[Tuple[str, str]]:
    """
    user.name and user.email from the config files, read like git (pygit.core.config):
    ~/.pygitconfig, then .pygit/config, key by key, so the local file wins. As in git,
    the crud is trimmed from both ends; a name of crud only is refused, an email of crud
    only is the empty email. None if either key is missing or the name is empty: git
    would then read the system (the user's account name, the host name), pygit does not.
    """
    values: Dict[str, Optional[str]] = {}
    for path in (global_config_path or Path.home() / ".pygitconfig", repo_root / ".pygit" / "config"):
        if path.is_file():
            try:
                values.update(read_config(path))
            except OSError as e:
                raise IdentityError(f"cannot read config file '{path}': {e}") from e
    for key in ("user.name", "user.email"):
        if key in values and values[key] is None:  # a key alone: git refuses it as well
            raise IdentityError(f"missing value for '{key}'")
    name, email = values.get("user.name"), values.get("user.email")
    if not name or email is None:
        return None
    if not name.strip(_CRUD):
        raise IdentityError(f"name consists only of disallowed characters: {name}")
    return _checked(name.strip(_CRUD), email.strip(_CRUD))


def resolve_identity(
    repo_root: Path,
    author_override: Optional[str] = None,
    global_config_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    The author (name, email):
    1. author_override ('Name <email>', the --author flag);
    2. otherwise the config files (config_identity);
    3. otherwise IdentityError.
    As git does, the crud is trimmed from both ends of the name and the email. pygit
    reads no environment variable and no file of git's own (DD Section 3.4).
    """
    if author_override is not None:  # '' is given, and invalid; only None means not given
        match = _AUTHOR.fullmatch(author_override)
        name = match.group(1).strip(_CRUD) if match else ""
        email = match.group(2).strip(_CRUD) if match else ""
        if name and email:
            return _checked(name, email)
        raise IdentityError(f"Invalid author format '{author_override}'. Expected 'Name <email>'")

    identity = config_identity(repo_root, global_config_path)
    if identity is not None:
        return identity
    raise IdentityError(
        "Author identity unknown.\n"
        "Please configure your name and email in .pygit/config or ~/.pygitconfig:\n"
        "  [user]\n"
        "  name = Your Name\n"
        "  email = your@email.com\n"
        "Or pass --author \"Your Name <your@email.com>\""
    )


def resolve_committer(
    repo_root: Path,
    author: Tuple[str, str],
    global_config_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    The committer: the identity in the config files, as in git, so `commit --author`
    changes only the author. With none, the author: git refuses there ("Committer
    identity unknown"), pygit takes the identity the command was given.
    """
    return config_identity(repo_root, global_config_path) or author


def _checked(name: str, email: str) -> Tuple[str, str]:
    """The identity, if it can be written into a commit header. git drops '<', '>' and a
    line break inside a name or email (they would end a field or the header line);
    pygit refuses them rather than write another identity than the one given."""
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
