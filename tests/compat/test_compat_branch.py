"""
Cross-compatibility tests for branch management against native Git (DD Section 7, M4).
"""

from pathlib import Path
import shutil
import subprocess

import pytest

from pygit.cli import main
from pygit.core.branch import list_branches
from pygit.core.refs import resolve_ref


def run_git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess:
    """Run native Git with .pygit as git-dir."""
    return subprocess.run(
        ["git", f"--git-dir={repo_dir / '.pygit'}", f"--work-tree={repo_dir}", *args],
        capture_output=True,
        text=True,
    )


def test_native_git_recognizes_pygit_branch(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Create branch using pygit CLI
    ret = main(["branch", "pygit-feature"])
    assert ret == 0

    # 1. Native git rev-parse resolves pygit branch to exact SHA
    res_rev = run_git(repo, "rev-parse", "pygit-feature")
    assert res_rev.returncode == 0
    assert res_rev.stdout.strip() == sha

    # 2. Native git branch lists the branch
    res_branch = run_git(repo, "branch")
    assert res_branch.returncode == 0
    lines = [l.strip() for l in res_branch.stdout.strip().split("\n")]
    assert "pygit-feature" in lines


def test_pygit_recognizes_native_git_branch(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Create branch using native git
    res_create = run_git(repo, "branch", "git-feature")
    assert res_create.returncode == 0

    # PyGit resolves branch and lists it
    assert resolve_ref(repo, "git-feature") == sha
    branches = list_branches(repo)
    branch_names = [b[0] for b in branches]
    assert "git-feature" in branch_names


def test_pygit_deletes_native_git_branch(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Native git creates branch
    run_git(repo, "branch", "to-remove")
    assert (repo / ".pygit" / "refs" / "heads" / "to-remove").is_file()

    # PyGit deletes branch
    ret = main(["branch", "-d", "to-remove"])
    assert ret == 0

    # Native git verifies deletion
    res_branch = run_git(repo, "branch")
    assert "to-remove" not in res_branch.stdout


def test_hierarchical_branch_native_git_parity(repo_with_commit: tuple[Path, str]):
    repo, sha = repo_with_commit

    # Create hierarchical branch feature/sub/system in pygit
    assert main(["branch", "feature/sub/system"]) == 0

    # Native git resolves it
    res_rev = run_git(repo, "rev-parse", "feature/sub/system")
    assert res_rev.returncode == 0
    assert res_rev.stdout.strip() == sha


def test_git_fsck_strict_passes_after_branch_operations(repo_with_commit: tuple[Path, str]):
    repo, _ = repo_with_commit

    # Perform multiple branch creations and deletions
    assert main(["branch", "b1"]) == 0
    assert main(["branch", "b2"]) == 0
    assert main(["branch", "-d", "b2"]) == 0

    # Verify internal integrity with git fsck --strict
    res_fsck = run_git(repo, "fsck", "--strict")
    assert res_fsck.returncode == 0, f"git fsck failed:\n{res_fsck.stderr}"


def _two_branches_and_a_side_commit(repo: Path) -> None:
    """merged and sub/x at the first commit, which main has moved past; side forks off it."""
    (repo / "a.txt").write_text("a\n")
    main(["add", "a.txt"])
    main(["commit", "-m", "base", "--author", "A <a@example.com>", "--date", "1700000000 +0000"])
    main(["branch", "merged"])
    main(["branch", "sub/x"])
    main(["checkout", "-b", "side"])
    (repo / "b.txt").write_text("b\n")
    main(["add", "b.txt"])
    main(["commit", "-m", "side", "--author", "A <a@example.com>", "--date", "1700000100 +0000"])
    main(["checkout", "main"])
    (repo / "c.txt").write_text("c\n")
    main(["add", "c.txt"])
    main(["commit", "-m", "main", "--author", "A <a@example.com>", "--date", "1700000200 +0000"])


def _ref_files(repo: Path) -> list[str]:
    """Everything under refs/heads (files and directories), to compare what is left."""
    heads = repo / ".pygit" / "refs" / "heads"
    return sorted(p.relative_to(heads).as_posix() for p in heads.rglob("*"))


def _same_run(tmp_path: Path, repo: Path, capsys, args: list[str]) -> Path:
    """Run `pygit <args>` on repo and `git <args>` on a copy made first; compare everything."""
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    capsys.readouterr()

    code = main(args)
    out, err = capsys.readouterr()
    git = run_git(git_copy, *args)

    def norm(text: str, root: Path) -> str:
        # git names the main worktree by stripping "/.git" from the git directory; with
        # --git-dir=.pygit nothing is stripped, so its path ends in /.pygit. In a normal
        # git repository the message names the worktree, as pygit's does.
        return text.replace(f"{root}/.pygit", "<repo>").replace(str(root), "<repo>")

    assert (code, out, norm(err, repo)) == (git.returncode, git.stdout, norm(git.stderr, git_copy))
    assert _ref_files(repo) == _ref_files(git_copy)
    return git_copy


BRANCH_NAMES = [
    pytest.param(name, id=label) for name, label in [
        ("ok/name", "hierarchical"), ("a/b/c", "deep"), ("@", "at_sign_alone_is_a_branch"),
        ("@x", "leading_at"), ("x@", "trailing_at"), ("a.lock.b", "lock_inside_a_component"),
        ("x/HEAD", "HEAD_as_last_component"), ("heads", "heads"), ("refs/heads/x", "looks_like_a_full_ref"),
        ("HEAD", "HEAD"), ("foo.lock/bar", "component_ending_in_lock"), ("a/b.lock", "ending_in_lock"),
        ("a..b", "dot_dot"), ("a@{b", "at_brace"), (".x", "leading_dot"), ("x/.y", "component_leading_dot"),
        ("x.", "trailing_dot"), ("a//b", "double_slash"), ("x/", "trailing_slash"), ("a b", "space"),
        ("a\\b", "backslash"), ("a~b", "tilde"), ("a:b", "colon"), ("a\tb", "tab"),
    ]
]


@pytest.mark.parametrize("name", BRANCH_NAMES)
def test_branch_name_rules_match_git(tmp_path: Path, repo_with_commit: tuple[Path, str], capsys, name: str):
    repo, _ = repo_with_commit
    _same_run(tmp_path, repo, capsys, ["branch", name])


def _write(rel: str, content: str):
    def setup(repo: Path) -> None:
        (repo / ".pygit" / rel).write_text(content)
    return setup


def _detach(repo: Path) -> None:
    sha = run_git(repo, "rev-parse", "main").stdout
    (repo / ".pygit" / "HEAD").write_text(sha)


def _none(repo: Path) -> None:
    pass


DELETE_CASES = [
    pytest.param(_none, ["-d", "merged"], id="merged_branch"),
    pytest.param(_none, ["-d", "sub/x"], id="hierarchical_branch_prunes_its_directory"),
    pytest.param(_none, ["-d", "side"], id="unmerged_branch_is_refused"),
    pytest.param(_none, ["-D", "side"], id="unmerged_branch_with_force"),
    pytest.param(_none, ["-d", "main"], id="current_branch_is_refused"),
    pytest.param(_none, ["-D", "main"], id="current_branch_is_refused_even_with_force"),
    pytest.param(_none, ["-d", "nosuch"], id="missing_branch"),
    pytest.param(_none, ["-d", "a..b"], id="invalid_name_is_not_found"),
    pytest.param(_none, ["-d", "../../HEAD"], id="traversal_is_not_found"),
    pytest.param(_write("refs/heads/bad", "garbage\n"), ["-d", "bad"], id="broken_ref_is_not_found_and_kept"),
    pytest.param(_detach, ["-d", "side"], id="detached_head_unmerged_is_refused"),
    pytest.param(_detach, ["-d", "merged"], id="detached_head_merged"),
    pytest.param(_write("HEAD", "ref: refs/heads/orphan\n"), ["-d", "merged"], id="unborn_head_merges_nothing"),
]


@pytest.fixture
def _no_broken_ref_left(repo: Path):
    yield
    (repo / ".pygit" / "refs" / "heads" / "bad").unlink(missing_ok=True)  # git fsck rejects it


@pytest.mark.parametrize(("setup", "args"), DELETE_CASES)
def test_branch_delete_matches_git(tmp_path: Path, repo: Path, capsys, _no_broken_ref_left, setup, args):
    """
    git branch -d refuses a branch whose tip HEAD cannot reach (its commits would become
    unreachable); -D deletes anyway. The current branch is never deleted, and a name that
    is invalid, missing or broken is "not found".
    """
    _two_branches_and_a_side_commit(repo)
    setup(repo)
    _same_run(tmp_path, repo, capsys, ["branch", *args])
