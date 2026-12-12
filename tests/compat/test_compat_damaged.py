"""
Commands on a damaged repository, compared with git: the exit code and the refs left
behind. Each kind of damage is applied to the repository and to a copy of it; pygit
runs on the first and git on the copy. A command that does not read the damaged part
succeeds in git too, so the expected result is git's for each pair, not "128 everywhere".

After each case the damaged file is restored in both repositories, so the teardown
check (git fsck --strict) still sees what the command itself wrote.

gc is compared with `git prune`: `gc` (a dry run) with `git prune --dry-run`, and
`gc --prune` with `git prune --expire=2.weeks.ago` (gc's grace period).

The reason of a refusal is checked against the damage, not against git's wording: the
first line pygit prints must name what was broken (Damage.marker: the object's SHA, the
ref, the index file). git names the same cause at another level ("bad object HEAD"
where pygit gives the SHA), so comparing the two texts would only restate each message;
the test knows the cause because it made it. A refusal for another reason (a different
missing object, an earlier check, a bug) names something else and fails.

DIFFERENT_CHECK lists the pairs where both refuse and leave the refs as they were, but
git's first failing check is another one than pygit's, so the exit codes differ.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
from typing import Callable

import pytest

from pygit.cli import main
from pygit.core.commit import parse_commit
from pygit.core.tree import parse_tree
from pygit.storage.objects import get_object_path, hash_object, read_object
from helpers import head_commit

DATE = "1700000000 +0000"
GIT_ENV = {"GIT_AUTHOR_DATE": DATE, "GIT_COMMITTER_DATE": DATE}


def _commit(message: str) -> None:
    assert main(["commit", "-m", message, "--date", DATE]) == 0


@pytest.fixture
def history(repo: Path) -> Path:
    """
    main: c1 (a.txt, sub/b.txt) -> c2 (a.txt edited); other: c1 -> o (o.txt); n.txt is
    staged on main, so commit has something to record. An identity is configured, for
    both tools.
    """
    with open(repo / ".pygit" / "config", "a") as config:
        config.write("[user]\n\tname = A\n\temail = a@example.com\n")
    (repo / "sub").mkdir()
    (repo / "a.txt").write_text("a1\n")
    (repo / "sub" / "b.txt").write_text("b\n")
    assert main(["add", "."]) == 0
    _commit("c1")
    assert main(["checkout", "-b", "other"]) == 0
    (repo / "o.txt").write_text("o\n")
    assert main(["add", "o.txt"]) == 0
    _commit("o")
    assert main(["checkout", "main"]) == 0
    (repo / "a.txt").write_text("a2\n")
    assert main(["add", "a.txt"]) == 0
    _commit("c2")
    (repo / "n.txt").write_text("n\n")
    assert main(["add", "n.txt"]) == 0
    return repo


def _head_commit(repo: Path) -> str:
    return head_commit(repo)


def _root_tree(repo: Path) -> str:
    return parse_commit(read_object(repo, _head_commit(repo))[1]).tree_sha


def _entry(repo: Path, tree: str, name: str) -> str:
    return next(e.sha1 for e in parse_tree(read_object(repo, tree)[1]) if e.name == name)


@dataclass(frozen=True)
class Damage:
    """
    file: what is broken, relative to .pygit; content: what it is replaced with (None:
    the file is deleted); marker: what the first line of a refusal caused by it must name.
    """
    file: str
    content: bytes | None
    marker: str


def _object(repo: Path, sha: str, content: bytes | None = None) -> Damage:
    """A damaged object file; a refusal it causes names the object's SHA."""
    return Damage(get_object_path(repo, sha).relative_to(repo / ".pygit").as_posix(), content, sha)


# Each damage is found in the undamaged repository, then applied to it and to its copy.
DAMAGES: dict[str, Callable[[Path], Damage]] = {
    "missing_head_commit": lambda r: _object(r, _head_commit(r)),
    "corrupt_head_commit": lambda r: _object(r, _head_commit(r), b"not zlib"),
    "missing_root_tree": lambda r: _object(r, _root_tree(r)),
    "missing_subtree": lambda r: _object(r, _entry(r, _root_tree(r), "sub")),
    "missing_blob": lambda r: _object(r, hash_object("blob", b"a2\n")[0]),
    "branch_ref_garbage": lambda r: Damage("refs/heads/main", b"garbage\n", "refs/heads/main"),
    "head_garbage": lambda r: Damage("HEAD", b"garbage\n", "not a pygit repository"),
    "index_garbage": lambda r: Damage("index", b"garbage", ".pygit/index"),
}


def _damage(repo: Path, rel: str, content: bytes | None) -> None:
    path = repo / ".pygit" / rel
    if content is None:
        path.unlink()
    else:
        path.chmod(0o644)  # object files are read-only
        path.write_bytes(content)


def _restore(repo: Path, rel: str, original: bytes, mode: int) -> None:
    path = repo / ".pygit" / rel
    if path.exists():
        path.chmod(0o644)
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(original)
    path.chmod(mode)


# pygit's arguments; git runs the same, except where GIT_ARGS names its command.
COMMANDS = [
    pytest.param(["log"], id="log"),
    pytest.param(["log", "--oneline", "other"], id="log_other_branch"),
    pytest.param(["branch"], id="branch"),
    pytest.param(["branch", "-v"], id="branch_verbose"),
    pytest.param(["branch", "new"], id="branch_create"),
    pytest.param(["branch", "-D", "other"], id="branch_delete"),
    pytest.param(["checkout", "other"], id="checkout"),
    pytest.param(["checkout", "-b", "new"], id="checkout_new_branch"),
    pytest.param(["add", "a.txt"], id="add"),
    pytest.param(["commit", "-m", "x", "--date", DATE], id="commit"),
    pytest.param(["diff"], id="diff"),
    pytest.param(["diff", "--cached"], id="diff_cached"),
    pytest.param(["diff", "HEAD"], id="diff_head"),
    pytest.param(["merge", "other"], id="merge"),
    pytest.param(["gc"], id="gc"),
    pytest.param(["gc", "--prune"], id="gc_prune"),
]
GIT_ARGS = {
    ("gc",): ["prune", "--dry-run"],
    ("gc", "--prune"): ["prune", "--expire=2.weeks.ago"],
}


# (command id, damage) -> (pygit's exit code, git's exit code), with the reason.
DIFFERENT_CHECK = {
    # git cannot read HEAD's commit and switches as if from an empty tree, so the staged
    # files look like local changes that would be overwritten (1); pygit stops at the
    # unreadable HEAD (128) instead of guessing what it held.
    ("checkout", "missing_head_commit"): (128, 1),
    ("checkout", "branch_ref_garbage"): (128, 1),
    # git ignores a HEAD commit it cannot read and compares the index with nothing,
    # printing nothing (0); pygit reports the missing commit (128).
    ("diff_cached", "missing_head_commit"): (128, 0),
    # Without a valid HEAD the directory is no repository for either tool. git's diff
    # then falls back to comparing two paths outside a repository (--no-index), for
    # which these arguments are a usage error (129); pygit has no such mode (128).
    ("diff", "head_garbage"): (128, 129),
    ("diff_cached", "head_garbage"): (128, 129),
    ("diff_head", "head_garbage"): (128, 129),
    # n.txt is staged, so a 3-way merge refuses (2) before it reads the trees. pygit
    # checks the staged changes first: with a missing blob it refuses for them (2), where
    # git first fails to write the index as a tree (128). With a missing subtree pygit
    # first fails to read HEAD's tree (128), where git refuses for the staged changes (2).
    ("merge", "missing_blob"): (2, 128),
    ("merge", "missing_subtree"): (128, 2),
    # git prune never reads blobs, so a missing one does not stop it (0). DD 4.3: a missing
    # reachable object stops gc (128), which decides nothing on an incomplete picture.
    ("gc", "missing_blob"): (128, 0),
    ("gc_prune", "missing_blob"): (128, 0),
}


# (command id, damage) -> what the refusal names instead of the damage, with the reason.
OTHER_CAUSE = {
    # n.txt is staged, and pygit refuses the 3-way merge for it before reading any
    # blob (see DIFFERENT_CHECK): the refusal is about the staged changes.
    ("merge", "missing_blob"): "Your local changes",
}


# (command id, damage) -> (pygit's exit code, the exit codes git releases give), with the reason.
GIT_RELEASES_DIFFER = {
    # A commit whose object file is corrupt: older git releases die on it (128), as pygit
    # does; newer ones read it as a missing object and go on as for one (see
    # missing_head_commit above): branch -v leaves that branch out (0), checkout switches
    # as if from an empty tree and finds the staged files in the way (1).
    ("branch_verbose", "corrupt_head_commit"): (128, {128, 0}),
    ("checkout", "corrupt_head_commit"): (128, {128, 1}),
}


def test_every_listed_difference_is_a_pair_of_the_table():
    commands = {p.id for p in COMMANDS}
    pairs = {(c, d) for c in commands for d in DAMAGES}
    assert set(DIFFERENT_CHECK) <= pairs and set(OTHER_CAUSE) <= pairs and set(GIT_RELEASES_DIFFER) <= pairs
    assert not set(DIFFERENT_CHECK) & set(GIT_RELEASES_DIFFER)


def _state(repo: Path, args: list[str]) -> dict[str, bytes | None]:
    """HEAD and every ref with its content; for gc also every object file (which ones
    it removed). Other commands may write different intermediate objects than git."""
    git_dir = repo / ".pygit"
    state: dict[str, bytes | None] = {
        p.relative_to(git_dir).as_posix(): p.read_bytes()
        for p in [git_dir / "HEAD", *sorted((git_dir / "refs").rglob("*"))] if p.is_file()
    }
    if args[0] == "gc":
        state.update({p.relative_to(git_dir).as_posix(): None
                      for p in (git_dir / "objects").rglob("*") if p.is_file()})
    return state


@pytest.mark.parametrize("damage", DAMAGES)
@pytest.mark.parametrize("args", COMMANDS)
def test_command_on_a_damaged_repository_matches_git(
        tmp_path: Path, history: Path, capsys, request: pytest.FixtureRequest, damage: str, args):
    broken = DAMAGES[damage](history)
    rel = broken.file
    damaged_file = history / ".pygit" / rel
    original, mode = damaged_file.read_bytes(), damaged_file.stat().st_mode & 0o777
    git_copy = tmp_path / "git_copy"
    shutil.copytree(history, git_copy, symlinks=True)
    _damage(history, rel, broken.content)
    _damage(git_copy, rel, broken.content)
    capsys.readouterr()

    try:
        code = main(args)
        # The copy has new inodes and ctimes: compare only mtime and size, so that git,
        # like pygit on the original, sees unchanged files as unchanged and does not read them.
        git = subprocess.run(["git", "-c", "core.checkStat=minimal", "-c", "core.trustctime=false",
                              "--git-dir=.pygit", "--work-tree=.", *GIT_ARGS.get(tuple(args), args)],
                             cwd=git_copy, capture_output=True, env={**os.environ, **GIT_ENV})

        err = capsys.readouterr().err
        assert not err.startswith("pygit error:")  # never the handler for bugs
        command = request.node.callspec.id.split("-")[0]
        if code != 0:  # the refusal names its cause: the damage, or the listed other one
            assert OTHER_CAUSE.get((command, damage), broken.marker) in err.splitlines()[0]
        if (command, damage) in DIFFERENT_CHECK:
            assert (code, git.returncode) == DIFFERENT_CHECK[command, damage]
            assert _state(history, args) == _state(git_copy, args)
        elif (command, damage) in GIT_RELEASES_DIFFER:
            pygit_code, git_codes = GIT_RELEASES_DIFFER[command, damage]
            assert (code, git.returncode in git_codes) == (pygit_code, True)
            assert _state(history, args) == _state(git_copy, args)
        else:
            assert (code, _state(history, args)) == (git.returncode, _state(git_copy, args))
    finally:
        for repo in (history, git_copy):
            _restore(repo, rel, original, mode)
