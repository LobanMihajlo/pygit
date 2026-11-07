"""
Unit tests for reference management, identity, and timestamp resolution (DD Section 2.4 & 3.4).
"""

from pathlib import Path
import time
import pytest

from pygit.cli import main
from pygit.core.refs import (
    ConcurrencyError,
    IdentityError,
    RefError,
    get_head,
    resolve_identity,
    resolve_ref,
    resolve_timestamp,
    update_head,
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo_dir = tmp_path / "repo"
    res = main(["init", str(repo_dir)])
    assert res == 0
    return repo_dir


def test_get_head_unborn_branch(repo: Path):
    branch_name, commit_sha = get_head(repo)
    assert branch_name == "main"
    assert commit_sha is None


def test_get_head_existing_branch(repo: Path):
    target_ref = repo / ".pygit" / "refs" / "heads" / "main"
    dummy_sha = "a" * 40
    target_ref.write_text(f"{dummy_sha}\n")

    branch_name, commit_sha = get_head(repo)
    assert branch_name == "main"
    assert commit_sha == dummy_sha


def test_get_head_detached(repo: Path):
    head_file = repo / ".pygit" / "HEAD"
    dummy_sha = "b" * 40
    head_file.write_text(f"{dummy_sha}\n")

    branch_name, commit_sha = get_head(repo)
    assert branch_name is None
    assert commit_sha == dummy_sha


def test_update_head_initial_commit(repo: Path):
    dummy_sha = "c" * 40
    update_head(repo, dummy_sha, expected_old_sha=None)

    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    assert ref_file.is_file()
    assert ref_file.read_text().strip() == dummy_sha


def test_update_head_advance_branch(repo: Path):
    sha1 = "1" * 40
    sha2 = "2" * 40

    update_head(repo, sha1, expected_old_sha=None)
    update_head(repo, sha2, expected_old_sha=sha1)

    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    assert ref_file.read_text().strip() == sha2


def test_update_head_concurrency_conflict(repo: Path):
    sha1 = "1" * 40
    sha2 = "2" * 40
    wrong_old = "9" * 40

    update_head(repo, sha1, expected_old_sha=None)

    with pytest.raises(ConcurrencyError, match="concurrently modified"):
        update_head(repo, sha2, expected_old_sha=wrong_old)


def test_update_head_detached(repo: Path):
    sha1 = "1" * 40
    sha2 = "2" * 40

    # Set detached HEAD
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    update_head(repo, sha2, expected_old_sha=sha1)
    assert (repo / ".pygit" / "HEAD").read_text().strip() == sha2


def test_resolve_ref(repo: Path):
    dummy_sha = "d" * 40
    (repo / ".pygit" / "refs" / "heads" / "main").write_text(f"{dummy_sha}\n")

    assert resolve_ref(repo, "HEAD") == dummy_sha
    assert resolve_ref(repo, "main") == dummy_sha
    assert resolve_ref(repo, "refs/heads/main") == dummy_sha
    assert resolve_ref(repo, dummy_sha) == dummy_sha
    assert resolve_ref(repo, "nonexistent") is None


def test_resolve_identity_cli_flag(repo: Path):
    name, email = resolve_identity(repo, author_override="Alice Smith <alice@example.com>")
    assert name == "Alice Smith"
    assert email == "alice@example.com"


def test_resolve_identity_invalid_cli_flag(repo: Path):
    with pytest.raises(IdentityError, match="Invalid author format"):
        resolve_identity(repo, author_override="Alice Without Email")


def test_resolve_identity_local_config(repo: Path):
    config_file = repo / ".pygit" / "config"
    config_file.write_text("[user]\nname = Local User\nemail = local@pygit.org\n")

    name, email = resolve_identity(repo)
    assert name == "Local User"
    assert email == "local@pygit.org"


def test_resolve_identity_global_config(repo: Path, tmp_path: Path):
    global_cfg = tmp_path / "global.config"
    global_cfg.write_text("[user]\nname = Global User\nemail = global@pygit.org\n")

    name, email = resolve_identity(repo, global_config_path=global_cfg)
    assert name == "Global User"
    assert email == "global@pygit.org"


def test_resolve_identity_local_overrides_global(repo: Path, tmp_path: Path):
    global_cfg = tmp_path / "global.config"
    global_cfg.write_text("[user]\nname = Global User\nemail = global@pygit.org\n")

    local_cfg = repo / ".pygit" / "config"
    local_cfg.write_text("[user]\nname = Local User\nemail = local@pygit.org\n")

    name, email = resolve_identity(repo, global_config_path=global_cfg)
    assert name == "Local User"
    assert email == "local@pygit.org"


def test_resolve_identity_missing_fails(repo: Path, tmp_path: Path):
    nonexistent_global = tmp_path / "nonexistent.config"
    with pytest.raises(IdentityError, match="Author identity unknown"):
        resolve_identity(repo, global_config_path=nonexistent_global)


def test_resolve_timestamp_date_override():
    epoch, tz = resolve_timestamp("1700000000 +0200")
    assert epoch == 1700000000
    assert tz == "+0200"

    epoch2, tz2 = resolve_timestamp("1700000000")
    assert epoch2 == 1700000000
    assert tz2.startswith(("+", "-"))


def test_resolve_timestamp_invalid():
    with pytest.raises(ValueError, match="Invalid date format"):
        resolve_timestamp("invalid-date-string")


def test_resolve_timestamp_default():
    before = int(time.time())
    epoch, tz = resolve_timestamp()
    after = int(time.time())

    assert before <= epoch <= after
    assert len(tz) == 5
    assert tz[0] in "+-"
