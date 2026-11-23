# PyGit

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-standard--library--only-brightgreen.svg)](#architecture-overview)
[![Tests Passing](https://img.shields.io/badge/tests-340%20passed-success.svg)](#testing--verification)

**PyGit** is a clean-room, Git-compatible version control engine written in pure Python 3.12 using **only the Python standard library for runtime execution** (zero external runtime dependencies).

It implements the core systems algorithms of distributed version control: content-addressable Merkle storage, binary Index V2 parsing, atomic POSIX file locking, greedy $O(ND)$ Myers diff, topological commit DAG traversal, and 3-way branch merging.

---

## Progress Overview

### 1. Milestone Progress (Milestones 1–6)

```
[████████████████░░░░] 80% (M1–M4 Complete, M5 Core Complete; Polish & Testing in Progress)
```

| Milestone | Status | Description |
| :--- | :--- | :--- |
| **M1: Storage Engine** | ✅ Complete | Content-addressable object store (Blob, Tree, Commit), zlib compression, SHA-1 loose object storage, `pygit init`. Level 1–2 Git compatibility (`git fsck` code 0). |
| **M2: Index & Commit DAG** | ✅ Complete | Binary Index V2 parser & serializer, Merkle tree builder, commit formatting, ref resolution (`HEAD`, branches), `pygit add`, `pygit commit`, `pygit log`. |
| **M3: Crash Resistance** | ✅ Complete | Atomic `LockFile` (`O_EXCL`, single `os.replace` commit point, stale-lock reporting), systematic syscall fault injection (`os.read/write/replace/fsync`), SIGKILL (`os._exit(137)`) crash resistance tests. |
| **M4: Diff & Checkout Engine** | ✅ Complete | $O(ND)$ Myers diff with diagonal snakes & trimming, unified diff hunks (`-U3`), `--numstat`, property-based testing with Hypothesis, `pygit checkout`, `pygit branch`, `pygit diff`. |
| **M5: 3-Way Merge & Graph Algorithms** | 🔄 90% (Core Complete) | Topological LCA (`merge-base`), line `merge3`, 3-way tree reconciliation, multi-stage index, fast-forward, conflict markers, `--abort`, and post-conflict 2-parent commits complete. |
| **M6: Garbage Collection & Polish** | ⏳ Planned | Mark-and-sweep unreachable object pruning (`pygit gc`), mutation testing with `mutmut` ($\ge 85\%$ target), memory & runtime benchmarking. |

---

### 2. Algorithmic Core Size

Production code is classified into **Core** (named algorithms and data formats), **Judgment** (domain orchestration) and **Excluded** (CLI adapters, boilerplate). Tests are not counted.

> [!NOTE]
> **Line Count Breakdown**:
> - **Core VCS Algorithms**: 2,657 pure code lines across `algo/diff.py`, `algo/graph.py`, `algo/merge.py`, `core/diff.py`, `core/index.py`, `core/checkout.py`, `core/merge.py`, `core/refs.py`, `core/tree.py`, `core/commit.py`, `storage/objects.py`, `storage/lockfile.py`.
> - **Judgment (Orchestrators & Domain Logic)**: 421 pure code lines across `core/commands/log.py`, `core/branch.py`, `core/worktree.py`, `storage/fs.py`.
> - **Algorithmic Core + Judgment Total**: **3,078 pure code lines** (strictly excluding comments, docstrings, and blanks).
> - **Excluded (CLI Adapters & Boilerplate)**: 897 lines (`cli.py`, `commands/commit.py`, `commands/merge.py`, `commands/branch.py`, `checkout.py`, `diff.py`, `add.py`, `init.py`, `base.py`, `gc.py`, package exports).
> - **Total Production Code**: **3,975 pure code lines** (**5,567 physical code lines**).

#### Detailed Code Classification by File

> Strictly counted as pure executable code (0 comments, 0 docstrings, 0 blank lines).

| File Path | Code lines | Category | Named Algorithm / Architectural Role |
| :--- | :---: | :---: | :--- |
| `pygit/algo/diff.py` | 280 | **Core** | Myers $O(ND)$ shortest edit script with trace backtracking; prefix/suffix trimming; unified hunk grouping |
| `pygit/algo/graph.py` | 142 | **Core** | Commit DAG traversal with committer-date priority queue (`heapq`); topological sorting; BFS LCA merge-base |
| `pygit/algo/merge.py` | 151 | **Core** | Three-way line merge over two Myers diffs with conflict marker formatting (DD Section 5.3) |
| `pygit/core/diff.py` | 487 | **Core** | Worktree/index/tree comparison with stat fast path, raw bytes diffing, binary detection, git diff headers |
| `pygit/core/index.py` | 296 | **Core** | Git index v2 binary codec (multi-stage entries, padding, canonical sorting, SHA-1 trailer, atomic write via `LockFile`) |
| `pygit/core/checkout.py` | 216 | **Core** | Pre-flight conflict detection, then worktree and index synchronisation; mode & symlink restoration |
| `pygit/core/merge.py` | 427 | **Core** | Three-way tree reconciliation, blob diffing, stage 1/2/3 multi-stage indexing, fast-forward, merge orchestrator |
| `pygit/core/refs.py` | 182 | **Core** | Ref resolution; strict timezone regex; atomic compare-and-swap ref update under `LockFile` |
| `pygit/core/tree.py` | 94 | **Core** | Tree codec with git canonical sort order; bottom-up Merkle tree construction |
| `pygit/core/commit.py` | 217 | **Core** | Commit model, canonical Git serialization/parsing, domain `commit()` orchestrator and 2-parent merge commits |
| `pygit/storage/objects.py` | 90 | **Core** | Content-addressed loose object store, POSIX short-write loop (`write_all`), integrity verification |
| `pygit/storage/lockfile.py` | 75 | **Core** | Lock-file protocol (`O_EXCL`, atomic rename commit point, stale-lock error, `read_existing`) |
| `pygit/core/commands/log.py` | 126 | **Judgment** | DAG log traversal orchestration, git date formatting, oneline/full log formatting |
| `pygit/core/branch.py` | 81 | **Judgment** | Branch reference management; ref-name traversal validation rules; `resolve_commit` existence check |
| `pygit/core/worktree.py` | 174 | **Judgment** | Centralized worktree domain: path canonicalization, sub-second nanosecond stat comparison, racy git check |
| `pygit/storage/fs.py` | 40 | **Judgment** | POSIX `write_all` short-write loop, `atomic_write` / `fsync` helpers |
| `pygit/core/commands/commit.py` | 108 | Excluded | `CommitCommand` thin CLI adapter with typed `CommitOptions` |
| `pygit/core/commands/merge.py` | 112 | Excluded | `MergeCommand` thin CLI adapter with typed `MergeOptions` |
| `pygit/core/commands/branch.py` | 150 | Excluded | `BranchCommand` CLI listing, creation, deletion with typed `BranchOptions` |
| `pygit/core/commands/diff.py` | 185 | Excluded | `DiffCommand` CLI argument parsing with typed `DiffOptions` and revision disambiguation |
| `pygit/core/commands/checkout.py` | 88 | Excluded | `CheckoutCommand` CLI adapter with typed `CheckoutOptions` |
| `pygit/core/commands/add.py` | 62 | Excluded | `AddCommand` CLI adapter with typed `AddOptions` |
| `pygit/core/commands/init.py` | 46 | Excluded | `InitCommand` CLI: repository initialization with typed `InitOptions` |
| `pygit/core/commands/gc.py` | 22 | Excluded | `GcCommand` stub (M6 planned) |
| `pygit/core/commands/base.py` | 15 | Excluded | `BaseCommand` abstract class for typed CLI commands |
| `pygit/cli.py` | 44 | Excluded | Top-level CLI parser, subparser registry, `SystemExit` exception trap, process return codes |
| Package boilerplate & exports | 65 | Excluded | `__init__.py`, `__main__.py`, package re-exports |
| **Total Core + Judgment** | **3,078** | | **Pure Algorithmic & Systems Logic (0 comments, 0 docstrings, 0 blanks; 4,374 physical lines)** |
| **Total Production Code** | **3,975** | | **All Production Code (0 comments, 0 docstrings, 0 blanks; 5,567 physical lines)** |

---

## Architecture Overview

PyGit follows a four-layer architecture (DD Section 2). The dependency rule is `cli → core → (algo, storage)`; `algo` is intended to hold pure functions over in-memory data (the commit-graph loader in `algo/graph.py` still reads objects and is due to move into `core`):

```mermaid
flowchart TD
    subgraph CLI["1. CLI & Command Dispatch (pygit/core/commands/ & pygit/cli.py)"]
        Commands["pygit init | add | commit | branch | checkout | diff | log | merge | gc"]
    end

    subgraph CoreEngine["2. Core VCS Engine (pygit/core/)"]
        Index["Index V2 Parser & Binary Pack<br/>(pygit/core/index.py)"]
        MerkleTree["Tree Builder & Virtual '/' Sorting<br/>(pygit/core/tree.py)"]
        Refs["Ref Resolver & Atomic HEAD<br/>(pygit/core/refs.py)"]
        CheckoutEngine["Checkout & Tree Unpacker<br/>(pygit/core/checkout.py)"]
        DiffEngine["Working Tree & Staged Diffs<br/>(pygit/core/diff.py)"]
        CommitModel["Commit Model & Domain Orchestration<br/>(pygit/core/commit.py)"]
        MergeEngine["Three-Way Tree Merge & Staging<br/>(pygit/core/merge.py)"]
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
```

---

## Testing & Verification

PyGit contains an extensive, multi-layered automated test suite ensuring byte-level Git compatibility, algorithmic correctness, and failure resilience.

### Running the Full Test Suite
```bash
pytest
```
*Current status: **340 passed in ~10.4 seconds**.*

### Test Suite Structure

- **Unit Tests (`tests/unit/`)**: Fast, isolated tests covering index binary packing, Merkle tree building, commit parsing, lockfiles, and commands:
  ```bash
  pytest tests/unit/ -v
  ```
- **Cross-Validation Compat Tests (`tests/compat/`)**: Ground-truth validation testing PyGit data structures against native Git (`git fsck`, `git diff`, `git checkout`, `git log`):
  ```bash
  pytest tests/compat/ -v
  ```
- **Syscall Fault Injection & Crash Tests (`tests/fault/`)**: Systematic interception of `os.read`, `os.write`, `os.replace`, and `os.fsync` across failure permutations, simulating disk exhaustion (`ENOSPC`), I/O errors (`EIO`), and hard uncatchable `SIGKILL` (`os._exit(137)`):
  ```bash
  pytest tests/fault/ -v
  ```
- **Property-Based Testing (`tests/property/`)**: Formal verification using `hypothesis` proving mathematical invariants (e.g. $\text{apply}(A, \text{diff}(A, B)) == B$ across hundreds of fuzzed inputs):
  ```bash
  pytest tests/property/ -v
  ```

---

## License

This project is licensed under the [MIT License](LICENSE).
