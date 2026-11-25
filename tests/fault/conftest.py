"""Fixtures shared by the fault-injection and crash tests."""

import os
from pathlib import Path

import pytest


def make_checkout_template(repo: Path) -> None:
    """
    main -> feat touches every kind of worktree change checkout performs: a modified
    file, a deleted file, a new nested file, a 644 -> 755 mode change, a retargeted
    symlink and a file 'd' replaced by a directory 'd/x'. A resolved merge is in
    progress (MERGE_HEAD/MERGE_MSG present, index clean), so checkout must also end it.
    """
    from pygit.cli import main

    author = ["--author", "A <a@example.com>"]
    assert main(["init"]) == 0
    (repo / ".pygit" / "info").mkdir(exist_ok=True)
    (repo / ".pygit" / "info" / "exclude").write_text(".pygit/\n")  # for git status
    (repo / "a.txt").write_text("a1\n")
    (repo / "gone.txt").write_text("gone\n")
    (repo / "run.sh").write_text("echo run\n")
    (repo / "dir").mkdir()
    (repo / "dir" / "x.txt").write_text("x\n")
    (repo / "d").write_text("d is a file\n")
    os.symlink("a.txt", repo / "link")
    assert main(["add", "."]) == 0
    assert main(["commit", "-m", "main", *author, "--date", "1700000000 +0000"]) == 0

    assert main(["checkout", "-b", "feat"]) == 0
    (repo / "a.txt").write_text("a2\n")
    (repo / "gone.txt").unlink()
    (repo / "new" / "deep").mkdir(parents=True)
    (repo / "new" / "deep" / "n.txt").write_text("new\n")
    (repo / "run.sh").chmod(0o755)
    (repo / "link").unlink()
    os.symlink("dir", repo / "link")
    (repo / "d").unlink()
    (repo / "d").mkdir()
    (repo / "d" / "x").write_text("d is a dir\n")
    assert main(["add", "."]) == 0
    assert main(["commit", "-m", "feat", *author, "--date", "1700000100 +0000"]) == 0
    assert main(["checkout", "main"]) == 0

    feat_sha = (repo / ".pygit" / "refs" / "heads" / "feat").read_text()
    (repo / ".pygit" / "MERGE_HEAD").write_text(feat_sha)
    (repo / ".pygit" / "MERGE_MSG").write_text("Merge branch 'feat'\n")


@pytest.fixture
def checkout_template():
    """Builds the main -> feat checkout scenario in a given (current) directory."""
    return make_checkout_template
