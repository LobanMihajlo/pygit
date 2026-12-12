"""
Unit tests for reference management (DD Section 2.4).
"""

from pathlib import Path
import pytest

from pygit.cli import main
from pygit.core.refs import (
    BrokenRefError,
    ConcurrencyError,
    Detached,
    HeadLock,
    RefError,
    clear_merge_state,
    get_head,
    head_branch,
    resolve_commit,
    resolve_ref,
    split_revisions_and_paths,
)
from helpers import empty_tree_commit, head_commit


def _move_head(repo: Path, sha: str, expected_old_sha):
    """Move what HEAD names, as a command does: through HEAD.lock."""
    with HeadLock(repo) as head:
        head.move(sha, expected_old_sha=expected_old_sha)


def test_get_head_unborn_branch(repo: Path):
    head = get_head(repo)
    branch_name, commit_sha = head.branch, head.commit
    assert branch_name == "main"
    assert commit_sha is None


def test_get_head_existing_branch(repo: Path):
    target_ref = repo / ".pygit" / "refs" / "heads" / "main"
    commit_sha = empty_tree_commit(repo, "existing branch")
    target_ref.write_text(f"{commit_sha}\n")

    head = get_head(repo)

    branch_name, actual_commit_sha = head.branch, head.commit
    assert branch_name == "main"
    assert actual_commit_sha == commit_sha


def test_get_head_detached(repo: Path):
    head_file = repo / ".pygit" / "HEAD"
    commit_sha = empty_tree_commit(repo, "detached head")
    head_file.write_text(f"{commit_sha}\n")

    head = get_head(repo)

    assert (type(head), head.branch, head.commit) == (Detached, None, commit_sha)


def test_move_head_initial_commit(repo: Path):
    commit_sha = empty_tree_commit(repo, "initial commit")
    _move_head(repo, commit_sha, expected_old_sha=None)

    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    assert ref_file.is_file()
    assert ref_file.read_text().strip() == commit_sha


def test_move_head_advance_branch(repo: Path):
    sha1 = empty_tree_commit(repo, "commit 1")
    sha2 = empty_tree_commit(repo, "commit 2", parents=[sha1])

    _move_head(repo, sha1, expected_old_sha=None)
    _move_head(repo, sha2, expected_old_sha=sha1)

    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    assert ref_file.read_text().strip() == sha2


def test_move_head_concurrency_conflict(repo: Path):
    sha1 = empty_tree_commit(repo, "commit 1")
    sha2 = empty_tree_commit(repo, "commit 2", parents=[sha1])
    wrong_old = empty_tree_commit(repo, "wrong old")

    _move_head(repo, sha1, expected_old_sha=None)

    with pytest.raises(ConcurrencyError, match="concurrently modified"):
        _move_head(repo, sha2, expected_old_sha=wrong_old)


def test_move_head_unborn_branch_concurrency(repo: Path):
    """
    On an unborn branch, if a commit ref already exists, HeadLock.move must raise ConcurrencyError.
    """
    sha1 = empty_tree_commit(repo, "commit 1")
    sha2 = empty_tree_commit(repo, "commit 2")

    # Pre-create the ref file to simulate another process creating the initial commit
    ref_file = repo / ".pygit" / "refs" / "heads" / "main"
    ref_file.parent.mkdir(parents=True, exist_ok=True)
    ref_file.write_text(f"{sha1}\n")

    with pytest.raises(ConcurrencyError, match="Expected unborn branch"):
        _move_head(repo, sha2, expected_old_sha=None)


def test_commit_fails_if_ref_moves_between_check_and_lock(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    If the branch moves after our commit read HEAD, before it takes the branch's lock,
    the commit must fail and not silently replace the other commit. Another pygit
    command cannot do this (it waits for HEAD.lock); a writer that takes neither lock
    can, e.g. another tool moving the branch.
    """
    (repo / "f.txt").write_text("0\n")
    main(["add", "f.txt"])
    main(["commit", "-m", "P", "--author", "A <a@example.com>", "--date", "1700000000 +0000"])
    (repo / "f.txt").write_text("1\n")
    main(["add", "f.txt"])
    other_commit = []

    import pygit.core.refs as refs_module
    from pygit.storage.lockfile import LockFile

    class OtherCommitLandsFirst(LockFile):
        def __enter__(self):
            if self.target.name != "main":  # HEAD.lock, taken first: not the branch's lock yet
                return super().__enter__()
            monkeypatch.setattr(refs_module, "LockFile", LockFile)  # interleave only once
            other = empty_tree_commit(repo, "B", parents=[head_commit(repo)])
            (repo / ".pygit" / "refs" / "heads" / "main").write_text(f"{other}\n")
            other_commit.append(other)
            return super().__enter__()

    monkeypatch.setattr(refs_module, "LockFile", OtherCommitLandsFirst)

    ret = main(["commit", "-m", "A", "--author", "A <a@example.com>", "--date", "1700000200 +0000"])

    assert ret == 128  # git dies: "cannot lock ref 'HEAD': is at <other> but expected <old>"
    assert head_commit(repo) == other_commit[0]


def test_commit_detached_head_fails_when_head_locked(repo: Path):
    """
    When HEAD is detached and HEAD.lock exists, commit must fail and not bypass the lock.
    """
    sha1 = empty_tree_commit(repo, "base commit")
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    (repo / "f.txt").write_text("detached edit\n")
    main(["add", "f.txt"])

    # Inject stale HEAD.lock
    head_lock = repo / ".pygit" / "HEAD.lock"
    head_lock.write_text("stale lock\n")

    ret = main(["commit", "-m", "detached commit", "--author", "A <a@example.com>"])
    assert ret == 128  # git: "cannot lock ref 'HEAD': ... File exists", fatal
    assert (repo / ".pygit" / "HEAD").read_text().strip() == sha1


def test_move_head_detached(repo: Path):
    sha1 = empty_tree_commit(repo, "commit 1")
    sha2 = empty_tree_commit(repo, "commit 2", parents=[sha1])

    # Set detached HEAD
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    _move_head(repo, sha2, expected_old_sha=sha1)
    assert (repo / ".pygit" / "HEAD").read_text().strip() == sha2


def test_resolve_ref(repo: Path):
    commit_sha = empty_tree_commit(repo, "resolve commit")
    (repo / ".pygit" / "refs" / "heads" / "main").write_text(f"{commit_sha}\n")

    assert resolve_ref(repo, "HEAD") == commit_sha
    assert resolve_ref(repo, "main") == commit_sha
    assert resolve_ref(repo, "refs/heads/main") == commit_sha
    assert resolve_ref(repo, commit_sha) == commit_sha
    assert resolve_ref(repo, "nonexistent") is None


@pytest.mark.parametrize("expected", [
    pytest.param(None, id="none_means_no_value"),
    pytest.param("0" * 40, id="another_sha"),
])
def test_move_head_detached_checks_the_expected_value(repo: Path, expected):
    """None means "expect no value" on a detached HEAD too, not "don't check": a detached
    HEAD always has a value, so a caller passing None is working from a stale view."""
    sha1 = empty_tree_commit(repo, "commit 1")
    sha2 = empty_tree_commit(repo, "commit 2", parents=[sha1])
    (repo / ".pygit" / "HEAD").write_text(f"{sha1}\n")

    with pytest.raises(ConcurrencyError):
        _move_head(repo, sha2, expected_old_sha=expected)

    assert (repo / ".pygit" / "HEAD").read_text() == f"{sha1}\n"


def test_move_head_never_overwrites_a_broken_ref(repo: Path):
    """A branch holding no SHA is broken, not unborn: moving it would start a new history over it."""
    sha = empty_tree_commit(repo, "commit")
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    ref.write_text("garbage\n")

    with pytest.raises(BrokenRefError):
        _move_head(repo, sha, expected_old_sha=None)

    assert ref.read_text() == "garbage\n"
    ref.write_text(f"{sha}\n")  # a valid repository for the fsck at teardown


LOOKUP_ORDER = [".pygit/x", "refs/x", "refs/tags/x", "refs/heads/x", "refs/remotes/x", "refs/remotes/x/HEAD"]


@pytest.mark.parametrize("first", [
    pytest.param(i, id=f"{LOOKUP_ORDER[i]}_before_{LOOKUP_ORDER[i + 1]}") for i in range(4)
] + [pytest.param(5, id="refs/remotes/x/HEAD_alone")])
def test_resolve_ref_looks_a_name_up_in_git_order(repo: Path, first: int):
    """
    gitrevisions(7): <name> is the first of $GIT_DIR/<name>, refs/<name>, refs/tags/<name>,
    refs/heads/<name>, refs/remotes/<name>, refs/remotes/<name>/HEAD that exists. Checked
    pairwise: of two neighbours in that list, the earlier one wins. (refs/remotes/x and
    refs/remotes/x/HEAD cannot both exist: one is a file, the other needs a directory.)
    """
    winner = empty_tree_commit(repo, "winner")
    loser = empty_tree_commit(repo, "loser", parents=[winner])
    places = [(LOOKUP_ORDER[first], winner)] + ([(LOOKUP_ORDER[first + 1], loser)] if first < 4 else [])
    for place, sha in places:
        path = repo / ".pygit" / place.removeprefix(".pygit/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{sha}\n")

    assert resolve_ref(repo, "x") == winner


@pytest.mark.parametrize("name", [
    pytest.param("../outside", id="relative_path_out_of_git_dir"),
    pytest.param("refs/../../outside", id="dotdot_inside_a_ref_name"),
    pytest.param("ABSOLUTE", id="absolute_path"),
])
def test_resolve_ref_never_reads_outside_the_git_dir(repo: Path, name: str):
    """A file outside .pygit holding a SHA is still not a ref (git: ref name rules)."""
    sha = empty_tree_commit(repo, "commit")
    outside = repo / ".pygit" / ".." / "outside"
    outside.write_text(f"{sha}\n")
    name = str(outside.resolve()) if name == "ABSOLUTE" else name

    assert resolve_ref(repo, name) is None


@pytest.mark.parametrize("content", [
    pytest.param(b"garbage\n", id="neither_ref_nor_sha"),
    pytest.param(b"ref: ../../outside\n", id="symbolic_ref_outside_refs"),
    pytest.param(b"", id="empty"),
])
def test_get_head_rejects_a_corrupt_head(repo: Path, content: bytes):
    head = repo / ".pygit" / "HEAD"
    head.write_bytes(content)
    try:
        with pytest.raises(RefError, match="HEAD is corrupt"):
            get_head(repo)
    finally:
        head.write_text("ref: refs/heads/main\n")


def test_get_head_reads_a_branch_name_that_is_not_utf8(repo: Path):
    """git allows any bytes in a branch name but a few (git checkout writes this HEAD
    for the branch b\\xff); pygit holds the byte as its stand-in character."""
    head = repo / ".pygit" / "HEAD"
    head.write_bytes(b"ref: refs/heads/b\xff\n")
    try:
        assert get_head(repo) == ("b\udcff", None)
    finally:
        head.write_text("ref: refs/heads/main\n")


def test_get_head_reports_a_broken_current_branch(repo: Path):
    ref = repo / ".pygit" / "refs" / "heads" / "main"
    ref.write_text("garbage\n")
    try:
        with pytest.raises(BrokenRefError):
            get_head(repo)
    finally:
        ref.unlink()


@pytest.mark.parametrize(("head", "ref", "expected"), [
    pytest.param("ref: refs/heads/main\n", None, "main", id="unborn_branch"),
    pytest.param("ref: refs/heads/feature/x\n", "0" * 40 + "\n", "feature/x", id="hierarchical_branch"),
    pytest.param("ref: refs/heads/main\n", "garbage\n", "main", id="broken_ref_is_not_read"),
    pytest.param("0" * 40 + "\n", None, None, id="detached"),
])
def test_head_branch_names_the_branch_without_reading_its_ref(repo: Path, head: str, ref, expected):
    (repo / ".pygit" / "HEAD").write_text(head)
    ref_path = repo / ".pygit" / head.removeprefix("ref: ").strip()
    if ref is not None:
        ref_path.parent.mkdir(parents=True, exist_ok=True)
        ref_path.write_text(ref)
    try:
        assert head_branch(repo) == expected
    finally:  # leave a repository git fsck accepts
        (repo / ".pygit" / "HEAD").write_text("ref: refs/heads/main\n")
        if ref is not None:
            ref_path.unlink()


def test_resolve_commit(repo_with_commit: tuple[Path, str]):
    from pygit.core.refs import resolve_commit
    from pygit.storage.objects import write_object
    repo, sha = repo_with_commit

    # HEAD resolves to commit
    assert resolve_commit(repo, "HEAD") == sha

    # Branch resolves to commit
    assert resolve_commit(repo, "main") == sha

    # Direct 40-hex SHA of existing commit
    assert resolve_commit(repo, sha) == sha

    # Nonexistent 40-hex SHA raises RefError
    with pytest.raises(RefError, match="not a valid branch point"):
        resolve_commit(repo, "0123456789abcdef0123456789abcdef01234567")

    # Nonexistent ref name raises RefError
    with pytest.raises(RefError, match="not a valid object name"):
        resolve_commit(repo, "nonexistent-branch")

    # Non-commit object (e.g. blob) raises RefError
    blob_sha = write_object(repo, "blob", b"hello")
    with pytest.raises(RefError, match="not a valid branch point"):
        resolve_commit(repo, blob_sha)


def test_clear_merge_state_removes_merge_head_and_msg_and_accepts_missing_files(repo: Path):
    (repo / ".pygit" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
    (repo / ".pygit" / "MERGE_MSG").write_text("Merge branch 'x'\n", encoding="utf-8")

    clear_merge_state(repo)
    clear_merge_state(repo)  # nothing left to remove: still fine

    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (repo / ".pygit" / "MERGE_MSG").exists()


def test_clear_merge_state_warns_when_only_merge_msg_cannot_be_removed(repo: Path, capsys):
    """
    MERGE_HEAD goes first: once it is gone the merge is over, and a MERGE_MSG left
    behind is read by nothing (commit reads it only with MERGE_HEAD). Failing to remove
    it is a warning that names it, not an error after a finished merge or abort.
    """
    (repo / ".pygit" / "MERGE_HEAD").write_text("0" * 40 + "\n")
    (repo / ".pygit" / "MERGE_MSG").mkdir()  # unlink() of a directory fails

    clear_merge_state(repo)

    assert capsys.readouterr().err == f"warning: unable to remove '{repo / '.pygit' / 'MERGE_MSG'}': Is a directory\n"
    assert not (repo / ".pygit" / "MERGE_HEAD").exists()
    (repo / ".pygit" / "MERGE_MSG").rmdir()


def test_clear_merge_state_raises_when_merge_head_cannot_be_removed(repo: Path):
    """A MERGE_HEAD that silently survives would make the next commit a merge commit."""
    (repo / ".pygit" / "MERGE_HEAD").mkdir()  # unlink() of a directory fails

    with pytest.raises(IsADirectoryError) as exc_info:
        clear_merge_state(repo)
    assert exc_info.value.filename == str((repo / ".pygit" / "MERGE_HEAD").resolve())
    (repo / ".pygit" / "MERGE_HEAD").rmdir()  # leave a valid repo for the fsck fixture


@pytest.mark.parametrize("rev", ["HEAD", "main"])
def test_resolve_commit_names_the_missing_object_behind_a_valid_name(repo_with_commit, removed_object, rev: str):
    """The name is valid; the repository is damaged: the message names the object."""
    repo, sha = repo_with_commit
    with removed_object(repo, sha), pytest.raises(RefError) as exc_info:
        resolve_commit(repo, rev)
    assert exc_info.value.report() == f"fatal: not a valid branch point: '{rev}' (object {sha} is missing)"


def test_resolve_commit_of_a_typed_sha_that_is_missing_names_only_the_sha(repo_with_commit):
    """A SHA the user typed is the object: there is nothing more to name."""
    repo, _ = repo_with_commit
    missing = "0123456789abcdef0123456789abcdef01234567"
    with pytest.raises(RefError) as exc_info:
        resolve_commit(repo, missing)
    assert exc_info.value.report() == f"fatal: not a valid branch point: '{missing}'"


# Revision syntax (DD 1.1): pygit takes a branch name, HEAD or a full 40-hex SHA. A word
# git reads as another revision form is refused in every command with one message that
# names the cause (it said "pathspec did not match", "not a valid object name", ...).

def _unsupported(rev: str) -> str:
    return f"fatal: revision syntax is not supported: '{rev}' (pygit takes a branch name, HEAD or a full 40-hex SHA)\n"


def _feat_short(repo: Path) -> str:
    return resolve_ref(repo, "feat")[:7]


@pytest.mark.parametrize("rev", [
    pytest.param("@", id="at_alone"),
    pytest.param("HEAD~1", id="tilde"),
    pytest.param("feat^", id="caret"),
    pytest.param("feat^{commit}", id="caret_brace"),
    pytest.param("HEAD@{0}", id="reflog"),
    pytest.param("@{-1}", id="previous_branch"),
    pytest.param("main..feat", id="two_dots"),
    pytest.param("main...feat", id="three_dots"),
    pytest.param("...", id="three_dots_alone"),
    pytest.param("feat:file1.txt", id="tree_path"),
    pytest.param(":file1.txt", id="index_path"),
    pytest.param("SHORT", id="short_sha"),
])
def test_every_revision_form_is_refused_by_name(two_branches: Path, repo_state, capsys, rev: str):
    rev = rev.replace("SHORT", _feat_short(two_branches))
    before = repo_state(two_branches)
    capsys.readouterr()
    assert main(["checkout", rev]) == 128
    assert capsys.readouterr().err == _unsupported(rev)
    assert repo_state(two_branches) == before


@pytest.mark.parametrize("args", [
    pytest.param(["checkout", "REV"], id="checkout"),
    pytest.param(["checkout", "-b", "n", "REV"], id="checkout_new_branch_start"),
    pytest.param(["branch", "n", "REV"], id="branch_start"),
    pytest.param(["log", "REV"], id="log"),
    pytest.param(["diff", "REV"], id="diff"),
    pytest.param(["merge", "REV"], id="merge"),
])
def test_every_command_refuses_a_revision_form(two_branches: Path, repo_state, capsys, args: list[str]):
    """resolve_ref is where each command reads a revision; merge does not turn the error
    into its "not something we can merge"."""
    args = [a.replace("REV", "feat~1") for a in args]
    before = repo_state(two_branches)
    capsys.readouterr()
    assert main(args) == 128
    assert capsys.readouterr().err == _unsupported("feat~1")
    assert repo_state(two_branches) == before


@pytest.mark.parametrize("target, message", [
    pytest.param("nope~", "error: pathspec 'nope~' did not match any file(s) known to git\n", id="tilde_after_no_revision"),
    pytest.param("abcd", "error: pathspec 'abcd' did not match any file(s) known to git\n", id="hex_naming_no_object"),
    pytest.param("..", "PATH", id="two_dots_alone_is_a_path"),
    # git splits at the first '..' and needs each side to be one revision
    pytest.param("..feat..", "error: pathspec '..feat..' did not match any file(s) known to git\n",
                 id="range_side_holding_dots"),
    pytest.param("main..feat..", "error: pathspec 'main..feat..' did not match any file(s) known to git\n",
                 id="range_followed_by_dots"),
    pytest.param("main..feat...main", "error: pathspec 'main..feat...main' did not match any file(s) known to git\n",
                 id="first_two_dots_decide_not_the_three"),
    pytest.param("....", "error: pathspec '....' did not match any file(s) known to git\n", id="four_dots"),
])
def test_a_word_that_only_looks_like_revision_syntax_keeps_its_answer(two_branches: Path, capsys, target, message):
    """As in git, a form counts only when its parts name revisions: otherwise the word
    is a name or a path."""
    capsys.readouterr()
    code = main(["checkout", target])
    err = capsys.readouterr().err
    if message == "PATH":
        assert (code, err) == (128, f"fatal: ..: '..' is outside repository at '{two_branches}'\n")
    else:
        assert (code, err) == (1, message)


def test_a_branch_named_like_a_short_sha_is_the_branch(two_branches: Path):
    """A ref wins over an abbreviated SHA, as in git."""
    short = _feat_short(two_branches)
    assert main(["branch", short, "main"]) == 0
    assert main(["checkout", short]) == 0
    assert get_head(two_branches).branch == short


def test_at_alone_is_refused_even_where_a_branch_at_exists(two_branches: Path, capsys):
    """git reads '@' as HEAD before any branch named '@' (a valid branch name)."""
    assert main(["branch", "@"]) == 0
    capsys.readouterr()
    assert main(["checkout", "@"]) == 128
    assert capsys.readouterr().err == _unsupported("@")
    assert get_head(two_branches).branch == "main"


# How a command's words split into revisions and paths (diff and log), as git splits them.

_BOTH = ("fatal: ambiguous argument 'both': both a revision and a path in the working tree "
         "(use '--' to separate them)")


def _neither(word: str) -> str:
    return f"fatal: ambiguous argument '{word}': not a revision or a path in the working tree (use '--' to separate them)"


@pytest.mark.parametrize(("args", "expected"), [
    pytest.param([], ([], []), id="nothing"),
    pytest.param(["feat", "main"], (["feat", "main"], []), id="revisions"),
    pytest.param(["file1.txt", "d"], ([], ["file1.txt", "d"]), id="paths"),
    pytest.param(["feat", "file1.txt"], (["feat"], ["file1.txt"]), id="revision_then_path"),
    pytest.param(["dangling"], ([], ["dangling"]), id="dangling_symlink_is_a_path"),
    # git takes a word with a wildcard for a pattern: a path, whether a file has its name or not
    pytest.param(["feat", "f*", "x[1]"], (["feat"], ["f*", "x[1]"]), id="patterns_are_paths_without_a_file"),
    pytest.param(["file1.txt", "feat"], _neither("feat"), id="a_revision_after_a_path_must_be_a_path"),
    pytest.param(["nosuch"], _neither("nosuch"), id="neither"),
    pytest.param([""], _neither(""), id="empty_word"),
    pytest.param(["both"], _BOTH, id="both"),
    # lexists: a dangling symlink is a file of that name too
    pytest.param(["gone"], _BOTH.replace("'both'", "'gone'"), id="both_with_a_dangling_symlink"),
    pytest.param(["feat", "both"], _BOTH, id="both_after_a_revision"),
    pytest.param(["both", "--"], (["both"], []), id="both_before_dashdash_is_a_revision"),
    pytest.param(["--", "both"], ([], ["both"]), id="both_after_dashdash_is_a_path"),
    pytest.param(["feat", "--", "nosuch", "-x"], (["feat"], ["nosuch", "-x"]), id="after_dashdash_need_not_exist"),
    # the first '--' splits; a later one is a path (git: `diff HEAD -- -- f` compares f)
    pytest.param(["feat", "--", "--", "x"], (["feat"], ["--", "x"]), id="second_dashdash_is_a_path"),
    pytest.param(["nosuch", "--"], "fatal: bad revision 'nosuch'", id="bad_revision_before_dashdash"),
])
def test_words_split_into_revisions_and_paths_like_git(two_branches: Path, args: list[str], expected):
    """
    Without '--', words are revisions while they resolve and paths after that, and each
    path must exist; a word that is both a revision and a file is refused, since either
    reading could show the user something else than they asked for. '--' decides.
    """
    repo = two_branches
    assert main(["branch", "both"]) == 0
    (repo / "both").write_text("a file named like the branch\n")
    assert main(["branch", "gone"]) == 0
    (repo / "gone").symlink_to("nowhere")
    (repo / "d").mkdir()
    (repo / "dangling").symlink_to("nowhere")
    try:
        revisions, paths = split_revisions_and_paths(repo, args, repo)
    except RefError as e:
        assert (e.report(), e.exit_code) == (expected, 128)
    else:
        assert ([word for word, _ in revisions], paths) == expected
        assert all(sha == resolve_ref(repo, word) for word, sha in revisions)


def test_a_revision_is_ambiguous_only_where_a_file_has_its_name(two_branches: Path):
    """The file is looked for relative to the current directory, as paths are: 'both'
    is a revision at the root and ambiguous in d/, which holds a file 'both'."""
    repo = two_branches
    assert main(["branch", "both"]) == 0
    (repo / "d").mkdir()
    (repo / "d" / "both").write_text("x\n")
    assert split_revisions_and_paths(repo, ["both"], repo) == ([("both", resolve_ref(repo, "both"))], [])
    with pytest.raises(RefError, match="both a revision and a path"):
        split_revisions_and_paths(repo, ["both"], repo / "d")
