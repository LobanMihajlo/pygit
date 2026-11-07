"""
Unit tests for 'pygit log' history traversal command (DD Section 2.3 & 3.5.2 Level 3).
"""

from pathlib import Path
import pytest

from pygit.cli import main
from pygit.core.commit import Commit, serialize_commit
from pygit.core.refs import get_head, update_head
from pygit.storage.objects import write_object


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo_dir = tmp_path / "repo"
    res = main(["init", str(repo_dir)])
    assert res == 0
    monkeypatch.chdir(repo_dir)
    return repo_dir


def test_log_unborn_branch_fails(repo: Path, capsys: pytest.CaptureFixture):
    res = main(["log"])
    assert res == 1

    captured = capsys.readouterr()
    assert "does not have any commits yet" in captured.err


def test_log_single_commit_default(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "file.txt").write_bytes(b"hello\n")
    main(["add", "file.txt"])
    main([
        "commit",
        "-m", "feat: initial commit\n\nDetailed body explanation.",
        "--author", "Alice Smith <alice@example.com>",
        "--date", "1700000000 +0000",
    ])

    res = main(["log"])
    assert res == 0

    captured = capsys.readouterr()
    _, head_sha = get_head(repo)

    assert f"commit {head_sha}" in captured.out
    assert "Author: Alice Smith <alice@example.com>" in captured.out
    assert "Date:   Tue Nov 14 22:13:20 2023 +0000" in captured.out
    assert "    feat: initial commit" in captured.out
    assert "    Detailed body explanation." in captured.out


def test_log_multiple_commits_linear(repo: Path, capsys: pytest.CaptureFixture):
    # Commit 1
    (repo / "f.txt").write_bytes(b"1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "first", "--author", "A <a@ex.com>", "--date", "1700000000 +0000"])
    _, sha1 = get_head(repo)

    # Commit 2
    (repo / "f.txt").write_bytes(b"2\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "second", "--author", "A <a@ex.com>", "--date", "1700000100 +0000"])
    _, sha2 = get_head(repo)

    # Commit 3
    (repo / "f.txt").write_bytes(b"3\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "third", "--author", "A <a@ex.com>", "--date", "1700000200 +0000"])
    _, sha3 = get_head(repo)

    res = main(["log"])
    assert res == 0

    captured = capsys.readouterr()
    # History must appear in reverse chronological order (sha3 -> sha2 -> sha1)
    pos3 = captured.out.find(f"commit {sha3}")
    pos2 = captured.out.find(f"commit {sha2}")
    pos1 = captured.out.find(f"commit {sha1}")

    assert pos3 != -1 and pos2 != -1 and pos1 != -1
    assert pos3 < pos2 < pos1


def test_log_oneline_flag(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "f.txt").write_bytes(b"1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "first commit\n\nbody", "--author", "A <a@ex.com>"])

    (repo / "f.txt").write_bytes(b"2\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "second commit\n\nbody", "--author", "A <a@ex.com>"])

    capsys.readouterr()
    res = main(["log", "--oneline"])
    assert res == 0

    captured = capsys.readouterr()
    lines = captured.out.strip().split("\n")
    assert len(lines) == 2
    assert "second commit" in lines[0]
    assert "first commit" in lines[1]
    # Each line starts with 7-char short SHA
    assert len(lines[0].split()[0]) == 7


def test_log_max_count_flag(repo: Path, capsys: pytest.CaptureFixture):
    for i in range(3):
        (repo / "f.txt").write_bytes(f"{i}\n".encode())
        main(["add", "f.txt"])
        main(["commit", "-m", f"commit {i}", "--author", "A <a@ex.com>"])

    capsys.readouterr()
    res = main(["log", "--oneline", "-n", "2"])
    assert res == 0

    captured = capsys.readouterr()
    lines = captured.out.strip().split("\n")
    assert len(lines) == 2
    assert "commit 2" in lines[0]
    assert "commit 1" in lines[1]


def test_log_custom_revision(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "f.txt").write_bytes(b"1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "first", "--author", "A <a@ex.com>"])
    _, sha1 = get_head(repo)

    (repo / "f.txt").write_bytes(b"2\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "second", "--author", "A <a@ex.com>"])

    # Log starting specifically from sha1
    capsys.readouterr()
    res = main(["log", "--oneline", sha1])
    assert res == 0

    captured = capsys.readouterr()
    lines = captured.out.strip().split("\n")
    assert len(lines) == 1
    assert "first" in lines[0]


def test_log_ambiguous_revision_fails(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "f.txt").write_bytes(b"1\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "first", "--author", "A <a@ex.com>"])

    res = main(["log", "nonexistent_branch"])
    assert res == 1

    captured = capsys.readouterr()
    assert "ambiguous argument 'nonexistent_branch'" in captured.err


def test_log_merge_commit_formatting(repo: Path, capsys: pytest.CaptureFixture):
    # Create base commit
    (repo / "f.txt").write_bytes(b"base\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "base", "--author", "A <a@ex.com>"])
    _, base_sha = get_head(repo)

    # Directly forge two child commits and one merge commit
    dummy_tree = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    c1 = Commit(dummy_tree, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "branch 1", [base_sha])
    sha_c1 = write_object(repo, "commit", serialize_commit(c1))

    c2 = Commit(dummy_tree, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "branch 2", [base_sha])
    sha_c2 = write_object(repo, "commit", serialize_commit(c2))

    merge = Commit(dummy_tree, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "merge commit", [sha_c1, sha_c2])
    sha_merge = write_object(repo, "commit", serialize_commit(merge))

    update_head(repo, sha_merge, expected_old_sha=base_sha)

    res = main(["log", "-n", "1"])
    assert res == 0

    captured = capsys.readouterr()
    assert f"commit {sha_merge}" in captured.out
    assert f"Merge: {sha_c1[:7]} {sha_c2[:7]}" in captured.out
    assert "merge commit" in captured.out


def test_log_first_parent_flag(repo: Path, capsys: pytest.CaptureFixture):
    (repo / "f.txt").write_bytes(b"base\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "base", "--author", "A <a@ex.com>"])
    _, base_sha = get_head(repo)

    dummy_tree = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    c1 = Commit(dummy_tree, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "c1", [base_sha])
    sha_c1 = write_object(repo, "commit", serialize_commit(c1))

    c2 = Commit(dummy_tree, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "c2", [base_sha])
    sha_c2 = write_object(repo, "commit", serialize_commit(c2))

    merge = Commit(dummy_tree, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "merge", [sha_c1, sha_c2])
    sha_merge = write_object(repo, "commit", serialize_commit(merge))

    update_head(repo, sha_merge, expected_old_sha=base_sha)

    capsys.readouterr()
    # First parent must visit sha_merge -> sha_c1 -> base_sha, ignoring sha_c2
    res = main(["log", "--oneline", "--first-parent"])
    assert res == 0

    captured = capsys.readouterr()
    lines = captured.out.strip().split("\n")
    assert len(lines) == 3
    assert "merge" in lines[0]
    assert "c1" in lines[1]
    assert "base" in lines[2]
