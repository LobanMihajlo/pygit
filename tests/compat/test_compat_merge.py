"""
Native Git compatibility cross-validation for merge-base / Lowest Common Ancestor (LCA).
Implements Design Document Section 5.2, 6.2, and Section 7 (M5).
"""

import os
import posixpath
import shutil
import subprocess
import tempfile
from pathlib import Path

from hypothesis import HealthCheck, assume, example, given, settings
import hypothesis.strategies as st
import pytest

from pygit.algo.graph import find_merge_bases, is_ancestor
from pygit.algo.merge import merge3
from pygit.cli import main
from pygit.core.log import load_commit_graph
from pygit.core.index import Index
from pygit.core.refs import get_head


# ---------------------------------------------------------------------------
# Merge base: pygit's graph algorithms against `git merge-base` on commit graphs
# written as git commits. Two branches grow side by side; a step commits on one of them,
# merges one of the other branch's latest commits into it (merging an older one is how
# criss-cross histories with several merge bases arise), or starts an unrelated root.
# ---------------------------------------------------------------------------

@st.composite
def two_branch_histories(draw) -> tuple[list[list[int]], list[list[int]]]:
    """(parents of each commit, commits of each branch oldest first); commit 0 is the root."""
    parents: list[list[int]] = [[]]
    branches: list[list[int]] = [[0], [0]]
    for _ in range(draw(st.integers(min_value=1, max_value=18))):
        this = draw(st.sampled_from([0, 1]))
        step = draw(st.sampled_from(["commit"] * 5 + ["merge"] * 4 + ["root"]))
        if step == "merge":
            merged = draw(st.sampled_from(branches[1 - this][-3:]))
            new = sorted({branches[this][-1], merged})
        elif step == "root":
            new = []
        else:
            new = [branches[this][-1]]
        parents.append(new)
        branches[this].append(len(parents) - 1)
    return parents, branches


def _git_commits(repo: Path, parents: list[list[int]]) -> list[str]:
    """Write the graph as git commits (all with the empty tree); return their SHAs."""
    tree = subprocess.run(["git", "hash-object", "-t", "tree", "-w", "--stdin"], cwd=repo, input=b"",
                          capture_output=True, check=True).stdout.decode().strip()
    shas: list[str] = []
    for i, ps in enumerate(parents):
        args = [arg for p in ps for arg in ("-p", shas[p])]
        shas.append(subprocess.run(["git", "commit-tree", tree, *args, "-m", f"c{i}"], cwd=repo, env=MERGE_ENV,
                                   capture_output=True, text=True, check=True).stdout.strip())
    return shas


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(history=two_branch_histories(), data=st.data())
def test_merge_bases_match_git_merge_base(compat_repo: Path, history, data):
    parents, branches = history
    shas = _git_commits(compat_repo, parents)
    a = shas[data.draw(st.sampled_from(branches[0][-2:]))]
    b = shas[data.draw(st.sampled_from(branches[1][-2:]))]
    graph = load_commit_graph(compat_repo, [a, b])

    git = subprocess.run(["git", "merge-base", "--all", a, b], cwd=compat_repo, capture_output=True, text=True)
    assert find_merge_bases(graph, a, b) == sorted(git.stdout.split())
    for x, y in ((a, b), (b, a)):
        git_is_ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", x, y], cwd=compat_repo).returncode
        assert is_ancestor(graph, x, y) == (git_is_ancestor == 0)


# ---------------------------------------------------------------------------
# merge3 against `git merge-file -p` (DD 3.5.2: merge results identical to git's):
# merged bytes and the number of conflicts (git's exit code).
# ---------------------------------------------------------------------------

def _git_merge_file(base: bytes, ours: bytes, theirs: bytes) -> tuple[bytes, int]:
    """git merge-file -p with pygit's labels: (output, number of conflicts)."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, content in (("ours", ours), ("base", base), ("theirs", theirs)):
            path = Path(tmp) / name
            path.write_bytes(content)
            paths.append(str(path))
        res = subprocess.run(["git", "merge-file", "-p", "-L", "HEAD", "-L", "base", "-L", "feature", *paths],
                             capture_output=True)
    return res.stdout, res.returncode


def _assert_merge3_matches_git(base: bytes, ours: bytes, theirs: bytes) -> None:
    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert (res.content, res.conflict_count) == _git_merge_file(base, ours, theirs)


MERGE_FILE_CASES = [
    pytest.param(b"a\nb\nc\nd\n", b"A\nb\nc\nd\n", b"a\nb\nC\nd\n", id="edits_one_line_apart_merge_cleanly"),
    pytest.param(b"a\nb\n", b"top\na\nb\n", b"a\nb\nbottom\n", id="insertions_at_both_ends"),
    pytest.param(b"1\n2\n3\n", b"1\nboth\n3\n", b"1\nboth\n3\n", id="same_edit_on_both_sides"),
    pytest.param(b"s\nx\ne\n", b"s\nours\ne\n", b"s\ntheirs\ne\n", id="different_edits_of_a_line_conflict"),
    pytest.param(b"f\ns\nt\n", b"f\nt\n", b"f\nchanged\nt\n", id="delete_against_edit_conflicts"),
    pytest.param(b"", b"hello\nworld\n", b"hello\nthere\n", id="add_add_shared_first_line_is_outside"),
    pytest.param(b"x\n", b"o\nsame\n", b"t\nsame\n", id="shared_last_line_is_outside"),
    pytest.param(b"A\nB\nC\nD\nE\n", b"A1\nB\nC\nD1\nE\n", b"A2\nB\nC\nD2\nE\n", id="conflicts_2_lines_apart_join"),
    pytest.param(b"A\nB\nC\nD\nE\n", b"A1\nB\nC\nD\nE1\n", b"A2\nB\nC\nD\nE2\n", id="conflicts_3_lines_apart_join"),
    pytest.param(b"A\nB\nC\nD\nE\nF\n", b"A1\nB\nC\nD\nE\nF1\n", b"A2\nB\nC\nD\nE\nF2\n",
                 id="conflicts_4_lines_apart_stay_apart"),
    pytest.param(b"A\nB\nC\nD\nE\n", b"A1\nB\nC\nD\nE1\n", b"A2\nB\nC2\nD\nE2\n",
                 id="a_change_only_theirs_made_keeps_conflicts_apart"),
    pytest.param(b"A\nB\nC\nD\nE\n", b"A1\nB\nC1\nD\nE1\n", b"A2\nB\nC\nD\nE2\n",
                 id="a_change_only_ours_made_keeps_conflicts_apart"),
    pytest.param(b"0\n1\n2\n", b"x\n0\nz\n1\n", b"y\n0\nz\n1\nx\n",
                 id="a_change_both_sides_made_is_common_text_between_conflicts"),
    pytest.param(b"base", b"ours", b"theirs", id="no_final_newline"),
    pytest.param(b"x\n", b"o\nx", b"t\nx", id="no_final_newline_after_a_conflict"),
]


@pytest.mark.parametrize(("base", "ours", "theirs"), MERGE_FILE_CASES)
def test_merge3_matches_git_merge_file(base: bytes, ours: bytes, theirs: bytes):
    _assert_merge3_matches_git(base, ours, theirs)


def test_merge3_keeps_conflicts_apart_by_lines_without_letters_like_git_merge(tmp_path: Path):
    """
    The one rule `git merge-file` has and `git merge` does not: it also joins conflicts
    apart by more than 3 lines when none of those lines holds a letter or digit.
    merge3 is the line merge of `pygit merge`, so it follows `git merge` here.
    """
    base, ours, theirs = b"A\n\n}\n\n{\nF\n", b"A1\n\n}\n\n{\nF1\n", b"A2\n\n}\n\n{\nF2\n"
    repo = tmp_path / "git"
    repo.mkdir()

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=repo, env=MERGE_ENV, capture_output=True)

    git("init", "-q", "-b", "main")
    for branch, content in (("main", base), ("feature", theirs), ("main", ours)):
        if branch == "feature":
            git("checkout", "-q", "-b", "feature")
        elif git("rev-parse", "-q", "--verify", "HEAD").returncode == 0:
            git("checkout", "-q", "main")
        (repo / "f").write_bytes(content)
        git("add", "f")
        git("commit", "-q", "-m", branch).check_returncode()
    assert git("merge", "feature").returncode == 1

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert (res.content, res.conflict_count) == ((repo / "f").read_bytes(), 2)


# No line repeats within a file: base lines are all different, and an edit only adds
# one of NEW_LINES the side does not hold yet. Every diff merge3 takes (base against each
# side, and ours against theirs inside a conflict) then has a single best alignment, so
# git's diff heuristics, which only choose between equally good ones, never come in.
# Both sides edit around the same spots: overlapping edits, conflicts and conflicts
# close together are common.
NEW_LINES = [b"x\n", b"y\n", b"z\n", b"w\n"]


@st.composite
def merge_file_inputs(draw) -> tuple[bytes, bytes, bytes]:
    base = [f"{i}\n".encode() for i in range(draw(st.integers(min_value=0, max_value=16)))]
    spots = draw(st.lists(st.integers(min_value=0, max_value=len(base)), min_size=1, max_size=3))

    def edited() -> list[bytes]:
        lines = list(base)
        for _ in range(draw(st.integers(min_value=1, max_value=4))):
            at = min(max(draw(st.sampled_from(spots)) + draw(st.integers(min_value=-1, max_value=1)), 0), len(lines))
            op = draw(st.sampled_from(["replace", "insert", "delete"]))
            unused = [line for line in NEW_LINES if line not in lines]
            if op == "delete":
                if at < len(lines):
                    del lines[at]
            elif unused:
                new = draw(st.sampled_from(unused))
                if op == "insert" or at == len(lines):
                    lines.insert(at, new)
                else:
                    lines[at] = new
        return lines

    ours, theirs = edited(), edited()
    final = draw(st.sampled_from([b"", b"end"]))  # sometimes no line break at the end
    return tuple(b"".join(lines) + final for lines in (base, ours, theirs))


@settings(max_examples=300, deadline=None)
@given(files=merge_file_inputs())
@example(files=(b"0\n1\n2\n", b"x\n0\nz\n1\n", b"y\n0\nz\n1\nx\n"))  # the same insertion between two conflicts
def test_merge3_matches_git_merge_file_on_generated_files(files):
    _assert_merge3_matches_git(*files)


# ---------------------------------------------------------------------------
# Commands run while a merge conflict is in progress (index has stage 1-3 entries).
# A conflicted path has no merged (stage 0) entry, so every command must handle it
# explicitly instead of treating one of its stages as "the" entry.
# History is built with native git; the conflict itself comes from `pygit merge`.
# ---------------------------------------------------------------------------

def _git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def _git_commit_all(repo: Path, message: str) -> None:
    _git_out(repo, "add", "-A")
    _git_out(repo, "commit", "-q", "-m", message)


@pytest.fixture
def content_conflict(compat_repo: Path) -> Path:
    """main and feature change c.txt differently; ok.txt is untouched. Merge -> conflict on c.txt."""
    (compat_repo / "c.txt").write_text("base\n")
    (compat_repo / "ok.txt").write_text("unrelated\n")
    _git_commit_all(compat_repo, "base")
    _git_out(compat_repo, "checkout", "-q", "-b", "feature")
    (compat_repo / "c.txt").write_text("theirs\n")
    _git_commit_all(compat_repo, "feature")
    _git_out(compat_repo, "checkout", "-q", "main")
    (compat_repo / "c.txt").write_text("ours\n")
    _git_commit_all(compat_repo, "main")

    assert main(["merge", "feature"]) == 1
    assert Index.read_from(compat_repo).unmerged_paths() == ["c.txt"]
    return compat_repo


@pytest.mark.parametrize("args", [["diff", "--cached"], ["diff", "--cached", "--numstat"]], ids=["patch", "numstat"])
def test_diff_cached_reports_unmerged_path_like_git(content_conflict: Path, capsysbinary, args):
    """git prints '* Unmerged path c.txt' (or '0<TAB>0<TAB>c.txt'); the file is not 'deleted'."""
    capsysbinary.readouterr()
    assert main(args) == 0
    pygit_out = capsysbinary.readouterr().out

    git_out = subprocess.run(["git", *args], cwd=content_conflict, check=True, capture_output=True).stdout
    assert pygit_out == git_out


def test_diff_unstaged_reports_unmerged_path(content_conflict: Path, capsysbinary):
    """
    git shows a combined diff (diff --cc) here, which pygit does not implement; pygit
    reports the path as unmerged instead of silently diffing against one stage.
    """
    capsysbinary.readouterr()
    assert main(["diff"]) == 0
    assert capsysbinary.readouterr().out == b"* Unmerged path c.txt\n"


@pytest.mark.parametrize("target", ["feature", "main"], ids=["other_branch", "current_branch"])
def test_checkout_refuses_while_index_is_unmerged(content_conflict: Path, capsys, target: str):
    """
    Like git: 'you need to resolve your current index first'; nothing is touched and the
    merge stays in progress. Checking out the branch you are on is no exception (git
    has no "already on" shortcut here).
    """
    capsys.readouterr()
    assert main(["checkout", target]) == 1

    assert capsys.readouterr().err == (
        "error: you need to resolve your current index first\nc.txt: needs merge\n"
    )
    assert get_head(content_conflict)[0] == "main"
    assert Index.read_from(content_conflict).unmerged_paths() == ["c.txt"]
    assert "<<<<<<<" in (content_conflict / "c.txt").read_text()
    assert (content_conflict / ".pygit" / "MERGE_HEAD").is_file()


@pytest.mark.parametrize(
    "leave",
    ["force_switch", "resolve_then_switch", "resolve_then_checkout_current_branch"],
)
def test_checkout_ends_the_merge_so_the_next_commit_has_one_parent(content_conflict: Path, leave: str):
    """
    If MERGE_HEAD survived 'checkout -f', the next commit on any branch would silently
    become a merge commit with the abandoned branch as second parent. git removes the
    merge state on every successful checkout, including of the current branch.
    """
    repo = content_conflict
    _git_out(repo, "branch", "other")  # same commit as main
    if leave == "force_switch":
        assert main(["checkout", "-f", "other"]) == 0
    else:
        (repo / "c.txt").write_text("resolved\n")
        assert main(["add", "c.txt"]) == 0
        target = "other" if leave == "resolve_then_switch" else "main"
        assert main(["checkout", target]) == 0  # resolved c.txt is carried over (main == target)

    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()

    (repo / "next.txt").write_text("next\n")
    assert main(["add", "next.txt"]) == 0
    assert main(["commit", "-m", "next", "--author", "A <a@e.com>", "--date", "1700000500 +0000"]) == 0
    commit_and_parents = _git_out(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert len(commit_and_parents) == 2  # the commit and exactly one parent


def test_add_of_deleted_conflicted_file_stages_the_deletion(content_conflict: Path):
    """Resolving a conflict by deleting the file: 'add <path>' removes all its stages."""
    (content_conflict / "c.txt").unlink()

    assert main(["add", "c.txt"]) == 0

    index = Index.read_from(content_conflict)
    assert not index.has_conflicts()
    assert "c.txt" not in index.all_paths()
    assert _git_out(content_conflict, "status", "--porcelain") == "D  c.txt\n"


def test_abort_removes_conflicted_file_that_head_does_not_have(compat_repo: Path):
    """
    Modify/delete: ours deleted gone.txt, theirs modified it. The merge leaves theirs'
    version in the worktree (stages 1 and 3 only). Aborting must remove it again,
    because HEAD does not have it.
    """
    (compat_repo / "gone.txt").write_text("base\n")
    _git_commit_all(compat_repo, "base")
    _git_out(compat_repo, "checkout", "-q", "-b", "feature")
    (compat_repo / "gone.txt").write_text("theirs edit\n")
    _git_commit_all(compat_repo, "feature")
    _git_out(compat_repo, "checkout", "-q", "main")
    (compat_repo / "gone.txt").unlink()
    _git_commit_all(compat_repo, "main deletes")

    assert main(["merge", "feature"]) == 1
    assert (compat_repo / "gone.txt").is_file()
    assert Index.read_from(compat_repo).unmerged_paths() == ["gone.txt"]

    assert main(["merge", "--abort"]) == 0

    assert not (compat_repo / "gone.txt").exists()
    assert _git_out(compat_repo, "status", "--porcelain") == ""


# ---------------------------------------------------------------------------
# Merge preconditions: the index must equal HEAD before a 3-way merge.
# git builds the merge result in the index, so it refuses when anything is staged;
# unstaged edits are allowed unless the merge touches that path.
# Oracle: git merge on a byte-for-byte copy of the same repository.
# ---------------------------------------------------------------------------

@pytest.fixture
def diverged(compat_repo: Path) -> Path:
    """base: a.txt, b.txt. feature changes b.txt; main adds c.txt. A 3-way merge is clean."""
    (compat_repo / "a.txt").write_text("a\n")
    (compat_repo / "b.txt").write_text("b\n")
    _git_commit_all(compat_repo, "base")
    _git_out(compat_repo, "checkout", "-q", "-b", "feature")
    (compat_repo / "b.txt").write_text("b theirs\n")
    _git_commit_all(compat_repo, "feature")
    _git_out(compat_repo, "checkout", "-q", "main")
    (compat_repo / "c.txt").write_text("c\n")
    _git_commit_all(compat_repo, "main")
    return compat_repo


def _stage_edit(repo: Path) -> None:
    (repo / "a.txt").write_text("a staged\n")
    _git_out(repo, "add", "a.txt")


def _stage_new_file(repo: Path) -> None:
    (repo / "n.txt").write_text("new\n")
    _git_out(repo, "add", "n.txt")


def _stage_deletion(repo: Path) -> None:
    _git_out(repo, "rm", "-q", "a.txt")


def _stage_mode_change(repo: Path) -> None:
    (repo / "a.txt").chmod(0o755)
    _git_out(repo, "add", "a.txt")


def _stage_edit_of_merged_path(repo: Path) -> None:
    (repo / "b.txt").write_text("b mine\n")  # the merge would overwrite this staged edit
    _git_out(repo, "add", "b.txt")


def _stage_then_restore(repo: Path) -> None:
    _stage_edit(repo)
    (repo / "a.txt").write_text("a\n")
    _git_out(repo, "add", "a.txt")  # index == HEAD again


def _edit_without_staging(repo: Path) -> None:
    (repo / "a.txt").write_text("a unstaged\n")


def _content_or_none(path: Path):
    return path.read_bytes() if path.exists() else None


@pytest.mark.parametrize(
    ("local_change", "git_refuses"),
    [
        (_stage_edit, True),
        (_stage_new_file, True),
        (_stage_deletion, True),
        (_stage_mode_change, True),
        (_stage_edit_of_merged_path, True),
        (_stage_then_restore, False),
        (_edit_without_staging, False),
    ],
    ids=lambda v: v.__name__.lstrip("_") if callable(v) else None,
)
def test_merge_requires_index_to_match_head(diverged: Path, tmp_path: Path, git_listing, local_change, git_refuses):
    """
    The merge commit is built from the whole index, so without this check an unrelated
    staged change would be silently committed as part of the merge (and a staged edit
    of a merged path overwritten). git refuses (exit 2) as soon as the index differs from HEAD,
    in content, mode or presence, and changes nothing. Edits that are not staged are
    carried over.
    """
    local_change(diverged)
    git_copy = tmp_path / "git_copy"
    shutil.copytree(diverged, git_copy, symlinks=True)
    head_before = _git_out(diverged, "rev-parse", "HEAD")

    pygit_rc = main(["merge", "feature", "-m", "merge"])
    git_rc = subprocess.run(
        ["git", "merge", "feature", "-m", "merge"], cwd=git_copy, capture_output=True
    ).returncode

    assert git_rc == (2 if git_refuses else 0)  # the scenario still means what it says
    assert pygit_rc == git_rc
    if git_refuses:
        assert _git_out(diverged, "rev-parse", "HEAD") == head_before
    else:
        assert _git_out(diverged, "rev-parse", "HEAD^{tree}", "HEAD^@") == _git_out(
            git_copy, "rev-parse", "HEAD^{tree}", "HEAD^@"
        )
    assert git_listing.staged(diverged) == git_listing.staged(git_copy)
    assert _git_out(diverged, "status", "--porcelain") == _git_out(git_copy, "status", "--porcelain")
    assert _content_or_none(diverged / "a.txt") == _content_or_none(git_copy / "a.txt")
    assert not (diverged / ".pygit" / "MERGE_HEAD").exists()


def test_merge_refusal_lists_every_staged_path(diverged: Path, capsys):
    """git's message: sorted paths on one line, separated by spaces."""
    _stage_new_file(diverged)
    _stage_edit(diverged)
    capsys.readouterr()

    assert main(["merge", "feature"]) == 2

    assert capsys.readouterr().err == (
        "error: Your local changes to the following files would be overwritten by merge:\n"
        "  a.txt n.txt\n"
    )


@pytest.mark.parametrize("merged", ["older", "newer"], ids=["already_up_to_date", "fast_forward"])
def test_merge_without_a_merge_commit_keeps_staged_changes(compat_repo: Path, git_listing, merged: str):
    """
    No merge commit is built, so git allows staged changes here and carries them over:
    'Already up to date.' (HEAD stays), or a fast-forward that does not touch the
    staged path (HEAD moves to the merged commit).
    """
    (compat_repo / "a.txt").write_text("a\n")
    _git_commit_all(compat_repo, "older")
    _git_out(compat_repo, "branch", "older")
    (compat_repo / "b.txt").write_text("b\n")
    _git_commit_all(compat_repo, "newer")
    _git_out(compat_repo, "branch", "newer")
    if merged == "newer":
        _git_out(compat_repo, "reset", "-q", "--hard", "older")  # main is behind: fast-forward
    _stage_new_file(compat_repo)

    assert main(["merge", merged]) == 0

    assert _git_out(compat_repo, "rev-parse", "HEAD") == _git_out(compat_repo, "rev-parse", "newer")
    assert git_listing.staged(compat_repo) == git_listing.tree(compat_repo, "HEAD") + [
        git_listing.worktree_file(compat_repo, "n.txt")
    ]


# ---------------------------------------------------------------------------
# Differential test against `git merge` (DD 6.2): generated base/ours/theirs trees and
# local worktree edits. Git builds the repository; `git merge` and `pygit merge` run on
# two copies and must agree on the exit code, the index (all stages), the worktree
# (bytes, modes, symlinks), HEAD's tree and parents, and MERGE_HEAD.
# state = (base, ours, theirs, disk): each maps path -> index into MERGE_VERSIONS.
#   ours None: main IS the base commit, so the merge is a fast-forward.
#   disk None: the worktree equals HEAD; otherwise it is the full worktree content.
# The index always equals HEAD (staged changes are covered by the tests above).
# ---------------------------------------------------------------------------

MERGE_PATHS = ["a", "b", "d", "d/x", "d/y"]
MERGE_VERSIONS = [  # (git mode, blob content); edits on lines 1, 3 and 5 of the same file
    (0o100644, b"1\n2\n3\n4\n5\n"),  # 0
    (0o100644, b"X\n2\n3\n4\n5\n"),  # 1: line 1 edited
    (0o100644, b"1\n2\n3\n4\nY\n"),  # 2: line 5 edited
    (0o100644, b"1\n2\nP\n4\n5\n"),  # 3: line 3 edited (conflicts with 4)
    (0o100644, b"1\n2\nQ\n4\n5\n"),  # 4: line 3 edited differently
    (0o100755, b"1\n2\n3\n4\n5\n"),  # 5: 0 made executable
    (0o100755, b"1\n2\nP\n4\n5\n"),  # 6: 3 made executable
    (0o120000, b"t1"),  # 7: symlinks (dangling is fine)
    (0o120000, b"t2"),  # 8
    (0o120000, b"t3"),  # 9
    (0o100644, b"other\n"),  # 10: shares no line with 0-6
]
SIMILAR_TEXT = set(range(7))  # versions 0-6 share most of their lines
MERGE_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_AUTHOR_DATE": "1700000000 +0000",
    "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": "1700000000 +0000",
}


def _valid_tree(tree: dict) -> bool:
    """A tree cannot hold a file 'd' and a directory 'd/' at once."""
    return not ("d" in tree and any(p.startswith("d/") for p in tree))


def _edit_tree(draw, base: dict) -> dict:
    """base with each path changed (new version or removed) with probability 1/3."""
    out = dict(base)
    for path in MERGE_PATHS:
        if draw(st.integers(0, 2)) == 0:
            version = draw(st.sampled_from([None, *range(len(MERGE_VERSIONS))]))
            if version is None:
                out.pop(path, None)
            else:
                out[path] = version
    if not _valid_tree(out):
        out.pop("d")
    return out


@st.composite
def merge_states(draw):
    tree = st.dictionaries(st.sampled_from(MERGE_PATHS), st.integers(0, len(MERGE_VERSIONS) - 1), max_size=4)
    base = draw(tree.filter(_valid_tree))
    ours = None if draw(st.integers(0, 4)) == 0 else _edit_tree(draw, base)
    theirs = _edit_tree(draw, base)
    disk = _edit_tree(draw, base if ours is None else ours) if draw(st.booleans()) else None
    return base, ours, theirs, disk


def _git_sees_a_rename(base: dict, ours: dict, theirs: dict) -> bool:
    """
    git's merge detects renames (-X no-renames does not turn that off for merge-ort):
    a side that deletes p and adds a similar q has "moved" p, and the other side's change
    to p follows it to q. pygit has no rename detection (not in the DD). True if such a
    pair exists and the outcome depends on it: the other side changed p or also has q,
    or added a file in p's directory (git then sees the directory renamed and moves that
    file along: "CONFLICT (file location)").
    """
    for side, other in ((ours, theirs), (theirs, ours)):
        for p in [p for p in base if p not in side]:
            directory = posixpath.dirname(p)
            added_in_directory = bool(directory) and any(
                r.startswith(directory + "/") and r not in base for r in other)
            for q in [q for q in side if q not in base]:
                similar = (base[p] in SIMILAR_TEXT and side[q] in SIMILAR_TEXT) or (
                    MERGE_VERSIONS[base[p]][1] == MERGE_VERSIONS[side[q]][1]
                )
                if similar and (other.get(p) != base[p] or q in other or added_in_directory):
                    return True
    return False


def _mgit(repo: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, input=stdin, capture_output=True, text=True, check=True, env=env or MERGE_ENV,
    ).stdout


def _build_merge_repo(repo: Path, base: dict, ours: dict | None, theirs: dict, disk: dict | None, branch: str) -> None:
    _mgit(repo, "init", "-q", "-b", "main")
    _mgit(repo, "config", "user.name", "A")  # pygit's merge commit reads its identity from config
    _mgit(repo, "config", "user.email", "a@example.com")
    shas = [
        subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=content,
                       capture_output=True, check=True).stdout.decode().strip()
        for _, content in MERGE_VERSIONS
    ]
    # git treats the empty tree as built in and never writes it; pygit needs the object
    subprocess.run(["git", "hash-object", "-w", "-t", "tree", "--stdin"], cwd=repo, input=b"",
                   capture_output=True, check=True)

    scratch_env = {**MERGE_ENV, "GIT_INDEX_FILE": str(repo / ".git" / "scratch-index")}

    def commit(tree: dict, *parents: str) -> str:
        _mgit(repo, "read-tree", "--empty", env=scratch_env)
        info = "".join(f"{MERGE_VERSIONS[v][0]:o} {shas[v]}\t{p}\n" for p, v in sorted(tree.items()))
        _mgit(repo, "update-index", "--index-info", stdin=info, env=scratch_env)
        tree_sha = _mgit(repo, "write-tree", env=scratch_env).strip()
        return _mgit(repo, "commit-tree", tree_sha, *(a for p in parents for a in ("-p", p)), "-m", "c").strip()

    base_commit = commit(base)
    main_commit = base_commit if ours is None else commit(ours, base_commit)
    _mgit(repo, "update-ref", "refs/heads/main", main_commit)
    _mgit(repo, "update-ref", f"refs/heads/{branch}", commit(theirs, base_commit))
    (repo / ".git" / "scratch-index").unlink()

    _mgit(repo, "read-tree", "main")  # index == HEAD
    head = base if ours is None else ours
    for path, v in sorted((head if disk is None else disk).items()):
        mode, content = MERGE_VERSIONS[v]
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == 0o120000:
            os.symlink(content, target)
        else:
            target.write_bytes(content)
            target.chmod(0o755 if mode == 0o100755 else 0o644)


def _merge_snapshot(repo: Path, git_dir: str) -> dict:
    """Everything a merge can change, as git reads it."""
    worktree = {}
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in (".git", ".pygit")]
        for name in dirs + files:
            p = Path(root) / name
            rel = p.relative_to(repo).as_posix()
            if p.is_symlink():
                worktree[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                worktree[rel] = ("dir",)
            else:
                worktree[rel] = ("file", p.read_bytes(), bool(p.stat().st_mode & 0o100))
    git = ("git", f"--git-dir={repo / git_dir}")
    merge_head = repo / git_dir / "MERGE_HEAD"
    return {
        "index": subprocess.run([*git, "ls-files", "--stage"], capture_output=True, text=True, check=True).stdout,
        "HEAD tree and parents": subprocess.run(
            [*git, "rev-parse", "HEAD^{tree}", "HEAD^@"], capture_output=True, text=True, check=True
        ).stdout,
        "MERGE_HEAD": merge_head.read_text() if merge_head.exists() else None,
        "worktree": worktree,
    }


def _assert_merge_matches_git(state: tuple, branch: str) -> None:
    """Build the repository, run `git merge` and `pygit merge` on two copies, compare."""
    base, ours, theirs, disk = state
    with tempfile.TemporaryDirectory() as tmp:
        built = Path(tmp) / "built"
        built.mkdir()
        _build_merge_repo(built, base, ours, theirs, disk, branch)
        with_git, with_pygit = Path(tmp) / "git", Path(tmp) / "pygit"
        shutil.copytree(built, with_git, symlinks=True)
        shutil.copytree(built, with_pygit, symlinks=True)
        (with_pygit / ".git").rename(with_pygit / ".pygit")

        args = ["merge", branch, "-m", "merge"]
        git_rc = subprocess.run(["git", *args], cwd=with_git, capture_output=True, env=MERGE_ENV).returncode
        cwd = os.getcwd()
        try:
            os.chdir(with_pygit)
            pygit_rc = main(args)
        finally:
            os.chdir(cwd)

        assert pygit_rc == git_rc
        if git_rc == 2:
            # The merge refused (staged or local changes in the way), so pygit must not
            # have touched anything. git's own state is no oracle here: after a refused
            # strategy, git restores its pre-merge state with a hard reset and its
            # auto-stash, which can rewrite the worktree, even delete an untracked file.
            assert _merge_snapshot(with_pygit, ".pygit") == _merge_snapshot(built, ".git")
        else:
            assert _merge_snapshot(with_pygit, ".pygit") == _merge_snapshot(with_git, ".git")


# Hand-picked merges, one per rule; state = (base, ours, theirs, disk) as above.
# Each id says what git does in that case.
MERGE_SCENARIOS = [
    # file/directory conflicts are decided on the merge's outcome
    pytest.param(({"d": 0, "a": 0}, {"d": 0, "a": 1}, {"d/x": 0, "a": 0}, None), "feat",
                 id="theirs_replaces_file_by_dir_ours_edits_elsewhere_is_clean"),
    pytest.param(({"d": 0}, {"d": 1}, {"d/x": 10}, None), "feat",
                 id="modify_delete_conflict_moves_to_d~HEAD_when_d/x_survives"),
    pytest.param(({}, {"d": 0}, {"d/x": 0}, None), "feat",
                 id="ours_file_d_moves_to_d~HEAD"),
    pytest.param(({}, {"d/x": 0}, {"d": 0}, None), "f/x",
                 id="theirs_file_d_moves_to_d~f_x_slash_replaced"),
    pytest.param(({"d": 0}, {"d": 1, "d~HEAD": 0}, {"d/x": 10}, None), "feat",
                 id="taken_name_d~HEAD_gets_suffix_0"),
    # line merge: the conflict markers hold only the lines the two sides disagree on
    pytest.param(({"b": 0}, {"a": 3, "b": 0}, {"a": 4, "b": 0}, None), "feat",
                 id="add_add_similar_files_conflict_only_on_the_line_that_differs"),
    pytest.param(({"a": 10}, {"a": 1}, {"a": 2}, None), "feat",
                 id="similar_rewrites_conflicts_3_lines_apart_join"),
    # modes
    pytest.param(({}, {"a": 0}, {"a": 5}, None), "feat",
                 id="add_add_same_content_different_modes_conflicts"),
    pytest.param(({"a": 5}, {"a": 4}, {"a": 6}, None), "feat",
                 id="content_conflict_worktree_gets_3way_merged_mode_644"),
    pytest.param(({"a": 0}, {"a": 5}, {"a": 3}, None), "feat",
                 id="ours_chmod_theirs_edit_merge_cleanly_to_755"),
    pytest.param(({"a": 0}, {"a": 6}, {"a": 4}, None), "feat",
                 id="content_conflict_keeps_ours_755"),
    # symlinks
    pytest.param(({"a": 0}, {"a": 7}, {"a": 1}, None), "feat",
                 id="distinct_types_theirs_file_moves_to_a~feat"),
    pytest.param(({}, {"a": 0}, {"a": 7}, None), "feat",
                 id="distinct_types_ours_file_moves_to_a~HEAD"),
    pytest.param(({"a": 7}, {"a": 8}, {"a": 9}, None), "feat",
                 id="symlink_retargeted_on_both_sides_conflicts_without_line_merge"),
    pytest.param(({}, {"a": 7}, {"a": 8}, None), "feat",
                 id="add_add_symlinks_conflict"),
    # local changes in the way of the merge's worktree update: refused, nothing touched
    pytest.param(({"d/x": 0, "a": 0}, {"d/x": 0, "a": 1}, {"d": 0, "a": 0}, {"d/x": 0, "d/y": 0, "a": 1}), "feat",
                 id="untracked_file_in_a_directory_theirs_replaces"),
    pytest.param(({"a": 0}, {"a": 1}, {"a": 0, "b": 2}, {"a": 1, "b": 10}), "feat",
                 id="untracked_file_where_theirs_adds_one"),
    pytest.param(({"a": 0, "b": 0}, {"a": 1, "b": 0}, {"a": 0, "b": 2}, {"a": 1, "b": 10}), "feat",
                 id="dirty_file_theirs_changes"),
    pytest.param(({"a": 0}, {"a": 1}, {"a": 0, "d/x": 0}, {"a": 1, "d": 10}), "feat",
                 id="untracked_file_d_where_theirs_adds_d/x"),
    # fast-forward: a switch to theirs, not a 3-way merge
    pytest.param(({"d": 0}, None, {"d/x": 0}, None), "feat",
                 id="fast_forward_replaces_file_by_directory"),
    pytest.param(({"a": 0, "b": 0}, None, {"a": 0, "b": 1}, {"a": 1, "b": 0}), "feat",
                 id="fast_forward_keeps_an_unrelated_dirty_file"),
]


@pytest.mark.parametrize(("state", "branch"), MERGE_SCENARIOS)
def test_merge_matches_native_git_in_chosen_scenarios(state, branch):
    _assert_merge_matches_git(state, branch)


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(state=merge_states(), branch=st.sampled_from(["feat", "f/x"]))
def test_merge_matches_native_git_on_generated_states(state, branch):
    base, ours, theirs, _ = state
    if ours is not None:  # a fast-forward merges nothing
        assume(not _git_sees_a_rename(base, ours, theirs))
    _assert_merge_matches_git(state, branch)


# ---------------------------------------------------------------------------
# `merge --abort` is git's `reset --merge`: only the paths the merge changed (or that
# were staged since) go back to HEAD; local edits made before the merge survive.
# Each case: a conflicted merge, then something done to the repository, then abort.
# The same steps run with git and with pygit on two copies; abort's exit code and the
# resulting index, worktree, HEAD and MERGE_HEAD must be equal.
# State: c conflicts (line 3 edited on both sides), b merges cleanly (feat edits it),
# u is not touched by the merge.
# ---------------------------------------------------------------------------

ABORT_STATE = ({"c": 0, "b": 0, "u": 0}, {"c": 3, "b": 0, "u": 0}, {"c": 4, "b": 1, "u": 0})


def _write(path: str, content: str):
    return lambda repo, add: (repo / path).write_text(content)


def _write_and_add(path: str, content: str):
    def act(repo, add):
        (repo / path).write_text(content)
        add(repo, path)
    return act


ABORT_CASES = [
    pytest.param(ABORT_STATE, {"c": 3, "b": 0, "u": 10}, None,
                 id="keeps_an_edit_made_before_the_merge"),
    pytest.param(ABORT_STATE, None, _write("b", "edited after the merge\n"),
                 id="refuses_when_a_merged_file_was_edited_after_the_merge"),
    pytest.param(ABORT_STATE, None, _write("c", "resolved\n"),
                 id="resets_an_edited_conflicted_file"),
    pytest.param(ABORT_STATE, None, _write_and_add("c", "resolved\n"),
                 id="resets_a_resolved_and_added_conflict"),
    pytest.param(ABORT_STATE, None, _write("n", "new\n"),
                 id="keeps_a_file_created_after_the_merge"),
    pytest.param(ABORT_STATE, None, _write_and_add("n", "new\n"),
                 id="removes_a_file_staged_after_the_merge"),
    pytest.param(ABORT_STATE, None, _write_and_add("u", "staged after the merge\n"),
                 id="resets_a_file_staged_after_the_merge"),
    pytest.param(({"d": 0}, {"d": 1}, {"d/x": 10}), None, None,
                 id="restores_a_file_the_merge_moved_aside_for_a_directory"),
]


def _pygit_in(repo: Path, *args: str) -> int:
    cwd = os.getcwd()
    try:
        os.chdir(repo)
        return main(list(args))
    finally:
        os.chdir(cwd)


@pytest.mark.parametrize(("state", "disk", "after_merge"), ABORT_CASES)
def test_merge_abort_matches_native_git(tmp_path: Path, state, disk, after_merge):
    built, with_git, with_pygit = tmp_path / "built", tmp_path / "git", tmp_path / "pygit"
    built.mkdir()
    _build_merge_repo(built, *state, disk, "feat")
    shutil.copytree(built, with_git, symlinks=True)
    shutil.copytree(built, with_pygit, symlinks=True)
    (with_pygit / ".git").rename(with_pygit / ".pygit")

    def git(*args: str) -> int:
        return subprocess.run(["git", *args], cwd=with_git, capture_output=True, env=MERGE_ENV).returncode

    assert git("merge", "feat") == 1  # the scenario really is a conflicted merge
    assert _pygit_in(with_pygit, "merge", "feat") == 1
    if after_merge is not None:
        after_merge(with_git, lambda repo, path: git("add", path))
        after_merge(with_pygit, lambda repo, path: _pygit_in(repo, "add", path))

    assert _pygit_in(with_pygit, "merge", "--abort") == git("merge", "--abort")
    assert _merge_snapshot(with_pygit, ".pygit") == _merge_snapshot(with_git, ".git")
