"""
Cross-compatibility tests for branch management against native Git (DD Section 7, M4).
"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from hypothesis import assume, example, given, settings, strategies as st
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


def _ref_files(repo: Path) -> dict[str, str | None]:
    """Everything under refs/heads, to compare what is left: each ref with the SHA it
    holds, each directory as None."""
    heads = repo / ".pygit" / "refs" / "heads"
    return {p.relative_to(heads).as_posix(): p.read_text() if p.is_file() else None for p in heads.rglob("*")}


def _same_run(tmp_path: Path, repo: Path, args: list[str]) -> None:
    """Run `pygit <args>` on repo and `git <args>` on a copy made first; compare the exit
    code and the refs each leaves, with their values (the messages are each tool's own)."""
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)

    code = main(args)
    git = run_git(git_copy, *args)

    assert code == git.returncode
    assert _ref_files(repo) == _ref_files(git_copy)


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
def test_branch_name_rules_match_git(tmp_path: Path, repo_with_commit: tuple[Path, str], name: str):
    repo, _ = repo_with_commit
    _same_run(tmp_path, repo, ["branch", name])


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
    pytest.param(_write("refs/heads/bad", "garbage\n"), ["-d", "bad"], id="broken_ref_is_not_found_and_kept",
                 marks=pytest.mark.leaves_a_broken_repository),
    pytest.param(_detach, ["-d", "side"], id="detached_head_unmerged_is_refused"),
    pytest.param(_detach, ["-d", "merged"], id="detached_head_merged"),
    pytest.param(_write("HEAD", "ref: refs/heads/orphan\n"), ["-d", "merged"], id="unborn_head_merges_nothing"),
    pytest.param(_none, ["-d", "merged", "sub/x"], id="several_branches"),
    pytest.param(_none, ["-d", "nosuch", "merged"], id="a_failed_name_does_not_stop_the_next"),
    pytest.param(_none, ["-d", "side", "merged"], id="an_unmerged_name_does_not_stop_the_next"),
    pytest.param(_none, ["-d"], id="no_name"),
    pytest.param(_none, ["-D"], id="no_name_with_force"),
    pytest.param(_none, ["-d", "-a", "merged"], id="all_with_delete"),
]


CREATE_CASES = [
    pytest.param(_none, ["merged", "side"], id="existing_branch_is_refused"),
    pytest.param(_none, ["-f", "merged", "side"], id="force_moves_an_existing_branch"),
    pytest.param(_none, ["-f", "main", "side"], id="force_refuses_the_current_branch"),
    pytest.param(_detach, ["-f", "main", "side"], id="detached_head_force_moves_the_branch_it_was_on"),
    pytest.param(_write("HEAD", "ref: refs/heads/orphan\n"), ["-f", "orphan", "side"], id="unborn_current_branch_is_created"),
    pytest.param(_none, ["-v", "new"], id="verbose_with_a_name_creates"),
    pytest.param(_none, ["new", "side", "extra"], id="three_names_is_a_usage_error"),
    pytest.param(_none, ["-a", "new"], id="all_with_a_name"),
    pytest.param(_none, ["--", "-x"], id="name_with_a_leading_dash"),
    pytest.param(_none, ["-f"], id="force_alone_lists"),
]


@pytest.mark.parametrize(("setup", "args"), CREATE_CASES)
def test_branch_create_matches_git(tmp_path: Path, repo: Path, setup, args):
    """
    An existing branch is moved only with -f, and never the one HEAD is on: its index
    and worktree would stay at the old commit. A detached HEAD is on no branch, and an
    unborn branch has no ref to move yet.
    """
    _two_branches_and_a_side_commit(repo)
    setup(repo)
    try:
        _same_run(tmp_path, repo, ["branch", *args])
    finally:  # git fsck needs HEAD to name a commit or a branch that has one
        (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/main\n")


@pytest.fixture
def _no_broken_ref_left(repo: Path):
    yield
    (repo / ".pygit" / "refs" / "heads" / "bad").unlink(missing_ok=True)  # git fsck rejects it


@pytest.mark.parametrize(("setup", "args"), DELETE_CASES)
def test_branch_delete_matches_git(tmp_path: Path, repo: Path, _no_broken_ref_left, setup, args):
    """
    git branch -d refuses a branch whose tip HEAD cannot reach (its commits would become
    unreachable); -D deletes anyway. The current branch is never deleted, and a name that
    is invalid, missing or broken is "not found".
    """
    _two_branches_and_a_side_commit(repo)
    setup(repo)
    _same_run(tmp_path, repo, ["branch", *args])


def _git_dir_files(git_dir: Path) -> dict[str, bytes]:
    """Every file of a repository directory but its objects, with its bytes."""
    return {str(p.relative_to(git_dir)): p.read_bytes() for p in sorted(git_dir.rglob("*"))
            if p.is_file() and p.relative_to(git_dir).parts[0] != "objects"}


INVALID_NEW_NAMES = ["../../HEAD", "../../index", "a..b", "x.lock", "HEAD", ""]
ENTRY_POINTS = {
    "branch": lambda name: ["branch", name],
    "checkout_new_branch": lambda name: ["checkout", "-b", name],
    "branch_delete": lambda name: ["branch", "-D", name],
}


@pytest.mark.parametrize("head", ["on_a_branch", "detached"])
@pytest.mark.parametrize("entry", list(ENTRY_POINTS))
@pytest.mark.parametrize("name", INVALID_NEW_NAMES)
def test_an_invalid_branch_name_is_refused_by_every_entry_point_like_git(
    tmp_path: Path, repo_with_commit: tuple[Path, str], name: str, entry: str, head: str
):
    """
    One rule for branch names, through each command that takes one (creating with
    branch and checkout -b, deleting with branch -D), on a branch and on a detached
    HEAD: the exit code is git's, and neither tool changes any file of the repository
    (HEAD, the index and every ref included): ../../HEAD and ../../index, read as paths
    under refs/heads, would be HEAD and the index themselves.
    """
    repo, _ = repo_with_commit
    if head == "detached":
        _detach(repo)
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    before = _git_dir_files(repo / ".pygit")
    args = ENTRY_POINTS[entry](name)

    code = main(args)
    git = run_git(git_copy, *args)

    assert code == git.returncode
    assert _git_dir_files(repo / ".pygit") == before
    assert _git_dir_files(git_copy / ".pygit") == before


@pytest.mark.parametrize(
    "existing, new",
    [("a", "a/b"), ("a/b", "a"), ("a", "a/b/c")],
    ids=["dir_over_a_branch", "branch_over_a_dir", "deep_dir_over_a_branch"],
)
def test_branch_refused_by_a_ref_in_the_way_matches_git(
    tmp_path: Path, repo_with_commit: tuple[Path, str], existing: str, new: str
):
    """A ref is a file named by its path: branches a and a/b cannot both exist."""
    repo, _ = repo_with_commit
    assert main(["branch", existing]) == 0
    _same_run(tmp_path, repo, ["branch", new])


@pytest.mark.parametrize("args", [[], ["-a"], ["--all"], ["-f"], ["-v"]],
                         ids=["plain", "all", "all_long", "force_alone", "verbose"])
def test_branch_listing_matches_git(repo: Path, capsys: pytest.CaptureFixture, args: list[str]):
    """Every form that lists prints what git prints (no remotes: -a adds nothing)."""
    _two_branches_and_a_side_commit(repo)
    capsys.readouterr()
    assert main(["branch", *args]) == 0
    assert capsys.readouterr().out == run_git(repo, "branch", *args).stdout


# Branch names beyond ASCII. git stores a branch name as bytes: in the ref's path and,
# for the current branch, in HEAD ("ref: refs/heads/<name>"). Every command that reads
# or writes a name must use the same bytes: a command that encodes it another way
# fails halfway (checkout switched the files but not HEAD) or prints another name.
WIDE_NAMES = [
    pytest.param("ünï", id="latin_two_bytes"),
    pytest.param("🙂", id="emoji_four_bytes"),
    pytest.param("b\udcff", id="not_utf8"),  # the byte 0xff, as Python holds it (surrogateescape)
]
DATE = "1700000000 +0000"


def _commit_file(name: str, content: str, date: str = DATE) -> None:
    Path(name).write_text(content)
    assert main(["add", name]) == 0
    assert main(["commit", "-m", name, "--author", "A <a@example.com>", "--date", date]) == 0


@pytest.fixture
def forked(repo: Path, monkeypatch: pytest.MonkeyPatch):
    """
    A function that makes main: c1 -> c2 (adds g) and branch <name> at c1, plus one
    commit of its own on <name> when diverged (so a merge needs a merge commit).
    """
    with open(repo / ".pygit" / "config", "a") as config:
        config.write("[user]\n\tname = A\n\temail = a@example.com\n")
    monkeypatch.setenv("GIT_COMMITTER_DATE", DATE)

    def _make(name: str, diverged: bool = False) -> Path:
        _commit_file("a.txt", "a\n")
        assert main(["branch", name]) == 0
        _commit_file("g", "g\n", "1700000100 +0000")
        if diverged:
            assert main(["checkout", name]) == 0
            _commit_file("b.txt", "b\n", "1700000200 +0000")
            assert main(["checkout", "main"]) == 0
        return repo

    return _make


def _head_and_refs(repo: Path) -> dict[str, bytes]:
    git_dir = repo / ".pygit"
    return {p.relative_to(git_dir).as_posix(): p.read_bytes()
            for p in [git_dir / "HEAD", *(git_dir / "refs").rglob("*")] if p.is_file()}


def _same_as_git(tmp_path: Path, repo: Path, capsysbinary, args: list[str], compare_out: bool = False) -> None:
    """Run `pygit <args>` on repo and `git <args>` on a copy made first; compare the exit
    code, HEAD and every ref, and the bytes of stdout when it is data (a listing, a log)."""
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    capsysbinary.readouterr()
    code = main(args)
    out = capsysbinary.readouterr().out
    git = subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", *args], cwd=git_copy, capture_output=True)
    assert (code, _head_and_refs(repo)) == (git.returncode, _head_and_refs(git_copy))
    if compare_out:
        assert out == git.stdout


@pytest.mark.parametrize("name", WIDE_NAMES)
def test_branch_create_with_a_wide_name_matches_git(tmp_path: Path, repo_with_commit, capsysbinary, name: str):
    repo, _ = repo_with_commit
    _same_as_git(tmp_path, repo, capsysbinary, ["branch", name])


@pytest.mark.parametrize("args", [["branch"], ["branch", "-v"]], ids=["list", "verbose"])
def test_branch_listing_of_wide_names_matches_git(tmp_path: Path, forked, capsysbinary, args: list[str]):
    """All names at once: git sorts by bytes, and pads -v by display width."""
    repo = forked("ünï")
    for param in WIDE_NAMES:
        if param.values[0] != "ünï":
            assert main(["branch", param.values[0]]) == 0
    assert main(["branch", "日本"]) == 0  # wide in a terminal: two columns per letter
    assert main(["branch", "e\u0301"]) == 0  # 'e' and a combining accent: one column
    assert main(["branch", "soft\u00adhyphen"]) == 0  # the soft hyphen is shown: one column
    assert main(["branch", "\u1100\u1161"]) == 0  # a Hangul syllable in two letters: two columns
    _same_as_git(tmp_path, repo, capsysbinary, args, compare_out=True)


@pytest.mark.parametrize("name", WIDE_NAMES)
def test_checkout_of_a_wide_name_matches_git(tmp_path: Path, forked, capsysbinary, name: str):
    repo = forked(name)
    _same_as_git(tmp_path, repo, capsysbinary, ["checkout", name])
    assert not (repo / "g").exists()  # the files switched too


@pytest.mark.parametrize("name", WIDE_NAMES)
def test_checkout_new_branch_with_a_wide_name_matches_git(tmp_path: Path, repo_with_commit, capsysbinary, name: str):
    repo, _ = repo_with_commit
    _same_as_git(tmp_path, repo, capsysbinary, ["checkout", "-b", name])


@pytest.mark.parametrize("name", WIDE_NAMES)
def test_log_of_a_wide_name_matches_git(tmp_path: Path, forked, capsysbinary, name: str):
    repo = forked(name, diverged=True)
    _same_as_git(tmp_path, repo, capsysbinary, ["log", name], compare_out=True)


@pytest.mark.parametrize("name", WIDE_NAMES)
def test_branch_delete_of_a_wide_name_matches_git(tmp_path: Path, forked, capsysbinary, name: str):
    repo = forked(name)
    _same_as_git(tmp_path, repo, capsysbinary, ["branch", "-D", name])


@pytest.mark.parametrize("name", WIDE_NAMES)
def test_merge_of_a_wide_name_records_the_name_like_git(tmp_path: Path, forked, capsysbinary, name: str):
    """A merge commit's message names the branch ("Merge branch '<name>'"), in its bytes.
    pygit's merge commit takes the current time, so the commits are compared by their
    parents and message, not by SHA."""
    repo = forked(name, diverged=True)
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    assert main(["merge", name]) == 0
    subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", "merge", "--no-edit", name], cwd=git_copy,
                   check=True, capture_output=True)
    show = ["git", "--git-dir=.pygit", "log", "-1", "--format=%P%n%B", "main"]
    assert (subprocess.run(show, cwd=repo, capture_output=True).stdout
            == subprocess.run(show, cwd=git_copy, capture_output=True).stdout)


# Generated names: letters of one, two and four UTF-8 bytes, a byte that is not UTF-8,
# and the characters git's name rules are about ('/', '@', '-', '.'). Most drawn names
# are invalid; git's exit code decides each, so the rules are compared too.
NAME_ALPHABET = ["a", "b", "ü", "я", "日", "🙂", "\udcff", "/", "@", "-", "."]


def _git_long_options(command: str) -> list[str]:
    """Every long option git knows for the command, hidden ones and --no- forms included,
    as git lists them for its shell completion."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "-q", tmp], check=True)
        listed = subprocess.run(["git", command, "--git-completion-helper-all"], cwd=tmp, check=True,
                                capture_output=True, text=True).stdout
    return [option.rstrip("=") for option in listed.split() if option.startswith("--") and option != "--"]


GIT_LONG_OPTIONS = {command: _git_long_options(command) for command in ("branch", "checkout")}


def _abbreviates_a_git_option(name: str) -> bool:
    """git reads a prefix of exactly one of a command's long options as that option
    (`branch --ab` is `branch --abbrev`); pygit refuses every abbreviation (an
    intentional divergence, see CLAUDE.md). A prefix of several (`--a`) git refuses
    too, so only a unique one is left out."""
    return name.startswith("--") and any(
        [option.startswith(name) for option in options].count(True) == 1 and name not in options
        for options in GIT_LONG_OPTIONS.values())


@pytest.fixture(scope="module")
def branch_base(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """main: c1 -> c2 (adds g); branch a at c1, so a name a/... is refused (a ref is in
    the way). Built once: each example works on copies."""
    repo = tmp_path_factory.mktemp("branch_base")
    cwd = os.getcwd()
    try:
        os.chdir(repo)
        assert main(["init"]) == 0
        _commit_file("c.txt", "c\n")
        assert main(["branch", "a"]) == 0
        _commit_file("g", "g\n", "1700000100 +0000")
    finally:
        os.chdir(cwd)
    return repo


def _worktree(repo: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()}


def _run_both(pygit_repo: Path, git_repo: Path, args: list[str]) -> None:
    """The same command in each; the exit code, HEAD, the refs and the worktree must match."""
    cwd = os.getcwd()
    try:
        os.chdir(pygit_repo)
        code = main(args)
    finally:
        os.chdir(cwd)
    git = subprocess.run(["git", "--git-dir=.pygit", "--work-tree=.", *args], cwd=git_repo, capture_output=True)
    assert (code, _head_and_refs(pygit_repo), _worktree(pygit_repo)) == \
        (git.returncode, _head_and_refs(git_repo), _worktree(git_repo)), git.stderr


@settings(max_examples=150, deadline=None)
@given(name=st.lists(st.sampled_from(NAME_ALPHABET), min_size=1, max_size=6).map("".join))
@example(name="..a..")  # no range: git splits at the first '..', and 'a..' is no revision
@example(name="--a")  # ambiguous in git (--abbrev, --all, ...): refused by both (129)
def test_generated_branch_names_go_through_branch_and_checkout_like_git(branch_base: Path, repository_check, name: str):
    """
    `branch <name>` then `checkout <name>`; and, from the start, `checkout -b <name>`.
    Some names are not compared, each for a stated reason:
    - one that is the root as a path ('.', 'a/..'): git restores the files of the
      index from it (exit 0); pygit does not restore paths (DD 1.1) and refuses (1);
    - '@' alone, and a name with '...': git reads them as revisions (HEAD, and A...B,
      the merge base of A and B); revision syntax is refused (DD 1.1);
    - a name A..B whose sides are empty, @ or the branches main and a: a range, which
      pygit refuses as revision syntax (128); git's checkout reads no range and takes
      the name as a path ("did not match", 1);
    - '--' alone: git's path mode with no path (exit 0); pygit has no path mode;
    - a prefix of one of git's long options ('--ab' for '--abbrev'): git takes the
      abbreviation as the option, pygit refuses every abbreviation (129).
    """
    assume(os.path.normpath(name) != "." and name not in ("@", "--") and "..." not in name)
    assume(not _abbreviates_a_git_option(name))
    assume(not (".." in name and name != ".." and all(side in ("", "@", "a", "main") for side in name.split("..", 1))))
    with tempfile.TemporaryDirectory() as tmp:
        for scenario in ([["branch", name], ["checkout", name]], [["checkout", "-b", name]]):
            pygit_repo, git_repo = Path(tmp) / "pygit", Path(tmp) / "git"
            for repo in (pygit_repo, git_repo):
                shutil.rmtree(repo, ignore_errors=True)
                shutil.copytree(branch_base, repo, symlinks=True)
            for args in scenario:
                _run_both(pygit_repo, git_repo, args)
            repository_check(pygit_repo / ".pygit")
