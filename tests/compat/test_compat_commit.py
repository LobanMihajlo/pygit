"""
Compatibility cross-validation tests for PyGit commit against native Git (DD Section 3.4 & 3.5.2).
Verifies that:
1. 'pygit commit' produces the exact same commit SHA-1 as 'git commit-tree' under identical metadata.
2. Native 'git log' can traverse and read PyGit-generated commit graphs.
3. Native 'git fsck --strict' passes with 0 errors on repositories with PyGit commits.
"""

import os
from pathlib import Path
import shutil
import subprocess

from hypothesis import example, given, settings, strategies as st
import pytest

from pygit.cli import main
from pygit.core.refs import get_head, resolve_ref
from pygit.storage.objects import read_object
from pygit.core.commit import cleanup_message, parse_commit


def test_commit_sha_parity_with_git_commit_tree(repo: Path):
    """
    DD Section 3.4 & 3.5.2 Level 2:
    Verify that PyGit's serialized commit produces an identical SHA-1 hash to native 'git commit-tree'.
    """
    pygit_dir = str(repo / ".pygit")

    # 1. Create files and stage them with PyGit
    (repo / "README.md").write_bytes(b"# Test Repo\nHello world.\n")
    (repo / "main.py").write_bytes(b"print('ok')\n")
    assert main(["add", "."]) == 0

    fixed_author = "Alice Smith <alice@example.com>"
    fixed_date = "1700000000 +0000"

    # 2. Commit with PyGit
    res1 = main([
        "commit",
        "-m", "feat: initial commit",
        "--author", fixed_author,
        "--date", fixed_date,
    ])
    assert res1 == 0

    pygit_commit1_sha = get_head(repo).commit
    assert pygit_commit1_sha is not None

    # Retrieve tree SHA from PyGit commit
    _, commit1_payload = read_object(repo, pygit_commit1_sha)
    commit1_parsed = parse_commit(commit1_payload)
    tree1_sha = commit1_parsed.tree_sha

    # 3. Compute commit using native Git: git commit-tree
    git_env = {
        "GIT_AUTHOR_NAME": "Alice Smith",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_AUTHOR_DATE": fixed_date,
        "GIT_COMMITTER_NAME": "Alice Smith",
        "GIT_COMMITTER_EMAIL": "alice@example.com",
        "GIT_COMMITTER_DATE": fixed_date,
    }

    git_res1 = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "commit-tree", tree1_sha, "-m", "feat: initial commit"],
        capture_output=True,
        text=True,
        check=True,
        env=git_env,
    )
    git_commit1_sha = git_res1.stdout.strip()

    # The SHA-1 digests must be 100% bit-for-bit identical!
    assert pygit_commit1_sha == git_commit1_sha

    # 4. Now create a child commit and verify parent chaining parity
    (repo / "new_file.txt").write_bytes(b"another file\n")
    assert main(["add", "new_file.txt"]) == 0

    fixed_date2 = "1700000100 +0000"
    res2 = main([
        "commit",
        "-m", "feat: child commit",
        "--author", fixed_author,
        "--date", fixed_date2,
    ])
    assert res2 == 0

    pygit_commit2_sha = get_head(repo).commit
    _, commit2_payload = read_object(repo, pygit_commit2_sha)
    commit2_parsed = parse_commit(commit2_payload)
    tree2_sha = commit2_parsed.tree_sha

    git_env2 = {
        "GIT_AUTHOR_NAME": "Alice Smith",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_AUTHOR_DATE": fixed_date2,
        "GIT_COMMITTER_NAME": "Alice Smith",
        "GIT_COMMITTER_EMAIL": "alice@example.com",
        "GIT_COMMITTER_DATE": fixed_date2,
    }

    git_res2 = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "commit-tree", tree2_sha, "-p", git_commit1_sha, "-m", "feat: child commit"],
        capture_output=True,
        text=True,
        check=True,
        env=git_env2,
    )
    git_commit2_sha = git_res2.stdout.strip()

    assert pygit_commit2_sha == git_commit2_sha


def test_native_git_log_reads_pygit_commits(repo: Path):
    """
    Verify that native Git's 'git log' traverses PyGit commit history seamlessly.
    """
    pygit_dir = str(repo / ".pygit")

    (repo / "app.txt").write_bytes(b"v1\n")
    main(["add", "app.txt"])
    main(["commit", "-m", "commit one", "--author", "Dev <dev@ex.com>", "--date", "1700000000 +0000"])

    (repo / "app.txt").write_bytes(b"v2\n")
    main(["add", "app.txt"])
    main(["commit", "-m", "commit two", "--author", "Dev <dev@ex.com>", "--date", "1700000100 +0000"])

    head_sha = get_head(repo).commit

    # Native Git log formatted as: "%H %s"
    git_log_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "log", "--format=%H %s"],
        capture_output=True,
        text=True,
        check=True,
    )
    lines = git_log_res.stdout.strip().split("\n")
    assert len(lines) == 2
    assert lines[0].startswith(head_sha)
    assert lines[0].endswith("commit two")
    assert lines[1].endswith("commit one")


def test_native_git_fsck_strict_passes_after_commit(repo: Path):
    """
    Ensure 'git fsck --strict' passes with exit code 0 and no errors or warnings
    on a repository containing PyGit commits.
    """
    pygit_dir = str(repo / ".pygit")

    (repo / "data.csv").write_bytes(b"id,name\n1,test\n")
    main(["add", "data.csv"])
    main(["commit", "-m", "add dataset", "--author", "DataEng <de@ex.com>"])

    fsck_res = subprocess.run(
        ["git", f"--git-dir={pygit_dir}", "fsck", "--strict"],
        capture_output=True,
        text=True,
    )
    assert fsck_res.returncode == 0, f"git fsck failed:\nSTDOUT: {fsck_res.stdout}\nSTDERR: {fsck_res.stderr}"
    assert "dangling" not in fsck_res.stdout  # Since HEAD points to the commit, objects are reachable!


def test_compat_post_conflict_commit_flow(compat_repo: Path):
    """
    DD Section 5.3 & 7 (M5):
    End-to-end post-conflict commit flow cross-validation against native Git:
    1. Base commit on main branch.
    2. Branch 'feature': conflicting modification.
    3. Branch 'main': conflicting modification.
    4. Run native git merge feature -> leaves unmerged conflicts, MERGE_HEAD, MERGE_MSG.
    5. Attempt 'pygit commit' -> rejected with exit code 128 due to unmerged conflicts.
    6. Resolve conflict in worktree and stage with 'pygit add common.txt'.
    7. Commit via 'pygit commit' without -m (defaults to MERGE_MSG).
    8. Verify resulting commit has 2 parents via native 'git log -1 --format=%P'.
    9. Verify .pygit/MERGE_HEAD and .pygit/MERGE_MSG are deleted.
    10. Verify native 'git fsck --strict' passes with 0 errors.
    """
    # 1. Base commit
    (compat_repo / "common.txt").write_text("line1\nbase_line\nline3\n", encoding="utf-8")
    subprocess.run(["git", "add", "common.txt"], cwd=compat_repo, check=True)
    subprocess.run(["git", "commit", "-m", "Base commit"], cwd=compat_repo, check=True)
    base_sha = resolve_ref(compat_repo, "HEAD")
    assert base_sha is not None

    # Determine branch name ('main' or 'master')
    branch_name = "main" if resolve_ref(compat_repo, "refs/heads/main") else "master"

    # 2. Feature branch
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=compat_repo, check=True)
    (compat_repo / "common.txt").write_text("line1\nfeature_change\nline3\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "Feature commit"], cwd=compat_repo, check=True)
    feature_sha = resolve_ref(compat_repo, "HEAD")
    assert feature_sha is not None

    # 3. Main branch
    subprocess.run(["git", "checkout", branch_name], cwd=compat_repo, check=True)
    (compat_repo / "common.txt").write_text("line1\nmain_change\nline3\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "Main commit"], cwd=compat_repo, check=True)
    main_sha = resolve_ref(compat_repo, "HEAD")
    assert main_sha is not None

    # 4. Native git merge creates unmerged conflicts and sets up MERGE_HEAD / MERGE_MSG
    res_merge = subprocess.run(["git", "merge", "feature"], cwd=compat_repo, capture_output=True, text=True)
    assert res_merge.returncode != 0
    assert (compat_repo / ".pygit" / "MERGE_HEAD").is_file()
    assert (compat_repo / ".pygit" / "MERGE_MSG").is_file()

    # 5. PyGit commit fails while conflicts are unmerged
    ret_fail = main(["commit", "-m", "attempt before resolution"])
    assert ret_fail == 128

    # 6. Resolve conflict and stage with PyGit
    (compat_repo / "common.txt").write_text("line1\nresolved_line\nline3\n", encoding="utf-8")
    assert main(["add", "common.txt"]) == 0

    # 7. Commit merge resolution with PyGit (using default MERGE_MSG, no -m)
    ret_commit = main(["commit", "--author", "PyGit Tester <test@pygit.local>"])
    assert ret_commit == 0

    # 8. Verify 2-parent commit with native Git
    log_parents = subprocess.run(
        ["git", "log", "-1", "--format=%P"],
        cwd=compat_repo,
        capture_output=True,
        text=True,
        check=True,
    )
    parents = log_parents.stdout.strip().split()
    assert len(parents) == 2
    assert parents[0] == main_sha
    assert parents[1] == feature_sha

    # Verify message matches MERGE_MSG
    log_msg = subprocess.run(
        ["git", "log", "-1", "--format=%B"],
        cwd=compat_repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Merge branch 'feature'" in log_msg.stdout

    # 9. Verify merge state cleaned up
    assert not (compat_repo / ".pygit" / "MERGE_HEAD").exists()
    assert not (compat_repo / ".pygit" / "MERGE_MSG").exists()


@pytest.mark.parametrize("messages", [
    pytest.param(["a", "b"], id="two"),
    pytest.param(["subject", "body line 1\nbody line 2", "trailer: x"], id="three_with_a_multiline_one"),
])
def test_repeated_messages_make_the_same_commit_as_git(tmp_path: Path, repo: Path, messages: list[str]):
    """
    git joins repeated -m as paragraphs; the commit ids are equal only if the whole
    message is. (Messages git would clean up, such as an empty -m, come with the
    message cleanup.)
    """
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    date = "1700000500 +0000"
    args = ["commit", *[w for m in messages for w in ("-m", m)], "--author", "A <a@example.com>", "--date", date]

    assert main(args) == 0
    git = subprocess.run(
        ["git", "--git-dir=.pygit", "--work-tree=.", *args], cwd=git_copy, capture_output=True,
        env={**os.environ, "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com",
             "GIT_COMMITTER_DATE": date},
    )

    assert git.returncode == 0
    assert get_head(repo) == get_head(git_copy)  # the same branch and SHA: the same commit


@pytest.mark.parametrize("raw", [
    pytest.param(b"x\xffy", id="latin1_byte"),
    pytest.param(b"\xe6\x97x", id="truncated_sequence"),
    pytest.param(b"\xc0\xaf", id="overlong"),
    pytest.param(b"\xed\xa0\x80", id="encoded_surrogate"),
    pytest.param(b"\xf4\x90\x80\x80", id="above_u10ffff"),
    pytest.param(b"\xef\xbf\xbe", id="noncharacter"),
    pytest.param("x\U0001fffey".encode(), id="noncharacter_of_another_plane"),
    pytest.param("x\ufdd0y".encode(), id="noncharacter_u_fdd0"),
    pytest.param("x\ufdefy".encode(), id="noncharacter_u_fdef"),
    pytest.param("x\ufdcf\ufdf0y".encode(), id="next_to_the_fdd0_block_kept"),
    pytest.param("ünï 🙂".encode(), id="valid_utf8_kept"),
])
def test_a_message_that_is_not_utf8_makes_the_same_commit_as_git(tmp_path: Path, repo: Path, raw: bytes):
    """git stores a new commit as UTF-8: each byte that does not start valid UTF-8 is
    read as Latin-1. The commit ids are equal only if both convert the same bytes."""
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    date = "1700000500 +0000"
    message = os.fsdecode(raw)  # as Python reads a command-line argument
    args = ["commit", "-m", message, "--author", "A <a@example.com>", "--date", date]

    assert main(args) == 0
    git = subprocess.run(
        ["git", "--git-dir=.pygit", "--work-tree=.", *args], cwd=git_copy, capture_output=True,
        env={**os.environ, "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com",
             "GIT_COMMITTER_DATE": date},
    )

    assert git.returncode == 0
    assert get_head(repo) == get_head(git_copy)


@pytest.mark.parametrize("messages", [
    pytest.param(["-x"], id="like_a_short_option"),
    pytest.param(["--amend"], id="like_a_long_option"),
    pytest.param(["--"], id="dashes"),
    pytest.param(["-m", "=b"], id="like_the_option_itself_then_an_equals_sign"),
])
def test_a_message_that_looks_like_an_option_is_the_message_as_in_git(tmp_path: Path, repo: Path, messages):
    """An option that takes a value takes the next word, whatever it starts with."""
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    date = "1700000500 +0000"
    args = ["commit", *[w for m in messages for w in ("-m", m)], "--author", "A <a@example.com>", "--date", date]

    assert main(args) == 0
    git = subprocess.run(
        ["git", "--git-dir=.pygit", "--work-tree=.", *args], cwd=git_copy, capture_output=True,
        env={**os.environ, "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com",
             "GIT_COMMITTER_DATE": date},
    )

    assert git.returncode == 0, git.stderr
    assert get_head(repo) == get_head(git_copy)



def _commit_like_git(tmp_path: Path, repo: Path, args: list[str], git_args: list[str] | None = None):
    """Run `commit` with pygit and git (on a copy of the repository) at a fixed author and
    date; the exit codes and the branch and commit id (equal only if every byte is)."""
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    date = "1700000500 +0000"
    fixed = ["--author", "A <a@example.com>", "--date", date]

    code = main(["commit", *args, *fixed])
    git = subprocess.run(
        ["git", "--git-dir=.pygit", "--work-tree=.", "commit", *(git_args or args), *fixed],
        cwd=git_copy, capture_output=True,
        env={**os.environ, "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@example.com",
             "GIT_COMMITTER_DATE": date},
    )
    return (code, get_head(repo)), (git.returncode, get_head(git_copy))


@pytest.mark.parametrize("messages", [
    pytest.param(["\n\n  subject  \t\n\n\n\nbody\r\n\n# kept\n \n"], id="blank_lines_and_trailing_space"),
    pytest.param(["a\vb \f"], id="vertical_tab_and_form_feed_are_not_space"),
    pytest.param(["  indented\n\tline"], id="leading_whitespace_kept"),
    pytest.param(["a\n\n\n", "\n\nb", ""], id="paragraphs_cleaned_after_joining"),
    pytest.param(["", "a"], id="empty_first_paragraph"),
])
def test_message_is_cleaned_up_like_git(tmp_path: Path, repo: Path, messages: list[str]):
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0

    pygit, git = _commit_like_git(tmp_path, repo, [w for m in messages for w in ("-m", m)])

    assert pygit[0] == 0
    assert pygit == git


@pytest.mark.parametrize("messages", [
    pytest.param([""], id="empty"),
    pytest.param([" \t\r\n\n"], id="whitespace_only"),
    pytest.param(["", " "], id="several_blank"),
])
def test_message_empty_once_cleaned_is_refused_like_git(tmp_path: Path, repo: Path, messages: list[str]):
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0

    pygit, git = _commit_like_git(tmp_path, repo, [w for m in messages for w in ("-m", m)])

    assert pygit == git == (1, ("main", None))


def _resolved_conflict(repo: Path) -> None:
    """A merge of 'feature' into main stopped on a conflict in f.txt, resolved and staged."""
    (repo / "f.txt").write_text("base\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "base", "--author", "A <a@example.com>", "--date", "1700000000 +0000"]) == 0
    assert main(["checkout", "-b", "feature"]) == 0
    (repo / "f.txt").write_text("feature\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "feature", "--author", "A <a@example.com>", "--date", "1700000100 +0000"]) == 0
    assert main(["checkout", "main"]) == 0
    (repo / "f.txt").write_text("main\n")
    assert main(["add", "f.txt"]) == 0
    assert main(["commit", "-m", "main", "--author", "A <a@example.com>", "--date", "1700000200 +0000"]) == 0
    assert main(["merge", "feature"]) == 1
    (repo / "f.txt").write_text("resolved\n")
    assert main(["add", "f.txt"]) == 0


def test_merge_message_is_cleaned_up_like_git_without_an_editor(tmp_path: Path, repo: Path):
    """Without -m, the message is MERGE_MSG, cleaned as `git commit --no-edit` cleans it:
    blank lines and trailing spaces go, the '#' lines stay."""
    _resolved_conflict(repo)
    (repo / ".pygit" / "MERGE_MSG").write_bytes(b"\n\nMerge it  \n\n\n# Conflicts:\n#\tf.txt\n\n")

    pygit, git = _commit_like_git(tmp_path, repo, [], git_args=["--no-edit"])

    assert pygit[0] == 0
    assert pygit == git


def test_empty_message_in_a_merge_is_refused_like_git(tmp_path: Path, repo: Path):
    """An -m that is given is the message, even in a merge: an empty one is refused,
    not replaced by MERGE_MSG."""
    _resolved_conflict(repo)
    head = get_head(repo)

    pygit, git = _commit_like_git(tmp_path, repo, ["-m", ""])

    assert pygit == git == (1, head)


# (global ~/.pygitconfig, local .pygit/config, --author): git reads the same two files
# (GIT_CONFIG_GLOBAL, and .pygit/config as its repository config).
IDENTITY_CONFIGS = [
    pytest.param(None, b"[user]\n\tname = Local\n\temail = local@x\n", None, id="local"),
    pytest.param(b"[user]\n\tname = Global\n\temail = global@x\n", None, None, id="global"),
    pytest.param(b"[user]\nname = Global\nemail = global@x\n", b"[user]\nname = Local\n", None,
                 id="local_wins_key_by_key"),
    pytest.param(b"[user]\nname = G\nemail = g@x\n", b'[user "x"]\nname = Sub\n[user.y]\nemail = sub@x\n', None,
                 id="subsections_are_not_user"),
    pytest.param(None, b"[user]\nname = Config\nemail = config@x\n", "Flag <flag@x>", id="committer_from_config"),
    pytest.param(None, b'[user]\nname = " .Ivan Jr., "\nemail = " <a@b>; "\n', None, id="crud_trimmed"),
    pytest.param(None, b"[user]\nname = N\nemail = n@x\n", ", Jr. ; <x@y>", id="crud_trimmed_in_the_flag"),
    pytest.param(None, b'[user]\nname = "Iv\\"an" \\\n  P\nemail = a@b # c\n', None, id="quotes_escapes_continuation"),
    pytest.param(None, b"[user]\nname = N\nemail = <>\n", None, id="email_of_crud_only_is_empty"),
    pytest.param(None, b"[user]\nname = N\nemail =\n", None, id="empty_email_is_given"),
    pytest.param(None, b"[user]\nname = N\xff\nemail = a@b\n", None, id="name_that_is_not_utf8"),
    pytest.param(None, b"[user]\nname = N\xef\xb7\x90\nemail = a@b\n", None, id="name_with_noncharacter_u_fdd0"),
    pytest.param(None, b"[user]\nname = N\nemail = n@x\n", "A\ufdef <a@b>", id="author_with_noncharacter_u_fdef"),
]


def _commit_with_git_and_pygit(tmp_path: Path, repo: Path, monkeypatch, global_config, local_config, author):
    """Commit the same index with pygit and with git (on a copy); the exit codes, and the
    branch and commit id (equal only if every byte of the commit is)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    if global_config is not None:
        (home / ".pygitconfig").write_bytes(global_config)
    if local_config is not None:
        (repo / ".pygit" / "config").write_bytes(local_config)  # pygit init writes none
    (repo / "f.txt").write_text("f\n")
    assert main(["add", "f.txt"]) == 0
    git_copy = tmp_path / "git_copy"
    shutil.copytree(repo, git_copy, symlinks=True)
    date = "1700000500 +0000"
    args = ["commit", "-m", "m", "--date", date, *(["--author", author] if author is not None else [])]

    code = main(args)
    git = subprocess.run(
        ["git", "--git-dir=.pygit", "--work-tree=.", *args], cwd=git_copy, capture_output=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": str(home / ".pygitconfig"), "GIT_COMMITTER_DATE": date},
    )
    return (code, get_head(repo)), (git.returncode, get_head(git_copy))


@pytest.mark.parametrize(("global_config", "local_config", "author"), IDENTITY_CONFIGS)
def test_identity_from_the_config_files_makes_the_same_commit_as_git(
        tmp_path: Path, repo: Path, monkeypatch, global_config, local_config, author):
    pygit, git = _commit_with_git_and_pygit(tmp_path, repo, monkeypatch, global_config, local_config, author)

    assert pygit[0] == 0
    assert pygit == git


REFUSED_IDENTITY_CONFIGS = [
    pytest.param(b"[user]\nname = ,\nemail = a@b\n", None, id="name_of_crud_only"),
    pytest.param(b"[user]\nname = ,\nemail = a@b\n", "A <a@x>", id="committer_name_of_crud_only"),
    pytest.param(b"[user]\nname\nemail = a@b\n", "A <a@x>", id="name_without_a_value"),
    pytest.param(b"[user]\nname = A\nemail = a\\qb\n", "A <a@x>", id="bad_config_line"),
]


@pytest.mark.parametrize(("local_config", "author"), REFUSED_IDENTITY_CONFIGS)
def test_identity_git_refuses_is_refused(tmp_path: Path, repo: Path, monkeypatch, local_config, author):
    """A config git refuses gives no commit, with or without --author: the committer
    comes from it too."""
    try:
        pygit, git = _commit_with_git_and_pygit(tmp_path, repo, monkeypatch, None, local_config, author)

        assert pygit == git == (128, ("main", None))
    finally:  # git fsck (run on every test repo) refuses a bad config
        for git_dir in (repo / ".pygit", tmp_path / "git_copy" / ".pygit"):
            if git_dir.is_dir():
                (git_dir / "config").write_bytes(b"")


# Messages drawn from the characters the cleanup looks at: git's whitespace, the two
# space-like characters it keeps (\v, \f), '#' and a non-breaking space.
MESSAGE_PIECES = ["a", "#", " ", "\t", "\r", "\n", "\n\n", "\v", "\f", " "]


@settings(max_examples=300, deadline=None)
@given(text=st.lists(st.sampled_from(MESSAGE_PIECES), max_size=12).map("".join))
@example(text=" \n\na \t\r\n\n\n\nb\n\n")
def test_generated_message_is_cleaned_up_like_git(text: str):
    """`git stripspace` runs the cleanup `git commit -m` stores a message with."""
    git = subprocess.run(["git", "stripspace"], input=text.encode(), capture_output=True, check=True)

    assert cleanup_message(text).encode() == git.stdout
