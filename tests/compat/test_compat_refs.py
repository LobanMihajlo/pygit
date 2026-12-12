"""
Revision names resolved like git (gitrevisions(7)), checked through every command that
takes one: log, branch <name> <start-point>, checkout <rev> and merge <rev>. Each case
runs pygit on the repository and git on a copy of it, and compares the exit code, log's
output and the state the command leaves (error messages are each tool's own).

What a name means: a full SHA; 'HEAD'; a file in the git directory holding a SHA
(ORIG_HEAD, MERGE_HEAD); or refs/<name>, refs/tags/<name>, refs/heads/<name>, ... in
that order. A file that exists but holds no SHA (config, index) is not a ref, and a
name breaking the ref name rules ('..') never reaches a file.
"""

from pathlib import Path
import shutil
import subprocess
from typing import Callable

from hypothesis import assume, given, settings, strategies as st
import pytest

from pygit.cli import main
from pygit.core.refs import is_revision_syntax, is_valid_refname
from functools import partial
from helpers import git


_git = partial(git, on_pygit=True, check=False)


MISSING_SHA = "1234567890123456789012345678901234567890"


def _history(repo: Path) -> list[str]:
    """
    first <- second on main. Returns the SHAs of the two commits (oldest first), then of
    first.txt's blob and first's tree (objects that are no commit), then one no object has.
    """
    shas = []
    for i, name in enumerate(["first", "second"]):
        (repo / f"{name}.txt").write_text(f"{name}\n")
        main(["add", f"{name}.txt"])
        main(["commit", "-m", name, "--author", "A <a@example.com>", "--date", f"{1700000000 + i} +0000"])
        shas.append(_git(repo, "rev-parse", "HEAD").stdout.strip())
    shas += [_git(repo, "rev-parse", f"{shas[0]}:first.txt").stdout.strip(),
             _git(repo, "rev-parse", f"{shas[0]}^{{tree}}").stdout.strip(), MISSING_SHA]
    return shas


def _git_dir_file(rel: str, content: Callable[[list[str]], str]):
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


# (prepare, revision). The revision may use {0}..{4} for the SHAs _history returns.
NAMES = [
    pytest.param(_nothing, "main", id="branch_name"),
    pytest.param(_nothing, "refs/heads/main", id="full_ref_name"),
    pytest.param(_nothing, "heads/main", id="name_under_refs"),
    pytest.param(_git_dir_file("ORIG_HEAD", lambda s: f"{s[0]}\n"), "ORIG_HEAD", id="file_in_git_dir_holding_a_sha"),
    pytest.param(_tag, "v1", id="tag_made_by_git"),
    # git reads the hex digits of a ref file in either case (another tool may write
    # capitals); the SHA is the object's name only in lowercase, as files are named
    pytest.param(_git_dir_file("refs/heads/upper", lambda s: f"{s[0].upper()}\n"), "upper",
                 id="ref_file_in_capital_hex"),
    pytest.param(_git_dir_file("HEAD", lambda s: f"{s[1].upper()}\n"), "HEAD", id="detached_head_in_capital_hex"),
    pytest.param(_nothing, "{0}", id="full_sha"),
    pytest.param(_nothing, "{2}", id="sha_of_a_blob"),
    pytest.param(_nothing, "{3}", id="sha_of_a_tree"),
    pytest.param(_nothing, "{4}", id="sha_no_object_has"),
    pytest.param(_config, "config", id="config_is_not_a_ref"),
    pytest.param(_nothing, "index", id="binary_index_is_not_a_ref"),
    pytest.param(_nothing, "objects", id="directory_is_not_a_ref"),
    pytest.param(_nothing, "refs/heads/../heads/main", id="dotdot_never_matches"),
    # refs/heads/../../ORIG_HEAD is the file .pygit/ORIG_HEAD: a name that is no ref name
    # must never be joined to a ref directory, even when the file it reaches holds a SHA
    pytest.param(_git_dir_file("ORIG_HEAD", lambda s: f"{s[0]}\n"), "../../ORIG_HEAD", id="dotdot_reaching_a_sha_file"),
    pytest.param(_git_dir_file("refs/heads/broken", lambda s: "garbage\n"), "broken", id="broken_ref_is_ignored",
                 marks=pytest.mark.leaves_a_broken_repository),
    pytest.param(_git_dir_file("refs/heads/sub/x", lambda s: f"{s[0]}\n"), "sub", id="ref_directory_is_not_a_ref"),
    pytest.param(_nothing, "nosuch", id="unknown_name"),
]


def _prepared(tmp_path: Path, repo: Path, prepare, rev: str) -> tuple[Path, str]:
    """Commits, the case's extra files, and a copy of it all for git."""
    shas = _history(repo)
    prepare(repo, shas)
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    return git_copy, rev.format(*shas)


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
    assert (code, capsys.readouterr().out) == (git.returncode, git.stdout)


@pytest.mark.parametrize(("prepare", "rev"), NAMES)
def test_branch_start_point_resolves_like_git(tmp_path: Path, repo: Path, prepare, rev):
    git_copy, rev = _prepared(tmp_path, repo, prepare, rev)

    code = main(["branch", "new", rev])

    git = _git(git_copy, "branch", "new", rev)
    assert code == git.returncode
    assert _git(repo, "rev-parse", "-q", "--verify", "refs/heads/new").stdout == \
        _git(git_copy, "rev-parse", "-q", "--verify", "refs/heads/new").stdout


@pytest.mark.parametrize(("prepare", "rev"), NAMES)
def test_checkout_target_resolves_like_git(tmp_path: Path, repo: Path, prepare, rev):
    git_copy, rev = _prepared(tmp_path, repo, prepare, rev)

    code = main(["checkout", rev])

    git = _git(git_copy, "checkout", rev)
    assert code == git.returncode
    for state in (["symbolic-ref", "-q", "HEAD"], ["rev-parse", "HEAD"], ["ls-files", "--stage"]):
        assert _git(repo, *state).stdout == _git(git_copy, *state).stdout, state


@pytest.mark.parametrize(("prepare", "rev"), NAMES)
def test_merge_target_resolves_like_git(tmp_path: Path, repo: Path, prepare, rev):
    """
    merge <rev> on a branch at first: a name for second fast-forwards, one for first is
    already merged, and a name that is no commit (a blob, a tree, a missing object, no
    ref) is not something we can merge (git: exit 1, nothing changed).
    """
    git_copy, rev = _prepared(tmp_path, repo, prepare, rev)
    for where in (repo, git_copy):
        _git(where, "checkout", "-q", "-b", "side", "HEAD~1").check_returncode()

    code = main(["merge", rev])

    git = _git(git_copy, "merge", rev)
    assert code == git.returncode
    for state in (["symbolic-ref", "-q", "HEAD"], ["rev-parse", "HEAD"], ["ls-files", "--stage"],
                  ["rev-parse", "-q", "--verify", "MERGE_HEAD"]):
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


# Words with dots: a range only when git splits them into sides that are each empty or
# one revision. main has two commits, so main~1 exists. (pygit does not evaluate ~ or ^:
# a side like a~1 counts as a revision when a is one, even where git finds no such
# commit, as a word a~1 alone is refused as revision syntax. Those words are left out.)
DOTTED_WORDS = ["..a..", "..main..", "a..main..", "a..b...c", "a...main...a", "..a", "a..", "a..main",
                "a...main", "...a", "a...", "main~1..a", "a..main~1", "@..a", "a..@", "x..a",
                "a..x", "..a^..", "a..main^{commit}", "...", "....", "a..a..a", "....a", "a....", "a.....main"]


@pytest.mark.parametrize("word", DOTTED_WORDS)
def test_dotted_words_are_ranges_exactly_when_git_reads_them_so(repo: Path, word: str):
    """
    pygit refuses a range as revision syntax (DD 1.1) and reads any other word as a name
    or a path. Whether a word is a range is git's to say: `git rev-parse` accepts it.
    ('..' alone, which rev-parse also accepts, is a path for checkout: a unit test.)
    """
    shas = _history(repo)
    _git(repo, "branch", "a", shas[0]).check_returncode()

    git_reads_a_revision = _git(repo, "rev-parse", word).returncode == 0

    assert is_revision_syntax(repo, word) == git_reads_a_revision
