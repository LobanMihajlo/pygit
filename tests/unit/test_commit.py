"""
Unit tests for Commit model, serialization, and 'pygit commit' CLI command (DD Section 2.4 & 3.4).
"""

from pathlib import Path
import pytest

from pygit.cli import main
from pygit.core.commit import Commit, CommitCorruptError, parse_commit, serialize_commit
from pygit.core.refs import get_head
from pygit.storage.objects import read_object


def test_commit_object_roundtrip():
    orig = Commit(
        tree_sha="11" * 20,
        author_name="Alice Smith",
        author_email="alice@example.com",
        author_time=1700000000,
        author_tz="+0200",
        committer_name="Alice Smith",
        committer_email="alice@example.com",
        committer_time=1700000000,
        committer_tz="+0200",
        message="feat: initial commit\n\nDetailed body explanation.\n",
        parent_shas=["22" * 20],
    )

    serialized = serialize_commit(orig)
    assert b"tree " + ("11" * 20).encode() in serialized
    assert b"parent " + ("22" * 20).encode() in serialized
    assert b"author Alice Smith <alice@example.com> 1700000000 +0200" in serialized
    assert b"\n\nfeat: initial commit\n" in serialized

    parsed = parse_commit(serialized)
    assert parsed.tree_sha == orig.tree_sha
    assert parsed.parent_shas == orig.parent_shas
    assert parsed.author_name == orig.author_name
    assert parsed.author_email == orig.author_email
    assert parsed.author_time == orig.author_time
    assert parsed.author_tz == orig.author_tz
    assert parsed.committer_name == orig.committer_name
    assert parsed.committer_email == orig.committer_email
    assert parsed.committer_time == orig.committer_time
    assert parsed.committer_tz == orig.committer_tz
    assert parsed.message == orig.message


def test_commit_object_multiple_parents():
    commit = Commit(
        tree_sha="aa" * 20,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=100,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=100,
        committer_tz="+0000",
        message="Merge branch 'feat'",
        parent_shas=["bb" * 20, "cc" * 20],
    )

    serialized = serialize_commit(commit)
    parsed = parse_commit(serialized)
    assert parsed.parent_shas == ["bb" * 20, "cc" * 20]


def test_parse_commit_corrupt():
    # Missing header-message delimiter
    with pytest.raises(CommitCorruptError, match="missing header-message delimiter"):
        parse_commit(b"tree 123456\nauthor User <u@ex> 0 +0000\ncommitter User <u@ex> 0 +0000")

    # Missing tree header
    with pytest.raises(CommitCorruptError, match="missing mandatory 'tree' header"):
        parse_commit(b"author User <u@ex> 0 +0000\ncommitter User <u@ex> 0 +0000\n\nmessage")

    # Missing author header
    with pytest.raises(CommitCorruptError, match="missing mandatory 'author' header"):
        parse_commit(b"tree " + (b"0" * 40) + b"\ncommitter User <u@ex> 0 +0000\n\nmessage")


def test_commit_command_initial_commit(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "hello.txt").write_bytes(b"hello world\n")
    assert main(["add", "hello.txt"]) == 0

    res = main([
        "commit",
        "-m", "feat: initial commit",
        "--author", "Developer <dev@pygit.org>",
        "--date", "1700000000 +0000",
    ])
    assert res == 0

    captured = capsys.readouterr()
    assert "[main (root-commit) " in captured.out
    assert "feat: initial commit" in captured.out

    branch_name, commit_sha = get_head(repo)
    assert branch_name == "main"
    assert commit_sha is not None

    obj_type, payload = read_object(repo, commit_sha)
    assert obj_type == "commit"

    parsed = parse_commit(payload)
    assert parsed.parent_shas == []
    assert parsed.author_name == "Developer"
    assert parsed.author_email == "dev@pygit.org"
    assert parsed.author_time == 1700000000
    assert parsed.author_tz == "+0000"
    assert parsed.message == "feat: initial commit\n"


def test_commit_command_child_commit(repo: Path):
    # Commit 1
    (repo / "file1.txt").write_bytes(b"first\n")
    main(["add", "file1.txt"])
    main(["commit", "-m", "first", "--author", "Dev <dev@ex.com>"])
    _, first_sha = get_head(repo)

    # Commit 2
    (repo / "file2.txt").write_bytes(b"second\n")
    main(["add", "file2.txt"])
    res = main(["commit", "-m", "second", "--author", "Dev <dev@ex.com>"])
    assert res == 0

    _, second_sha = get_head(repo)
    assert first_sha != second_sha

    _, payload = read_object(repo, second_sha)
    second_commit = parse_commit(payload)
    assert second_commit.parent_shas == [first_sha]


def test_commit_command_nothing_to_commit_clean(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "file.txt").write_bytes(b"content\n")
    main(["add", "file.txt"])
    main(["commit", "-m", "init", "--author", "Dev <dev@ex.com>"])

    # Try committing again without changes
    res = main(["commit", "-m", "again", "--author", "Dev <dev@ex.com>"])
    assert res == 1

    captured = capsys.readouterr()
    assert "nothing to commit, working tree clean" in captured.out


def test_commit_command_empty_index_initial(repo: Path, capsys: pytest.CaptureFixture):
    res = main(["commit", "-m", "empty", "--author", "Dev <dev@ex.com>"])
    assert res == 1

    captured = capsys.readouterr()
    assert "Initial commit" in captured.out
    assert "nothing to commit" in captured.out


def test_commit_command_identity_missing_fails(repo: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch):
    (repo / "file.txt").write_bytes(b"content\n")
    main(["add", "file.txt"])

    # Ensure no global config interferes
    monkeypatch.setattr(Path, "home", lambda: repo / "fake_home")

    res = main(["commit", "-m", "should fail without author"])
    assert res == 1

    captured = capsys.readouterr()
    assert "Author identity unknown" in captured.err


def test_commit_command_reads_local_config(repo: Path, capsys: pytest.CaptureFixture):
    (repo / ".pygit" / "config").write_text("[user]\nname = Config User\nemail = config@pygit.org\n")
    (repo / "file.txt").write_bytes(b"content\n")
    main(["add", "file.txt"])

    res = main(["commit", "-m", "using config"])
    assert res == 0

    _, commit_sha = get_head(repo)
    _, payload = read_object(repo, commit_sha)
    commit = parse_commit(payload)
    assert commit.author_name == "Config User"
    assert commit.author_email == "config@pygit.org"


@pytest.mark.parametrize("bad_tz", ["+2", "EET", "+02:00", "-5", "UTC", "+12345"])
def test_commit_rejects_malformed_timezone(repo: Path, bad_tz: str):
    """
    --date '<epoch> <tz>' with a malformed timezone must be rejected at the boundary;
    otherwise the commit object is invalid (badTimezone) and cannot be parsed.
    """
    (repo / "f.txt").write_bytes(b"x\n")
    main(["add", "f.txt"])
    ret = main(["commit", "-m", "m", "--author", "A <a@example.com>", "--date", f"1700000000 {bad_tz}"])
    assert ret == 1
    assert get_head(repo)[1] is None
