"""
Unit tests for worktree scanning and 'pygit add' command (DD Section 2.3 & 3.5.2).
"""

import os
import subprocess
from pathlib import Path

import pytest

from pygit.cli import main
import pygit.core.add as add_module
from pygit.core.index import Index
from pygit.core.refs import get_head
from pygit.storage.objects import read_object
from helpers import commit_file, fork


def test_add_single_file(repo: Path):
    file_path = repo / "hello.txt"
    file_path.write_bytes(b"hello world\n")

    res = main(["add", "hello.txt"])
    assert res == 0

    idx = Index.read_from(repo)
    assert "hello.txt" in idx.entries
    entry = idx.entries["hello.txt"]
    assert entry.mode == 0o100644
    assert entry.file_size == len(b"hello world\n")

    # Verify blob in object database
    obj_type, data = read_object(repo, entry.sha1)
    assert obj_type == "blob"
    assert data == b"hello world\n"


def test_add_directory_recursive(repo: Path):
    src_dir = repo / "src" / "sub"
    src_dir.mkdir(parents=True)
    (src_dir / "app.py").write_bytes(b"print('app')\n")
    (repo / "src" / "util.py").write_bytes(b"print('util')\n")

    res = main(["add", "src"])
    assert res == 0

    idx = Index.read_from(repo)
    assert "src/sub/app.py" in idx.entries
    assert "src/util.py" in idx.entries


def test_add_current_directory_dot(repo: Path):
    (repo / "a.txt").write_bytes(b"a")
    (repo / "b.txt").write_bytes(b"b")

    res = main(["add", "."])
    assert res == 0

    idx = Index.read_from(repo)
    assert "a.txt" in idx.entries
    assert "b.txt" in idx.entries


def test_add_ignores_pygit_directory(repo: Path):
    (repo / "valid.txt").write_bytes(b"valid")
    res = main(["add", "."])
    assert res == 0

    idx = Index.read_from(repo)
    assert "valid.txt" in idx.entries
    # Ensure no .pygit internal files got staged
    for path in idx.entries:
        assert not path.startswith(".pygit")
        assert not path.startswith(".git")


def test_add_updates_modified_file(repo: Path):
    file_path = repo / "data.txt"
    file_path.write_bytes(b"version 1")
    main(["add", "data.txt"])

    idx1 = Index.read_from(repo)
    sha1 = idx1.entries["data.txt"].sha1

    # Modify file
    file_path.write_bytes(b"version 2 updated")
    res = main(["add", "data.txt"])
    assert res == 0

    idx2 = Index.read_from(repo)
    sha2 = idx2.entries["data.txt"].sha1
    assert sha1 != sha2


def test_add_deleted_tracked_file_stages_deletion(repo: Path):
    file_path = repo / "to_delete.txt"
    file_path.write_bytes(b"temp")
    main(["add", "to_delete.txt"])

    idx1 = Index.read_from(repo)
    assert "to_delete.txt" in idx1.entries

    # Remove from disk and stage
    file_path.unlink()
    res = main(["add", "to_delete.txt"])
    assert res == 0

    idx2 = Index.read_from(repo)
    assert "to_delete.txt" not in idx2.entries


def test_add_nonexistent_path_fails(repo: Path, repo_state, capsys: pytest.CaptureFixture):
    """A path that matches nothing is fatal (128, as in git), named in the message, and
    nothing is staged."""
    before = repo_state(repo)

    assert main(["add", "nonexistent.txt"]) == 128

    assert capsys.readouterr().err == "fatal: pathspec 'nonexistent.txt' did not match any files\n"
    assert repo_state(repo) == before


@pytest.mark.parametrize(("where", "outside"), [
    pytest.param(".", "../outside.txt", id="from_the_root"),
    pytest.param("sub", "../../outside.txt", id="from_a_subdirectory"),  # relative to the cwd
])
def test_add_outside_repo_fails(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
                                where: str, outside: str):
    """Exit 128 (git's code for this), the message names the path, and nothing is staged."""
    (repo.parent / "outside.txt").write_bytes(b"outside")
    (repo / "sub").mkdir()
    (repo / "sub" / "inside.txt").write_bytes(b"inside")
    monkeypatch.chdir(repo / where)

    assert main(["add", outside, str(repo / "sub" / "inside.txt")]) == 128
    assert capsys.readouterr().err == f"fatal: {outside}: '{outside}' is outside repository at '{repo}'\n"
    assert not (repo / ".pygit" / "index").exists()


def test_add_keeps_entry_staged_concurrently(repo: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Another 'add' finishes just before ours takes index.lock: ours must read the index only
    after locking it, so the other command's entry is kept.
    """
    import pygit.core.index as index_module
    from pygit.storage.lockfile import LockFile

    (repo / "a.txt").write_text("a\n")
    (repo / "b.txt").write_text("b\n")

    class OtherAddLandsFirst(LockFile):
        def __enter__(self):
            monkeypatch.setattr(index_module, "LockFile", LockFile)  # interleave only once
            main(["add", "b.txt"])
            return super().__enter__()

    monkeypatch.setattr(index_module, "LockFile", OtherAddLandsFirst)

    assert main(["add", "a.txt"]) == 0
    assert sorted(Index.read_from(repo).entries) == ["a.txt", "b.txt"]


def test_checkout_started_during_add_fails_and_add_is_kept(
    repo: Path, git_listing, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """
    'checkout feat' runs while 'add new.txt' holds index.lock (between add's read and write).
    Checkout must fail before changing anything; add must stage new.txt on top of main's index.
    Without the lock around the whole read-modify-write, both succeed and the index mixes
    feat's checkout with add's stale copy of main's index.
    """
    fork(repo, {"file1.txt": "initial version\n"}, {"file1.txt": "feat version\n", "feat.txt": "only on feat\n"})
    (repo / "new.txt").write_text("new\n")  # untracked
    capsys.readouterr()
    # main's tree plus new.txt; ls-files lists paths in sorted order
    expected = sorted(
        git_listing.tree(repo, "main") + [git_listing.worktree_file(repo, "new.txt")],
        key=lambda line: line.split("\t")[1],
    )
    checkout_rc = []
    real_write_object = add_module.write_object

    def write_object_then_run_checkout(*args, **kwargs):
        if not checkout_rc:
            checkout_rc.append(main(["checkout", "feat"]))
        return real_write_object(*args, **kwargs)

    monkeypatch.setattr(add_module, "write_object", write_object_then_run_checkout)

    assert main(["add", "new.txt"]) == 0
    assert checkout_rc == [128]  # index.lock is taken: fatal, as in git
    assert capsys.readouterr() == ("", (
        f"fatal: lock exists: {repo / '.pygit' / 'index.lock'}; if pygit is not running, delete the lock file.\n"))
    assert get_head(repo).branch == "main"
    assert (repo / "file1.txt").read_text() == "initial version\n"
    assert not (repo / "feat.txt").exists()
    assert git_listing.staged(repo) == expected


def test_add_dot_stages_deletion_inside_directory(repo: Path):
    """Staging with '.' must stage deletions of tracked files under subdirectories."""
    commit_file(repo, "file1.txt", "initial version\n", "Initial commit")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("a\n")
    (repo / "src" / "b.py").write_text("b\n")
    main(["add", "."])
    (repo / "src" / "b.py").unlink()

    main(["add", "."])

    assert sorted(Index.read_from(repo).entries) == ["file1.txt", "src/a.py"]


def test_add_file_replaced_by_directory(repo: Path):
    """Tracked file replaced by directory must remove the file entry from index."""
    commit_file(repo, "file1.txt", "initial version\n", "Initial commit")
    (repo / "lib").write_text("old\n")
    main(["add", "lib"])
    (repo / "lib").unlink()
    (repo / "lib").mkdir()
    (repo / "lib" / "mod.py").write_text("new\n")

    main(["add", "lib"])

    assert sorted(Index.read_from(repo).entries) == ["file1.txt", "lib/mod.py"]


def test_add_symlink_to_directory(repo: Path):
    """A symlink pointing to a directory is staged as a mode 120000 entry."""
    (repo / "real").mkdir()
    (repo / "real" / "r.txt").write_text("r\n")
    os.symlink("real", repo / "alias")
    main(["add", "."])
    entry = Index.read_from(repo).get("alias")
    assert entry is not None
    assert entry.mode == 0o120000


def test_edit_while_add_reads_the_file_stays_visible(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    The file is edited while 'add' reads it: add stages the content it read, and the edit
    must still show up as an unstaged change. Native git, reading pygit's index, is the
    oracle: it trusts the stored stat too, so it only sees the edit if that stat is honest.
    """
    commit_file(repo, "file1.txt", "initial version\n", "Initial commit")
    f = repo / "file1.txt"
    f.write_text("staged version\n", encoding="utf-8")
    real_read = add_module.read_worktree_blob

    def read_then_edit(path, *args, **kwargs):
        blob = real_read(path, *args, **kwargs)
        f.write_text("edited during add, longer\n", encoding="utf-8")
        os.utime(f, ns=(1_600_000_000 * 10**9, 1_600_000_000 * 10**9))  # old mtime: not racy
        return blob

    monkeypatch.setattr(add_module, "read_worktree_blob", read_then_edit)

    assert main(["add", "file1.txt"]) == 0
    git = ["git", "--git-dir", str(repo / ".pygit"), "--work-tree", str(repo)]
    staged = subprocess.run(git + ["show", ":file1.txt"], capture_output=True, text=True, check=True)
    unstaged = subprocess.run(git + ["diff", "--name-only"], capture_output=True, text=True, check=True)
    assert staged.stdout == "staged version\n"
    assert unstaged.stdout == "file1.txt\n"


def test_add_refuses_a_path_beyond_a_symlink(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture):
    """Staging d/x through the link d would store a file from outside the repository."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").write_bytes(b"outside\n")
    os.symlink(outside, repo / "d")

    assert main(["add", "d/x"]) == 128
    assert capsys.readouterr().err == "fatal: pathspec 'd/x' is beyond a symbolic link\n"
    assert Index.read_from(repo).all_entries() == []


# Paths that never enter the index (DD 3.4), where pygit is stricter than git: git knows
# only .git, so it would stage '.PYGIT/f' or a directory's '.pygit'; and it records a
# nested git repository with a commit as a gitlink (a submodule, not in the DD). The
# cases git refuses too are compared with git in tests/compat/test_compat_add.py.

def _files(repo: Path, *paths: str) -> None:
    for rel in paths:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(f"{rel}\n")


def _git_repository_with_a_commit(repo: Path) -> None:
    _files(repo, "n/f")
    subprocess.run(["git", "init", "-q"], cwd=repo / "n", check=True)
    subprocess.run(["git", "add", "f"], cwd=repo / "n", check=True)
    subprocess.run(["git", "-c", "user.name=A", "-c", "user.email=a@example.com", "commit", "-q", "-m", "n"],
                   cwd=repo / "n", check=True)


NESTED = "fatal: 'n' is a repository of its own: pygit does not add nested repositories\n"


def _pygit_repository(repo: Path) -> None:
    _files(repo, "n/f")
    (repo / "n" / ".pygit").mkdir()


@pytest.mark.parametrize(("prepare", "pathspec", "message"), [
    pytest.param(lambda repo: _files(repo, ".PYGIT/f"), ".PYGIT/f", "fatal: invalid path '.PYGIT/f'\n",
                 id="dotpygit_in_capitals"),
    pytest.param(lambda repo: _files(repo, ".PYGIT/f"), ".", "fatal: invalid path '.PYGIT'\n",
                 id="dotpygit_in_capitals_through_dot"),
    pytest.param(lambda repo: _files(repo, "s/.Pygit/f"), "s", "fatal: invalid path 's/.Pygit'\n",
                 id="dotpygit_in_a_subdirectory"),
    pytest.param(_pygit_repository, ".", NESTED, id="nested_pygit_repository_through_dot"),
    pytest.param(_pygit_repository, "n", NESTED, id="nested_pygit_repository"),
    pytest.param(_pygit_repository, "n/f", NESTED, id="file_of_a_nested_pygit_repository"),
    pytest.param(_git_repository_with_a_commit, ".", NESTED, id="nested_git_repository_with_a_commit_through_dot"),
    pytest.param(_git_repository_with_a_commit, "n", NESTED, id="nested_git_repository_with_a_commit"),
    pytest.param(_git_repository_with_a_commit, "n/f", NESTED, id="file_of_a_nested_git_repository"),
])
def test_add_refuses_a_path_that_never_enters_the_index(repo: Path, capsys: pytest.CaptureFixture, prepare,
                                                         pathspec: str, message: str):
    """Refused with 128, the message names the path and why, and the index keeps what
    was staged before."""
    _files(repo, "staged", "ok")
    assert main(["add", "staged"]) == 0
    prepare(repo)
    capsys.readouterr()

    assert main(["add", pathspec]) == 128
    assert capsys.readouterr().err == message
    assert list(Index.read_from(repo).entries) == ["staged"]


def test_add_stages_a_symlink_to_a_nested_repository_as_a_link(repo: Path):
    """A symlink is staged as it is (its target as content): nothing of the repository
    it points to is read, so it is no nested repository."""
    _pygit_repository(repo)
    os.symlink("n", repo / "link")

    assert main(["add", "link"]) == 0
    assert list(Index.read_from(repo).entries) == ["link"]


def test_add_names_the_invalid_path(repo: Path, capsys: pytest.CaptureFixture):
    _files(repo, "s/.GIT/f")

    assert main(["add", "."]) == 128
    assert capsys.readouterr().err == "fatal: invalid path 's/.GIT'\n"


@pytest.mark.parametrize("pathspec", [".", "n", "n/f"])
def test_add_names_the_nested_repository(repo: Path, capsys: pytest.CaptureFixture, pathspec: str):
    """Through each way add reaches it: the reason is the repository, not its '.pygit'
    seen as an invalid path."""
    _pygit_repository(repo)

    assert main(["add", pathspec]) == 128
    assert capsys.readouterr().err == "fatal: 'n' is a repository of its own: pygit does not add nested repositories\n"


def _pattern_refusal(pattern: str) -> str:
    return f"fatal: pygit does not read pathspec patterns: '{pattern}' ('*', '?', '[', '\\' and a leading ':' make one)\n"


@pytest.mark.parametrize(("args", "pattern"), [
    pytest.param(["a*"], "a*", id="star"),
    pytest.param(["ax", "a?"], "a?", id="question_mark_after_a_plain_path"),
    pytest.param(["--", "[ab]x"], "[ab]x", id="brackets_after_dashdash"),
    pytest.param(["sub/*"], "sub/*", id="star_in_a_directory"),
    pytest.param(["a\\x"], "a\\x", id="backslash_escape"),  # git: matches 'ax'
    pytest.param([":!ax"], ":!ax", id="magic_exclude"),
    pytest.param([":/ax"], ":/ax", id="magic_from_the_root"),
    pytest.param([":(top)ax"], ":(top)ax", id="magic_long_form"),
])
def test_add_refuses_a_pathspec_pattern(repo_with_commit, repo_state, capsys, args: list, pattern: str):
    """
    DD 3.5.4: a path with '*', '?', '[' or '\\', or with a leading ':' (magic), is a
    pattern to git, which stages every file it fits. pygit reads no patterns and refuses
    it before anything is staged, the plain paths beside it too. Files the patterns fit
    exist (ax, bx, sub/x), and so do files named like the patterns: neither "matched
    nothing" nor "staged the file of that name" would be git's answer.
    """
    repo, _ = repo_with_commit
    for name in ("ax", "bx", "a*", "a?", "[ab]x", "a\\x", ":!ax"):
        (repo / name).write_text("x\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "x").write_text("x\n")
    before = repo_state(repo)
    capsys.readouterr()

    assert (main(["add", *args]), capsys.readouterr().err) == (128, _pattern_refusal(pattern))
    assert repo_state(repo) == before


def test_add_reaches_a_name_with_a_backslash_only_through_its_directory(repo_with_commit, capsys):
    """A backslash escapes the next character of a git pattern ('back\\slash' also
    matches 'backslash'), so pygit refuses the name as a path (DD 3.5.4), as it refuses
    'a*': `add .` stages the file."""
    repo, _ = repo_with_commit
    (repo / "back\\slash").write_text("x\n")
    assert main(["add", "back\\slash"]) == 128
    assert capsys.readouterr().err == _pattern_refusal("back\\slash")
    assert main(["add", "."]) == 0
    assert sorted(e.path for e in Index.read_from(repo).all_entries()) == ["back\\slash", "file1.txt"]
