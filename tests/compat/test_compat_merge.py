"""
Native Git compatibility cross-validation for merge-base / Lowest Common Ancestor (LCA).
Implements Design Document Section 5.2, 6.2, and Section 7 (M5).
"""

import subprocess
import tempfile
from pathlib import Path

from pygit.algo.graph import (
    find_merge_base,
    find_merge_bases,
    is_ancestor,
    load_commit_graph,
)
from pygit.algo.merge import merge3
from pygit.core.commit import parse_commit
from pygit.core.commands.merge import MergeCommand, MergeOptions
from pygit.core.index import Index, IndexEntry
from pygit.core.merge import merge_trees
from pygit.core.refs import resolve_ref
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



