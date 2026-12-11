"""
Unit tests for 'pygit log' (DD Section 2.3 & 3.5.2 Level 3) and for core/log.py, which
reads commit history: load_commit_graph (merge base input) and traverse_commits (log order).
"""

from contextlib import contextmanager
import os
from pathlib import Path
from typing import Iterator

import pytest

from pygit.algo.graph import find_merge_base
from pygit.cli import main
from pygit.core.commit import Commit, serialize_commit
from pygit.core.log import UnreadableParentError, load_commit_graph, traverse_commits
from pygit.core.refs import HeadLock, get_head
from pygit.storage.objects import write_object


def _move_head(repo: Path, sha: str, expected_old_sha):
    """Move what HEAD names, as a command does: through HEAD.lock."""
    with HeadLock(repo) as head:
        head.move(sha, expected_old_sha=expected_old_sha)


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
    head_sha = get_head(repo).commit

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
    sha1 = get_head(repo).commit

    # Commit 2
    (repo / "f.txt").write_bytes(b"2\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "second", "--author", "A <a@ex.com>", "--date", "1700000100 +0000"])
    sha2 = get_head(repo).commit

    # Commit 3
    (repo / "f.txt").write_bytes(b"3\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "third", "--author", "A <a@ex.com>", "--date", "1700000200 +0000"])
    sha3 = get_head(repo).commit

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
    sha1 = get_head(repo).commit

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


def test_log_merge_commit_formatting(repo: Path, capsys: pytest.CaptureFixture):
    # Create base commit
    (repo / "f.txt").write_bytes(b"base\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "base", "--author", "A <a@ex.com>"])
    base_sha = get_head(repo).commit

    # Directly forge two child commits and one merge commit
    tree_sha = write_object(repo, "tree", b"")
    c1 = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "branch 1", [base_sha])
    sha_c1 = write_object(repo, "commit", serialize_commit(c1))

    c2 = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "branch 2", [base_sha])
    sha_c2 = write_object(repo, "commit", serialize_commit(c2))

    merge = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "merge commit", [sha_c1, sha_c2])
    sha_merge = write_object(repo, "commit", serialize_commit(merge))

    _move_head(repo, sha_merge, expected_old_sha=base_sha)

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
    base_sha = get_head(repo).commit

    tree_sha = write_object(repo, "tree", b"")
    c1 = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "c1", [base_sha])
    sha_c1 = write_object(repo, "commit", serialize_commit(c1))

    c2 = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "c2", [base_sha])
    sha_c2 = write_object(repo, "commit", serialize_commit(c2))

    merge = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "merge", [sha_c1, sha_c2])
    sha_merge = write_object(repo, "commit", serialize_commit(merge))

    _move_head(repo, sha_merge, expected_old_sha=base_sha)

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


def _commit(repo: Path, message: str, time: int, parents: list[str]) -> str:
    tree_sha = write_object(repo, "tree", b"")
    commit = Commit(tree_sha, "A", "a@ex.com", time, "+0000", "A", "a@ex.com", time, "+0000", message, parents)
    return write_object(repo, "commit", serialize_commit(commit))


@contextmanager
def _unreadable(repo: Path, sha: str, how: str) -> Iterator[None]:
    """Make object `sha` missing or corrupt, and put it back afterwards (the repo stays valid)."""
    path = repo / ".pygit" / "objects" / sha[:2] / sha[2:]
    saved, mode = path.read_bytes(), path.stat().st_mode
    if how == "missing":
        path.unlink()
    else:
        os.chmod(path, 0o644)
        path.write_bytes(b"not zlib data")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
        path.write_bytes(saved)
        os.chmod(path, mode)


def test_load_commit_graph_from_storage(repo: Path):
    """Verify load_commit_graph correctly reads real commits from object storage."""
    tree_sha = write_object(repo, "tree", b"")

    # Create commit R
    c_r = Commit(
        tree_sha=tree_sha,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=1700000000,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=1700000000,
        committer_tz="+0000",
        message="Root commit",
        parent_shas=[],
    )
    sha_r = write_object(repo, "commit", serialize_commit(c_r))

    # Create commit A with parent R
    c_a = Commit(
        tree_sha=tree_sha,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=1700000100,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=1700000100,
        committer_tz="+0000",
        message="Branch A",
        parent_shas=[sha_r],
    )
    sha_a = write_object(repo, "commit", serialize_commit(c_a))

    # Create commit B with parent R
    c_b = Commit(
        tree_sha=tree_sha,
        author_name="Dev",
        author_email="dev@example.com",
        author_time=1700000200,
        author_tz="+0000",
        committer_name="Dev",
        committer_email="dev@example.com",
        committer_time=1700000200,
        committer_tz="+0000",
        message="Branch B",
        parent_shas=[sha_r],
    )
    sha_b = write_object(repo, "commit", serialize_commit(c_b))

    graph = load_commit_graph(repo, [sha_a, sha_b])
    assert sha_a in graph
    assert sha_b in graph
    assert sha_r in graph
    assert graph[sha_a] == [sha_r]
    assert graph[sha_b] == [sha_r]
    assert graph[sha_r] == []

    assert find_merge_base(graph, sha_a, sha_b) == sha_r


def test_traverse_commits_chronological_order(repo: Path):
    """
    traverse_commits yields commits in descending order of committer timestamp,
    ensuring that across merge branches, newer commits are yielded before older commits.
    """
    tree_sha = write_object(repo, "tree", b"")

    # Root commit at t = 100
    c_root = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "root", [])
    sha_root = write_object(repo, "commit", serialize_commit(c_root))

    # Parent 1 on branch 1 at t = 200 (older branch)
    c_p1 = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "p1 (older)", [sha_root])
    sha_p1 = write_object(repo, "commit", serialize_commit(c_p1))

    # Parent 2 on branch 2 at t = 300 (newer branch)
    c_p2 = Commit(tree_sha, "A", "a@ex.com", 300, "+0000", "A", "a@ex.com", 300, "+0000", "p2 (newer)", [sha_root])
    sha_p2 = write_object(repo, "commit", serialize_commit(c_p2))

    # Merge commit at t = 400 with parents [p1, p2]
    c_merge = Commit(tree_sha, "A", "a@ex.com", 400, "+0000", "A", "a@ex.com", 400, "+0000", "merge", [sha_p1, sha_p2])
    sha_merge = write_object(repo, "commit", serialize_commit(c_merge))

    # Traversal must follow: merge (400) -> p2 (300) -> p1 (200) -> root (100)
    shas = [sha for sha, _ in traverse_commits(repo, [sha_merge])]
    assert shas == [sha_merge, sha_p2, sha_p1, sha_root]


def test_traverse_commits_first_parent_flag(repo: Path):
    """first_parent=True ignores secondary parents of merge commits."""
    tree_sha = write_object(repo, "tree", b"")

    c_root = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "root", [])
    sha_root = write_object(repo, "commit", serialize_commit(c_root))

    c_p1 = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "p1", [sha_root])
    sha_p1 = write_object(repo, "commit", serialize_commit(c_p1))

    c_p2 = Commit(tree_sha, "A", "a@ex.com", 300, "+0000", "A", "a@ex.com", 300, "+0000", "p2", [sha_root])
    sha_p2 = write_object(repo, "commit", serialize_commit(c_p2))

    c_merge = Commit(tree_sha, "A", "a@ex.com", 400, "+0000", "A", "a@ex.com", 400, "+0000", "merge", [sha_p1, sha_p2])
    sha_merge = write_object(repo, "commit", serialize_commit(c_merge))

    # First parent only: merge -> p1 -> root (p2 is completely omitted)
    shas = [sha for sha, _ in traverse_commits(repo, [sha_merge], first_parent=True)]
    assert shas == [sha_merge, sha_p1, sha_root]


def test_traverse_commits_max_count(repo: Path):
    """max_count limits the total number of yielded commits."""
    tree_sha = write_object(repo, "tree", b"")

    c1 = Commit(tree_sha, "A", "a@ex.com", 100, "+0000", "A", "a@ex.com", 100, "+0000", "c1", [])
    sha1 = write_object(repo, "commit", serialize_commit(c1))

    c2 = Commit(tree_sha, "A", "a@ex.com", 200, "+0000", "A", "a@ex.com", 200, "+0000", "c2", [sha1])
    sha2 = write_object(repo, "commit", serialize_commit(c2))

    c3 = Commit(tree_sha, "A", "a@ex.com", 300, "+0000", "A", "a@ex.com", 300, "+0000", "c3", [sha2])
    sha3 = write_object(repo, "commit", serialize_commit(c3))

    shas = [sha for sha, _ in traverse_commits(repo, [sha3], max_count=2)]
    assert shas == [sha3, sha2]


# A parent that cannot be read is an error, never the end of history: as a "root" it would
# make log print a shortened history with exit 0 and could change the merge base.
UNREADABLE = [pytest.param("missing", id="missing"), pytest.param("corrupt", id="corrupt")]


@pytest.mark.parametrize("how", UNREADABLE)
def test_load_commit_graph_raises_on_an_unreadable_parent(repo: Path, how: str):
    root = _commit(repo, "root", 100, [])
    child = _commit(repo, "child", 200, [root])
    other = _commit(repo, "other", 300, [root])

    with _unreadable(repo, root, how), pytest.raises(UnreadableParentError) as exc:
        load_commit_graph(repo, [child, other])

    assert (exc.value.parent, exc.value.child) == (root, child)


@pytest.mark.parametrize("how", UNREADABLE)
def test_traverse_commits_raises_on_an_unreadable_parent_before_showing_its_child(repo: Path, how: str):
    root = _commit(repo, "root", 100, [])
    middle = _commit(repo, "middle", 200, [root])
    tip = _commit(repo, "tip", 300, [middle])
    shown = []

    with _unreadable(repo, root, how), pytest.raises(UnreadableParentError) as exc:
        for sha, _ in traverse_commits(repo, [tip]):
            shown.append(sha)

    assert (exc.value.parent, exc.value.child) == (root, middle)
    assert shown == [tip]  # middle is not shown: its parents are read first, as in git


def test_log_on_a_broken_branch_names_its_ref(repo_with_commit: tuple[Path, str], capsys):
    repo, sha = repo_with_commit
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    ref.write_text("garbage\n")
    try:
        capsys.readouterr()
        assert main(["log"]) == 128
        assert capsys.readouterr().err == (
            "fatal: your current branch appears to be broken (refs/heads/main holds no commit id)\n")
    finally:
        ref.write_text(f"{sha}\n")
