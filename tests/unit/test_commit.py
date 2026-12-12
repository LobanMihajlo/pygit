"""
Unit tests for Commit model, serialization, and 'pygit commit' CLI command (DD Section 2.4 & 3.4).
"""

from pathlib import Path
import subprocess

import pytest

from pygit.cli import main
from pygit.core.commit import (
    Commit,
    CommitCorruptError,
    CommitResult,
    EmptyCommitMessageError,
    NothingToCommitError,
    commit,
    parse_commit,
    serialize_commit,
)
from pygit.core.index import Index, IndexEntry
from pygit.core.refs import get_head
from pygit.storage.objects import read_object, write_object
from helpers import empty_tree_commit, head_commit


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
    assert (captured.out, captured.err) == (f"[main (root-commit) {head_commit(repo)[:7]}] feat: initial commit\n", "")

    head = get_head(repo)

    branch_name, commit_sha = head.branch, head.commit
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


def test_commit_on_a_broken_branch_fails_and_keeps_the_ref(repo: Path, capsys: pytest.CaptureFixture):
    """
    A branch file holding no SHA is broken, not unborn: committing must not start a new
    root commit over it (git: "unable to resolve reference ... reference broken").
    """
    (repo / "file1.txt").write_bytes(b"first\n")
    main(["add", "file1.txt"])
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    ref.write_text("garbage\n")
    objects_before = sorted((repo / ".pygit" / "objects").rglob("*"))
    capsys.readouterr()
    try:
        code = main(["commit", "-m", "first", "--author", "Dev <dev@ex.com>"])
        assert ref.read_text() == "garbage\n"
    finally:
        ref.unlink()

    assert code == 128
    assert capsys.readouterr().err == (
        "fatal: cannot lock ref 'HEAD': unable to resolve reference 'refs/heads/main': reference broken\n"
    )
    assert sorted((repo / ".pygit" / "objects").rglob("*")) == objects_before


def test_commit_command_child_commit(repo: Path):
    # Commit 1
    (repo / "file1.txt").write_bytes(b"first\n")
    main(["add", "file1.txt"])
    main(["commit", "-m", "first", "--author", "Dev <dev@ex.com>"])
    first_sha = head_commit(repo)

    # Commit 2
    (repo / "file2.txt").write_bytes(b"second\n")
    main(["add", "file2.txt"])
    res = main(["commit", "-m", "second", "--author", "Dev <dev@ex.com>"])
    assert res == 0

    second_sha = head_commit(repo)
    assert first_sha != second_sha

    _, payload = read_object(repo, second_sha)
    second_commit = parse_commit(payload)
    assert second_commit.parent_shas == [first_sha]


def test_commit_command_nothing_to_commit_clean(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "file.txt").write_bytes(b"content\n")
    main(["add", "file.txt"])
    main(["commit", "-m", "init", "--author", "Dev <dev@ex.com>", "--date", "1700000000 +0000"])
    capsys.readouterr()

    # Try committing again without changes
    res = main(["commit", "-m", "again", "--author", "Dev <dev@ex.com>"])
    assert res == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("On branch main\nnothing to commit, working tree clean\n", "")


def test_commit_command_empty_index_initial(repo: Path, capsys: pytest.CaptureFixture):
    res = main(["commit", "-m", "empty", "--author", "Dev <dev@ex.com>"])
    assert res == 1

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (
        "On branch main\n\nInitial commit\n\nnothing to commit (create/copy files and use 'pygit add' to track)\n", "")


@pytest.mark.parametrize(("config", "error"), [
    pytest.param(None, "fatal: Author identity unknown", id="no_config"),
    pytest.param("[user\nname = A\nemail = a@x\n", "fatal: bad config line 1 in file {config}\n", id="bad_config"),
])
def test_commit_command_identity_missing_fails(
        repo: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch, config, error: str):
    """Exit 128, as git does ("fatal: unable to auto-detect email address", or a bad config line)."""
    (repo / "file.txt").write_bytes(b"content\n")
    main(["add", "file.txt"])
    monkeypatch.setattr(Path, "home", lambda: repo / "fake_home")  # no global config
    config_path = repo / ".pygit" / "config"
    if config is not None:
        config_path.write_text(config)
    capsys.readouterr()
    try:
        res = main(["commit", "-m", "should fail without author"])

        assert res == 128
        assert capsys.readouterr().err.startswith(error.format(config=config_path))
        assert get_head(repo) == ("main", None)
    finally:
        config_path.unlink(missing_ok=True)  # git fsck (run on every test repo) refuses a bad config


def test_commit_command_reads_local_config(repo: Path, capsys: pytest.CaptureFixture):
    (repo / ".pygit" / "config").write_text("[user]\nname = Config User\nemail = config@pygit.org\n")
    (repo / "file.txt").write_bytes(b"content\n")
    main(["add", "file.txt"])

    res = main(["commit", "-m", "using config"])
    assert res == 0

    commit_sha = head_commit(repo)
    _, payload = read_object(repo, commit_sha)
    commit = parse_commit(payload)
    assert commit.author_name == "Config User"
    assert commit.author_email == "config@pygit.org"


@pytest.mark.parametrize("date", [
    pytest.param("1700000000 +2", id="short_offset"),
    pytest.param("1700000000 EET", id="zone_name"),
    pytest.param("1700000000 +02:00", id="offset_with_colon"),
    pytest.param("1700000000 +12345", id="long_offset"),
    pytest.param("1700000000 0200", id="offset_without_sign"),
    pytest.param("1700000000 +\u0660\u0662\u0660\u0660", id="non_ascii_offset"),
    pytest.param("-5 +0000", id="negative_epoch"),
    pytest.param("yesterday", id="not_an_epoch"),
])
def test_commit_rejects_malformed_date(repo: Path, capsys: pytest.CaptureFixture, date: str):
    """
    --date must be rejected at the boundary; otherwise the commit header holds a date or
    timezone git fsck rejects (badDate, badTimezone) and the commit cannot be parsed.
    """
    (repo / "f.txt").write_bytes(b"x\n")
    main(["add", "f.txt"])
    capsys.readouterr()

    ret = main(["commit", "-m", "m", "--author", "A <a@example.com>", "--date", date])

    assert (ret, capsys.readouterr().err) == (128, (
        f"fatal: Invalid date format '{date}'. "
        "Expected '<epoch> <tz_offset>' with timezone '[+-]HHMM' or '<epoch>'\n"))
    assert get_head(repo) == ("main", None)


@pytest.mark.parametrize(("date", "reason"), [
    pytest.param("9223372036854775808 +0000", "the time is after 9223372036854775807 (2^63 - 1)", id="epoch_2^63"),
    pytest.param("1700000000 +2400", "time zone +2400 is out of range (hours 00-23, minutes 00-59)", id="24_hours"),
    pytest.param("0 -0100", "it is before 1970-01-01 00:00:00 in its time zone", id="local_time_before_1970"),
])
def test_commit_refuses_a_date_out_of_range(repo: Path, capsys: pytest.CaptureFixture, date: str, reason: str):
    """Out of range, a date gives a commit git fsck rejects (badDateOverflow,
    badTimezone) or git log cannot show: refused, and no commit is made."""
    (repo / "f.txt").write_bytes(b"x\n")
    main(["add", "f.txt"])
    capsys.readouterr()

    ret = main(["commit", "-m", "m", "--author", "A <a@example.com>", "--date", date])

    assert (ret, capsys.readouterr().err) == (128, f"fatal: Invalid date '{date}': {reason}\n")
    assert get_head(repo) == ("main", None)


def test_commit_unmerged_conflicts_rejected(repo: Path, capsys: pytest.CaptureFixture):
    """
    DD Section 5.3 & 7 (M5):
    Attempting 'pygit commit' when index.has_conflicts() is True must be rejected:
    outputs 'U\t<file>' to stdout, writes conflict error to stderr, exits with code 128.
    """
    (repo / "f.txt").write_bytes(b"initial\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "init", "--author", "A <a@ex.com>", "--date", "1700000000 +0000"])

    # Simulate multi-stage unmerged conflict in index with valid blob objects
    conflict_file = repo / "conflict.txt"
    conflict_file.write_bytes(b"conflict data\n")
    st = conflict_file.stat()
    sha1 = write_object(repo, "blob", b"base version\n")
    sha2 = write_object(repo, "blob", b"ours version\n")

    idx = Index()
    idx.add(IndexEntry.from_stat("conflict.txt", sha1, st, stage=1))
    idx.add(IndexEntry.from_stat("conflict.txt", sha2, st, stage=2))
    idx.write_to(repo)

    capsys.readouterr()
    ret = main(["commit", "-m", "try to commit", "--author", "A <a@ex.com>"])
    assert ret == 128

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (
        "U\tconflict.txt\n",
        "error: Committing is not possible because you have unmerged files.\n"
        "hint: Fix them up in the work tree, and then use 'pygit add/rm <file>'\n"
        "hint: as appropriate to mark resolution and make a commit.\n"
        "fatal: Exiting because of an unresolved conflict.\n")


def test_commit_merge_head_creates_two_parent_commit(repo: Path):
    """
    DD Section 5.2, 5.3:
    When .pygit/MERGE_HEAD exists, committing (without -m) creates a 2-parent commit
    [parent_sha, merge_head_sha], defaults to message in .pygit/MERGE_MSG, and cleans up
    both MERGE_HEAD and MERGE_MSG.
    """
    (repo / "f.txt").write_bytes(b"v1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "c1", "--author", "A <a@ex.com>"])
    c1_sha = head_commit(repo)

    c2_sha = empty_tree_commit(repo, "c2", parents=[c1_sha])

    # Simulate pending merge state
    (repo / ".pygit" / "MERGE_HEAD").write_text(f"{c2_sha}\n", encoding="utf-8")
    expected_msg = "Merge branch 'feature'\n\n# Conflicts:\n#\tf.txt\n"
    (repo / ".pygit" / "MERGE_MSG").write_text(expected_msg, encoding="utf-8")

    # Update file resolving conflict
    (repo / "f.txt").write_bytes(b"v2\n")
    main(["add", "f.txt"])

    ret = main(["commit", "--author", "A <a@ex.com>"])
    assert ret == 0

    merge_sha = head_commit(repo)
    _, payload = read_object(repo, merge_sha)
    commit = parse_commit(payload)

    assert commit.parent_shas == [c1_sha, c2_sha]
    assert commit.message == expected_msg
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()


def test_commit_merge_head_bypasses_clean_tree_check(repo: Path):
    """
    In native Git, committing during a merge is permitted even if the resulting tree
    matches HEAD (e.g. conflict resolved by choosing HEAD's version).
    """
    (repo / "f.txt").write_bytes(b"v1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "c1", "--author", "A <a@ex.com>"])
    c1_sha = head_commit(repo)

    c2_sha = empty_tree_commit(repo, "c2", parents=[c1_sha])

    (repo / ".pygit" / "MERGE_HEAD").write_text(f"{c2_sha}\n", encoding="utf-8")
    (repo / ".pygit" / "MERGE_MSG").write_text("Merge branch 'other'\n", encoding="utf-8")

    # Working tree and index are clean / match c1 tree
    ret = main(["commit", "--author", "A <a@ex.com>"])
    assert ret == 0

    merge_sha = head_commit(repo)
    assert merge_sha != c1_sha
    _, payload = read_object(repo, merge_sha)
    commit = parse_commit(payload)
    assert commit.parent_shas == [c1_sha, c2_sha]


def test_commit_merge_head_with_custom_message(repo: Path):
    """
    Verify that providing -m overrides MERGE_MSG when committing a merge.
    """
    (repo / "f.txt").write_bytes(b"v1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "c1", "--author", "A <a@ex.com>"])
    c1_sha = head_commit(repo)

    c2_sha = empty_tree_commit(repo, "c2", parents=[c1_sha])

    (repo / ".pygit" / "MERGE_HEAD").write_text(f"{c2_sha}\n", encoding="utf-8")
    (repo / ".pygit" / "MERGE_MSG").write_text("Default merge message\n", encoding="utf-8")

    (repo / "f.txt").write_bytes(b"v2\n")
    main(["add", "f.txt"])

    ret = main(["commit", "-m", "Custom merge message", "--author", "A <a@ex.com>"])
    assert ret == 0

    merge_sha = head_commit(repo)
    _, payload = read_object(repo, merge_sha)
    commit = parse_commit(payload)
    assert commit.message == "Custom merge message\n"
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()


def test_commit_no_message_when_not_merging_fails(repo: Path, capsys: pytest.CaptureFixture):
    """
    When not merging and -m is omitted, commit must fail with an informative message.
    """
    (repo / "f.txt").write_bytes(b"content\n")
    main(["add", "f.txt"])

    capsys.readouterr()
    ret = main(["commit", "--author", "A <a@ex.com>"])
    assert ret == 1

    assert capsys.readouterr() == ("", "error: no commit message specified (use -m or fix conflicts from merge)\n")
    assert get_head(repo) == ("main", None)


@pytest.mark.parametrize("message", ["", " \t\r\n\n"])
def test_commit_message_empty_once_cleaned_is_refused(repo: Path, capsys: pytest.CaptureFixture, message: str):
    (repo / "f.txt").write_bytes(b"content\n")
    main(["add", "f.txt"])
    capsys.readouterr()

    assert main(["commit", "-m", message, "--author", "A <a@ex.com>"]) == 1

    assert capsys.readouterr() == ("", "error: Aborting commit due to empty commit message.\n")
    assert get_head(repo) == ("main", None)


def test_nothing_to_commit_is_checked_before_the_message(repo: Path, capsys: pytest.CaptureFixture):
    """git's order: with nothing staged, an empty message is not the reason given."""
    (repo / "f.txt").write_bytes(b"content\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "first", "--author", "A <a@ex.com>"])
    capsys.readouterr()

    assert main(["commit", "-m", " ", "--author", "A <a@ex.com>"]) == 1

    assert capsys.readouterr() == ("On branch main\nnothing to commit, working tree clean\n", "")


def test_commit_domain_function_direct(repo: Path):
    """
    Directly test the domain function 'commit()' in pygit.core.commit.
    """
    (repo / "f.txt").write_bytes(b"hello world\n")
    main(["add", "f.txt"])

    res = commit(repo, message="domain commit", author="Dev <dev@pygit.org>")
    assert isinstance(res, CommitResult)
    assert res.is_root_commit is True
    assert res.is_merge is False
    assert res.message == "domain commit\n"  # as stored: cleaned up, every line ended
    assert res.branch_display == "main"

    # Subsequent commit without changes raises NothingToCommitError
    with pytest.raises(NothingToCommitError):
        commit(repo, message="empty commit", author="Dev <dev@pygit.org>")

    # Empty message raises EmptyCommitMessageError
    (repo / "f.txt").write_bytes(b"hello world 2\n")
    main(["add", "f.txt"])
    with pytest.raises(EmptyCommitMessageError):
        commit(repo, message="", author="Dev <dev@pygit.org>")




@pytest.mark.parametrize("content", [
    pytest.param("garbage", id="not_a_sha"),
    pytest.param("", id="empty"),
    pytest.param("0123456789" * 4, id="no_such_object"),
    pytest.param("{blob}", id="a_blob"),
])
def test_commit_with_a_corrupt_merge_head_fails_like_git(repo: Path, capsys: pytest.CaptureFixture, content: str):
    """git's wording and exit code; nothing is committed. Used as a parent, the content
    would make a commit git fsck rejects (or silently drop the second parent)."""
    (repo / "f.txt").write_text("x\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "c1", "--author", "A <a@x>", "--date", "1700000000 +0000"]) == 0
    content = content.format(blob=Index.read_from(repo).entries["f.txt"].sha1)
    head_before = get_head(repo)
    (repo / "f.txt").write_text("y\n")
    assert main(["add", "f.txt"]) == 0
    merge_head = repo / ".pygit" / "MERGE_HEAD"
    merge_head.write_text(content + "\n")
    capsys.readouterr()
    try:
        code = main(["commit", "-m", "m", "--author", "A <a@x>", "--date", "1700000100 +0000"])

        assert (code, capsys.readouterr().err) == (128, f"fatal: Corrupt MERGE_HEAD file ({content})\n")
        assert get_head(repo) == head_before
    finally:
        merge_head.unlink()


def test_commit_with_a_line_break_in_the_author_commits_nothing(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "f.txt").write_text("x\n")
    assert main(["add", "f.txt"]) == 0
    capsys.readouterr()

    code = main(["commit", "-m", "c1", "--author", "A\nB <a@x>", "--date", "1700000000 +0000"])

    assert (code, capsys.readouterr().err) == (128, (
        "fatal: Invalid identity 'A\\nB' <'a@x'>: a name or email cannot contain '<', '>' or a line break\n"))
    assert get_head(repo) == ("main", None)


# ---------------------------------------------------------------------------
# commit holds index.lock from reading the index until HEAD has moved and the merge
# state is gone, so it never interleaves with a merge (which writes MERGE_HEAD, the
# worktree and the index under the same lock). The test runs commit at the worst moment,
# from a hook inside merge.
# ---------------------------------------------------------------------------

_AUTHOR = ["--author", "A <a@example.com>", "--date", "1700000000 +0000"]


def _conflicting_branches(repo: Path) -> None:
    """main and feat both edit f.txt differently from their base: merging feat conflicts."""
    (repo / "f.txt").write_text("base\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "base", *_AUTHOR]) == 0
    assert main(["checkout", "-b", "feat"]) == 0
    (repo / "f.txt").write_text("feat\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "feat", *_AUTHOR]) == 0
    assert main(["checkout", "main"]) == 0
    (repo / "f.txt").write_text("main\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "main", *_AUTHOR]) == 0


def _sneaked_in_commit(capsys: pytest.CaptureFixture) -> tuple[int, str]:
    """A commit run inside another command (a test double calls it): its exit code and
    its stderr, with whatever the outer command printed before cleared."""
    capsys.readouterr()
    code = main(["commit", "-m", "sneaked in", *_AUTHOR])
    return code, capsys.readouterr().err


def _refused_for_head_lock(repo: Path) -> tuple[int, str]:
    """The answer of a command that finds HEAD.lock taken by the command it runs inside."""
    lock = (repo / ".pygit" / "HEAD.lock").resolve()
    return 128, f"fatal: lock exists: {lock}; if pygit is not running, delete the lock file.\n"


def test_commit_during_a_merge_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """
    A commit that starts once merge has written MERGE_HEAD, before the merged index is
    in place: without the lock it would read the old index (HEAD's tree) with the new
    MERGE_HEAD and record a "merge" commit that drops feat's changes.
    """
    _conflicting_branches(repo)
    main_sha = head_commit(repo)
    import pygit.core.merge as merge_module

    real_write_merge_state = merge_module.write_merge_state
    commit_codes = []

    def write_then_commit(*args, **kwargs):
        real_write_merge_state(*args, **kwargs)
        commit_codes.append(_sneaked_in_commit(capsys))

    monkeypatch.setattr(merge_module, "write_merge_state", write_then_commit)

    assert main(["merge", "feat"]) == 1  # the merge conflicts
    assert commit_codes == [_refused_for_head_lock(repo)]
    assert get_head(repo) == ("main", main_sha)
    assert Index.read_from(repo).has_conflicts()
    assert (repo / ".pygit" / "MERGE_HEAD").is_file()



def _tree_files(repo: Path, rev: str) -> list[str]:
    """`git ls-tree -r <rev>`: every path of the commit's tree with its mode and blob."""
    return subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", "ls-tree", "-r", rev], capture_output=True, text=True, check=True
    ).stdout.splitlines()


def test_commit_during_merge_abort_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """
    A commit that starts once --abort has reset the index to HEAD, before MERGE_HEAD is
    gone: without the lock it would record a "merge" commit with none of feat's changes,
    and git would then call feat merged.
    """
    _conflicting_branches(repo)
    main_sha = head_commit(repo)
    assert main(["merge", "feat"]) == 1
    import pygit.core.merge as merge_module

    real_clear = merge_module.clear_merge_state
    commit_codes = []

    def commit_then_clear(*args, **kwargs):
        commit_codes.append(_sneaked_in_commit(capsys))
        real_clear(*args, **kwargs)

    monkeypatch.setattr(merge_module, "clear_merge_state", commit_then_clear)

    assert main(["merge", "--abort"]) == 0
    assert commit_codes == [_refused_for_head_lock(repo)]
    assert get_head(repo) == ("main", main_sha)
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


def test_commit_during_a_checkout_that_abandons_a_merge_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """
    checkout leaves a conflicted merge behind. A commit that starts once the new index is
    in place, before MERGE_HEAD is gone, would record feat's tree as a "merge" commit on
    main.
    """
    _conflicting_branches(repo)
    main_sha = head_commit(repo)
    assert main(["merge", "feat"]) == 1
    import pygit.core.checkout as checkout_module

    real_clear = checkout_module.clear_merge_state
    commit_codes = []

    def commit_then_clear(*args, **kwargs):
        commit_codes.append(_sneaked_in_commit(capsys))
        real_clear(*args, **kwargs)

    monkeypatch.setattr(checkout_module, "clear_merge_state", commit_then_clear)

    assert main(["checkout", "--force", "feat"]) == 0
    assert commit_codes == [_refused_for_head_lock(repo)]
    assert (repo / ".pygit" / "refs" / "heads" / "main").read_text() == f"{main_sha}\n"
    assert get_head(repo).branch == "feat"
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


def test_commit_during_a_clean_merge_commit_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """
    A clean merge records its commit, then removes MERGE_HEAD. A commit that starts in
    between would find MERGE_HEAD still there and record a second merge of feat on top.
    """
    (repo / ".pygit" / "config").write_text("[user]\n\tname = A\n\temail = a@example.com\n")
    (repo / "f.txt").write_text("base\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "base", *_AUTHOR]) == 0
    assert main(["checkout", "-b", "feat"]) == 0
    (repo / "f.txt").write_text("feat\n")
    assert main(["add", "f.txt"]) == 0 and main(["commit", "-m", "feat", *_AUTHOR]) == 0
    assert main(["checkout", "main"]) == 0
    (repo / "g.txt").write_text("main\n")
    assert main(["add", "g.txt"]) == 0 and main(["commit", "-m", "main", *_AUTHOR]) == 0
    main_sha = head_commit(repo)
    feat_sha = (repo / ".pygit" / "refs" / "heads" / "feat").read_text().strip()
    from pygit.core.refs import HeadLock

    commit_codes = []
    real_move = HeadLock.move

    def move_then_commit(self, *args, **kwargs):
        real_move(self, *args, **kwargs)
        if not commit_codes:  # once: the sneaked-in commit moves HEAD through here too
            commit_codes.append(_sneaked_in_commit(capsys))

    monkeypatch.setattr(HeadLock, "move", move_then_commit)

    assert main(["merge", "feat"]) == 0
    assert commit_codes == [_refused_for_head_lock(repo)]
    merge_sha = head_commit(repo)
    assert parse_commit(read_object(repo, merge_sha)[1]).parent_shas == [main_sha, feat_sha]
    git_merged_tree = subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", "merge-tree", "--write-tree", main_sha, feat_sha],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert _tree_files(repo, merge_sha) == _tree_files(repo, git_merged_tree)
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()


@pytest.mark.parametrize("config", [
    pytest.param(None, id="no_config"),
    pytest.param(b"[user]\nname = Only Name\n", id="name_without_email"),
    pytest.param(b"[user]\nemail = only@email\n", id="email_without_name"),
    pytest.param(b"[user]\nname =\nemail = e@x\n", id="empty_name"),
])
def test_committer_without_a_config_identity_is_the_author(
        repo: Path, monkeypatch: pytest.MonkeyPatch, config: bytes | None):
    """
    Where the config files give no committer, pygit takes the --author identity; git
    reads the system there (account name, host name) or refuses, which pygit never
    does (DD Section 3.4). The author and committer lines are then the same.
    """
    monkeypatch.setattr(Path, "home", lambda: repo / "no_home")
    if config is not None:
        (repo / ".pygit" / "config").write_bytes(config)
    (repo / "f.txt").write_bytes(b"f\n")
    main(["add", "f.txt"])

    assert main(["commit", "-m", "m", "--author", "Flag <flag@x>", "--date", "1700000000 +0100"]) == 0

    _, payload = read_object(repo, head_commit(repo))
    assert payload.split(b"\n")[1:3] == [
        b"author Flag <flag@x> 1700000000 +0100",
        b"committer Flag <flag@x> 1700000000 +0100",
    ]
