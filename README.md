# PyGit

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-standard--library--only-brightgreen.svg)](#architecture-overview)
[![Tests](https://img.shields.io/badge/tests-2176%20%2B%2016%20performance-success.svg)](#results-at-a-given-commit)

**PyGit** is a clean-room, Git-compatible version control engine written in pure Python 3.12 using **only the Python standard library for runtime execution** (zero external runtime dependencies).

It implements the core systems algorithms of distributed version control: content-addressable Merkle storage, binary Index V2 parsing, atomic POSIX file locking, Myers $O(ND)$ diff in linear space, date-ordered commit DAG traversal, merge bases, 3-way branch merging, and mark-and-sweep garbage collection.

---

## Progress Overview

### 1. Milestones (DD Section 7)

M1–M6 are implemented.

| Milestone | Status | Description |
| :--- | :--- | :--- |
| **M1: Storage Engine** | ✅ Implemented | Content-addressable object store (blob, tree, commit), zlib compression, SHA-1 loose objects, `pygit init`; `git fsck --strict` accepts the repository. |
| **M2: Index & Commit DAG** | ✅ Implemented | Index v2 codec, Merkle tree builder, commit serialization, ref resolution (`HEAD`, branches), `pygit add`, `pygit commit`, `pygit log`. |
| **M3: Crash Resistance** | ✅ Implemented | `LockFile` (`O_EXCL`, single `os.replace` commit point, stale-lock error), syscall fault injection (`os.open/read/write/replace/fsync`), `os._exit(137)` crash tests. |
| **M4: Diff & Checkout** | ✅ Implemented | Myers $O(ND)$ diff, unified hunks (`-U3`), `--numstat`, two-tree `pygit checkout`, `pygit branch`, `pygit diff`. |
| **M5: 3-Way Merge & Graph Algorithms** | ✅ Implemented | Merge bases (LCA), line `merge3`, 3-way tree merge, multi-stage index, fast-forward, conflict markers, `merge --abort`, 2-parent merge commits. |
| **M6: Garbage Collection & Polish** | ✅ Implemented | Mark-and-sweep `pygit gc` (roots: refs, HEAD, every index stage; 2-week grace period), mutation testing with `mutmut`, performance tests with time budgets and scaling checks. |

### 2. Algorithmic Core Size

Production code is classified into **Core** (named algorithms and data formats), **Judgment** (domain orchestration) and **Excluded** (CLI adapters, boilerplate). Tests are not counted. Lines are counted like `cloc`: no blank lines, comments or docstrings.

> [!NOTE]
> **Line Count Breakdown**:
> - **Core**: 3,056 code lines across `algo/diff.py`, `algo/graph.py`, `algo/merge.py`, `core/diff.py`, `core/index.py`, `core/checkout.py`, `core/merge.py`, `core/refs.py`, `core/tree.py`, `core/commit.py`, `core/gc.py`, `core/config.py`, `storage/objects.py`, `storage/lockfile.py`. Of these, 47 lines are used only by the tests: `apply_patch` in `algo/diff.py` (38), which applies an edit script and is the oracle of the property test $\text{apply}(A, \text{diff}(A, B)) == B$ (DD 6.3), and `Index.replace_with`, `Index.get_stage` and `Index.write_to` in `core/index.py` (9), with which tests build and read index states directly. The pygit commands run the other 3,009.
> - **Judgment**: 756 code lines across `core/log.py`, `core/worktree.py`, `core/branch.py`, `core/identity.py`, `core/add.py`, `names.py`, `storage/fs.py`.
> - **Core + Judgment**: **3,812 code lines**.
> - **Excluded**: 996 code lines (`cli.py`, `errors.py`, `core/commands/*`, `core/init.py`, package `__init__.py`/`__main__.py`).
> - **Total production code**: **4,808 code lines**.

#### Detailed Code Classification by File

| File Path | Code lines | Category | Named Algorithm / Architectural Role |
| :--- | :---: | :---: | :--- |
| `pygit/algo/diff.py` | 302 | **Core** | Myers shortest edit script in linear space, in the steps of git's xdiff (common prefix and suffix; lines found nowhere in the other file left out of the search; the middle snake, divided in half recursively); unified hunks with function-context headers; binary detection; `--numstat` counts; `apply_patch` (used only by the tests, as the oracle of DD 6.3) |
| `pygit/algo/graph.py` | 66 | **Core** | Pure commit-graph algorithms: ancestor sets, `is_ancestor`, merge bases (LCA) with a single-pass minimality filter, $O(V + E)$ |
| `pygit/algo/merge.py` | 225 | **Core** | Three-way line merge over two Myers diffs; conflicts narrowed by a diff of ours against theirs and joined when close, like `git merge`; conflict markers (DD Section 5.3), with CRLF line ends where git uses them |
| `pygit/core/diff.py` | 286 | **Core** | Tree/index/worktree comparison (stat fast path), one change type per file, binary detection, git patch and `--numstat` output with git's path quoting, the comparison an argument list names (pathspec patterns refused) |
| `pygit/core/index.py` | 326 | **Core** | Git index v2 binary codec (stages 0–3, padding, canonical order, SHA-1 trailer; optional extensions skipped, required ones refused); file/directory rule via per-directory entry counts; conflict stages set per path; `update_index` read-modify-write under `index.lock` with racy-entry smudging; `replace_with`, `get_stage`, `write_to` (used only by the tests) |
| `pygit/core/checkout.py` | 340 | **Core** | Two-tree switch planner (git's `read-tree -m` rules: carry local changes, refuse conflicts, untracked-file checks) and executor under `HEAD.lock` and `index.lock`; target resolution like git's (`HEAD`, or no target, keeps the branch checked out) |
| `pygit/core/merge.py` | 418 | **Core** | Pure 3-way tree-merge planner (file/directory, mode and type conflicts), stage 1/2/3 indexing, fast-forward as a switch, merge state, git's default merge message, `--abort` as `reset --merge` |
| `pygit/core/refs.py` | 265 | **Core** | Ref name rules and resolution order, compare-and-swap ref updates under `LockFile`, `HEAD.lock` held for a command's whole run (DD 4.2), merge-state files, commit resolution, splitting a command's words into revisions and paths as git does |
| `pygit/core/tree.py` | 109 | **Core** | Tree codec with git canonical sort order and safe-name checks; bottom-up Merkle tree construction |
| `pygit/core/commit.py` | 297 | **Core** | Commit serialization/parsing, message cleanup as git's `stripspace`, text stored as UTF-8 as git stores it, `commit()` under `HEAD.lock` and `index.lock`, 2-parent merge commits, MERGE_HEAD validation |
| `pygit/core/gc.py` | 123 | **Core** | Mark and sweep (DD 4.3): reachability from refs, HEAD, every index stage and recent unreachable objects, by iterative DFS; each object to delete is first renamed aside and its age checked again, so an object written again meanwhile is put back |
| `pygit/core/config.py` | 123 | **Core** | Config files in git's syntax (sections, subsections, quoted values, escapes, line continuations, comments): reads what git reads, refuses what git refuses |
| `pygit/storage/objects.py` | 82 | **Core** | Content-addressed loose object store, atomic object write, typed read errors (missing, unreadable, corrupt), SHA checks and abbreviation |
| `pygit/storage/lockfile.py` | 94 | **Core** | Lock-file protocol (`O_EXCL`, atomic rename commit point, stale-lock error, `read_existing`) |
| `pygit/core/log.py` | 152 | **Judgment** | Loading the commit graph from storage; the start of `log` (one revision, no paths); date-ordered history traversal; unreadable parents are errors; git's log formats (full and oneline, git's date format, message lines, tab expansion, the `encoding` header) |
| `pygit/core/worktree.py` | 266 | **Judgment** | Worktree rules: path conversion (pathspec patterns refused), scanning, nested repositories, reading a path as git stores it, stat-based change check by git's fields (size, mtime, ctime, inode, owner) with racy-git handling, paths beyond a symlink, materialization |
| `pygit/core/branch.py` | 117 | **Judgment** | Branch listing (`-v` columns by terminal width), creation (name rules, refs in the way, existence re-checked under the lock, never force-moving the current branch), deletion (refuses an unmerged branch unless forced) |
| `pygit/core/identity.py` | 93 | **Judgment** | Author/committer identity and date resolution (flags, config files, date and timezone ranges) |
| `pygit/core/add.py` | 23 | **Judgment** | `add`: patterns refused, stat before read, stage files and deletions inside `update_index` |
| `pygit/names.py` | 49 | **Judgment** | Names as git stores them: bytes held as `str` (`surrogateescape`), git's path quoting, git's pathspec wildcards, terminal width of a character |
| `pygit/storage/fs.py` | 56 | **Judgment** | `write_all` short-write loop, `write_file`, `atomic_write`, `fsync` helpers |
| `pygit/core/commands/branch.py` | 137 | Excluded | `BranchCommand` CLI adapter: `ListBranches`, `CreateBranch`, `DeleteBranches` |
| `pygit/core/commands/log.py` | 135 | Excluded | `LogCommand` CLI adapter with typed `LogOptions`: options anywhere before `--`, `-<n>`, counts read as git reads them, error messages |
| `pygit/core/commands/commit.py` | 99 | Excluded | `CommitCommand` CLI adapter with typed `CommitOptions` |
| `pygit/core/commands/diff.py` | 104 | Excluded | `DiffCommand` CLI adapter with typed `DiffOptions` |
| `pygit/core/commands/checkout.py` | 93 | Excluded | `CheckoutCommand` CLI adapter: `SwitchTo` (no target: HEAD as it is), `CreateAndSwitch` |
| `pygit/core/commands/merge.py` | 76 | Excluded | `MergeCommand` CLI adapter: `MergeTarget`, `AbortMerge` |
| `pygit/core/commands/gc.py` | 59 | Excluded | `GcCommand` CLI adapter: dry run by default, `--prune` |
| `pygit/core/commands/init.py` | 39 | Excluded | `InitCommand` CLI adapter with typed `InitOptions` |
| `pygit/core/commands/add.py` | 38 | Excluded | `AddCommand` CLI adapter with typed `AddOptions` |
| `pygit/core/commands/base.py` | 23 | Excluded | `BaseCommand` abstract class (with git's exit code for a usage error); `CommandLineError` with git's exit code |
| `pygit/core/init.py` | 12 | Excluded | Repository directory layout |
| `pygit/cli.py` | 98 | Excluded | Top-level parser, subcommand registry, the one error handler, exit codes |
| `pygit/errors.py` | 16 | Excluded | `PygitError` (message and git's exit code), warnings |
| Package boilerplate & exports | 67 | Excluded | `__init__.py`, `__main__.py`, package re-exports |
| **Total Core + Judgment** | **3,812** | | |
| **Total Production Code** | **4,808** | | |

---

## Architecture Overview

PyGit follows a four-layer architecture (DD Section 2). The dependency rule is `cli → core → (algo, storage)`; `algo` holds pure functions over in-memory data (no I/O), and loading the commit graph from storage lives in `core/log.py`:

```mermaid
flowchart TD
    subgraph CLI["1. CLI & Command Dispatch (pygit/core/commands/ & pygit/cli.py)"]
        Commands["pygit init | add | commit | branch | checkout | diff | log | merge | gc"]
    end

    subgraph CoreEngine["2. Core VCS Engine (pygit/core/)"]
        Index["Index V2 Parser & Binary Pack<br/>(pygit/core/index.py)"]
        MerkleTree["Tree Builder & Virtual '/' Sorting<br/>(pygit/core/tree.py)"]
        Refs["Ref Resolver & Atomic HEAD<br/>(pygit/core/refs.py)"]
        CheckoutEngine["Two-Tree Checkout Planner<br/>(pygit/core/checkout.py)"]
        DiffEngine["Working Tree & Staged Diffs<br/>(pygit/core/diff.py)"]
        CommitModel["Commit Model & Domain Orchestration<br/>(pygit/core/commit.py)"]
        MergeEngine["Three-Way Tree Merge & Staging<br/>(pygit/core/merge.py)"]
        History["Commit Graph Loading & Log Traversal<br/>(pygit/core/log.py)"]
        Worktree["Worktree Rules<br/>(pygit/core/worktree.py)"]
        Config["Config Files in Git's Syntax<br/>(pygit/core/config.py)"]
        GC["Mark & Sweep Garbage Collector<br/>(pygit/core/gc.py)"]
    end

    subgraph AlgoCore["3. Algorithmic Core (pygit/algo/)"]
        Myers["Myers $O(ND)$ Diff in Linear Space<br/>(pygit/algo/diff.py)"]
        LCA["Graph LCA / Merge Base Finder<br/>(pygit/algo/graph.py)"]
        Merge3["Three-Way Line Merge (merge3)<br/>(pygit/algo/merge.py)"]
    end

    subgraph StorageReliability["4. Storage & Reliability Layer (pygit/storage/)"]
        ObjectStore["Content-Addressable Store (Loose SHA-1 zlib)<br/>(pygit/storage/objects.py)"]
        LockFile["Atomic LockFile (O_EXCL, Stale-Lock Error)<br/>(pygit/storage/lockfile.py)"]
        CrashFS["Crash-Resilient Atomic Replacement & Fsync<br/>(pygit/storage/fs.py)"]
    end

    Commands --> CoreEngine
    CoreEngine --> AlgoCore
    CoreEngine --> StorageReliability
    AlgoCore -.->|"Pure Data"| CoreEngine
```

---

## Installation & Setup

PyGit requires **Python 3.12+**. Runtime execution uses only the Python standard library. Development and testing require `pytest`, `hypothesis` and `mutmut` (installed by the `test` extra below).

### 1. Clone & Set Up Virtual Environment

```bash
git clone https://github.com/lobanm/pygit.git
cd pygit

# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Install in Editable Mode with Test Dependencies

```bash
pip install -e ".[test]"
```

Verify installation:
```bash
pygit --help
```

---

## Usage Guide & Command Examples

PyGit commands mirror standard Git commands and operate on the `.pygit` directory, which git reads too: `git --git-dir=.pygit log`, `git --git-dir=.pygit fsck`.

### Repository Initialization
```bash
# Initialize a new repository in current directory
pygit init

# Or initialize in a specific target directory
pygit init my_project
```

### Staging Files (`add`)
```bash
# Stage a single file
pygit add app.py

# Stage multiple files or directory trees
pygit add src/ README.md
```

### Recording Changes (`commit`)
```bash
# Commit staged changes with message
pygit commit -m "feat: implement user authentication"

# Commit with custom author and timestamp
pygit commit -m "Initial commit" --author "Alice <alice@example.com>" --date "1700000000 +0200"
```
The committer comes from `user.name` and `user.email` in `.pygit/config` or `~/.pygitconfig` (git's config syntax); with neither, `--author` is the committer too, and without `--author` the commit is refused. pygit never takes an identity from the system.

### Branch Management (`branch`)
```bash
# List all branches (active branch marked with *); -v adds each tip's commit
pygit branch
pygit branch -v

# Create a new branch
pygit branch feature-auth

# Delete a branch: -d refuses one HEAD's history does not contain, -D deletes it anyway
pygit branch -d feature-auth
pygit branch -D experiment

# Move an existing branch (never the current one)
pygit branch -f feature-auth main
```

### Switching Branches (`checkout`)
```bash
# Switch to an existing branch
pygit checkout feature-auth

# Create and switch to a new branch (-b), optionally from a start point
pygit checkout -b feature-payment
pygit checkout -b hotfix main

# Detach HEAD at a commit
pygit checkout <40-char-sha>

# Discard local changes and switch anyway
pygit checkout -f main

# Discard local changes, staying where HEAD is (git's `checkout -f`)
pygit checkout -f
```

### Inspecting Changes (`diff`)
```bash
# Unstaged diff (working tree vs index)
pygit diff

# Staged diff (index vs HEAD commit)
pygit diff --cached
pygit diff --staged

# Revision diff between two commits or branches
pygit diff main feature-auth

# Machine-readable line stats
pygit diff --numstat

# Only some paths
pygit diff -- src/app.py
```

### Inspecting Commit Logs (`log`)
```bash
# Standard multi-line commit log
pygit log

# One-line compact log
pygit log --oneline

# Limit number of commits
pygit log -n 5
pygit log -5

# History of one branch or commit (options may also follow it)
pygit log feature-auth --oneline

# Follow first parent on merge commits
pygit log --first-parent
```

### Merging Branches (`merge`)
```bash
# Fast-forward or 3-way merge target branch into active branch
pygit merge feature-auth

# Abandon a conflicted merge (restores only the paths the merge changed)
pygit merge --abort
```

### Garbage Collection (`gc`)
```bash
# List unreachable objects older than 2 weeks (a dry run, the default)
pygit gc

# Delete them, and temporary files left by interrupted writes
pygit gc --prune
```
Objects reachable from any ref, from HEAD or from the index (all stages, so staged but uncommitted files are kept) are never removed, nor are unreachable objects younger than 2 weeks and the objects they lead to.

---

## Testing & Verification

PyGit contains an extensive, multi-layered automated test suite ensuring byte-level Git compatibility, algorithmic correctness, and failure resilience.

### Running the Tests
```bash
pytest                      # the full suite, a few minutes
pytest -m performance       # performance tests (deselected by default)
python tests/performance/compare_with_git.py   # pygit's times next to git's
mutmut run && mutmut results   # mutation testing, about 40 minutes
ruff check .                # lint (unused names, undefined names)
mypy pygit                  # type check of the production code
```

### Test Suite Structure

Every test runs with git's and pygit's user and system configuration blocked, and every repository a test leaves behind must pass `git fsck --strict` and be readable by pygit. Shared builders (a commit with a fixed date, running git or pygit in a directory) are in `tests/helpers.py`.

- **Unit Tests (`tests/unit/`)**: Fast, isolated tests covering index binary packing, Merkle tree building, commit parsing, lockfiles, and commands (whole outputs and exit codes, every command-line form):
  ```bash
  pytest tests/unit/ -v
  ```
- **Cross-Validation Compat Tests (`tests/compat/`)**: Native git is the oracle: byte compatibility (`git fsck --strict`, `ls-files --stage`) and differential tests that run the same command with git and pygit and compare exit code, output and resulting state (`add`, `checkout`, `branch`, `merge`, `merge-file`, `merge-base`, `diff`, `log`, `gc`, and exit codes for an unusable or locked index):
  ```bash
  pytest tests/compat/ -v
  ```
- **Syscall Fault Injection & Crash Tests (`tests/fault/`)**: Systematic interception of `os.open`, `os.read`, `os.write`, `os.replace`, and `os.fsync` at every call of a command, simulating disk exhaustion (`ENOSPC`), I/O errors (`EIO`), short writes, Ctrl-C (`KeyboardInterrupt`: exit 130, no lock left), and hard uncatchable `SIGKILL` (`os._exit(137)`). After every death, each lock left behind must guard an unchanged file (a file changes only by renaming its lock over it). An audit hook sees every other change to the filesystem, and each traced run checks that the injector saw every file the command changed. The trace of each command is also checked for the durability order of DD 4.1/4.2: every renamed file is fsynced before its rename, and its directory right after. `test_contention.py` releases six real processes at once with a barrier and checks the repository's invariants afterwards (`PYGIT_CONTENTION_ROUNDS` sets the rounds):
  ```bash
  pytest tests/fault/ -v
  ```
- **Property-Based Testing (`tests/property/`)**: `hypothesis` checks invariants on generated inputs (e.g. $\text{apply}(A, \text{diff}(A, B)) == B$; merge bases equal a naive definition-based oracle on 100–150 commit DAGs; the index equals a plain reference model after any sequence of operations). File contents are drawn from `tests/generators.py` (repeated and blank lines, CRLF, lone CR, NUL, non-UTF-8, no final line break), and each generator has a reach test that fails when it stops drawing an input that matters:
  ```bash
  pytest tests/property/ -v
  ```
- **Performance Tests (`tests/performance/`, DD Section 6.5)**: the DD's scenarios (add and commit of 2,000 files, Myers diff of a 1 MB file, `merge3` of 10,000 lines, merge base in a 5,000-commit DAG, reading 1,000 objects) plus an index of 50,000 entries. Each has a time budget several times the measured time, and checks its result against an oracle that does not depend on the code under test (git's tree SHA, `git merge-file`, the known fork point). A **scaling** check times every linear step at input size $n$ and $2n$: the ratio must stay below 2.5, which a quadratic step (ratio near 4) does not. Deselected by default (`-m performance` runs them). `test_work.py` there counts work instead of time (fsync calls, Python instructions, parent lists read), so its bounds are exact and it runs by default. `compare_with_git.py` there is a script, not a test: it times pygit's commands next to git's ([results](#results-at-a-given-commit)).
- **Mutation Testing (DD Section 6.4)**: `mutmut` mutates `algo/`, `storage/objects.py`, `storage/lockfile.py` and `core/config.py` (configured in `pyproject.toml`) and runs the tests that cover each mutated function. The DD's target is a mutation score of at least 85%, with surviving mutants reviewed by hand. Under mutmut, `tests/conftest.py` caps each test process at 2 GB of address space (enforced on Linux), so a mutant that loops while allocating fails with `MemoryError` instead of exhausting the machine's memory.

### Results at a Given Commit

Measured on 2026-12-12 and 2026-12-13 (Linux, Python 3.12, 22 CPU cores), with git 2.56.1 as the reference for the comparison tests (`pytest` prints the git it uses in its header). These numbers are a record of those runs, not a guarantee for later commits: re-run the commands above to check. The tests ran at the commit that refuses `checkout --branch` and a branch named twice in `branch -d`; mutation testing at an earlier commit (2e3bc37), as the commits since change none of the mutated files and only how command lines and paths are read.

**Tests.** 2,176 passed in the default run: 983 unit, 1,037 compat, 117 fault, 32 property, and 7 work-count tests (`tests/performance/test_work.py`); plus 16 performance tests, all passed.

**Mutation testing.** 1,530 mutants. 1,436 killed and 53 timed out (a timeout counts as caught: the mutant made a loop run until mutmut's limit); 2 were marked suspicious, and their tests fail (the mutant runs out of memory). One more survived the run: a `_middle_snake` mutant that chose another shortest diff than git on files of repeated lines; an example added to the comparison with `git diff --minimal` kills it (re-run by name). In all 1,492 caught (97.5%). The 38 survivors are equivalent mutants: no input makes the mutated program behave differently, so no test can catch them. Those in `algo/` and `core/config.py` were also run against the original on 4,000 diff pairs, 4,000 merge triples and 6,000 config files, with identical results.

| Module | Survivors | Why each one is equivalent |
| :--- | :---: | :--- |
| `algo/diff.py` | 25 | `_middle_snake` (18): the bounds of the search one step wider (arrays with a spare entry, a loop that also visits a diagonal outside the box, `>` for `>=` at the box's edge), sentinels with other values that are overwritten before they are read, and the parity `(fmid + bmid) & 1`, which equals `(fmid - bmid) & 1`; `myers_diff` (2): a line found only in the second file numbered `None` instead of a new number (it matches no line of the first file either way); `_edits_from_changes`: `j <= len(b)` where `j < len(b)` holds whenever the test is reached; `generate_unified_hunks`: `max(1, …)` in the start of a later change, which always joins the current hunk, so the value is not used; `"utf-8"` spelled `"UTF-8"` or left out (the default) (3) |
| `algo/merge.py` | 4 | `>` for `>=` and `<` for `<=` in guards that then copy or extend by an empty slice, which changes nothing |
| `core/config.py` | 5 | `<=` for `<` in the reader's loop (the extra pass reads nothing); `"ascii"` spelled `"ASCII"` (twice); a whitespace check with extra `X` letters, which cannot follow a section name there; `None` instead of `False` (both false) |
| `storage/objects.py` | 3 | `"ascii"` spelled `"ASCII"` (twice); a read size of 65,537 instead of 65,536 bytes in a loop that reads to the end |
| `storage/lockfile.py` | 1 | a read size of 4,097 instead of 4,096 bytes in a loop that reads to the end |

**Performance.** Measured on 2026-12-22 at commit 423d827 (Intel Core Ultra 7 155H, NVMe disk with ext4), with nothing else running. All 16 performance tests passed. The times are of the operation alone, without generating the input and checking the result, and are the middle of three runs:

| Scenario | What the time consists of | Budget | Measured |
| :--- | :--- | :---: | :---: |
| `add` of 2,000 new files | reading, SHA-1, zlib, and two fsyncs per object | < 30 s | 3.29 s |
| `commit` of these files | building and writing 41 trees and a commit | < 2 s | 0.13 s |
| Reading 1,000 objects of 8–32 KB | zlib decompression and the SHA-1 check | < 2 s | 0.24 s |
| Myers diff of 1 MB (20,000 lines), 400 changes | the search between scattered changes | < 2 s | 0.03 s |
| Myers diff of a rewritten file (10,000 lines) | no line in common, so no search is needed | < 2 s | 0.05 s |
| Myers diff of a rewritten block (3,000 of 40,000 lines) | trimming the equal start and end | < 2 s | 0.06 s |
| Myers diff of 4,000 lines that all match somewhere | the search itself, with 2,274 edits | < 3 s | 0.95 s |
| 10,000 hunks of a 100,000-line file | grouping edits, looking for function lines | < 2 s | 0.08 s |
| `merge3` of 10,000 lines, 60 conflicts | two diffs and joining their changes | < 2 s | 0.05 s |
| Merge base in a 5,000-commit DAG | the graph search, in memory | < 2 s | 0.003 s |
| 50,000 entries added to an index | the file/directory clash check, in memory | < 2 s | 0.23 s |

- **Memory.** The peak of Myers diff was 10.6 MB (400 changes), 4.7 MB (rewritten file) and 14.0 MB (rewritten block), against a budget of 150 MB: the linear-space search keeps no history of its steps. The test of lines that all match has a budget of 20 MB. That test takes about 54 s as a whole, because Python runs many times slower while `tracemalloc` records its allocations; the diff itself is the 0.95 s above.
- **Scaling.** Doubling the input multiplied the time by 2.06 (`Index.add`), 2.10 (Myers diff), 2.11 (`merge3`), 2.09 (merge base) and 2.01 (reading objects). Linear work gives about 2, quadratic work about 4; the tests' bound is 2.5.

**Comparison with git.** `tests/performance/compare_with_git.py` runs the same command with pygit and with git 2.56.1 on the same repository, each as a new process, and prints the median of 5 runs. It stops if the results (index, commit, tree or output) differ. git is timed with its default settings and with `core.fsync=all`, because by default it does not fsync loose objects, while pygit makes every object durable (DD Section 4.1).

| Command | pygit | git | git, fsync | pygit / git | pygit / git, fsync |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `branch` in an empty repository (start-up) | 108 ms | 3.2 ms | 2.7 ms | 33.3× | 40.4× |
| `add .`, 2,000 new files | 3515 ms | 173.8 ms | 1529.2 ms | 20.2× | 2.3× |
| `commit` of these 2,000 files | 284 ms | 22.3 ms | 78.0 ms | 12.7× | 3.6× |
| `add .`, nothing changed | 429 ms | 6.1 ms | 5.5 ms | 70.8× | 78.5× |
| `diff`, nothing changed | 180 ms | 6.3 ms | 4.5 ms | 28.7× | 39.6× |
| `checkout` of a branch, 500 files differ | 263 ms | 32.4 ms | 35.4 ms | 8.1× | 7.4× |
| `diff` of a 1 MB file, 400 changes | 176 ms | 17.0 ms | 14.9 ms | 10.4× | 11.8× |
| `log --oneline`, 3,500 commits | 254 ms | 64.4 ms | 73.3 ms | 3.9× | 3.5× |
| `merge` in a 5,000-commit history, 10,000-line file | 389 ms | 92.8 ms | 115.5 ms | 4.2× | 3.4× |

git is faster everywhere. How to read the differences:

- **Start-up is a fixed cost of about 0.1 s.** Every pygit command starts Python and imports its modules; for short commands this is most of the time, so their ratios say little about the algorithms.
- **`add` of new files is mostly fsync.** pygit makes two fsyncs per object, its file and then its directory; git with `core.fsync=all` makes one, for the file. With comparable durability the ratio falls from 20 to 2.3.
- **`add .` with nothing changed is the weakest result.** git compares each file's size and timestamps with the index and skips the unchanged ones; pygit's `add` reads and hashes every file again (`stage_file` in `core/add.py`). pygit's `diff` does compare them, which is why it takes less than half the time.
- **`log` and `merge` are the closest to git's default.** In this repository both tools spend most of `log` reading thousands of loose objects, one file each. A real git repository would normally be packed, and pygit reads no packs: with the same 5,001 commits packed, git's `log` took 27 ms instead of 94 ms.

---

## License

This project is licensed under the [MIT License](LICENSE).
