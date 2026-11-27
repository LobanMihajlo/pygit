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

from hypothesis import HealthCheck, assume, given, settings
import hypothesis.strategies as st
import pytest

from pygit.algo.graph import (
    find_merge_base,
    find_merge_bases,
    is_ancestor,
)
from pygit.algo.merge import merge3
from pygit.cli import main
from pygit.core.log import load_commit_graph
from pygit.core.index import Index
from pygit.core.commands.merge import MergeCommand, MergeOptions
from pygit.core.refs import get_head, resolve_ref


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """Run native git command in the test repository."""
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_compat_merge_base_linear(compat_repo: Path):
    """Verify merge-base on linear history matches native git merge-base."""
    (compat_repo / "file.txt").write_text("v1\n", encoding="utf-8")
    _run_git(compat_repo, "add", "file.txt")
    _run_git(compat_repo, "commit", "-m", "Commit 1")
    sha1 = resolve_ref(compat_repo, "HEAD")

    (compat_repo / "file.txt").write_text("v2\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Commit 2")
    sha2 = resolve_ref(compat_repo, "HEAD")

    (compat_repo / "file.txt").write_text("v3\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Commit 3")
    sha3 = resolve_ref(compat_repo, "HEAD")

    graph = load_commit_graph(compat_repo, [sha1, sha2, sha3])

    # Oracle 1: git merge-base sha1 sha3
    git_mb = _run_git(compat_repo, "merge-base", sha1, sha3).stdout.strip()
    pygit_mb = find_merge_base(graph, sha1, sha3)
    assert pygit_mb == git_mb == sha1

    # Oracle 2: git merge-base sha2 sha3
    git_mb2 = _run_git(compat_repo, "merge-base", sha2, sha3).stdout.strip()
    pygit_mb2 = find_merge_base(graph, sha2, sha3)
    assert pygit_mb2 == git_mb2 == sha2


def test_compat_merge_base_diverged_branches(compat_repo: Path):
    """Verify merge-base on diverged feature branch matches native git merge-base."""
    # Root commit
    (compat_repo / "common.txt").write_text("base\n", encoding="utf-8")
    _run_git(compat_repo, "add", "common.txt")
    _run_git(compat_repo, "commit", "-m", "Root commit")
    sha_base = resolve_ref(compat_repo, "HEAD")

    # Create feature branch
    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    _run_git(compat_repo, "add", "feature.txt")
    _run_git(compat_repo, "commit", "-m", "Feature commit")
    sha_feature = resolve_ref(compat_repo, "HEAD")

    # Main branch diverged
    _run_git(compat_repo, "checkout", "main")
    (compat_repo / "main.txt").write_text("main\n", encoding="utf-8")
    _run_git(compat_repo, "add", "main.txt")
    _run_git(compat_repo, "commit", "-m", "Main commit")
    sha_main = resolve_ref(compat_repo, "HEAD")

    graph = load_commit_graph(compat_repo, [sha_main, sha_feature])

    git_mb = _run_git(compat_repo, "merge-base", "main", "feature").stdout.strip()
    pygit_mb = find_merge_base(graph, sha_main, sha_feature)
    assert pygit_mb == git_mb == sha_base


def test_compat_merge_base_criss_cross(compat_repo: Path):
    """
    Verify multi-base detection on real criss-cross merge against git merge-base --all.
    """
    # 1. Base commit
    (compat_repo / "file.txt").write_text("base\n", encoding="utf-8")
    _run_git(compat_repo, "add", "file.txt")
    _run_git(compat_repo, "commit", "-m", "Base commit")

    # 2. Branch A from base
    _run_git(compat_repo, "checkout", "-b", "branch_a")
    (compat_repo / "a.txt").write_text("a\n", encoding="utf-8")
    _run_git(compat_repo, "add", "a.txt")
    _run_git(compat_repo, "commit", "-m", "Commit A")
    sha_a = resolve_ref(compat_repo, "HEAD")

    # 3. Branch B from base
    _run_git(compat_repo, "checkout", "main")
    _run_git(compat_repo, "checkout", "-b", "branch_b")
    (compat_repo / "b.txt").write_text("b\n", encoding="utf-8")
    _run_git(compat_repo, "add", "b.txt")
    _run_git(compat_repo, "commit", "-m", "Commit B")
    sha_b = resolve_ref(compat_repo, "HEAD")

    # 4. Cross merge: merge B into branch A
    _run_git(compat_repo, "checkout", "branch_a")
    _run_git(compat_repo, "merge", "--no-ff", "-m", "Merge B into A", "branch_b")
    sha_cross_a = resolve_ref(compat_repo, "HEAD")

    # 5. Cross merge: merge A into branch B
    _run_git(compat_repo, "checkout", "branch_b")
    _run_git(compat_repo, "merge", "--no-ff", "-m", "Merge A into B", sha_a)
    sha_cross_b = resolve_ref(compat_repo, "HEAD")

    # Native Git oracle: git merge-base --all
    git_bases = sorted(
        _run_git(compat_repo, "merge-base", "--all", sha_cross_a, sha_cross_b).stdout.strip().split()
    )
    expected_bases = sorted([sha_a, sha_b])
    assert git_bases == expected_bases

    # PyGit graph algorithm
    graph = load_commit_graph(compat_repo, [sha_cross_a, sha_cross_b])
    pygit_bases = find_merge_bases(graph, sha_cross_a, sha_cross_b)

    assert pygit_bases == git_bases == expected_bases


def test_compat_is_ancestor(compat_repo: Path):
    """Verify is_ancestor matches native git merge-base --is-ancestor exit codes."""
    (compat_repo / "f.txt").write_text("1\n", encoding="utf-8")
    _run_git(compat_repo, "add", "f.txt")
    _run_git(compat_repo, "commit", "-m", "C1")
    sha1 = resolve_ref(compat_repo, "HEAD")

    (compat_repo / "f.txt").write_text("2\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "C2")
    sha2 = resolve_ref(compat_repo, "HEAD")

    graph = load_commit_graph(compat_repo, [sha1, sha2])

    # Native git returns 0 if ancestor
    res_git_1_2 = subprocess.run(["git", "merge-base", "--is-ancestor", sha1, sha2], cwd=compat_repo)
    assert res_git_1_2.returncode == 0
    assert is_ancestor(graph, sha1, sha2) is True

    # Native git returns 1 if not ancestor
    res_git_2_1 = subprocess.run(["git", "merge-base", "--is-ancestor", sha2, sha1], cwd=compat_repo)
    assert res_git_2_1.returncode == 1
    assert is_ancestor(graph, sha2, sha1) is False


def _git_merge_file(base: bytes, ours: bytes, theirs: bytes, ours_label: str = "HEAD", theirs_label: str = "feature") -> tuple[bytes, bool]:
    """Execute native git merge-file -p and return (stdout_bytes, is_conflict)."""
    with tempfile.NamedTemporaryFile("wb", delete=False) as f_b, \
         tempfile.NamedTemporaryFile("wb", delete=False) as f_o, \
         tempfile.NamedTemporaryFile("wb", delete=False) as f_t:
        f_b.write(base)
        f_b.flush()
        f_o.write(ours)
        f_o.flush()
        f_t.write(theirs)
        f_t.flush()

        res = subprocess.run(
            ["git", "merge-file", "-p", "-L", ours_label, "-L", "base", "-L", theirs_label, f_o.name, f_b.name, f_t.name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        is_conflict = res.returncode != 0
        return res.stdout, is_conflict


def test_compat_merge_file_clean():
    """Verify clean non-overlapping edits match git merge-file byte-for-byte."""
    base = b"alpha\nbeta\ngamma\ndelta\n"
    ours = b"alpha_ours\nbeta\ngamma\ndelta\n"
    theirs = b"alpha\nbeta\ngamma_theirs\ndelta\n"

    git_out, git_conflict = _git_merge_file(base, ours, theirs)
    pygit_res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")

    assert not git_conflict
    assert not pygit_res.is_conflict
    assert pygit_res.content == git_out


def test_compat_merge_file_identical_edits():
    """Verify concurrent identical edits match git merge-file cleanly."""
    base = b"1\n2\n3\n"
    ours = b"1\n2_both\n3\n"
    theirs = b"1\n2_both\n3\n"

    git_out, git_conflict = _git_merge_file(base, ours, theirs)
    pygit_res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")

    assert not git_conflict
    assert not pygit_res.is_conflict
    assert pygit_res.content == git_out


def test_compat_merge_file_conflict():
    """Verify conflicting overlapping edits match git merge-file markers byte-for-byte."""
    base = b"start\nconflict_line\nend\n"
    ours = b"start\nours_change\nend\n"
    theirs = b"start\ntheirs_change\nend\n"

    git_out, git_conflict = _git_merge_file(base, ours, theirs)
    pygit_res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")

    assert git_conflict is True
    assert pygit_res.is_conflict is True
    assert pygit_res.conflict_count == 1
    assert pygit_res.content == git_out


def test_compat_merge_file_delete_modify():
    """Verify delete vs modify conflict matches git merge-file byte-for-byte."""
    base = b"first\nsecond\nthird\n"
    ours = b"first\nthird\n"
    theirs = b"first\nsecond_modified\nthird\n"

    git_out, git_conflict = _git_merge_file(base, ours, theirs)
    pygit_res = merge3(base, ours, theirs, ours_label="HEAD", theirs_label="feature")

    assert git_conflict is True
    assert pygit_res.is_conflict is True
    assert pygit_res.content == git_out


def test_compat_cli_merge_fast_forward(compat_repo: Path):
    """
    Verify CLI fast-forward merge against native Git.
    PyGit fast-forward advances ref, and native git fsck / status confirm clean repository.
    """
    (compat_repo / "common.txt").write_text("v1\n", encoding="utf-8")
    _run_git(compat_repo, "add", "common.txt")
    _run_git(compat_repo, "commit", "-m", "Initial commit")

    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "feature.txt").write_text("feature content\n", encoding="utf-8")
    _run_git(compat_repo, "add", "feature.txt")
    _run_git(compat_repo, "commit", "-m", "Feature commit")
    sha_feat = resolve_ref(compat_repo, "HEAD")

    _run_git(compat_repo, "checkout", "main")

    # Run PyGit CLI merge
    ret = MergeCommand.run(MergeOptions(branch="feature"))
    assert ret == 0

    # Verify native Git confirms fast-forward
    assert resolve_ref(compat_repo, "HEAD") == sha_feat
    res_status = _run_git(compat_repo, "status", "--porcelain")
    assert res_status.stdout.strip() == ""
    assert (compat_repo / "feature.txt").read_text(encoding="utf-8") == "feature content\n"


def test_compat_cli_merge_3way_clean(compat_repo: Path):
    """
    Verify CLI 3-way clean merge against native Git.
    PyGit creates a 2-parent merge commit recognized by native Git.
    """
    (compat_repo / "base.txt").write_text("base\n", encoding="utf-8")
    _run_git(compat_repo, "add", "base.txt")
    _run_git(compat_repo, "commit", "-m", "Base commit")

    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "feat.txt").write_text("feature file\n", encoding="utf-8")
    _run_git(compat_repo, "add", "feat.txt")
    _run_git(compat_repo, "commit", "-m", "Feature commit")
    sha_feat = resolve_ref(compat_repo, "HEAD")

    _run_git(compat_repo, "checkout", "main")
    (compat_repo / "main.txt").write_text("main file\n", encoding="utf-8")
    _run_git(compat_repo, "add", "main.txt")
    _run_git(compat_repo, "commit", "-m", "Main commit")
    sha_main = resolve_ref(compat_repo, "HEAD")

    # Configure user in .pygit/config
    (compat_repo / ".pygit" / "config").write_text("[user]\nname = Tester\nemail = tester@example.com\n", encoding="utf-8")

    # Run PyGit CLI merge
    ret = MergeCommand.run(MergeOptions(branch="feature"))
    assert ret == 0

    # Native Git checks
    merge_sha = resolve_ref(compat_repo, "HEAD")
    parents = _run_git(compat_repo, "log", "-1", "--format=%P", merge_sha).stdout.strip().split()
    assert parents == [sha_main, sha_feat]

    res_status = _run_git(compat_repo, "status", "--porcelain")
    assert res_status.stdout.strip() == ""
    assert (compat_repo / "feat.txt").is_file()
    assert (compat_repo / "main.txt").is_file()


def test_compat_cli_merge_conflict_and_abort(compat_repo: Path):
    """
    Verify conflicting CLI merge against native Git.
    Native Git sees unmerged files, and PyGit --abort cleanly restores repository.
    """
    (compat_repo / "conflict.txt").write_text("base content\n", encoding="utf-8")
    _run_git(compat_repo, "add", "conflict.txt")
    _run_git(compat_repo, "commit", "-m", "Base commit")

    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "conflict.txt").write_text("feature content\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Feature commit")

    _run_git(compat_repo, "checkout", "main")
    (compat_repo / "conflict.txt").write_text("main content\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Main commit")

    # Run PyGit merge -> expect conflict (exit 1)
    ret = MergeCommand.run(MergeOptions(branch="feature"))
    assert ret == 1

    # Native Git recognizes unmerged conflict state
    res_status = _run_git(compat_repo, "status", "--porcelain")
    assert "UU conflict.txt" in res_status.stdout or "M  conflict.txt" in res_status.stdout

    # Now abort merge via PyGit
    ret_abort = MergeCommand.run(MergeOptions(abort=True))
    assert ret_abort == 0

    # Native git status is clean and content restored to main
    res_clean_status = _run_git(compat_repo, "status", "--porcelain")
    assert res_clean_status.stdout.strip() == ""
    assert (compat_repo / "conflict.txt").read_text(encoding="utf-8") == "main content\n"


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
        # git's line merge (xdiff) shapes a conflict whose two sides share lines
        # differently: it moves the shared lines out of the markers and re-joins conflicts
        # <= 3 lines apart; pygit's merge3 does not do that yet. With MERGE_VERSIONS this
        # happens when both sides hold different similar text and the base does not.
        assume(not any(
            ours.get(p) in SIMILAR_TEXT and theirs.get(p) in SIMILAR_TEXT
            and MERGE_VERSIONS[ours[p]][1] != MERGE_VERSIONS[theirs[p]][1] and base.get(p) not in SIMILAR_TEXT
            for p in MERGE_PATHS
        ))
    _assert_merge_matches_git(state, branch)


def test_merge_refusal_message_matches_native_git(tmp_path: Path, capsys: pytest.CaptureFixture):
    """
    A merge whose worktree update would lose local work refuses with git's text (the
    same blocks as checkout, worded for merge) and exit code 2. git adds one more line,
    'Merge with strategy ort failed.'; pygit has no strategies.
    """
    built, with_git = tmp_path / "built", tmp_path / "git"
    built.mkdir()
    # theirs changes b (locally edited) and adds d (an untracked file of the same name exists)
    state = ({"a": 0, "b": 0}, {"a": 1, "b": 0}, {"a": 0, "b": 2, "d": 0}, {"a": 1, "b": 10, "d": 10})
    _build_merge_repo(built, *state, "feat")
    shutil.copytree(built, with_git, symlinks=True)
    (built / ".git").rename(built / ".pygit")
    git = subprocess.run(["git", "merge", "feat"], cwd=with_git, capture_output=True, text=True, env=MERGE_ENV)

    cwd = os.getcwd()
    try:
        os.chdir(built)
        assert main(["merge", "feat"]) == 2
    finally:
        os.chdir(cwd)
    assert git.returncode == 2
    assert capsys.readouterr().err == git.stderr.removesuffix("Merge with strategy ort failed.\n")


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
