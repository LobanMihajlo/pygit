"""
Unit tests for the commit identity and timestamp (DD Section 3.4): the --author flag,
.pygit/config and ~/.pygitconfig, and the --date forms.
"""

import os
from pathlib import Path
import re
import time

import pytest

from pygit.core.config import ConfigError
from pygit.core.identity import IdentityError, InvalidDateError, resolve_identity, resolve_timestamp


@pytest.mark.parametrize(("flag", "expected"), [
    pytest.param("Alice Smith <alice@example.com>", ("Alice Smith", "alice@example.com"), id="plain"),
    pytest.param("  A  <  a@x  >  ", ("A", "a@x"), id="spaces_trimmed"),
])
def test_author_flag_gives_name_and_email(repo: Path, flag: str, expected: tuple[str, str]):
    assert resolve_identity(repo, author_override=flag) == expected


@pytest.mark.parametrize("flag", [
    pytest.param("Alice Without Email", id="no_email"),
    pytest.param("   <a@x>", id="blank_name"),
    pytest.param("A < >", id="blank_email"),
    pytest.param("A <a@x> trailing", id="text_after_email"),
    pytest.param("", id="empty_is_given_not_absent"),
])
def test_author_flag_in_another_form_is_refused(repo: Path, flag: str):
    with pytest.raises(IdentityError, match=f"^Invalid author format '{re.escape(flag)}'. Expected 'Name <email>'$"):
        resolve_identity(repo, author_override=flag)


_UNSAFE = "a name or email cannot contain '<', '>' or a line break"


@pytest.mark.parametrize(("flag", "name", "email"), [
    pytest.param("A\nB <a@x>", "A\nB", "a@x", id="line_break_in_name"),
    pytest.param("A <a\n@x>", "A", "a\n@x", id="line_break_in_email"),
])
def test_author_flag_with_a_line_break_is_refused(repo: Path, flag: str, name: str, email: str):
    """It would start a new line in the commit header (git fsck rejects the commit)."""
    with pytest.raises(IdentityError, match=f"^{re.escape(f'Invalid identity {name!r} <{email!r}>: {_UNSAFE}')}$"):
        resolve_identity(repo, author_override=flag)


@pytest.mark.parametrize(("content", "name", "email"), [
    pytest.param("[user]\nname = A\\nB\nemail = a@x\n", "A\nB", "a@x", id="escaped_line_break_in_name"),
    pytest.param("[user]\nname = A <x>\nemail = a@x\n", "A <x", "a@x", id="angle_bracket_in_name"),  # '>' is crud
])
def test_config_identity_that_cannot_go_in_a_header_is_refused(
        repo: Path, tmp_path: Path, content: str, name: str, email: str):
    (repo / ".pygit" / "config").write_text(content)

    with pytest.raises(IdentityError, match=f"^{re.escape(f'Invalid identity {name!r} <{email!r}>: {_UNSAFE}')}$"):
        resolve_identity(repo, global_config_path=tmp_path / "none")


def test_identity_from_local_config(repo: Path, tmp_path: Path):
    (repo / ".pygit" / "config").write_text("[user]\nname = Local User\nemail = local@pygit.org\n")

    assert resolve_identity(repo, global_config_path=tmp_path / "none") == ("Local User", "local@pygit.org")


def test_identity_from_global_config(repo: Path, tmp_path: Path):
    global_cfg = tmp_path / "global.config"
    global_cfg.write_text("[user]\nname = Global User\nemail = global@pygit.org\n")

    assert resolve_identity(repo, global_config_path=global_cfg) == ("Global User", "global@pygit.org")


def test_local_config_overrides_global(repo: Path, tmp_path: Path):
    global_cfg = tmp_path / "global.config"
    global_cfg.write_text("[user]\nname = Global User\nemail = global@pygit.org\n")
    (repo / ".pygit" / "config").write_text("[user]\nname = Local User\nemail = local@pygit.org\n")

    assert resolve_identity(repo, global_config_path=global_cfg) == ("Local User", "local@pygit.org")


@pytest.mark.parametrize(("content", "expected"), [
    pytest.param("[core]\n\tbare = false\n[user]\n\tname = A\n\temail = a@x\n", ("A", "a@x"),
                 id="indented_as_git_config_writes"),
    pytest.param("[user]\nname = First\nemail = a@x\nname = Second\n", ("Second", "a@x"),
                 id="repeated_key_last_wins"),  # git config --add writes this
    pytest.param("[user]\nname = First\nemail = a@x\n[core]\nbare = false\n[user]\nname = Second\n",
                 ("Second", "a@x"), id="repeated_section_last_wins"),
])
def test_config_shapes_git_accepts_are_read(repo: Path, tmp_path: Path, content: str, expected: tuple[str, str]):
    """Not an error: a repeated key or section is valid, and the last value wins."""
    (repo / ".pygit" / "config").write_text(content)

    assert resolve_identity(repo, global_config_path=tmp_path / "none") == expected


def test_no_identity_anywhere_is_an_error(repo: Path, tmp_path: Path):
    with pytest.raises(IdentityError, match="^Author identity unknown"):
        resolve_identity(repo, global_config_path=tmp_path / "nonexistent.config")


@pytest.mark.parametrize(("content", "line"), [
    pytest.param(b"[user\nname = A\nemail = a@x\n", 1, id="unclosed_section"),
    pytest.param(b"[user]\nname = A\nemail = \"a@x\n", 3, id="open_quote"),
    pytest.param(b"[user]\nname = A\\q\nemail = a@x\n", 2, id="unknown_escape"),
])
def test_bad_global_config_is_an_error_not_a_missing_identity(repo: Path, tmp_path: Path, content: bytes, line: int):
    """A file that holds an identity pygit cannot read must not turn into 'identity
    unknown' (or, with a valid local file, into silently using another identity)."""
    global_cfg = tmp_path / "global.config"
    global_cfg.write_bytes(content)

    with pytest.raises(ConfigError, match=f"^bad config line {line} in file {re.escape(str(global_cfg))}$"):
        resolve_identity(repo, global_config_path=global_cfg)


def test_key_before_any_section_is_not_the_identity(repo: Path, tmp_path: Path):
    """git reads 'name' before any [user] header as the key 'name', not user.name."""
    global_cfg = tmp_path / "global.config"
    global_cfg.write_bytes(b"name = A\nemail = a@x\n")

    with pytest.raises(IdentityError, match="^Author identity unknown"):
        resolve_identity(repo, global_config_path=global_cfg)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_unreadable_global_config_is_an_error(repo: Path, tmp_path: Path):
    global_cfg = tmp_path / "global.config"
    global_cfg.write_text("[user]\nname = A\nemail = a@x\n")
    global_cfg.chmod(0)
    try:
        with pytest.raises(IdentityError, match=f"^cannot read config file '{re.escape(str(global_cfg))}': "):
            resolve_identity(repo, global_config_path=global_cfg)
    finally:
        global_cfg.chmod(0o644)


def test_bad_local_config_is_an_error_even_with_a_good_global_one(repo: Path, tmp_path: Path):
    global_cfg = tmp_path / "global.config"
    global_cfg.write_text("[user]\nname = Global User\nemail = global@pygit.org\n")
    local_cfg = repo / ".pygit" / "config"
    local_cfg.write_text("[user\nname = Local User\n")
    try:
        with pytest.raises(ConfigError, match=f"^bad config line 1 in file {re.escape(str(local_cfg))}$"):
            resolve_identity(repo, global_config_path=global_cfg)
    finally:
        local_cfg.unlink()  # git fsck (run on every test repo) refuses a bad config


@pytest.mark.parametrize(("date", "expected"), [
    pytest.param("1700000000 +0200", (1700000000, "+0200"), id="epoch_and_offset"),
    pytest.param(" 1700000000   -0130 ", (1700000000, "-0130"), id="extra_spaces"),
    pytest.param("0 +0000", (0, "+0000"), id="epoch_zero"),
    pytest.param("9223372036854775807 +0000", (2**63 - 1, "+0000"), id="largest_epoch_git_fsck_accepts"),
    pytest.param("1700000000 +2359", (1700000000, "+2359"), id="largest_offset"),
    pytest.param("1700000000 -2359", (1700000000, "-2359"), id="smallest_offset"),
    pytest.param("60 -0001", (60, "-0001"), id="local_time_exactly_1970"),
])
def test_date_flag_gives_epoch_and_offset(date: str, expected: tuple[int, str]):
    assert resolve_timestamp(date) == expected


@pytest.mark.parametrize("date", [
    pytest.param("invalid-date-string", id="not_a_number"),
    pytest.param("1700000000 +2", id="short_offset"),
    pytest.param("1700000000 EET", id="zone_name"),
    pytest.param("1700000000 +02:00", id="offset_with_colon"),
    pytest.param("1700000000 +12345", id="long_offset"),
    pytest.param("1700000000 0200", id="offset_without_sign"),  # git fsck: bad time zone
    pytest.param("1700000000 +0200 extra", id="text_after_offset"),
    pytest.param("-5 +0000", id="negative_epoch"),  # git fsck: bad date
    pytest.param("+5 +0000", id="signed_epoch"),
    pytest.param("1_700_000_000 +0000", id="underscores_in_epoch"),
    pytest.param("١٧٠٠٠٠٠٠٠٠ +0000", id="non_ascii_digits_in_epoch"),
    pytest.param("1700000000 +٠٢٠٠", id="non_ascii_digits_in_offset"),  # git fsck: bad time zone
    pytest.param("", id="empty_is_given_not_absent"),
])
def test_date_flag_in_another_form_is_refused(date: str):
    with pytest.raises(InvalidDateError, match=f"^Invalid date format '{re.escape(date)}'. Expected "):
        resolve_timestamp(date)


# Well formed, but out of range: git fsck rejects the first two (badDateOverflow,
# badTimezone), and git log cannot show the last (a local time before 1970).
@pytest.mark.parametrize(("date", "reason"), [
    pytest.param("9223372036854775808 +0000", "the time is after 9223372036854775807 (2^63 - 1)", id="epoch_2^63"),
    pytest.param("18446744073709551616 +0000", "the time is after 9223372036854775807 (2^63 - 1)", id="epoch_2^64"),
    pytest.param("9223372036854775808", "the time is after 9223372036854775807 (2^63 - 1)", id="epoch_2^63_no_zone"),
    pytest.param("1700000000 +2400", "time zone +2400 is out of range (hours 00-23, minutes 00-59)", id="24_hours"),
    pytest.param("1700000000 -2400", "time zone -2400 is out of range (hours 00-23, minutes 00-59)", id="minus_24_hours"),
    pytest.param("1700000000 +0060", "time zone +0060 is out of range (hours 00-23, minutes 00-59)", id="60_minutes"),
    pytest.param("59 -0001", "it is before 1970-01-01 00:00:00 in its time zone", id="local_time_before_1970"),
])
def test_date_flag_out_of_range_is_refused(date: str, reason: str):
    with pytest.raises(InvalidDateError, match=f"^{re.escape(f'Invalid date {date!r}: {reason}')}$"):
        resolve_timestamp(date)


@pytest.fixture
def local_zone(monkeypatch: pytest.MonkeyPatch):
    """Set the local time zone (TZ) for the test; the real one is back afterwards."""
    def set_zone(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield set_zone
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def kyiv_time(local_zone):
    local_zone("Europe/Kyiv")


@pytest.mark.parametrize(("epoch", "offset"), [
    pytest.param(1690000000, "+0300", id="summer_time"),  # 2023-07-22
    pytest.param(1700000000, "+0200", id="winter_time"),  # 2023-11-14
])
def test_date_without_offset_takes_the_local_offset_of_that_moment(kyiv_time, epoch: int, offset: str):
    """The offset belongs to the date given, not to the moment the command runs (git
    does the same), so the commit SHA does not depend on the season it was made in."""
    assert resolve_timestamp(str(epoch)) == (epoch, offset)


def test_date_without_offset_before_1970_in_the_local_zone_is_refused(local_zone):
    """The local offset counts like a given one: 0 in New York is 1969-12-31 19:00."""
    local_zone("America/New_York")
    with pytest.raises(InvalidDateError, match="^Invalid date '0': it is before 1970-01-01 00:00:00 in its time zone$"):
        resolve_timestamp("0")


def test_no_date_flag_uses_the_clock():
    before = int(time.time())
    epoch, tz = resolve_timestamp()
    after = int(time.time())

    assert before <= epoch <= after
    assert re.fullmatch(r"[+-][0-9]{4}", tz)
