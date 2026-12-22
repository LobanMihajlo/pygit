"""
How long pygit's commands take next to git's, on the same repositories.

A measurement, not a test (pytest does not collect it): it has no bound that could fail
on a slow machine. Run it alone on the machine, from the repository root (about a minute and a half):
    .venv/bin/python tests/performance/compare_with_git.py

Each command runs as a user runs it, as a new process, so Python's start-up is part of
pygit's time. git works on the same `.pygit` directory (--git-dir) and is timed twice:
- "git": its default settings, which do not fsync loose objects, or the index;
- "git, fsync": core.fsync=all, the closest it has to pygit's durability (DD Section 4.1).
The tools take turns within each round, the first round is not counted, and the median
of the others is printed. A command's result (tree or output) must be the same for every
tool, or the script stops: only equal work is compared.
"""

import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from workload import branchy_history  # noqa: E402

ROUNDS = 5
AUTHOR = ["--author", "A <a@example.com>", "--date", "1700000000 +0000"]

# One environment for both tools: no settings of the machine, no background gc, and no
# reflog (pygit writes none).
SETTINGS = {"user.name": "A", "user.email": "a@example.com", "gc.auto": "0",
            "maintenance.auto": "false", "core.logAllRefUpdates": "false"}


def _environment(home: Path, settings: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"HOME": str(home), "PYTHONPATH": str(ROOT), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": str(len(settings))}
    env["GIT_COMMITTER_DATE"] = AUTHOR[3]  # pygit's --date sets this date too, git's only the author's
    for i, (key, value) in enumerate(settings.items()):
        env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
    return env


class Bench:
    """A worktree with a .pygit repository, and the three ways to run a command on it."""

    def __init__(self, home: Path, repo: Path):
        self.repo = repo
        repo.mkdir()
        (home / ".pygitconfig").write_text("[user]\n\tname = A\n\temail = a@example.com\n")
        git = ["git", "--git-dir=.pygit", "--work-tree=."]
        plain = _environment(home, SETTINGS)
        durable = _environment(home, SETTINGS | {"core.fsync": "all", "core.fsyncMethod": "fsync"})
        self.tools = {"pygit": ([sys.executable, "-m", "pygit"], plain),
                      "git": (git, plain), "git, fsync": (git, durable)}
        self.init()

    def run(self, tool: str, *args: str, stdin: bytes | None = None) -> bytes:
        command, env = self.tools[tool]
        return subprocess.run([*command, *args], cwd=self.repo, env=env, input=stdin,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout

    def init(self) -> None:
        """A new, empty repository; the worktree's files stay."""
        shutil.rmtree(self.repo / ".pygit", ignore_errors=True)
        self.run("pygit", "init", ".")
        info = self.repo / ".pygit" / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text(".pygit\n")  # git's `add .` would stage it

    def compare(self, title: str, pygit_args: list[str], git_args: list[str] | None = None,
                before: Callable[[], object] = lambda: None,
                result: Callable[[bytes], object] = lambda output: output) -> None:
        """Time one command with every tool and print a row. `before` (not timed) puts the
        repository in the starting state; `result` turns the output into what must be equal."""
        seconds: dict[str, list[float]] = {tool: [] for tool in self.tools}
        results = []
        for round_number in range(ROUNDS + 1):
            for tool in self.tools:
                before()
                args = pygit_args if tool == "pygit" or git_args is None else git_args
                start = time.perf_counter()
                output = self.run(tool, *args)
                elapsed = time.perf_counter() - start
                results.append(result(output))
                if round_number > 0:
                    seconds[tool].append(elapsed)
        if any(r != results[0] for r in results):
            sys.exit(f"{title}: the tools' results differ")
        pygit, git, durable = (statistics.median(seconds[tool]) for tool in self.tools)
        print(f"| {title} | {pygit * 1000:.0f} ms | {git * 1000:.1f} ms | {durable * 1000:.1f} ms "
              f"| {pygit / git:.1f}× | {pygit / durable:.1f}× |", flush=True)


def files_scenarios(bench: Bench) -> None:
    """The 2,000 small files of the DD Section 6.5 scenario: 40 directories of 50."""
    for d in range(40):
        for f in range(50):
            path = bench.repo / f"dir{d:02}" / f"file{f:02}.txt"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(f"directory {d}, file {f}\n".encode() * (1 + f % 5))

    def staged() -> None:
        bench.init()
        bench.run("git", "add", ".")

    bench.compare("`add .`, 2,000 new files", ["add", "."], before=bench.init,
                  result=lambda _: bench.run("git", "ls-files", "--stage"))
    bench.compare("`commit` of these 2,000 files", ["commit", "-m", "bulk", *AUTHOR],
                  ["commit", "-q", "-m", "bulk", *AUTHOR], before=staged,
                  result=lambda _: bench.run("git", "rev-parse", "HEAD"))

    time.sleep(1.1)  # the index gets newer than the files, so their stat data can be trusted
    bench.run("git", "add", ".")
    bench.compare("`add .`, nothing changed", ["add", "."],
                  result=lambda _: bench.run("git", "ls-files", "--stage"))
    bench.compare("`diff`, nothing changed", ["diff"])

    first_branch = bench.run("git", "symbolic-ref", "--short", "HEAD").decode().strip()
    bench.run("git", "checkout", "-q", "-b", "other")
    for d in range(10):
        for f in range(50):
            (bench.repo / f"dir{d:02}" / f"file{f:02}.txt").write_text(f"other {d} {f}\n")
    bench.run("git", "commit", "-q", "-a", "-m", "other", *AUTHOR)
    bench.compare("`checkout` of a branch, 500 files differ", ["checkout", "other"], ["checkout", "-q", "other"],
                  before=lambda: bench.run("git", "checkout", "-q", first_branch),
                  result=lambda _: bench.run("git", "status", "--porcelain", "--branch"))


def diff_scenario(bench: Bench) -> None:
    """The 1 MB file of DD Section 6.5: 20,000 lines, 400 of them changed."""
    rng = random.Random(1)
    lines = [f"line {i:05} of the original file, padded {i * 7919 % 10007:05}\n" for i in range(20_000)]
    (bench.repo / "big.txt").write_text("".join(lines))
    bench.run("git", "add", "big.txt")
    for i in rng.sample(range(20_000), 400):
        lines[i] = f"replacement of line {i}\n"
    (bench.repo / "big.txt").write_text("".join(lines))
    bench.compare("`diff` of a 1 MB file, 400 changes", ["diff"])


def history_scenarios(bench: Bench) -> None:
    """The 5,000-commit graph of DD Section 6.5, and a merge of its two lines where each
    changed other lines of a 10,000-line file."""
    graph, tip_a, tip_b, fork = branchy_history(seed=3)
    base = [f"base line {i:05}\n" for i in range(10_000)]
    spots = random.Random(2).sample(range(0, 10_000, 10), 480)
    ours, theirs = list(base), list(base)
    for i in spots[:240]:
        ours[i] = f"ours changed line {i}\n"
    for i in spots[240:]:
        theirs[i] = f"theirs changed line {i}\n"

    versions = {next(iter(graph)): base, tip_a: ours, tip_b: theirs}
    marks = {sha: number for number, sha in enumerate(graph, start=1)}
    stream = []
    for sha, parents in graph.items():
        n = marks[sha]
        who = f"A <a@example.com> {1_700_000_000 + n} +0000"
        stream.append(f"commit refs/heads/history\nmark :{n}\nauthor {who}\ncommitter {who}\ndata <<E\ncommit {n}\nE\n")
        stream += [f"{'merge' if i else 'from'} :{marks[p]}\n" for i, p in enumerate(parents)]
        if sha in versions:
            text = "".join(versions[sha])
            stream.append(f"M 100644 inline f.txt\ndata {len(text)}\n{text}\n")
    stream += [f"reset refs/heads/main\nfrom :{marks[tip_a]}\n\nreset refs/heads/feature\nfrom :{marks[tip_b]}\n\n"]
    # Loose objects, not a pack: pygit reads no packs.
    bench.run("git", "-c", "fastimport.unpackLimit=1000000", "fast-import", "--quiet", "--force",
              stdin="".join(stream).encode())
    bench.run("git", "branch", "-q", "-D", "history")
    bench.run("git", "symbolic-ref", "HEAD", "refs/heads/main")
    start = bench.run("git", "rev-parse", "main").decode().strip()

    def unmerged() -> None:
        bench.run("git", "update-ref", "refs/heads/main", start)
        bench.run("git", "reset", "-q", "--hard")
        bench.run("git", "prune", "--expire=now")  # the last merge's objects: each run writes its own

    unmerged()
    bench.compare("`log --oneline`, 3,500 commits", ["log", "--oneline"])
    bench.compare("`merge` in a 5,000-commit history, 10,000-line file", ["merge", "-m", "m", "feature"],
                  ["merge", "-q", "-m", "m", "feature"], before=unmerged,
                  result=lambda _: bench.run("git", "rev-parse", "HEAD^{tree}", "HEAD^1", "HEAD^2"))


def main() -> None:
    print("| Command | pygit | git | git, fsync | pygit / git | pygit / git, fsync |")
    print("| :--- | ---: | ---: | ---: | ---: | ---: |")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        small = Bench(home, home / "small")
        small.compare("`branch` in an empty repository (start-up)", ["branch"])
        files_scenarios(Bench(home, home / "files"))
        diff_scenario(Bench(home, home / "diff"))
        history_scenarios(Bench(home, home / "history"))


if __name__ == "__main__":
    main()
