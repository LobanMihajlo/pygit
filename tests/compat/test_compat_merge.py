"""
pygit merge against native git (DD Sections 5.2, 5.3, 6.2 and 7 M5): merge bases, the
3-way line merge, commands during a conflict, and whole merges and aborts on generated
and hand-picked repository states.
"""

import os
import posixpath
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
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
from generators import draws, share

# Fixed identity and dates: git's commits get the same SHAs on every run.
MERGE_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_AUTHOR_DATE": "1700000000 +0000",
    "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": "1700000000 +0000",
}


def _git(repo: Path, *args: str, stdin: bytes | None = None, check: bool = True,
         env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, input=stdin, capture_output=True, check=check,
                          env={**MERGE_ENV, **(env or {})})


def _git_out(repo: Path, *args: str, **kwargs) -> str:
    return _git(repo, *args, **kwargs).stdout.decode()


def _pygit_in(repo: Path, *args: str) -> int:
    cwd = os.getcwd()
    try:
        os.chdir(repo)
        return main(list(args))
    finally:
        os.chdir(cwd)


def _nul_at(at: int, first: bytes = b"1") -> bytes:
    """Lines of text, the first one `first`, with a NUL byte at offset `at` and a line after it."""
    head = first + b"\n"
    data = head + b"a\n" * ((at - len(head)) // 2) + b"a" * ((at - len(head)) % 2) + b"\0\nend\n"
    assert data.index(b"\0") == at
    return data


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
    tree = _git_out(repo, "hash-object", "-t", "tree", "-w", "--stdin", stdin=b"").strip()
    shas: list[str] = []
    for i, ps in enumerate(parents):
        args = [arg for p in ps for arg in ("-p", shas[p])]
        shas.append(_git_out(repo, "commit-tree", tree, *args, "-m", f"c{i}").strip())
    return shas


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(history=two_branch_histories(), data=st.data())
def test_merge_bases_match_git_merge_base(compat_repo: Path, history, data):
    parents, branches = history
    shas = _git_commits(compat_repo, parents)
    a = shas[data.draw(st.sampled_from(branches[0][-2:]))]
    b = shas[data.draw(st.sampled_from(branches[1][-2:]))]
    graph = load_commit_graph(compat_repo, [a, b])

    assert find_merge_bases(graph, a, b) == sorted(_git_out(compat_repo, "merge-base", "--all", a, b, check=False).split())
    for x, y in ((a, b), (b, a)):
        git_is_ancestor = _git(compat_repo, "merge-base", "--is-ancestor", x, y, check=False).returncode
        assert is_ancestor(graph, x, y) == (git_is_ancestor == 0)


# ---------------------------------------------------------------------------
# merge3 against `git merge-file -p` (DD 3.5.2: merge results identical to git's):
# merged bytes and the number of conflicts (git's exit code).
# ---------------------------------------------------------------------------

def _git_merge_file(base: bytes, ours: bytes, theirs: bytes) -> tuple[bytes, int]:
    """git merge-file -p with pygit's labels: (output, number of conflicts)."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, content in (("ours", ours), ("base", base), ("theirs", theirs)):
            (Path(tmp) / name).write_bytes(content)
        res = _git(Path(tmp), "merge-file", "-p", "-L", "HEAD", "-L", "base", "-L", "feature",
                   "ours", "base", "theirs", check=False)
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
    # text in any encoding is merged line by line; git calls a file binary only for a NUL
    # byte in its first 8,000 bytes (git merge-file refuses binary files: see MERGE_SCENARIOS)
    pytest.param(b"caf\xe9\nmid\nna\xefve\n", b"CAF\xc9\nmid\nna\xefve\n", b"caf\xe9\nmid\nNA\xcfVE\n",
                 id="latin1_edits_of_two_lines_merge_cleanly"),
    pytest.param("а\nсвіт\nя\n".encode("cp1251"), "а\nмир\nя\n".encode("cp1251"), "а\nсвет\nя\n".encode("cp1251"),
                 id="cp1251_edits_of_one_line_conflict"),
    pytest.param(_nul_at(8000), _nul_at(8000, b"X"), _nul_at(8000) + b"more\n", id="nul_at_8000_is_text"),
    # The marker lines end with CRLF when ours' and theirs' line before the conflict and
    # base's first line end with CRLF (DD Section 5.3); a file that cannot tell (empty, a
    # single line without a break) leaves it to the next one.
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", id="crlf_conflict_crlf_markers"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", id="crlf_ours_line_before_lf"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\nY\r\nc\r\n", id="crlf_theirs_line_before_lf"),
    pytest.param(b"a\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", id="crlf_base_first_line_lf"),
    pytest.param(b"a\r\nb\nc\r\n", b"a\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n", id="crlf_only_base_first_line_counts"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\r\nX\nc\r\n", b"a\r\nY\nc\r\n", id="crlf_conflicting_lines_do_not_count"),
    pytest.param(b"b\r\nc\r\n", b"X\r\nc\r\n", b"Y\r\nc\r\n", id="crlf_conflict_at_the_start"),
    pytest.param(b"b\r\nc\r\n", b"X\nc\r\n", b"Y\r\nc\r\n", id="crlf_conflict_at_the_start_ours_first_lf"),
    pytest.param(b"", b"X\r\n", b"Y\r\n", id="crlf_empty_base_cannot_tell"),
    pytest.param(b"b", b"X\r\n", b"Y\r\n", id="crlf_base_single_line_without_break"),
    pytest.param(b"b\r\nc", b"X\r\nc", b"Y\r\nc", id="crlf_base_first_line_decides_without_a_final_break"),
    pytest.param(b"a\r\nb\r\n", b"a", b"a\r\nY\r\n", id="crlf_ours_single_line_without_break"),
    pytest.param(b"a\r\nb", b"a\r\nX", b"a\r\nY", id="crlf_added_line_break_is_crlf"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"N1\nN2\nN3\na\r\nX\r\nc\r\n", b"a\r\nY\r\nc\r\n",
                 id="crlf_ours_inserted_lines_before_the_conflict"),
    pytest.param(b"a\r\nb\r\nc\r\n", b"a\r\nX\r\nc\r\n", b"N1\nN2\nN3\na\r\nY\r\nc\r\n",
                 id="crlf_theirs_inserted_lines_before_the_conflict"),
    pytest.param(b"1\r\n2\r\n3\r\n4\r\n5\r\n6\r\n7\r\n", b"1\r\nA\nB\nC\nD\nE\nF\n3\r\n4\r\n5\r\n6\r\nX\r\n",
                 b"1\r\nZ\r\n3\r\n4\r\n5\r\n6\r\nY\r\n", id="crlf_second_conflict_after_a_longer_first"),
    pytest.param(b"1\r\n2\r\n3\r\n4\r\n5\r\n6\r\n7\r\n", b"1\r\nZ\r\n3\r\n4\r\n5\r\n6\r\nX\r\n",
                 b"1\r\nA\nB\nC\nD\nE\nF\n3\r\n4\r\n5\r\n6\r\nY\r\n", id="crlf_second_conflict_after_a_longer_first_on_theirs"),
    # The line before the second conflict ends in CRLF, the one before it in LF ('5' in
    # every file): reading any other line than the one just before the conflict gives LF
    # markers. The first region is a conflict or a change of one side, and three lines
    # long on one side, one on the other, so a miscounted position lands elsewhere.
    pytest.param(b"1\r\n2\r\n3\r\n4\r\n5\n6\r\n7\r\n", b"1\r\nA\nB\nC\n3\r\n4\r\n5\n6\r\nX\r\n",
                 b"1\r\nZ\r\n3\r\n4\r\n5\n6\r\nY\r\n", id="crlf_reads_the_line_just_before_after_a_conflict_ours_longer"),
    pytest.param(b"1\r\n2\r\n3\r\n4\r\n5\n6\r\n7\r\n", b"1\r\nZ\r\n3\r\n4\r\n5\n6\r\nX\r\n",
                 b"1\r\nA\nB\nC\n3\r\n4\r\n5\n6\r\nY\r\n", id="crlf_reads_the_line_just_before_after_a_conflict_theirs_longer"),
    pytest.param(b"1\r\n2\r\n3\r\n4\r\n5\n6\r\n7\r\n", b"1\r\nA\nB\nC\n3\r\n4\r\n5\n6\r\nX\r\n",
                 b"1\r\n2\r\n3\r\n4\r\n5\n6\r\nY\r\n", id="crlf_reads_the_line_just_before_after_a_change_of_ours"),
    pytest.param(b"1\r\n2\r\n3\r\n4\r\n5\n6\r\n7\r\n", b"1\r\n2\r\n3\r\n4\r\n5\n6\r\nX\r\n",
                 b"1\r\nA\nB\nC\n3\r\n4\r\n5\n6\r\nY\r\n", id="crlf_reads_the_line_just_before_after_a_change_of_theirs"),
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
    _git(tmp_path, "init", "-q", "-b", "main")
    for branch, content in (("main", base), ("feature", theirs), ("main", ours)):
        if branch == "feature":
            _git(tmp_path, "checkout", "-q", "-b", "feature")
        elif _git(tmp_path, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode == 0:
            _git(tmp_path, "checkout", "-q", "main")
        (tmp_path / "f").write_bytes(content)
        _git(tmp_path, "add", "f")
        _git(tmp_path, "commit", "-q", "-m", branch)
    assert _git(tmp_path, "merge", "feature", check=False).returncode == 1

    res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")
    assert (res.content, res.conflict_count) == ((tmp_path / "f").read_bytes(), 2)


# No line repeats within a file: base lines are all different, and an edit only adds
# one of NEW_LINES the side does not hold yet. Every diff merge3 takes (base against each
# side, and ours against theirs inside a conflict) then has a single best alignment, so
# git's diff heuristics, which only choose between equally good ones, never come in.
# Both sides edit around the same spots: overlapping edits, conflicts and conflicts
# close together are common.
NEW_LINES = [b"x\n", b"y\n", b"z\n", b"w\n", b"caf\xe9\n", b"\xff\xfe\n"]  # the last two are not UTF-8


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

    def ended(lines: list[bytes]) -> bytes:
        # Each file has its own line ends: LF, CRLF, or CRLF on the lines a drawn set
        # picks (the same lines in every file, so a side can keep base's mixed ends).
        style = draw(st.sampled_from(["lf", "crlf", "mixed"]))
        return b"".join(line[:-1] + b"\r\n" if style == "crlf" or (style == "mixed" and line in crlf_lines)
                        else line for line in lines)

    crlf_lines = set(draw(st.lists(st.sampled_from(base + NEW_LINES), max_size=8)))
    return tuple(ended(lines) + final for lines in (base, ours, theirs))


def _not_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


# What merge_file_inputs must draw (base, ours, theirs), with the least share of draws.
MERGE_FILE_REACH = {
    "crlf": (lambda f: any(b"\r\n" in x for x in f), 0.05),
    "lf_and_crlf_in_one_file": (lambda f: any(b"\r\n" in x and b"\n" in x.replace(b"\r\n", b"") for x in f), 0.05),
    "no_final_line_break": (lambda f: f[0].endswith(b"end"), 0.05),
    "not_utf8": (lambda f: any(_not_utf8(x) for x in f), 0.05),
    "three_different_files": (lambda f: len(set(f)) == 3, 0.05),
}


@pytest.mark.parametrize("feature", MERGE_FILE_REACH)
def test_merge_file_inputs_reach(feature: str):
    has, least = MERGE_FILE_REACH[feature]
    assert share(draws(merge_file_inputs()), has) >= least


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

def _git_commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def content_conflict(compat_repo: Path) -> Path:
    """main and feature change c.txt differently; ok.txt is untouched. Merge -> conflict on c.txt."""
    (compat_repo / "c.txt").write_text("base\n")
    (compat_repo / "ok.txt").write_text("unrelated\n")
    _git_commit_all(compat_repo, "base")
    _git(compat_repo, "checkout", "-q", "-b", "feature")
    (compat_repo / "c.txt").write_text("theirs\n")
    _git_commit_all(compat_repo, "feature")
    _git(compat_repo, "checkout", "-q", "main")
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

    assert pygit_out == _git(content_conflict, *args).stdout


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
    assert get_head(content_conflict).branch == "main"
    assert Index.read_from(content_conflict).unmerged_paths() == ["c.txt"]
    assert "<<<<<<<" in (content_conflict / "c.txt").read_text()
    assert (content_conflict / ".pygit" / "MERGE_HEAD").is_file()


@pytest.mark.parametrize("start_point", [[], ["HEAD"]], ids=["without_a_start_point", "at_head"])
def test_checkout_new_branch_during_a_conflict_like_git(tmp_path: Path, content_conflict: Path, start_point):
    """
    Without a start point, git's `checkout -b` only creates the branch at HEAD and moves
    HEAD there: the unmerged index and the conflicted file stay, the merge state goes.
    With one (even HEAD), it is a full checkout, refused while the index is unmerged.
    """
    git_copy = tmp_path / "git_copy"
    shutil.copytree(content_conflict, git_copy, symlinks=True)

    code = main(["checkout", "-b", "x", *start_point])
    git = subprocess.run(["git", "checkout", "-b", "x", *start_point], cwd=git_copy, capture_output=True)

    def state(repo: Path) -> tuple:
        return (
            (repo / ".pygit" / "HEAD").read_text(),
            _git(repo, "ls-files", "--stage").stdout,
            (repo / "c.txt").read_text(),
            (repo / ".pygit" / "MERGE_HEAD").exists(),
        )
    assert (code, state(content_conflict)) == (git.returncode, state(git_copy))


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
    _git(repo, "branch", "other")  # same commit as main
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


# ---------------------------------------------------------------------------
# Differential test against `git merge` (DD 6.2): a repository state is built with git,
# then `git merge` and `pygit merge` run on two copies and must agree on the exit code,
# the index (all stages), the worktree (bytes, modes, symlinks), HEAD's tree and
# parents, and MERGE_HEAD. Each tree maps path -> index into MERGE_VERSIONS.
# ---------------------------------------------------------------------------

# d~HEAD/keep and d~feat/keep put a directory where a moved file d would go (d~<side>)
# é: a name of two UTF-8 bytes, sorted after every ASCII name
MERGE_PATHS = ["a", "b", "d", "d/x", "d/y", "d~HEAD/keep", "d~feat/keep", "é"]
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
    # Latin-1 text (not UTF-8): merged line by line like any text
    (0o100644, b"caf\xe9\nb\xe4r\nm\xfcde\nk\xf6ln\nna\xefve\n"),  # 11
    (0o100644, b"CAF\xc9\nb\xe4r\nm\xfcde\nk\xf6ln\nna\xefve\n"),  # 12: line 1 edited
    (0o100644, b"caf\xe9\nb\xe4r\nM\xdcDE\nk\xf6ln\nna\xefve\n"),  # 13: line 3 edited
    (0o100644, b"caf\xe9\nb\xe4r\n\xec\xe8\xf0\nk\xf6ln\nna\xefve\n"),  # 14: line 3 edited differently
    # a NUL at offset 8,000 is text, at 7,999 binary (git looks at the first 8,000 bytes)
    (0o100644, _nul_at(8000)),  # 15
    (0o100644, _nul_at(8000, b"X")),  # 16: line 1 edited
    (0o100644, _nul_at(8000) + b"more\n"),  # 17: a line added at the end
    (0o100644, _nul_at(7999)),  # 18
    (0o100644, _nul_at(7999, b"X")),  # 19: line 1 edited
    (0o100644, _nul_at(7999) + b"more\n"),  # 20: a line added at the end
    # CRLF line ends: conflict markers then end with CRLF too
    (0o100644, b"1\r\n2\r\n3\r\n4\r\n5\r\n"),  # 21
    (0o100644, b"1\r\n2\r\nP\r\n4\r\n5\r\n"),  # 22: line 3 edited (conflicts with 23)
    (0o100644, b"1\r\n2\r\nQ\r\n4\r\n5\r\n"),  # 23: line 3 edited differently
]
# Versions git finds similar enough to pair as a rename; versions of different groups
# share no line. The CRLF versions are in the group of 0-6: git's rename similarity
# ignores the CR of a CRLF pair in text, so 1\r\n2\r\n... and 1\n2\n... share every line.
SIMILAR_GROUPS = [set(range(7)) | set(range(21, 24)), set(range(11, 15)), set(range(15, 21))]


@dataclass(frozen=True)
class MergeState:
    """
    What the repository holds before `merge <branch>`. ours and theirs are each a commit
    on top of base; None puts that branch at the base commit itself (ours None: the merge
    is a fast-forward; theirs None: it is already up to date). index None means the index
    equals HEAD; disk None means the worktree equals the index. head_state says what
    HEAD is: main ("branch"), main's commit detached ("detached"), or a branch with no
    commit yet ("unborn": HEAD's tree is empty and the merge is a fast-forward from it).
    """
    base: dict
    ours: dict | None
    theirs: dict | None
    index: dict | None = None
    disk: dict | None = None
    branch: str = "feat"
    head_state: str = "branch"

    @property
    def head(self) -> dict:
        if self.head_state == "unborn":
            return {}
        return self.base if self.ours is None else self.ours

    @property
    def fast_forward(self) -> bool:
        return self.ours is None or self.head_state == "unborn"


def _valid_tree(tree: dict) -> bool:
    """A tree cannot hold a file 'd' and a directory 'd/' at once."""
    return not ("d" in tree and any(p.startswith("d/") for p in tree))


def _file_dir_clash(t1: dict, t2: dict) -> bool:
    """One tree has a file 'd' while the other has paths under 'd/'."""
    return not _valid_tree({**t1, **t2})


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
def merge_states(draw) -> MergeState:
    tree = st.dictionaries(st.sampled_from(MERGE_PATHS), st.integers(0, len(MERGE_VERSIONS) - 1), max_size=4)
    base = draw(tree.filter(_valid_tree))
    ours = None if draw(st.integers(0, 4)) == 0 else _edit_tree(draw, base)
    theirs = _edit_tree(draw, base)
    head_state = draw(st.sampled_from(["branch", "branch", "detached", "unborn"]))
    head = {} if head_state == "unborn" else base if ours is None else ours
    index = _edit_tree(draw, head) if draw(st.integers(0, 4)) == 0 else None
    disk = _edit_tree(draw, head if index is None else index) if draw(st.booleans()) else None
    return MergeState(base, ours, theirs, index, disk, draw(st.sampled_from(["feat", "f/x"])), head_state)


def _versions(state: MergeState) -> set:
    return {v for tree in (state.base, state.ours or {}, state.theirs or {}) for v in tree.values()}


def _both_change_a_path_differently(state: MergeState) -> bool:
    if state.ours is None or state.theirs is None:
        return False
    return any(len({state.base.get(p), state.ours.get(p), state.theirs.get(p)}) == 3 for p in MERGE_PATHS)


def _symlink_and_file_over_a_symlink_base(state: MergeState) -> bool:
    """A path one side turns into a regular file while the other keeps a symlink, both
    from a symlink base: git keeps the base stage with the symlink, not the moved file."""
    if state.fast_forward or state.ours is None or state.theirs is None:
        return False
    def is_link(version: int) -> bool:
        return MERGE_VERSIONS[version][0] == 0o120000
    return any(
        p in state.base and p in state.ours and p in state.theirs
        and is_link(state.base[p]) and is_link(state.ours[p]) != is_link(state.theirs[p])
        for p in MERGE_PATHS
    )


# What merge_states must draw, with the least share of draws that has it.
MERGE_STATE_REACH = {
    "non_ascii_path": (lambda m: any("é" in tree for tree in (m.base, m.ours or {}, m.theirs or {})), 0.05),
    "both_sides_change_a_path_differently": (_both_change_a_path_differently, 0.05),
    "fast_forward": (lambda m: m.fast_forward, 0.05),
    "unborn": (lambda m: m.head_state == "unborn", 0.05),
    "detached": (lambda m: m.head_state == "detached", 0.05),
    "staged_change": (lambda m: m.index is not None, 0.05),
    "unstaged_change": (lambda m: m.disk is not None, 0.05),
    "crlf": (lambda m: bool(_versions(m) & {21, 22, 23}), 0.05),
    "binary": (lambda m: bool(_versions(m) & {18, 19, 20}), 0.05),
    "not_utf8": (lambda m: bool(_versions(m) & {11, 12, 13, 14}), 0.05),
    "symlink": (lambda m: bool(_versions(m) & {7, 8, 9}), 0.05),
    "symlink_and_file_over_a_symlink_base": (_symlink_and_file_over_a_symlink_base, 0.03),
    "branch_in_a_directory": (lambda m: m.branch == "f/x", 0.05),
}


@pytest.mark.parametrize("feature", MERGE_STATE_REACH)
def test_merge_states_reach(feature: str):
    has, least = MERGE_STATE_REACH[feature]
    assert share(draws(merge_states()), has) >= least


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
                similar = any(base[p] in group and side[q] in group for group in SIMILAR_GROUPS) or (
                    MERGE_VERSIONS[base[p]][1] == MERGE_VERSIONS[side[q]][1]
                )
                if similar and (other.get(p) != base[p] or q in other or added_in_directory):
                    return True
    return False


def _build_merge_repo(repo: Path, state: MergeState) -> None:
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "A")  # pygit's merge commit reads its identity from config
    _git(repo, "config", "user.email", "a@example.com")
    shas = [_git_out(repo, "hash-object", "-w", "--stdin", stdin=content).strip() for _, content in MERGE_VERSIONS]
    # git treats the empty tree as built in and never writes it; pygit needs the object
    _git(repo, "hash-object", "-w", "-t", "tree", "--stdin", stdin=b"")

    def fill_index(tree: dict, index_file: str | None = None) -> None:
        env = {"GIT_INDEX_FILE": index_file} if index_file else None
        _git(repo, "read-tree", "--empty", env=env)
        info = "".join(f"{MERGE_VERSIONS[v][0]:o} {shas[v]}\t{p}\n" for p, v in sorted(tree.items()))
        _git(repo, "update-index", "--index-info", stdin=info.encode(), env=env)

    scratch_index = str(repo / ".git" / "scratch-index")

    def commit(tree: dict, *parents: str) -> str:
        fill_index(tree, scratch_index)
        tree_sha = _git_out(repo, "write-tree", env={"GIT_INDEX_FILE": scratch_index}).strip()
        return _git_out(repo, "commit-tree", tree_sha, *(a for p in parents for a in ("-p", p)), "-m", "c").strip()

    base_commit = commit(state.base)
    for ref, tree in (("main", state.ours), (state.branch, state.theirs)):
        _git(repo, "update-ref", f"refs/heads/{ref}", base_commit if tree is None else commit(tree, base_commit))
    Path(scratch_index).unlink()
    if state.head_state == "detached":
        _git(repo, "update-ref", "--no-deref", "HEAD", _git_out(repo, "rev-parse", "main").strip())
    elif state.head_state == "unborn":
        _git(repo, "symbolic-ref", "HEAD", "refs/heads/fresh")

    index = state.head if state.index is None else state.index
    fill_index(index)
    for path, v in sorted((index if state.disk is None else state.disk).items()):
        mode, content = MERGE_VERSIONS[v]
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == 0o120000:
            os.symlink(content, target)
        else:
            target.write_bytes(content)
            target.chmod(0o755 if mode == 0o100755 else 0o644)


def _built_copies(tmp: Path, state: MergeState) -> tuple[Path, Path, Path]:
    """The state built once, then copied for git and for pygit: (built, git copy, pygit copy)."""
    built, with_git, with_pygit = tmp / "built", tmp / "git", tmp / "pygit"
    built.mkdir()
    _build_merge_repo(built, state)
    shutil.copytree(built, with_git, symlinks=True)
    shutil.copytree(built, with_pygit, symlinks=True)
    (with_pygit / ".git").rename(with_pygit / ".pygit")
    return built, with_git, with_pygit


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
    merge_head = repo / git_dir / "MERGE_HEAD"
    git_dir_arg = f"--git-dir={repo / git_dir}"
    return {
        "index": _git_out(repo, git_dir_arg, "ls-files", "--stage"),
        "HEAD names": _git_out(repo, git_dir_arg, "symbolic-ref", "-q", "HEAD", check=False),
        # empty while the branch has no commit
        "HEAD tree and parents": _git_out(repo, git_dir_arg, "rev-parse", "-q", "--verify", "HEAD^{tree}", check=False)
        + _git_out(repo, git_dir_arg, "rev-parse", "HEAD^@", check=False),
        "MERGE_HEAD": merge_head.read_text() if merge_head.exists() else None,
        "worktree": worktree,
    }


def _assert_merge_matches_git(state: MergeState, repository_check) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        built, with_git, with_pygit = _built_copies(Path(tmp), state)

        args = ["merge", state.branch, "-m", "merge"]
        git_rc = _git(with_git, *args, check=False).returncode
        assert _pygit_in(with_pygit, *args) == git_rc
        if git_rc == 2:
            # The merge refused (staged or local changes in the way), so pygit must not
            # have touched anything. git's own state is no oracle here: after a refused
            # strategy, git restores its pre-merge state with a hard reset and its
            # auto-stash, which can rewrite the worktree, even delete an untracked file.
            assert _merge_snapshot(with_pygit, ".pygit") == _merge_snapshot(built, ".git")
        else:
            assert _merge_snapshot(with_pygit, ".pygit") == _merge_snapshot(with_git, ".git")
        repository_check(with_pygit / ".pygit")


# Hand-picked merges, one per rule. Each id says what git does in that case.
# STAGED: main adds d/x, feat edits b; the 3-way merge is clean when nothing is staged.
STAGED_BASE, STAGED_OURS, STAGED_THEIRS = {"a": 0, "b": 0}, {"a": 0, "b": 0, "d/x": 0}, {"a": 0, "b": 1}
# UNBORN: HEAD names a branch with no commit; feat holds a and d/x.
UNBORN = MergeState({"a": 0}, None, {"a": 0, "d/x": 1}, head_state="unborn")
MERGE_SCENARIOS = [
    # a branch with no commit: the merge is a fast-forward from an empty tree
    pytest.param(UNBORN, id="unborn_branch_fast_forwards_to_the_target"),
    pytest.param(replace(UNBORN, index={"n": 2}), id="unborn_branch_keeps_a_staged_unrelated_file"),
    pytest.param(replace(UNBORN, index={"a": 0}), id="unborn_branch_takes_a_staged_file_equal_to_the_target"),
    pytest.param(replace(UNBORN, index={"a": 2}), id="unborn_branch_refuses_a_staged_file_the_target_changes_128"),
    pytest.param(replace(UNBORN, disk={"a": 0}), id="unborn_branch_refuses_an_untracked_file_even_if_equal_128"),
    pytest.param(replace(UNBORN, disk={"d": 2}), id="unborn_branch_refuses_an_untracked_file_where_a_dir_goes_128"),
    pytest.param(replace(UNBORN, disk={"n": 2}), id="unborn_branch_keeps_an_untracked_unrelated_file"),
    pytest.param(replace(UNBORN, index={"n": 2}, disk={"n": 3}), id="unborn_branch_keeps_a_staged_file_edited_since"),
    # a detached HEAD merges like a branch, and the merge commit moves HEAD only
    pytest.param(MergeState({"a": 0}, {"a": 0, "b": 0}, {"a": 1}, head_state="detached"),
                 id="detached_head_3way_merge_commits_on_HEAD"),
    pytest.param(MergeState({"a": 0}, None, {"a": 1}, head_state="detached"),
                 id="detached_head_fast_forwards"),
    # a conflict in a file with CRLF line ends: the marker lines end with CRLF too
    pytest.param(MergeState({"a": 21}, {"a": 22}, {"a": 23}), id="crlf_content_conflict_crlf_markers"),
    # file/directory conflicts are decided on the merge's outcome
    pytest.param(MergeState({"d": 0, "a": 0}, {"d": 0, "a": 1}, {"d/x": 0, "a": 0}),
                 id="theirs_replaces_file_by_dir_ours_edits_elsewhere_is_clean"),
    pytest.param(MergeState({"d": 0}, {"d": 1}, {"d/x": 10}),
                 id="modify_delete_conflict_moves_to_d~HEAD_when_d/x_survives"),
    pytest.param(MergeState({}, {"d": 0}, {"d/x": 0}),
                 id="ours_file_d_moves_to_d~HEAD"),
    pytest.param(MergeState({}, {"d/x": 0}, {"d": 0}, branch="f/x"),
                 id="theirs_file_d_moves_to_d~f_x_slash_replaced"),
    pytest.param(MergeState({"d": 0}, {"d": 1, "d~HEAD": 0}, {"d/x": 10}),
                 id="taken_name_d~HEAD_gets_suffix_0"),
    # a directory named like the moved copy is taken as well (on either side)
    pytest.param(MergeState({"a": 0}, {"a": 0, "d": 0, "d~HEAD/keep": 10}, {"a": 0, "d/x": 0}),
                 id="ours_directory_d~HEAD_moves_d_to_d~HEAD_0"),
    pytest.param(MergeState({"a": 0}, {"a": 0, "d": 0}, {"a": 0, "d/x": 0, "d~HEAD/keep": 10}),
                 id="theirs_directory_d~HEAD_moves_d_to_d~HEAD_0"),
    pytest.param(MergeState({"a": 0}, {"a": 0, "d/x": 0}, {"a": 0, "d": 0, "d~feat/keep": 10}),
                 id="theirs_file_d_and_directory_d~feat_move_d_to_d~feat_0"),
    pytest.param(MergeState({"a": 0}, {"a": 0, "p/d": 0, "p/d~HEAD/keep": 10}, {"a": 0, "p/d/x": 0}),
                 id="nested_directory_p/d~HEAD_moves_p/d_to_p/d~HEAD_0"),
    # line merge: the conflict markers hold only the lines the two sides disagree on
    pytest.param(MergeState({"b": 0}, {"a": 3, "b": 0}, {"a": 4, "b": 0}),
                 id="add_add_similar_files_conflict_only_on_the_line_that_differs"),
    pytest.param(MergeState({"a": 10}, {"a": 1}, {"a": 2}),
                 id="similar_rewrites_conflicts_3_lines_apart_join"),
    # text or binary: only a NUL in the first 8,000 bytes makes a file binary
    pytest.param(MergeState({"a": 11}, {"a": 12}, {"a": 13}),
                 id="latin1_edits_of_two_lines_merge_cleanly"),
    pytest.param(MergeState({"a": 11}, {"a": 13}, {"a": 14}),
                 id="latin1_edits_of_one_line_conflict_with_markers"),
    pytest.param(MergeState({"a": 15}, {"a": 16}, {"a": 17}),
                 id="nul_at_8000_edits_merge_cleanly_as_text"),
    pytest.param(MergeState({"a": 18}, {"a": 19}, {"a": 20}),
                 id="nul_at_7999_edits_conflict_as_binary_keeping_ours"),
    pytest.param(MergeState({"a": 15}, {"a": 16}, {"a": 18}),
                 id="theirs_binary_makes_the_merge_binary"),
    # modes
    pytest.param(MergeState({}, {"a": 0}, {"a": 5}),
                 id="add_add_same_content_different_modes_conflicts"),
    pytest.param(MergeState({"a": 5}, {"a": 4}, {"a": 6}),
                 id="content_conflict_worktree_gets_3way_merged_mode_644"),
    pytest.param(MergeState({"a": 0}, {"a": 5}, {"a": 3}),
                 id="ours_chmod_theirs_edit_merge_cleanly_to_755"),
    pytest.param(MergeState({"a": 0}, {"a": 3}, {"a": 5}),
                 id="ours_edit_theirs_chmod_merge_cleanly_to_755"),
    pytest.param(MergeState({"a": 0}, {"a": 6}, {"a": 4}),
                 id="content_conflict_keeps_ours_755"),
    # a path of HEAD beyond a symlink on disk (d/x tracked, d now a symlink): deleted
    pytest.param(MergeState({"a": 0, "d/x": 0}, {"a": 0, "b": 0, "d/x": 0}, {"a": 1, "d/x": 0},
                            disk={"a": 0, "b": 0, "d": 7}),
                 id="path_beyond_a_symlink_refuses_a_real_merge_128"),
    pytest.param(MergeState({"a": 0}, {"a": 0, "b": 0}, {"a": 1}, index={"a": 0, "b": 0, "d/x": 0},
                            disk={"a": 0, "b": 0, "d": 7}),
                 id="staged_path_beyond_a_symlink_is_a_staged_change_2"),
    pytest.param(MergeState({"a": 0, "d/x": 0}, None, {"a": 1, "d/x": 0}, disk={"a": 0, "d": 7}),
                 id="fast_forward_keeps_a_path_beyond_a_symlink_deleted"),
    # symlinks
    pytest.param(MergeState({"a": 0}, {"a": 7}, {"a": 1}),
                 id="distinct_types_theirs_file_moves_to_a~feat"),
    pytest.param(MergeState({}, {"a": 0}, {"a": 7}),
                 id="distinct_types_ours_file_moves_to_a~HEAD"),
    # a symlink base is a stage of the symlink, which stays at the path, not of the moved file
    pytest.param(MergeState({"a": 7}, {"a": 8}, {"a": 1}),
                 id="distinct_types_symlink_base_stays_with_ours_symlink"),
    pytest.param(MergeState({"a": 7}, {"a": 1}, {"a": 8}),
                 id="distinct_types_symlink_base_stays_with_theirs_symlink"),
    pytest.param(MergeState({"a": 7}, {"a": 8}, {"a": 9}),
                 id="symlink_retargeted_on_both_sides_conflicts_without_line_merge"),
    pytest.param(MergeState({}, {"a": 7}, {"a": 8}),
                 id="add_add_symlinks_conflict"),
    # a 3-way merge builds its commit from the whole index, so any staged change is refused
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, STAGED_THEIRS, index={**STAGED_OURS, "a": 2}),
                 id="staged_edit_refused"),
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, STAGED_THEIRS, index={**STAGED_OURS, "d/y": 0}),
                 id="staged_new_file_refused"),
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, STAGED_THEIRS, index={"b": 0, "d/x": 0}),
                 id="staged_deletion_refused"),
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, STAGED_THEIRS, index={**STAGED_OURS, "a": 5}),
                 id="staged_mode_change_refused"),
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, STAGED_THEIRS, index={**STAGED_OURS, "b": 2}),
                 id="staged_edit_of_a_path_the_merge_changes_refused"),
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, STAGED_THEIRS, disk={**STAGED_OURS, "a": 2}),
                 id="unstaged_edit_of_a_path_the_merge_keeps_is_carried_over"),
    # no merge commit is built, so staged changes are carried over
    pytest.param(MergeState(STAGED_BASE, STAGED_OURS, None, index={**STAGED_OURS, "d/y": 0}),
                 id="already_up_to_date_keeps_a_staged_file"),
    pytest.param(MergeState(STAGED_BASE, None, STAGED_THEIRS, index={**STAGED_BASE, "d/y": 0}),
                 id="fast_forward_keeps_a_staged_file"),
    # local changes in the way of the merge's worktree update: refused, nothing touched
    pytest.param(MergeState({"d/x": 0, "a": 0}, {"d/x": 0, "a": 1}, {"d": 0, "a": 0},
                            disk={"d/x": 0, "d/y": 0, "a": 1}),
                 id="untracked_file_in_a_directory_theirs_replaces"),
    pytest.param(MergeState({"a": 0}, {"a": 1}, {"a": 0, "b": 2}, disk={"a": 1, "b": 10}),
                 id="untracked_file_where_theirs_adds_one"),
    pytest.param(MergeState({"a": 0, "b": 0}, {"a": 1, "b": 0}, {"a": 0, "b": 2}, disk={"a": 1, "b": 10}),
                 id="dirty_file_theirs_changes"),
    pytest.param(MergeState({"a": 0}, {"a": 1}, {"a": 0, "d/x": 0}, disk={"a": 1, "d": 10}),
                 id="untracked_file_d_where_theirs_adds_d/x"),
    # fast-forward: a switch to theirs, not a 3-way merge
    pytest.param(MergeState({"d": 0}, None, {"d/x": 0}),
                 id="fast_forward_replaces_file_by_directory"),
    pytest.param(MergeState({"a": 0, "b": 0}, None, {"a": 0, "b": 1}, disk={"a": 1, "b": 0}),
                 id="fast_forward_keeps_an_unrelated_dirty_file"),
]


@pytest.mark.parametrize("state", MERGE_SCENARIOS)
def test_merge_matches_native_git_in_chosen_scenarios(state: MergeState, repository_check):
    _assert_merge_matches_git(state, repository_check)


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(state=merge_states())
def test_merge_matches_native_git_on_generated_states(state: MergeState, repository_check):
    if not state.fast_forward:  # a fast-forward merges nothing
        assume(not _git_sees_a_rename(state.base, state.ours, state.theirs))
    if state.index is not None:
        # A fast-forward is a checkout of theirs: git silently drops a staged file that
        # clashes (file vs dir) with HEAD or theirs, pygit refuses or keeps it (see the
        # checkout tests and CLAUDE.md).
        assume(not _file_dir_clash(state.index, state.head) and not _file_dir_clash(state.index, state.theirs))
    assume(not _fast_forward_over_an_untracked_link(state))
    _assert_merge_matches_git(state, repository_check)


def _fast_forward_over_an_untracked_link(state: MergeState) -> bool:
    """
    A fast-forward that changes d/ while the index tracks paths under d/ and d is now a
    symlink on disk (untracked): git deletes the link to write d/, pygit refuses to drop
    untracked data (see CLAUDE.md; pinned in tests/unit/test_checkout.py).
    """
    index = state.head if state.index is None else state.index
    under_d = {p for p in set(state.head) | set(state.theirs) if p == "d" or p.startswith("d/")}
    return (
        state.fast_forward
        and state.disk is not None
        and "d" in state.disk
        and MERGE_VERSIONS[state.disk["d"]][0] == 0o120000
        and any(p.startswith("d/") for p in index)
        and any(state.theirs.get(p) != state.head.get(p) for p in under_d)
    )



# ---------------------------------------------------------------------------
# `merge --abort` is git's `reset --merge`: only the paths the merge changed (or that
# were staged since) go back to HEAD; local edits made before the merge survive.
# Each case: a conflicted merge, then something done to the repository, then abort.
# The same steps run with git and with pygit on two copies; abort's exit code and the
# resulting index, worktree, HEAD and MERGE_HEAD must be equal.
# ABORT_STATE: c conflicts (line 3 edited on both sides), b merges cleanly (feat edits
# it), u is not touched by the merge.
# ---------------------------------------------------------------------------

ABORT_STATE = MergeState({"c": 0, "b": 0, "u": 0}, {"c": 3, "b": 0, "u": 0}, {"c": 4, "b": 1, "u": 0})


def _write(path: str, content: str):
    return lambda repo, add: (repo / path).write_text(content)


def _write_and_add(path: str, content: str):
    def act(repo, add):
        (repo / path).write_text(content)
        add(repo, path)
    return act


def _delete(path: str):
    """The user deletes a file or a whole directory during the conflict."""
    def act(repo, add):
        target = repo / path
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    return act


def _delete_and_add(path: str):
    def act(repo, add):
        (repo / path).unlink()
        add(repo, path)
    return act


def _replace_by_file(path: str):
    """A directory (with the files the merge wrote in it) becomes a file."""
    def act(repo, add):
        shutil.rmtree(repo / path)
        (repo / path).write_text("now a file\n")
    return act


def _replace_by_directory(path: str):
    def act(repo, add):
        (repo / path).unlink()
        (repo / path).mkdir()
        (repo / path / "inside").write_text("in a directory\n")
    return act


# The merge also adds d/x (theirs): a path the merge changed that HEAD does not have.
ADDING_ABORT_STATE = MergeState({"c": 0, "b": 0}, {"c": 3, "b": 0}, {"c": 4, "b": 1, "d/x": 10})

ABORT_CASES = [
    pytest.param(replace(ABORT_STATE, disk={"c": 3, "b": 0, "u": 10}), None,
                 id="keeps_an_edit_made_before_the_merge"),
    pytest.param(ABORT_STATE, _write("b", "edited after the merge\n"),
                 id="refuses_when_a_merged_file_was_edited_after_the_merge"),
    pytest.param(ABORT_STATE, _write("c", "resolved\n"),
                 id="resets_an_edited_conflicted_file"),
    pytest.param(ABORT_STATE, _write_and_add("c", "resolved\n"),
                 id="resets_a_resolved_and_added_conflict"),
    pytest.param(ABORT_STATE, _write("n", "new\n"),
                 id="keeps_a_file_created_after_the_merge"),
    pytest.param(ABORT_STATE, _write_and_add("n", "new\n"),
                 id="removes_a_file_staged_after_the_merge"),
    pytest.param(ABORT_STATE, _write_and_add("u", "staged after the merge\n"),
                 id="resets_a_file_staged_after_the_merge"),
    pytest.param(MergeState({"d": 0}, {"d": 1}, {"d/x": 10}), None,
                 id="restores_a_file_the_merge_moved_aside_for_a_directory"),
    pytest.param(MergeState({"a": 0}, {}, {"a": 1}), None,
                 id="removes_a_modify_delete_conflicted_file_head_does_not_have"),
    # changes a user can make during the conflict: a missing file has no edits to lose
    pytest.param(ADDING_ABORT_STATE, _delete("d/x"), id="a_file_the_merge_added_deleted"),
    pytest.param(ADDING_ABORT_STATE, _delete("d"), id="the_directory_the_merge_added_deleted"),
    pytest.param(ADDING_ABORT_STATE, _delete_and_add("d/x"), id="a_file_the_merge_added_deleted_and_staged"),
    pytest.param(ADDING_ABORT_STATE, _replace_by_file("d"), id="the_directory_the_merge_added_replaced_by_a_file"),
    pytest.param(ABORT_STATE, _delete("b"), id="a_merged_file_deleted"),
    pytest.param(ABORT_STATE, _delete_and_add("b"), id="a_merged_file_deleted_and_staged"),
    pytest.param(ABORT_STATE, _replace_by_directory("b"), id="a_merged_file_replaced_by_a_directory"),
    pytest.param(ABORT_STATE, _delete("c"), id="the_conflicted_file_deleted"),
    pytest.param(ABORT_STATE, _delete("u"), id="a_file_the_merge_left_alone_deleted"),
]


@pytest.mark.parametrize(("state", "after_merge"), ABORT_CASES)
def test_merge_abort_matches_native_git(tmp_path: Path, state: MergeState, after_merge):
    _, with_git, with_pygit = _built_copies(tmp_path, state)
    assert _git(with_git, "merge", state.branch, check=False).returncode == 1  # really a conflicted merge
    assert _pygit_in(with_pygit, "merge", state.branch) == 1
    if after_merge is not None:
        after_merge(with_git, lambda repo, path: _git(repo, "add", path))
        after_merge(with_pygit, lambda repo, path: _pygit_in(repo, "add", path))

    assert _pygit_in(with_pygit, "merge", "--abort") == _git(with_git, "merge", "--abort", check=False).returncode
    assert _merge_snapshot(with_pygit, ".pygit") == _merge_snapshot(with_git, ".git")


@pytest.mark.parametrize(("message", "exit_code"), [
    pytest.param("\n\n  Merge it  \n\n\n# kept\n\t", 0, id="cleaned_up"),
    pytest.param(" \n", 1, id="blank_leaves_the_merge_to_commit"),
])
def test_merge_message_is_cleaned_up_like_git(tmp_path: Path, repo: Path, message: str, exit_code: int):
    """A clean merge commits with -m cleaned up as `commit` cleans it; a message empty
    once cleaned leaves the merge in progress (exit 1) for `commit` to finish."""
    author = ["--author", "A <a@example.com>"]
    (repo / "base.txt").write_text("base\n")
    assert main(["add", "base.txt"]) == 0
    assert main(["commit", "-m", "base", *author, "--date", "1700000000 +0000"]) == 0
    assert main(["checkout", "-b", "feature"]) == 0
    (repo / "feat.txt").write_text("feat\n")
    assert main(["add", "feat.txt"]) == 0
    assert main(["commit", "-m", "feat", *author, "--date", "1700000100 +0000"]) == 0
    assert main(["checkout", "main"]) == 0
    (repo / "main.txt").write_text("main\n")
    assert main(["add", "main.txt"]) == 0
    assert main(["commit", "-m", "main", *author, "--date", "1700000200 +0000"]) == 0
    (repo / ".pygit" / "config").write_text("[user]\n\tname = A\n\temail = a@example.com\n")
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)

    code = main(["merge", "-m", message, "feature"])
    git = subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", "merge", "-m", message, "feature"],
                         cwd=git_copy, capture_output=True)

    def stored_message(where: Path) -> str:  # the commit's text after its header
        return _git_out(where, "--git-dir=.pygit", "cat-file", "commit", "HEAD").split("\n\n", 1)[1]

    assert code == git.returncode == exit_code
    assert _merge_snapshot(repo, ".pygit") == _merge_snapshot(git_copy, ".pygit")
    assert stored_message(repo) == stored_message(git_copy)


def _named_merge_repo(repo: Path, conflict: bool) -> str:
    """
    base <- feat (adds feat.txt, or changes base.txt) and base <- main (adds main.txt, or
    changes base.txt), so `merge feat` on main is a real merge: clean, or a conflict.
    feat's commit is also reachable through refs of every kind; returns its SHA.
    """
    author = ["--author", "A <a@example.com>"]
    (repo / ".pygit" / "config").write_text("[user]\n\tname = A\n\temail = a@example.com\n")
    (repo / "base.txt").write_text("base\n")
    assert _pygit_in(repo, "add", "base.txt") == 0
    assert _pygit_in(repo, "commit", "-m", "base", *author, "--date", "1700000000 +0000") == 0
    for i, branch in enumerate(["feat", "main"]):
        if branch == "feat":
            assert _pygit_in(repo, "checkout", "-b", "feat") == 0
        else:
            assert _pygit_in(repo, "checkout", "main") == 0
        changed = "base.txt" if conflict else f"{branch}.txt"
        (repo / changed).write_text(f"{branch}\n")
        assert _pygit_in(repo, "add", changed) == 0
        assert _pygit_in(repo, "commit", "-m", branch, *author, "--date", f"{1700000100 + i} +0000") == 0
    feat = _git_out(repo, "--git-dir=.pygit", "rev-parse", "feat").strip()
    for ref in ["refs/tags/v1", "refs/remotes/origin/feat", "refs/remotes/origin/HEAD", "refs/other",
                "ORIG_HEAD", "refs/tags/both", "refs/heads/both"]:
        (repo / ".pygit" / ref).parent.mkdir(parents=True, exist_ok=True)
        (repo / ".pygit" / ref).write_text(f"{feat}\n")
    return feat


def _on(branch: str):
    """Make `branch` current (at main's commit); 'detached' detaches HEAD there."""
    def switch(repo: Path) -> None:
        if branch == "detached":
            main_sha = _git_out(repo, "--git-dir=.pygit", "rev-parse", "main").strip()
            assert _pygit_in(repo, "checkout", main_sha) == 0
        elif branch != "main":
            assert _pygit_in(repo, "checkout", "-b", branch) == 0
    return switch


# (name merged, current branch). The name may use {0} (feat's SHA) and {1} (in capitals).
MESSAGE_NAMES = [
    *[pytest.param(name, "main", id=f"{kind}_{name}") for kind, name in [
        ("branch", "feat"), ("branch", "refs/heads/feat"), ("branch", "heads/feat"),
        ("tag", "v1"), ("tag", "tags/v1"), ("tag_before_branch", "both"),
        ("remote", "origin/feat"), ("remote", "remotes/origin/feat"), ("remote", "refs/remotes/origin/feat"),
        ("remote_head", "origin"),
        ("other_ref", "refs/other"), ("other_ref", "other"), ("sha_file", "ORIG_HEAD"),
        ("sha", "{0}"), ("sha_in_capitals", "{1}"),
    ]],
    *[pytest.param(name, current, id=f"{name}_on_{current}") for name, current in [
        ("feat", "master"), ("feat", "topic"), ("feat", "detached"), ("feat", "main_x"),
        ("{0}", "topic"), ("v1", "detached"), ("origin/feat", "master"),
    ]],
]


@pytest.mark.parametrize("conflict", [False, True], ids=["clean_commit", "conflict_MERGE_MSG"])
@pytest.mark.parametrize(("name", "current"), MESSAGE_NAMES)
def test_default_merge_message_is_gits(tmp_path: Path, repo: Path, name: str, current: str, conflict: bool):
    """
    Without -m, the merge commit's message (or MERGE_MSG, when the merge conflicts) is
    git's: the name as typed, called a branch, tag, remote-tracking branch or commit by
    the ref it resolves through, and ' into <current>' unless that is main or master.
    """
    feat = _named_merge_repo(repo, conflict)
    name = name.format(feat, feat.upper())
    _on(current)(repo)
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)

    code = _pygit_in(repo, "merge", name)
    git = _git(git_copy, "--git-dir=.pygit", "--work-tree=.", "merge", "--no-edit", name, check=False)

    assert code == git.returncode == (1 if conflict else 0)
    if conflict:
        assert (repo / ".pygit" / "MERGE_MSG").read_bytes() == (git_copy / ".pygit" / "MERGE_MSG").read_bytes()
    else:
        def stored_message(where: Path) -> str:  # the commit's text after its header
            return _git_out(where, "--git-dir=.pygit", "cat-file", "commit", "HEAD").split("\n\n", 1)[1]
        assert stored_message(repo) == stored_message(git_copy)
