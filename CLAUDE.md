# PyGit

University coursework: a local, Git-compatible VCS engine in pure Python (stdlib only at runtime).
Objects, index v2 and refs must be byte-compatible with git; the repo dir is `.pygit` and git
reads it via `git --git-dir=.pygit`.

## Ground truth

- `Design Document_ PyGit.md` is the approved spec (in Ukrainian): formats, algorithms, fault model,
  test strategy, milestones M1–M6. **Read only lines 1–330**: lines 331+ are base64 images.
  Don't edit the DD without asking. When code and DD disagree, flag it rather than silently
  picking one.
- Status: M1–M5 are implemented; **M6 (gc, mutation testing, performance tests) is not started**.
  Scope extension beyond the DD has not been agreed yet; don't add out-of-scope features unprompted.

## Course grading rules (shape every decision)

- The algorithmic core must be ≥ 3,000 code lines (counted with `cloc`; CLI, boilerplate and tests
  are excluded). The README holds the per-file Core / Judgment / Excluded classification;
  keep it accurate when files change.
- The grader injects bugs (sabotage + mutmut) and checks whether the tests catch them. Tests are
  graded on oracle strength, not count. Complex code without tests scores 0.
- The student answers for every line at the oral defense. Prefer simple, explainable code;
  explain non-obvious design choices when making them. LLM use is allowed.
- Don't put unverifiable or self-graded claims in README or docs.

## Architecture

```
pygit/cli.py              argparse dispatch → core/commands/*
pygit/core/commands/      thin CLI adapters (typed *Options dataclasses); no domain logic here
pygit/core/               domain: init, add, index, tree, commit, refs, branch, checkout, diff, merge, worktree,
                          log (reads commits: merge-base graph, log walk), identity (author, --date)
pygit/algo/               diff (Myers), merge (merge3), graph (merge base, pure)
pygit/storage/            objects (loose, zlib, SHA-1), lockfile, fs (write_all, atomic_write, fsync)
```

- Dependency rule (DD 2.3): `cli → core → (algo, storage)`. `algo` must stay pure: no I/O, no
  imports from `core`/`storage`. `storage` knows nothing about commands.
- Every state-file mutation (HEAD, refs, index) goes through `storage.lockfile.LockFile`;
  read-check-write must happen while the lock is held. Write-once merge state (MERGE_HEAD,
  MERGE_MSG) uses `storage.fs.atomic_write`, written while index.lock is held (DD 4.4). Objects are written tmp → fsync → `os.replace`
  → fsync dir (DD 4.1).
- Worktree ↔ index rules live in `core/worktree.py` (`entry_from_disk`, `is_modified`,
  `materialize_entry`). Reuse them; don't re-derive modes or stat checks elsewhere.
- Raise specific errors; don't swallow exceptions into default values or silent empty output.

## Commands

```bash
.venv/bin/python -m pytest                    # full suite (~12 s)
.venv/bin/python -m pytest tests/unit         # also: tests/compat, tests/fault, tests/property
.venv/bin/python -m pygit <cmd> ...           # run the CLI
```

## Comments

- Explanations are welcome and preferred: say why the code does what it does (the rule, the
  failure it prevents, the git behaviour it matches).
- A comment must make sense to someone with only the repository. Don't cite things that live
  outside it: plan steps ("step 4.2"), bug numbers from a review, scenario letters, dates of a
  conversation, or the git version something was checked against. Describe the behaviour
  instead. References to the DD (`DD Section 4.4`) are fine; it is in the repo.

## Testing conventions

- Layers: `unit/`, `compat/` (real git is the oracle), `fault/` (syscall fault injection, short
  writes, `os._exit(137)` crash tests), `property/` (Hypothesis). Performance and mutation are M6.
- `tests/conftest.py` autouse fixtures pin git config (`GIT_CONFIG_GLOBAL=/dev/null`) and run
  `git fsck --strict` on every test repo at teardown; tests must leave valid repos.
- Prefer comparing **full** output/state with git (`git diff`, `ls-files --stage`, `status --porcelain`)
  over substrings or summaries. Exact expected text over `in` assertions. One behaviour per test.
- Commits in tests use explicit `--author` and `--date "<epoch> +0000"` for deterministic SHAs.
- For each new rule, test it through every public entry point that relies on it, and add negative
  scenarios (invalid input, staged/dirty/untracked state, D/F swaps, symlinks, modes, detached HEAD).

## Intentional divergences from git

- checkout never silently drops a staged file. git does when the staged path clashes
  (file vs directory) with HEAD or the target; pygit keeps the file or refuses
  (tests in `tests/unit/test_checkout.py`, excluded from the git differential test).
- merge has no rename detection (not in the DD). git's merge-ort always detects renames
  (`-X no-renames` does not turn it off), so the merge differential test excludes states where a
  rename would change the outcome.
- A merge that refuses touches nothing. When git's merge strategy refuses (exit 2), git then
  restores its pre-merge state with a hard reset plus auto-stash, which can rewrite the worktree
  (even delete untracked files); the differential test compares pygit with the pre-merge state.

- pygit does not print git's "warning: ignoring broken ref <name>" when a name lookup skips a
  ref file that holds no SHA (git prints it once per lookup, so the count is an accident of
  its internals); the outcome is the same (tests in `tests/compat/test_compat_refs.py`).

## Known open issues (remove entries as they are fixed)

- pygit cannot read git's built-in empty tree (4b825dc…) when git never wrote it as an object.
- merge3 property tests only hit the early-return fast paths.
- merge3 does not shape conflict hunks like git's xdiff (moving lines both sides share out of the
  markers, re-joining conflicts <= 3 lines apart): add/add of similar files differs
  (excluded from the merge differential test until fixed).
- The syscall fault injector does not hook os.symlink/os.unlink/os.rmdir, so symlink creation and
  deletions are never failure points (covered by targeted crash tests where it matters).
