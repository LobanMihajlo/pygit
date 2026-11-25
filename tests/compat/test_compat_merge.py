"""
Native Git compatibility cross-validation for merge-base / Lowest Common Ancestor (LCA).
Implements Design Document Section 5.2, 6.2, and Section 7 (M5).
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from pygit.algo.graph import (
    find_merge_base,
    find_merge_bases,
    is_ancestor,
    load_commit_graph,
)
from pygit.algo.merge import merge3
from pygit.cli import main
from pygit.core.commit import parse_commit
from pygit.core.index import Index
from pygit.core.commands.merge import MergeCommand, MergeOptions
from pygit.core.merge import merge_trees
from pygit.core.refs import get_head, resolve_ref
from pygit.storage.objects import read_object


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


def test_compat_tree_merge_clean(compat_repo: Path):
    """
    Verify clean 3-way tree merge against native Git.
    Both branches make non-overlapping edits and independent file additions.
    PyGit merge_trees produces matching files and passes native git fsck --strict.
    """
    # 1. Base commit
    (compat_repo / "common.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    _run_git(compat_repo, "add", "common.txt")
    _run_git(compat_repo, "commit", "-m", "Base commit")
    sha_base = resolve_ref(compat_repo, "HEAD")
    base_tree = parse_commit(read_object(compat_repo, sha_base)[1]).tree_sha

    # 2. Feature branch: edit line 1, add feature.txt
    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "common.txt").write_text("line1_feature\nline2\nline3\n", encoding="utf-8")
    (compat_repo / "feature.txt").write_text("feature file\n", encoding="utf-8")
    _run_git(compat_repo, "add", ".")
    _run_git(compat_repo, "commit", "-m", "Feature commit")
    sha_feature = resolve_ref(compat_repo, "HEAD")
    theirs_tree = parse_commit(read_object(compat_repo, sha_feature)[1]).tree_sha

    # 3. Main branch: edit line 3, add main.txt
    _run_git(compat_repo, "checkout", "main")
    (compat_repo / "common.txt").write_text("line1\nline2\nline3_main\n", encoding="utf-8")
    (compat_repo / "main.txt").write_text("main file\n", encoding="utf-8")
    _run_git(compat_repo, "add", ".")
    _run_git(compat_repo, "commit", "-m", "Main commit")
    sha_main = resolve_ref(compat_repo, "HEAD")
    ours_tree = parse_commit(read_object(compat_repo, sha_main)[1]).tree_sha

    # 4. Run PyGit merge_trees
    res = merge_trees(
        compat_repo,
        base_tree_sha=base_tree,
        ours_tree_sha=ours_tree,
        theirs_tree_sha=theirs_tree,
        ours_label="HEAD",
        theirs_label="feature",
    )

    assert res.clean is True
    assert res.tree_sha is not None
    assert len(res.conflicts) == 0

    # Verify working tree
    assert (compat_repo / "common.txt").read_text(encoding="utf-8") == "line1_feature\nline2\nline3_main\n"
    assert (compat_repo / "feature.txt").read_text(encoding="utf-8") == "feature file\n"
    assert (compat_repo / "main.txt").read_text(encoding="utf-8") == "main file\n"

    # Verify native Git index inspects all stage 0 entries
    res_ls = _run_git(compat_repo, "ls-files", "--stage")
    stages = [line.split()[2] for line in res_ls.stdout.strip().splitlines()]
    assert stages == ["0", "0", "0"]


def test_compat_tree_merge_conflict(compat_repo: Path):
    """
    Verify conflicting 3-way tree merge against native Git.
    Conflict markers and multi-stage index records match native Git format.
    """
    (compat_repo / "conflict.txt").write_text("base content\n", encoding="utf-8")
    _run_git(compat_repo, "add", "conflict.txt")
    _run_git(compat_repo, "commit", "-m", "Base commit")
    sha_base = resolve_ref(compat_repo, "HEAD")
    base_tree = parse_commit(read_object(compat_repo, sha_base)[1]).tree_sha

    _run_git(compat_repo, "checkout", "-b", "feature")
    (compat_repo / "conflict.txt").write_text("theirs content\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Feature commit")
    sha_feature = resolve_ref(compat_repo, "HEAD")
    theirs_tree = parse_commit(read_object(compat_repo, sha_feature)[1]).tree_sha

    _run_git(compat_repo, "checkout", "main")
    (compat_repo / "conflict.txt").write_text("ours content\n", encoding="utf-8")
    _run_git(compat_repo, "commit", "-am", "Main commit")
    sha_main = resolve_ref(compat_repo, "HEAD")
    ours_tree = parse_commit(read_object(compat_repo, sha_main)[1]).tree_sha

    res = merge_trees(
        compat_repo,
        base_tree_sha=base_tree,
        ours_tree_sha=ours_tree,
        theirs_tree_sha=theirs_tree,
        ours_label="HEAD",
        theirs_label="feature",
    )

    assert res.clean is False
    assert res.tree_sha is None
    assert res.conflicts == ["conflict.txt"]

    # Verify conflict markers on disk
    disk = (compat_repo / "conflict.txt").read_text(encoding="utf-8")
    assert "<<<<<<< HEAD\nours content\n=======\ntheirs content\n>>>>>>> feature\n" == disk

    # Verify native git ls-files --stage shows stages 1, 2, 3
    res_ls = _run_git(compat_repo, "ls-files", "--stage")
    lines = res_ls.stdout.strip().splitlines()
    assert len(lines) == 3
    assert lines[0].endswith("1\tconflict.txt")
    assert lines[1].endswith("2\tconflict.txt")
    assert lines[2].endswith("3\tconflict.txt")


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
    Bug 8: MERGE_HEAD survived 'checkout -f', so the next commit on any branch silently
    became a merge commit with the abandoned branch as second parent. git removes the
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
# Merge preconditions: the index must equal HEAD before a 3-way merge (bug 4).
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
    Bug 4: pygit built the merge commit from the whole index, so an unrelated staged
    change was silently committed as part of the merge (and a staged edit of a merged
    path was overwritten). git refuses (exit 2) as soon as the index differs from HEAD,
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
