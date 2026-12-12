"""
File names are bytes (DD 3.4): every command that writes or reads a path must keep the
bytes git keeps. A path becomes bytes at several places (the worktree scan, the index
entry and its name length, the tree entry, the conflict markers); one that encodes it
another way stops on a name that is not UTF-8 or writes another name than git would.

The corpus goes through each entry point and is compared with git: the index and the
trees git lists (-z: the raw bytes), commit ids, the files in the worktree, and the
output of diff, where git quotes a name and lists names by their bytes.
"""

import os
from pathlib import Path
import shutil

import pytest

from functools import partial
from helpers import git, pygit
from pygit import names

DATE = "1700000000 +0000"
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_AUTHOR_DATE": DATE,
    "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com", "GIT_COMMITTER_DATE": DATE,
}

# Python holds a byte that is not UTF-8 as a stand-in character (surrogateescape), as
# it does for any file name it reads; "\udcff" is the byte 0xff.
UNUSUAL_NAMES = [
    "ünï.txt",           # two-byte letters: the name is longer in bytes than in letters
    "日本.txt",           # three-byte letters
    "🙂.txt",             # a four-byte letter
    "bad\udcff\udcfename",  # bytes that are not UTF-8
    "é.txt",       # a combining accent: kept as given, never normalized
    "sp ace.txt",
    "tab\tname",
    'quo"te',
    "back\\slash",
    "dir ü/n\udcff",     # a directory with such a name, and a file in it
    "line\nbreak",       # a control byte: git writes it as \n in quotes
    "del\x7f",           # DEL: git writes it in octal, \177
    # By bytes (git's order) \x80 comes before é (\xc3\xa9); as Python strings the
    # stand-in for \x80 (U+DC80) comes after é (U+00E9).
    "é one",
    "\udc80 two",
]


_git = partial(git, on_pygit=True, text=False, env=GIT_ENV)


@pytest.fixture
def repo(repo: Path) -> Path:
    """The standard repository, with .pygit excluded for git: git skips only a directory
    named .git, so its `add .` would stage .pygit. A copy made by _copy keeps the file."""
    (repo / ".pygit" / "info").mkdir(exist_ok=True)
    (repo / ".pygit" / "info" / "exclude").write_text("/.pygit/\n")
    return repo


def _write_each_name(repo: Path, names: list[str], content: str) -> None:
    for name in names:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{content} {name!r}\n")


def _index(repo: Path) -> bytes:
    """Every index entry as git reads it: mode, SHA, stage and the path's bytes."""
    return _git(repo, "ls-files", "--stage", "-z").stdout


def _tree(repo: Path, rev: str = "HEAD") -> bytes:
    return _git(repo, "ls-tree", "-r", "-z", rev).stdout


def _worktree(repo: Path) -> dict[bytes, bytes]:
    """Every file outside .pygit, by the bytes of its path."""
    root = os.fsencode(repo)
    files = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != b".pygit"]
        for f in filenames:
            path = os.path.join(dirpath, f)
            files[os.path.relpath(path, root)] = Path(os.fsdecode(path)).read_bytes()
    return files


def _copy(repo: Path, tmp_path: Path) -> Path:
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    return git_copy


def _commit_both(repo: Path, git_copy: Path, message: str) -> None:
    assert pygit(repo, "commit", "-m", message, "--author", "A <a@example.com>", "--date", DATE) == 0
    _git(git_copy, "commit", "-m", message)


def test_add_all_stages_every_name_like_git(tmp_path: Path, repo: Path):
    """The index pygit writes, as git reads it: a wrong name length in an entry's flags
    (letters counted instead of bytes) would make git read another path."""
    _write_each_name(repo, [*UNUSUAL_NAMES, "ok.txt"], "v1")
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "add", ".") == 0
    _git(git_copy, "add", ".")

    assert _index(repo) == _index(git_copy)


def test_add_of_each_name_given_explicitly_stages_it_like_git(tmp_path: Path, repo: Path):
    """Each name that is no pattern (a pattern is refused as a path, DD 3.5.4, and
    staged by `add .` above)."""
    plain = [n for n in UNUSUAL_NAMES if not names.is_pathspec_pattern(n)]
    _write_each_name(repo, plain, "v1")
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "add", *plain) == 0
    _git(git_copy, "add", "--", *plain)

    assert _index(repo) == _index(git_copy)


def test_commit_of_every_name_makes_the_same_commit_as_git(tmp_path: Path, repo: Path):
    """The trees pygit writes: names in entries and their order (by bytes)."""
    _write_each_name(repo, UNUSUAL_NAMES, "v1")
    assert pygit(repo, "add", ".") == 0
    git_copy = _copy(repo, tmp_path)

    _commit_both(repo, git_copy, "names")

    assert _git(repo, "rev-parse", "HEAD").stdout == _git(git_copy, "rev-parse", "HEAD").stdout


def test_an_index_and_trees_git_wrote_are_read_like_git(tmp_path: Path, repo: Path):
    """git writes the index and the commit; pygit reads both to stage edits and commit
    them. A reader that takes the name length in letters, or refuses a name that is not
    UTF-8, reads another index than git wrote."""
    _write_each_name(repo, UNUSUAL_NAMES, "v1")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "by git")
    _write_each_name(repo, UNUSUAL_NAMES[::2], "v2")  # every other file edited
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "add", ".") == 0
    _git(git_copy, "add", ".")
    assert _index(repo) == _index(git_copy)

    _commit_both(repo, git_copy, "edits")
    assert _git(repo, "rev-parse", "HEAD").stdout == _git(git_copy, "rev-parse", "HEAD").stdout


def test_checkout_writes_and_removes_every_name_like_git(tmp_path: Path, repo: Path):
    """main has ok.txt; branch names adds the corpus. Switching to it writes every name,
    switching back removes them: the worktree and the index match git's each time."""
    _write_each_name(repo, ["ok.txt"], "v1")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "base", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "-b", "names") == 0
    _write_each_name(repo, UNUSUAL_NAMES, "v1")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "names", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "main") == 0
    git_copy = _copy(repo, tmp_path)

    for target in ("names", "main"):
        assert pygit(repo, "checkout", target) == 0
        _git(git_copy, "checkout", target)
        assert (_worktree(repo), _index(repo)) == (_worktree(git_copy), _index(git_copy))


def test_merge_of_every_name_matches_git(tmp_path: Path, repo: Path):
    """side adds half of the corpus, main the other half: the merge commit's tree holds
    every name, as git's does (the commits differ only in their time)."""
    with open(repo / ".pygit" / "config", "a") as config:  # the merge commit's identity
        config.write("[user]\n\tname = A\n\temail = a@example.com\n")
    _write_each_name(repo, ["ok.txt"], "v1")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "base", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "-b", "side") == 0
    _write_each_name(repo, UNUSUAL_NAMES[::2], "side")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "side", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "main") == 0
    _write_each_name(repo, UNUSUAL_NAMES[1::2], "main")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "main", "--author", "A <a@example.com>", "--date", DATE) == 0
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "merge", "side") == 0
    _git(git_copy, "merge", "--no-edit", "side")

    assert (_tree(repo), _worktree(repo)) == (_tree(git_copy), _worktree(git_copy))


def test_a_conflict_on_a_name_that_is_not_utf8_matches_git(tmp_path: Path, repo: Path):
    """Both sides edit bad\\xff\\xfename; theirs is the branch b\\xff. The conflicted file,
    with the branch name in its markers, and the index stages match git's."""
    name = "bad\udcff\udcfename"
    _write_each_name(repo, [name], "base")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "base", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "-b", "b\udcff") == 0
    _write_each_name(repo, [name], "theirs")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "theirs", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "main") == 0
    _write_each_name(repo, [name], "ours")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "ours", "--author", "A <a@example.com>", "--date", DATE) == 0
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "merge", "b\udcff") == 1
    assert _git(git_copy, "merge", "--no-edit", "b\udcff", check=False).returncode == 1

    assert (_worktree(repo), _index(repo)) == (_worktree(git_copy), _index(git_copy))


def _diff_both(repo: Path, git_copy: Path, capsysbinary, args: list[str]) -> tuple[bytes, bytes]:
    capsysbinary.readouterr()
    assert pygit(repo, "diff", *args) == 0
    return capsysbinary.readouterr().out, _git(git_copy, "diff", *args).stdout


def _diff_state(repo: Path) -> None:
    """Branch base: the corpus and a binary file. HEAD: every other name edited, one
    deleted, one added. Index: one more file added. Worktree: other names edited, one
    deleted. Each header (edit, new file, deleted file, binary) shows unusual names."""
    _write_each_name(repo, [*UNUSUAL_NAMES, "keep"], "v1")
    (repo / "bin ü").write_bytes(b"\0v1")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "base", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "branch", "base") == 0
    _write_each_name(repo, UNUSUAL_NAMES[::2], "v2")
    (repo / "bin ü").write_bytes(b"\0v2")
    (repo / UNUSUAL_NAMES[1]).unlink()
    _write_each_name(repo, ["new ü.txt"], "v2")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "edits", "--author", "A <a@example.com>", "--date", DATE) == 0
    _write_each_name(repo, ["staged\tü"], "v3")
    assert pygit(repo, "add", "staged\tü") == 0
    _write_each_name(repo, UNUSUAL_NAMES[3::2], "v3")
    (repo / UNUSUAL_NAMES[2]).unlink()


@pytest.mark.parametrize("args", [
    [], ["--numstat"],
    ["--cached"], ["--cached", "--numstat"],
    ["base"], ["base", "--numstat"],
    ["base", "HEAD"], ["base", "HEAD", "--numstat"],
], ids=" ".join)
def test_diff_names_every_file_like_git(tmp_path: Path, repo: Path, capsysbinary, args: list[str]):
    """The whole output. git quotes a name that has a byte outside printable ASCII, a
    double quote or a backslash (C escapes inside double quotes); ends the --- and +++
    lines of a name with a space with a tab, so that patch knows where the name ends;
    and lists the files in the order of their bytes."""
    _diff_state(repo)
    git_copy = _copy(repo, tmp_path)

    pygit_out, git_out = _diff_both(repo, git_copy, capsysbinary, args)

    assert pygit_out == git_out


def _conflict_on_every_name(repo: Path, names: list[str] = UNUSUAL_NAMES) -> None:
    """main and side both edit every name (the corpus by default), so that merging side
    into main conflicts on each."""
    with open(repo / ".pygit" / "config", "a") as config:  # the merge's identity
        config.write("[user]\n\tname = A\n\temail = a@example.com\n")
    _write_each_name(repo, names, "base")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "base", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "-b", "side") == 0
    _write_each_name(repo, names, "side")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "side", "--author", "A <a@example.com>", "--date", DATE) == 0
    assert pygit(repo, "checkout", "main") == 0
    _write_each_name(repo, names, "main")
    assert pygit(repo, "add", ".") == 0
    assert pygit(repo, "commit", "-m", "main", "--author", "A <a@example.com>", "--date", DATE) == 0


@pytest.mark.parametrize("args", [["--cached"], ["--cached", "--numstat"]], ids=" ".join)
def test_diff_of_conflicted_names_matches_git(tmp_path: Path, repo: Path, capsysbinary, args: list[str]):
    """Each name is unmerged. git lists them in the order of their bytes, quoted in
    --numstat and as they are in '* Unmerged path'."""
    _conflict_on_every_name(repo)
    assert pygit(repo, "merge", "side") == 1
    git_copy = _copy(repo, tmp_path)

    pygit_out, git_out = _diff_both(repo, git_copy, capsysbinary, args)

    assert pygit_out == git_out


def test_merge_message_lists_the_conflicts_like_git(tmp_path: Path, repo: Path):
    """MERGE_MSG becomes the merge commit's message: its '# Conflicts:' list holds each
    name as it is, in the order of the names' bytes."""
    _conflict_on_every_name(repo)
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "merge", "side") == 1
    _git(git_copy, "merge", "--no-edit", "side", check=False)

    assert (repo / ".pygit" / "MERGE_MSG").read_bytes() == (git_copy / ".pygit" / "MERGE_MSG").read_bytes()


def test_merge_message_comments_every_line_of_a_name_like_git(tmp_path: Path, repo: Path):
    """git writes '#' before each line of a name with a newline, and a space after it
    unless the line is empty or starts with a tab: no part of the name is left in the
    message once the comments are removed."""
    _conflict_on_every_name(repo, ["\nlead", "a\n\nb", "c\n\td"])
    git_copy = _copy(repo, tmp_path)

    assert pygit(repo, "merge", "side") == 1
    _git(git_copy, "merge", "--no-edit", "side", check=False)

    assert (repo / ".pygit" / "MERGE_MSG").read_bytes() == (git_copy / ".pygit" / "MERGE_MSG").read_bytes()


def test_commit_lists_the_unmerged_names_like_git(tmp_path: Path, repo: Path, capsysbinary):
    """A commit with unmerged files is refused (128); its 'U <name>' lines on stdout hold
    each name as it is, in the order of the names' bytes."""
    _conflict_on_every_name(repo)
    assert pygit(repo, "merge", "side") == 1
    git_copy = _copy(repo, tmp_path)
    capsysbinary.readouterr()

    pygit_code = pygit(repo, "commit", "-m", "x", "--author", "A <a@example.com>", "--date", DATE)
    pygit_out = capsysbinary.readouterr().out
    git = _git(git_copy, "commit", "-m", "x", check=False)

    assert (pygit_code, pygit_out) == (git.returncode, git.stdout)
