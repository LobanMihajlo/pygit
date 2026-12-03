# PyGit

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-standard--library--only-brightgreen.svg)](#architecture-overview)
[![Tests](https://img.shields.io/badge/tests-853%20%2B%2012%20performance-success.svg)](#results-at-a-given-commit)

**PyGit** is a clean-room, Git-compatible version control engine written in pure Python 3.12 using **only the Python standard library for runtime execution** (zero external runtime dependencies).

It implements the core systems algorithms of distributed version control: content-addressable Merkle storage, binary Index V2 parsing, atomic POSIX file locking, greedy $O(ND)$ Myers diff, topological commit DAG traversal, 3-way branch merging, and mark-and-sweep garbage collection.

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
> - **Core**: 2,578 code lines across `algo/diff.py`, `algo/graph.py`, `algo/merge.py`, `core/diff.py`, `core/index.py`, `core/checkout.py`, `core/merge.py`, `core/refs.py`, `core/tree.py`, `core/commit.py`, `core/gc.py`, `storage/objects.py`, `storage/lockfile.py`.
> - **Judgment**: 531 code lines across `core/log.py`, `core/worktree.py`, `core/branch.py`, `core/identity.py`, `core/add.py`, `storage/fs.py`.
> - **Core + Judgment**: **3,109 code lines**.
> - **Excluded**: 974 code lines (`cli.py`, `core/commands/*`, `core/init.py`, package `__init__.py`/`__main__.py`).
> - **Total production code**: **4,083 code lines**.

#### Detailed Code Classification by File

| File Path | Code lines | Category | Named Algorithm / Architectural Role |
| :--- | :---: | :---: | :--- |
| `pygit/algo/diff.py` | 280 | **Core** | Myers $O(ND)$ shortest edit script with trace backtracking; prefix/suffix trimming; unified hunk grouping |
| `pygit/algo/graph.py` | 63 | **Core** | Pure commit-graph algorithms: ancestor sets, `is_ancestor`, merge bases (LCA) with a single-pass minimality filter, $O(V + E)$ |
| `pygit/algo/merge.py` | 206 | **Core** | Three-way line merge over two Myers diffs; conflicts narrowed by a diff of ours against theirs and joined when close, like `git merge`; conflict markers (DD Section 5.3) |
| `pygit/core/diff.py` | 285 | **Core** | Tree/index/worktree comparison (stat fast path), one change type per file, binary detection, git patch and `--numstat` output, revision/path argument parsing |
| `pygit/core/index.py` | 328 | **Core** | Git index v2 binary codec (stages 0–3, padding, canonical order, SHA-1 trailer; optional extensions skipped, required ones refused); file/directory rule via per-directory entry counts; `update_index` read-modify-write under `index.lock` with racy-entry smudging |
| `pygit/core/checkout.py` | 291 | **Core** | Two-tree switch planner (git's `read-tree -m` rules: carry local changes, refuse conflicts, untracked-file checks) and executor under `index.lock` |
| `pygit/core/merge.py` | 393 | **Core** | Pure 3-way tree-merge planner (file/directory, mode and type conflicts), stage 1/2/3 indexing, fast-forward as a switch, merge state, `--abort` as `reset --merge` |
| `pygit/core/refs.py` | 169 | **Core** | Ref name rules and resolution order, compare-and-swap ref/HEAD updates under `LockFile`, merge-state files |
| `pygit/core/tree.py` | 103 | **Core** | Tree codec with git canonical sort order and safe-name checks; bottom-up Merkle tree construction |
| `pygit/core/commit.py` | 222 | **Core** | Commit serialization/parsing, `commit()` orchestration under `index.lock`, 2-parent merge commits, MERGE_HEAD validation |
| `pygit/core/gc.py` | 88 | **Core** | Mark and sweep (DD 4.3): reachability from refs, HEAD and every index stage by iterative DFS; sweep of unreachable objects and stale temporary files past a 2-week grace period, with a re-check of each file's age before deleting it |
| `pygit/storage/objects.py` | 77 | **Core** | Content-addressed loose object store, atomic object write, typed read errors (missing, unreadable, corrupt) |
| `pygit/storage/lockfile.py` | 73 | **Core** | Lock-file protocol (`O_EXCL`, atomic rename commit point, stale-lock error, `read_existing`) |
| `pygit/core/log.py` | 96 | **Judgment** | Loading the commit graph from storage; date-ordered history traversal; unreadable parents are errors; git's log formats (full and oneline, git date format) |
| `pygit/core/worktree.py` | 193 | **Judgment** | Worktree rules: path conversion, scanning, reading a path as git stores it, stat-based change check with racy-git handling, paths beyond a symlink, materialization |
| `pygit/core/branch.py` | 99 | **Judgment** | Branch listing, creation (name rules, refs in the way, existence re-checked under the lock, never force-moving the current branch), deletion (refuses an unmerged branch unless forced) |
| `pygit/core/identity.py` | 66 | **Judgment** | Author/committer identity and date resolution (flags, config, timezone rules) |
| `pygit/core/add.py` | 22 | **Judgment** | `add`: stat before read, stage files and deletions inside `update_index` |
| `pygit/storage/fs.py` | 55 | **Judgment** | `write_all` short-write loop, `write_file`, `atomic_write`, `fsync` helpers |
| `pygit/core/commands/branch.py` | 153 | Excluded | `BranchCommand` CLI adapter (listing, `-v`, create, delete) |
| `pygit/core/commands/merge.py` | 135 | Excluded | `MergeCommand` CLI adapter with typed `MergeOptions` |
| `pygit/core/commands/commit.py` | 113 | Excluded | `CommitCommand` CLI adapter with typed `CommitOptions` |
| `pygit/core/commands/log.py` | 108 | Excluded | `LogCommand` CLI adapter with typed `LogOptions` (start revision, error messages) |
| `pygit/core/commands/diff.py` | 90 | Excluded | `DiffCommand` CLI adapter with typed `DiffOptions` |
| `pygit/core/commands/checkout.py` | 93 | Excluded | `CheckoutCommand` CLI adapter with typed `CheckoutOptions` |
| `pygit/core/commands/add.py` | 43 | Excluded | `AddCommand` CLI adapter with typed `AddOptions` |
| `pygit/core/commands/init.py` | 39 | Excluded | `InitCommand` CLI adapter with typed `InitOptions` |
| `pygit/core/commands/gc.py` | 57 | Excluded | `GcCommand` CLI adapter: dry run by default, `--prune` |
| `pygit/core/commands/base.py` | 15 | Excluded | `BaseCommand` abstract class for typed CLI commands |
| `pygit/core/init.py` | 12 | Excluded | Repository directory layout |
| `pygit/cli.py` | 49 | Excluded | Top-level parser, subcommand registry, exit codes |
| Package boilerplate & exports | 67 | Excluded | `__init__.py`, `__main__.py`, package re-exports |
| **Total Core + Judgment** | **3,109** | | |
| **Total Production Code** | **4,083** | | |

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
        GC["Mark & Sweep Garbage Collector<br/>(pygit/core/gc.py)"]
    end

    subgraph AlgoCore["3. Algorithmic Core (pygit/algo/)"]
        Myers["Myers $O(ND)$ Greedy Diff SES<br/>(pygit/algo/diff.py)"]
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

### Branch Management (`branch`)
```bash
# List all branches (active branch marked with *)
pygit branch

# Create a new branch
pygit branch feature-auth

# Delete a branch (with safety check against deleting active branch)
pygit branch -d feature-auth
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
```

### Inspecting Commit Logs (`log`)
```bash
# Standard multi-line commit log
pygit log

# One-line compact log
pygit log --oneline

# Limit number of commits
pygit log -n 5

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
Objects reachable from any ref, from HEAD or from the index (all stages, so staged but uncommitted files are kept) are never removed.

---

## Testing & Verification

PyGit contains an extensive, multi-layered automated test suite ensuring byte-level Git compatibility, algorithmic correctness, and failure resilience.

### Running the Tests
```bash
pytest                      # the full suite, about a minute
pytest -m performance       # performance tests (deselected by default)
mutmut run && mutmut results   # mutation testing, about 10 minutes
```

### Test Suite Structure

- **Unit Tests (`tests/unit/`)**: Fast, isolated tests covering index binary packing, Merkle tree building, commit parsing, lockfiles, and commands:
  ```bash
  pytest tests/unit/ -v
  ```
- **Cross-Validation Compat Tests (`tests/compat/`)**: Native git is the oracle: byte compatibility (`git fsck --strict`, `ls-files --stage`) and differential tests that run the same command with git and pygit and compare exit code, output and resulting state (`add`, `checkout`, `branch`, `merge`, `merge-file`, `merge-base`, `diff`, `log`, `gc`, and exit codes for an unusable or locked index):
  ```bash
  pytest tests/compat/ -v
  ```
- **Syscall Fault Injection & Crash Tests (`tests/fault/`)**: Systematic interception of `os.open`, `os.read`, `os.write`, `os.replace`, and `os.fsync` at every call of a command, simulating disk exhaustion (`ENOSPC`), I/O errors (`EIO`), and hard uncatchable `SIGKILL` (`os._exit(137)`). The trace of each command is also checked for the durability order of DD 4.1/4.2: every renamed file is fsynced before its rename, and its directory right after:
  ```bash
  pytest tests/fault/ -v
  ```
- **Property-Based Testing (`tests/property/`)**: `hypothesis` checks invariants on generated inputs (e.g. $\text{apply}(A, \text{diff}(A, B)) == B$; merge bases equal a naive definition-based oracle on 100–150 commit DAGs; the index equals a plain reference model after any sequence of operations):
  ```bash
  pytest tests/property/ -v
  ```
- **Performance Tests (`tests/performance/`, DD Section 6.5)**: the DD's scenarios (add and commit of 2,000 files, Myers diff of a 1 MB file, `merge3` of 10,000 lines, merge base in a 5,000-commit DAG, reading 1,000 objects) plus an index of 50,000 entries. Each has a time budget several times the measured time, and checks its result against an oracle that does not depend on the code under test (git's tree SHA, `git merge-file`, the known fork point). A **scaling** check times every linear step at input size $n$ and $2n$: the ratio must stay below 2.5, which a quadratic step (ratio near 4) does not. Deselected by default (`-m performance` runs them).
- **Mutation Testing (DD Section 6.4)**: `mutmut` mutates `algo/`, `storage/objects.py` and `storage/lockfile.py` (configured in `pyproject.toml`) and runs the tests that cover each mutated function. The DD's target is a mutation score of at least 85%, with surviving mutants reviewed by hand. Under mutmut, `tests/conftest.py` caps each test process at 2 GB of address space (enforced on Linux), so a mutant that loops while allocating fails with `MemoryError` instead of exhausting the machine's memory.

### Results at a Given Commit

Measured on 2026-12-03 at the commit that follows `4c500fb`, the one that added these numbers (Linux, Python 3.12, 22 CPU cores). They are a record of that run, not a guarantee for later commits: re-run the commands above to check.

**Tests.** 853 passed in the default run: 516 unit, 297 compat, 24 fault, 16 property; plus 12 performance tests, all passed.

**Mutation testing.** 1,146 mutants; 1,106 killed and 6 timed out (a timeout counts as caught: the mutant made a loop run until mutmut's limit), so 1,112 caught (97.0%). All 34 survivors are equivalent mutants: no input makes the mutated program behave differently, so no test can catch them.

| Module | Survivors | Why each one is equivalent |
| :--- | :---: | :--- |
| `algo/diff.py` | 11 | Myers loop bounds one step wider than the search can reach, and the message of an unreachable `AssertionError`; three backtrack conditions that only differ where `x == y`, which the code guarantees; `max(1, …)` in a hunk start that is never below 1; `"utf-8"` spelled `"UTF-8"` |
| `algo/merge.py` | 6 | Guards that skip an empty slice (extending by an empty slice does nothing either way); `"utf-8"` spelled `"UTF-8"` |
| `algo/graph.py` | 7 | `graph.get(sha, [])` with a different or missing default: every commit reached is a key of the graph, so the default is never used; `visited.add(None)`, which only adds work |
| `storage/objects.py` | 5 | `"ascii"` spelled `"ASCII"` (twice); a read size of 65,537 instead of 65,536 bytes; `max(null_idx, 1)` for a header that is refused either way; 33 instead of 32 bytes of a corrupt header shown in an error message |
| `storage/lockfile.py` | 5 | `is_committed` set in `__init__` (twice), which `__enter__` resets; `None` instead of `False` (both falsy); a read size of 4,097 bytes; `fd = ""` after the lock is closed, when it is not used again |

**Performance.** Whole-test times (input generation and the oracle included) against the budgets of the timed operation:

| Scenario | Budget | Whole test |
| :--- | :--- | :---: |
| `add` + `commit` of 2,000 files | add < 30 s, commit < 2 s | 4.03 s |
| Reading 1,000 objects of 8–32 KB | < 2 s | 3.22 s |
| Myers diff of 1 MB, 400 changes | < 2 s; peak memory < 150 MB | 0.09 s; 0.47 s |
| `merge3` of 10,000 lines | < 2 s | 0.11 s |
| Merge base in a 5,000-commit DAG | < 2 s | < 0.01 s |
| Index of 50,000 entries | < 2 s | 0.34 s |

Scaling ($t(2n) / t(n)$, must stay below 2.5): `Index.add` 2.09, Myers diff 2.01, `merge3` 2.02, merge base 2.10, reading objects 1.91.

---

## License

This project is licensed under the [MIT License](LICENSE).
