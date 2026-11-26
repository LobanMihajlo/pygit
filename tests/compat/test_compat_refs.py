"""
Revision names resolved like git (gitrevisions(7)), checked through every command that
takes one: log, branch <name> <start-point> and checkout <rev>. Each case runs pygit on
the repository and git on a copy of it, and compares exit code, output and the state
the command leaves.

What a name means: a full SHA; 'HEAD'; a file in the git directory holding a SHA
(ORIG_HEAD, MERGE_HEAD); or refs/<name>, refs/tags/<name>, refs/heads/<name>, ... in
that order. A file that exists but holds no SHA (config, index) is not a ref, and a
name breaking the ref name rules ('..') never reaches a file. pygit does not print git's
"warning: ignoring broken ref" lines, so those are left out of git's stderr.
"""

from pathlib import Path
import shutil
import subprocess
from typing import Callable

from hypothesis import assume, given, settings, strategies as st
import pytest

from pygit.cli import main
from pygit.core.refs import is_valid_refname


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", f"--git-dir={repo / '.pygit'}", f"--work-tree={repo}", *args],
        cwd=repo, capture_output=True, text=True,
    )


def _history(repo: Path) -> list[str]:
    """first <- second on main; returns their SHAs oldest first."""
    shas = []
    for i, name in enumerate(["first", "second"]):
        (repo / f"{name}.txt").write_text(f"{name}\n")
        main(["add", f"{name}.txt"])
        main(["commit", "-m", name, "--author", "A <a@example.com>", "--date", f"{1700000000 + i} +0000"])
        shas.append(_git(repo, "rev-parse", "HEAD").stdout.strip())
    return shas


def _write(rel: str, content: Callable[[list[str]], str]):
    def prepare(repo: Path, shas: list[str]) -> None:
        path = repo / ".pygit" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content(shas))
    return prepare


def _tag(repo: Path, shas: list[str]) -> None:
    _git(repo, "tag", "v1", shas[0]).check_returncode()


def _config(repo: Path, shas: list[str]) -> None:
    """pygit init writes no config file; git writes a real one."""
    _git(repo, "config", "user.name", "A").check_returncode()


def _nothing(repo: Path, shas: list[str]) -> None:
    pass


# (prepare, revision). The revision may use {0}/{1} for the SHAs of the two commits.
NAMES = [
    pytest.param(_nothing, "main", id="branch_name"),
    pytest.param(_nothing, "refs/heads/main", id="full_ref_name"),
    pytest.param(_nothing, "heads/main", id="name_under_refs"),
    pytest.param(_write("ORIG_HEAD", lambda s: f"{s[0]}\n"), "ORIG_HEAD", id="file_in_git_dir_holding_a_sha"),
    pytest.param(_tag, "v1", id="tag_made_by_git"),
    pytest.param(_nothing, "{0}", id="full_sha"),
    pytest.param(_config, "config", id="config_is_not_a_ref"),
    pytest.param(_nothing, "index", id="binary_index_is_not_a_ref"),
    pytest.param(_nothing, "objects", id="directory_is_not_a_ref"),
    pytest.param(_nothing, "refs/heads/../heads/main", id="dotdot_never_matches"),
    pytest.param(_write("refs/heads/broken", lambda s: "garbage\n"), "broken", id="broken_ref_is_ignored"),
    pytest.param(_write("refs/heads/sub/x", lambda s: f"{s[0]}\n"), "sub", id="ref_directory_is_not_a_ref"),
    pytest.param(_nothing, "nosuch", id="unknown_name"),
]


def _prepared(tmp_path: Path, repo: Path, prepare, rev: str) -> tuple[Path, str]:
    """Commits, the case's extra files, and a copy of it all for git."""
    shas = _history(repo)
    prepare(repo, shas)
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    return git_copy, rev.format(*shas)


def _without_broken_ref_warnings(stderr: str) -> str:
    return "".join(line for line in stderr.splitlines(keepends=True)
                   if not line.startswith("warning: ignoring broken ref"))


@pytest.fixture(autouse=True)
def _remove_broken_refs(repo: Path):
    """git fsck (run on every test repo) rightly rejects a broken ref: remove it afterwards."""
    yield
    (repo / ".pygit" / "refs" / "heads" / "broken").unlink(missing_ok=True)


@pytest.mark.parametrize(("prepare", "rev"), NAMES)
def test_log_resolves_a_revision_like_git(tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture, prepare, rev):
    git_copy, rev = _prepared(tmp_path, repo, prepare, rev)
    capsys.readouterr()

    code = main(["log", "--oneline", rev])

    git = _git(git_copy, "log", "--oneline", rev)
    assert (code, *capsys.readouterr()) == (git.returncode, git.stdout, _without_broken_ref_warnings(git.stderr))


@pytest.mark.parametrize(("prepare", "rev"), NAMES)
def test_branch_start_point_resolves_like_git(tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture, prepare, rev):
    git_copy, rev = _prepared(tmp_path, repo, prepare, rev)
    capsys.readouterr()

    code = main(["branch", "new", rev])

    git = _git(git_copy, "branch", "new", rev)
    assert (code, *capsys.readouterr()) == (git.returncode, git.stdout, _without_broken_ref_warnings(git.stderr))
    assert _git(repo, "rev-parse", "-q", "--verify", "refs/heads/new").stdout == \
        _git(git_copy, "rev-parse", "-q", "--verify", "refs/heads/new").stdout


@pytest.mark.parametrize(("prepare", "rev"), NAMES)
def test_checkout_target_resolves_like_git(tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture, prepare, rev):
    """Failures are compared in full; on success the resulting HEAD and files are (the
    detached-HEAD advice git prints is checkout's own wording, not name lookup)."""
    git_copy, rev = _prepared(tmp_path, repo, prepare, rev)
    capsys.readouterr()

    code = main(["checkout", rev])

    git = _git(git_copy, "checkout", rev)
    out, err = capsys.readouterr()
    assert code == git.returncode
    if code != 0:
        assert (out, err) == (git.stdout, _without_broken_ref_warnings(git.stderr))
    for state in (["symbolic-ref", "-q", "HEAD"], ["rev-parse", "HEAD"], ["ls-files", "--stage"]):
        assert _git(repo, *state).stdout == _git(git_copy, *state).stdout, state


# Pieces that hit every rule of git check-ref-format: separators, dots, '.lock', '@', '@{',
# forbidden characters, a control character.
REFNAME_PIECES = ["a", "b", "/", ".", ".lock", "@", "{", "~", " ", "\\", "*", ":", "\t", "-"]


@settings(max_examples=300, deadline=None)
@given(name=st.lists(st.sampled_from(REFNAME_PIECES), min_size=1, max_size=6).map("".join))
def test_ref_name_rules_match_git_check_ref_format(name: str):
    assume(not name.startswith("-"))  # git check-ref-format would read it as an option
    git = subprocess.run(["git", "check-ref-format", "--allow-onelevel", name], capture_output=True)
    assert is_valid_refname(name) == (git.returncode == 0)
