# PyGit

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-standard--library--only-brightgreen.svg)](#architecture-overview)
[![Tests Passing](https://img.shields.io/badge/tests-720%20passed-success.svg)](#testing--verification)

**PyGit** is a clean-room, Git-compatible version control engine written in pure Python 3.12 using **only the Python standard library for runtime execution** (zero external runtime dependencies).

It implements the core systems algorithms of distributed version control: content-addressable Merkle storage, binary Index V2 parsing, atomic POSIX file locking, greedy $O(ND)$ Myers diff, topological commit DAG traversal, and 3-way branch merging.

---

## Progress Overview

### 1. Milestones (DD Section 7)

M1–M5 are implemented; M6 has not started.

| Milestone | Status | Description |
| :--- | :--- | :--- |
| **M1: Storage Engine** | ✅ Implemented | Content-addressable object store (blob, tree, commit), zlib compression, SHA-1 loose objects, `pygit init`; `git fsck --strict` accepts the repository. |
| **M2: Index & Commit DAG** | ✅ Implemented | Index v2 codec, Merkle tree builder, commit serialization, ref resolution (`HEAD`, branches), `pygit add`, `pygit commit`, `pygit log`. |
| **M3: Crash Resistance** | ✅ Implemented | `LockFile` (`O_EXCL`, single `os.replace` commit point, stale-lock error), syscall fault injection (`os.open/read/write/replace/fsync`), `os._exit(137)` crash tests. |
| **M4: Diff & Checkout** | ✅ Implemented | Myers $O(ND)$ diff, unified hunks (`-U3`), `--numstat`, two-tree `pygit checkout`, `pygit branch`, `pygit diff`. |
| **M5: 3-Way Merge & Graph Algorithms** | ✅ Implemented | Merge bases (LCA), line `merge3`, 3-way tree merge, multi-stage index, fast-forward, conflict markers, `merge --abort`, 2-parent merge commits. |
| **M6: Garbage Collection & Polish** | ⏳ Not started | Mark-and-sweep pruning of unreachable objects (`pygit gc`), mutation testing with `mutmut`, performance tests. |

### 2. Algorithmic Core Size

Production code is classified into **Core** (named algorithms and data formats), **Judgment** (domain orchestration) and **Excluded** (CLI adapters, boilerplate). Tests are not counted. Lines are counted like `cloc`: no blank lines, comments or docstrings.

> [!NOTE]
> **Line Count Breakdown**:
> - **Core**: 2,430 code lines across `algo/diff.py`, `algo/graph.py`, `algo/merge.py`, `core/diff.py`, `core/index.py`, `core/checkout.py`, `core/merge.py`, `core/refs.py`, `core/tree.py`, `core/commit.py`, `storage/objects.py`, `storage/lockfile.py`.
> - **Judgment**: 583 code lines across `core/log.py`, `core/commands/log.py`, `core/worktree.py`, `core/branch.py`, `core/identity.py`, `core/add.py`, `storage/fs.py`.
> - **Core + Judgment**: **3,013 code lines**.
> - **Excluded**: 808 code lines (`cli.py`, `core/commands/*` except `log.py`, `core/init.py`, package `__init__.py`/`__main__.py`).
> - **Total production code**: **3,821 code lines**.

#### Detailed Code Classification by File

| File Path | Code lines | Category | Named Algorithm / Architectural Role |
| :--- | :---: | :---: | :--- |
| `pygit/algo/diff.py` | 280 | **Core** | Myers $O(ND)$ shortest edit script with trace backtracking; prefix/suffix trimming; unified hunk grouping |
| `pygit/algo/graph.py` | 61 | **Core** | Pure commit-graph algorithms: ancestor sets, `is_ancestor`, merge bases (LCA) with minimality filter |
| `pygit/algo/merge.py` | 209 | **Core** | Three-way line merge over two Myers diffs; conflicts narrowed by a diff of ours against theirs and joined when close, like `git merge`; conflict markers (DD Section 5.3) |
| `pygit/core/diff.py` | 285 | **Core** | Tree/index/worktree comparison (stat fast path), one change type per file, binary detection, git patch and `--numstat` output, revision/path argument parsing |
| `pygit/core/index.py` | 295 | **Core** | Git index v2 binary codec (stages 0–3, padding, canonical order, SHA-1 trailer); `update_index` read-modify-write under `index.lock`; staged-change detection |
| `pygit/core/checkout.py` | 290 | **Core** | Two-tree switch planner (git's `read-tree -m` rules: carry local changes, refuse conflicts, untracked-file checks) and executor under `index.lock` |
| `pygit/core/merge.py` | 399 | **Core** | Pure 3-way tree-merge planner (file/directory, mode and type conflicts), stage 1/2/3 indexing, fast-forward as a switch, merge state, `--abort` as `reset --merge` |
| `pygit/core/refs.py` | 152 | **Core** | Ref name rules and resolution order, compare-and-swap ref/HEAD updates under `LockFile`, merge-state files |
| `pygit/core/tree.py` | 103 | **Core** | Tree codec with git canonical sort order and safe-name checks; bottom-up Merkle tree construction |
| `pygit/core/commit.py` | 211 | **Core** | Commit serialization/parsing, `commit()` orchestration, 2-parent merge commits, MERGE_HEAD validation |
| `pygit/storage/objects.py` | 72 | **Core** | Content-addressed loose object store, atomic object write, typed read errors (missing, unreadable, corrupt) |
| `pygit/storage/lockfile.py` | 73 | **Core** | Lock-file protocol (`O_EXCL`, atomic rename commit point, stale-lock error, `read_existing`) |
| `pygit/core/log.py` | 65 | **Judgment** | Loading the commit graph from storage; date-ordered history traversal; unreadable parents are errors |
| `pygit/core/commands/log.py` | 134 | **Judgment** | Log orchestration, git date formatting, full and oneline formats |
| `pygit/core/worktree.py` | 169 | **Judgment** | Worktree rules: path conversion, scanning, disk → index entry, stat-based change check with racy-git handling, materialization |
| `pygit/core/branch.py` | 72 | **Judgment** | Branch listing, creation, deletion (refuses an unmerged branch unless forced) |
| `pygit/core/identity.py` | 66 | **Judgment** | Author/committer identity and date resolution (flags, config, timezone rules) |
| `pygit/core/add.py` | 22 | **Judgment** | `add`: stat before read, stage files and deletions inside `update_index` |
| `pygit/storage/fs.py` | 55 | **Judgment** | `write_all` short-write loop, `write_file`, `atomic_write`, `fsync` helpers |
| `pygit/core/commands/branch.py` | 150 | Excluded | `BranchCommand` CLI adapter (listing, `-v`, create, delete) |
| `pygit/core/commands/merge.py` | 128 | Excluded | `MergeCommand` CLI adapter with typed `MergeOptions` |
| `pygit/core/commands/commit.py` | 110 | Excluded | `CommitCommand` CLI adapter with typed `CommitOptions` |
| `pygit/core/commands/diff.py` | 90 | Excluded | `DiffCommand` CLI adapter with typed `DiffOptions` |
| `pygit/core/commands/checkout.py` | 87 | Excluded | `CheckoutCommand` CLI adapter with typed `CheckoutOptions` |
| `pygit/core/commands/add.py` | 40 | Excluded | `AddCommand` CLI adapter with typed `AddOptions` |
| `pygit/core/commands/init.py` | 39 | Excluded | `InitCommand` CLI adapter with typed `InitOptions` |
| `pygit/core/commands/gc.py` | 22 | Excluded | `GcCommand` stub (M6) |
| `pygit/core/commands/base.py` | 15 | Excluded | `BaseCommand` abstract class for typed CLI commands |
| `pygit/core/init.py` | 12 | Excluded | Repository directory layout |
| `pygit/cli.py` | 48 | Excluded | Top-level parser, subcommand registry, exit codes |
| Package boilerplate & exports | 67 | Excluded | `__init__.py`, `__main__.py`, package re-exports |
| **Total Core + Judgment** | **3,013** | | |
| **Total Production Code** | **3,821** | | |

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

PyGit requires **Python 3.12+**. Runtime execution uses only the Python standard library. Development and testing require `pytest` and `hypothesis`.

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

PyGit commands mirror standard Git commands and operate directly on the `.pygit` directory (interoperable with `.git`).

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

---

## Testing & Verification

PyGit contains an extensive, multi-layered automated test suite ensuring byte-level Git compatibility, algorithmic correctness, and failure resilience.

### Running the Full Test Suite
```bash
pytest
```
*Current status: **720 passed in about a minute**.*

### Test Suite Structure

- **Unit Tests (`tests/unit/`)**: Fast, isolated tests covering index binary packing, Merkle tree building, commit parsing, lockfiles, and commands:
  ```bash
  pytest tests/unit/ -v
  ```
- **Cross-Validation Compat Tests (`tests/compat/`)**: Native git is the oracle: byte compatibility (`git fsck --strict`, `ls-files --stage`) and differential tests that run the same command with git and pygit and compare exit code, output and resulting state (`checkout`, `merge`, `merge-file`, `merge-base`, `diff`, `log`):
  ```bash
  pytest tests/compat/ -v
  ```
- **Syscall Fault Injection & Crash Tests (`tests/fault/`)**: Systematic interception of `os.open`, `os.read`, `os.write`, `os.replace`, and `os.fsync` at every call of a command, simulating disk exhaustion (`ENOSPC`), I/O errors (`EIO`), and hard uncatchable `SIGKILL` (`os._exit(137)`):
  ```bash
  pytest tests/fault/ -v
  ```
- **Property-Based Testing (`tests/property/`)**: `hypothesis` checks invariants on generated inputs (e.g. $\text{apply}(A, \text{diff}(A, B)) == B$; merge bases equal a naive definition-based oracle on 100–150 commit DAGs):
  ```bash
  pytest tests/property/ -v
  ```

---

## License

This project is licensed under the [MIT License](LICENSE).
