# PyGit

University coursework: a local, Git-compatible VCS engine in pure Python (stdlib only at runtime).
Objects, index v2 and refs must be byte-compatible with git; the repo dir is `.pygit` and git
reads it via `git --git-dir=.pygit`.

## Ground truth

- `Design Document_ PyGit.md` is the approved spec (in Ukrainian): formats, algorithms, fault model,
  test strategy, milestones M1–M6. **Read only the text before the first `[image1]:` line** (`grep -n '^\[image' ...`): the lines from there on are base64 images.
  Don't edit the DD without asking. When code and DD disagree, flag it rather than silently
  picking one.
- Status: M1–M6 are implemented (M6: `gc`, mutation testing, performance tests).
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

- Dependency rule (DD 2.3): `cli → core → (algo, storage)`. `algo` must stay pure: no I/O, no
  imports from `core`/`storage`. `storage` knows nothing about commands. `core/commands/` are
  thin CLI adapters with no domain logic: the parsed command line becomes one typed
  options record per mode (e.g. `ListBranches`/`CreateBranch`/`DeleteBranches`), or a
  `CommandLineError` with git's exit code; no flag of one mode is silently ignored in another.
  A command line argparse cannot read exits with `BaseCommand.usage_exit_code`: 129, but 128
  for `log`, whose command line git reads with its revision parser.
- Every state-file mutation (HEAD, refs, index) goes through `storage.lockfile.LockFile`;
  read-check-write must happen while the lock is held. A command that reads HEAD and changes
  what depends on it (`commit`, `checkout`, `merge`, `merge --abort`, `branch -d`/`-f`) holds
  `refs.HeadLock` (HEAD.lock) for its whole run (DD 4.2); HEAD is written only through it.
  Locks are taken in one order: HEAD.lock, index.lock, a branch's lock. Write-once merge
  state (MERGE_HEAD, MERGE_MSG) uses `storage.fs.atomic_write`, written while index.lock is
  held (DD 4.4). Objects are written tmp → fsync → `os.replace` → fsync dir (DD 4.1).
- Worktree ↔ index rules live in `core/worktree.py` (`read_worktree_blob`, `is_modified`,
  `materialize_entry`; index entries from a stat: `IndexEntry.from_stat`). Reuse them; don't re-derive modes or stat checks elsewhere.
- Where the other shared rules live:
  - index read-modify-write: `update_index` (`core/index.py`), which holds index.lock from the
    read to the write; `commit` holds index.lock too (from reading the index and MERGE_HEAD to
    moving HEAD and clearing the merge state) without writing the index; a clean merge records
    its commit through `commit_holding_head()` under its own HEAD.lock; every command that
    reads or changes the merge state holds HEAD.lock, so the merge state never changes under a
    command that has read it;
  - two-tree switches, used by checkout and by fast-forward merges: `plan_checkout` /
    `apply_checkout_plan` (`core/checkout.py`);
  - 3-way tree merge: the pure `plan_tree_merge` in `core/merge.py`;
  - reading history from storage: `load_commit_graph` / `traverse_commits` (`core/log.py`);
    `algo/graph.py` only works on the in-memory graph.
- Raise specific errors; don't swallow exceptions into default values or silent empty output.
  Every error the user sees is a `pygit.errors.PygitError`: it carries git's exit code (128
  fatal by default, 1 for a refused operation) and its message has no `fatal:`/`error:`
  prefix (`report()` adds it). `cli.main` is the one handler; a command catches an error
  only to print something of its own (commit's "nothing to commit" status, log's texts).
  A failure after the command's change is complete (removing a lock it did not write, a
  MERGE_MSG once MERGE_HEAD is gone, a temporary file) is a warning through
  `pygit.errors.warn` naming the file that stayed, as git warns; the exit code is kept.

## Commands

```bash
.venv/bin/python -m pytest                    # full suite (~3 min)
.venv/bin/python -m pytest tests/unit         # also: tests/compat, tests/fault, tests/property
.venv/bin/python -m pytest -m performance     # DD 6.5 budgets and scaling (deselected by default)
.venv/bin/mutmut run --max-children 8 && .venv/bin/mutmut results   # mutation testing, DD 6.4 (~40 min)
.venv/bin/ruff check . && .venv/bin/mypy pygit   # lint, type check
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

- Layers: `unit/`, `compat/` (real git is the oracle), `fault/` (syscall fault injection: the
  injector replaces the fd calls and os.replace and sees every other change through an audit
  hook; each traced run checks that the injector saw every file the command changed; failure,
  short-write, Ctrl-C (exit 130, no lock left) and `os._exit(137)` kill loops at every call
  (after each death, every lock left must guard an unchanged file), and `test_contention.py`: six real processes released by
  a barrier, checking invariants, not one window; `PYGIT_CONTENTION_ROUNDS` sets the rounds),
  `property/` (Hypothesis), `performance/` (DD 6.5: a time budget and a correctness oracle per
  scenario, plus n vs 2n scaling; marked `performance`; `test_work.py` there counts the work
  instead (fsync calls, Python instructions, parent lists read: exact, so tightly bounded) and
  runs by default; its inputs and counters are in `tests/workload.py`).
- Generators: file contents come from the pieces pool in `tests/generators.py` (repeated and
  blank lines, CRLF, lone CR, NUL, non-UTF-8, no final line break); each generator has a reach
  test (`draws` with a fixed seed, `share` per feature) that fails when the generator stops
  drawing an input that matters. `tests/conftest.py` loads a Hypothesis profile with
  `print_blob=True`: keep a failure found once as an `@example`.
- Mutation testing (DD 6.4): `[tool.mutmut]` in `pyproject.toml` mutates `algo/`,
  `storage/objects.py` and `storage/lockfile.py`. `tests/conftest.py` caps each test process at
  2 GB under mutmut (Linux enforces it), so a runaway mutant fails instead of exhausting RAM.
  A surviving mutant is either killed by a new test or shown to be equivalent; don't silence
  one with `# pragma: no mutate` (it disables every mutation on that line).
- `tests/conftest.py`, when loaded, removes every `GIT_*` variable, blocks git's user and system
  config and points `HOME` at an empty directory, so neither git nor pygit reads the machine's
  settings (test modules may copy `os.environ` at import time). At teardown every `.pygit`
  under `tmp_path` (and in the cwd) must pass `check_repository`: `git fsck --strict`, an index
  pygit accepts, no file/directory clash. A test that breaks a repo on purpose is marked
  `leaves_a_broken_repository`; repos built in a `TemporaryDirectory` are checked explicitly
  through the `repository_check` fixture.
- Prefer comparing **full** output/state with git (`git diff`, `ls-files --stage`, `status --porcelain`)
  over substrings or summaries. Exact expected text over `in` assertions. One behaviour per test.
- Compat tests compare exit code, data output (diff, log, listings) and resulting state with git,
  never messages (errors, refusals, progress lines): pygit's wording is its own and is pinned by
  unit tests where it matters.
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
- diff has no rename detection either (DD 1.1 puts it out of scope): a moved file is a
  deletion and a new file, as `git diff --no-renames` prints it. git's `diff` detects
  renames by default, so the generated diff test compares with `--no-renames`
  (`tests/compat/test_compat_diff.py`).
- checkout and fast-forward never delete an untracked symlink in the way. When a tracked d/x
  must be written but d is now a symlink pointing nowhere, git deletes the link silently;
  pygit refuses (as git itself does when the link points to a directory). Test in
  `tests/unit/test_checkout.py`; excluded from the merge differential test.
- A refused `checkout -b` touches nothing. When the new branch cannot be created (a branch
  `a` exists and `a/b` is asked for, or the reverse), git switches the worktree and index
  first and only then fails (exit 128, HEAD unchanged); pygit checks before any write
  (test in `tests/unit/test_checkout.py`; the exit code is compared with git).
- `checkout --force` refuses an unreadable index (bad checksum, unsafe path, unsupported
  extension) with exit 128: pygit never guesses what the index held. git rebuilds the index
  from the target and switches. Recovery: delete `.pygit/index`, then
  `pygit checkout --force <branch>` (test in `tests/unit/test_checkout.py`).
- No built-in empty tree. git treats the empty tree (4b825dc…) as always present, so a commit
  made with git's plumbing (`git commit-tree 4b825dc…`) or a diff against it
  (`git diff 4b825dc… HEAD`) can name it without its object file; pygit reads only stored
  objects and refuses such a repository ("object not found"). pygit's own commands never need
  it (test in `tests/unit/test_storage.py`).
- A merge that refuses touches nothing. When git's merge strategy refuses (exit 2), git then
  restores its pre-merge state with a hard reset plus auto-stash, which can rewrite the worktree
  (even delete untracked files); the differential test compares pygit with the pre-merge state.
- `commit --author` takes only `Name <email>` (DD 3.4) and refuses anything else (128),
  `''` included. git, once the repository has commits, reads another value as a pattern
  and takes the author of the first matching commit (`''` matches any); pygit never guesses
  the author. The first commit, where git refuses too, is compared with git in
  `tests/compat/test_compat_cli.py`.

- The identity never comes from the system. git, when the config files lack user.name
  or user.email, takes the account's name or the host's email, or refuses ("Committer
  identity unknown"); pygit reads only `~/.pygitconfig` and `.pygit/config` (DD 3.4).
  With no identity there, `commit --author` uses the author as committer too, where git
  takes the system's or refuses (test in `tests/unit/test_commit.py`); without
  `--author`, pygit refuses (128). The config files themselves are read as git reads
  them (`tests/compat/test_compat_config.py`, `tests/compat/test_compat_commit.py`).

- No abbreviated long options (`--forc` for `--force`): git accepts a prefix that is unique
  among its own options, but pygit knows fewer options, so a prefix unique in pygit can be
  ambiguous in git (`branch --a`), where git refuses (129). pygit refuses every abbreviation
  (129) instead of acting where git refuses (test in `tests/unit/test_cli_dispatch.py`).
- `checkout <path>` does not restore paths (DD 1.1). A target that is no branch or commit
  but matches tracked files ('.', a directory, a file) is refused with exit 1 and "pygit
  checkout does not restore paths", where git restores them (exit 0); a path outside the
  repository and one matching nothing get git's answers (tests in `tests/unit/test_checkout.py`;
  excluded from the generated branch-name test in `tests/compat/test_compat_branch.py`).
- `add` refuses a nested repository (DD 1.1, 3.4): a directory below the root that holds a
  `.git` or `.pygit` is refused with exit 128, through `add .`, the directory or a file in
  it. git records a nested repository that has a commit as a gitlink (a submodule), refuses
  one without a commit (128), and adds the files of a directory whose `.git` is no
  repository (an empty directory, a `.git` file pointing nowhere). `.pygit` in any case is
  an invalid path (128) like `.git`, where git, which knows only `.git`, stages it (tests in
  `tests/unit/test_add.py`; the cases git refuses too are compared with git in
  `tests/compat/test_compat_add.py`).

- An index entry whose path has no NUL byte after it (the checksum valid) is refused as
  corrupt (128). git takes the name length from the entry's flags and reads on past the
  entry, so the path it shows holds bytes from its memory (test in
  `tests/unit/test_index.py`; the padding git does accept is compared in
  `tests/compat/test_compat_index.py`).

- `branch -d` refuses (128) when it cannot read HEAD's history, the only way it can show
  that a branch is merged. git reports the read error and decides on what it could read:
  it deleted a branch at HEAD's own commit (exit 0) and refused one whose commit was
  missing (exit 1, going on to the next name). `-D` needs no history in either (tests in
  `tests/unit/test_branch.py`).

## Known limitations (accepted; remove an entry if it is ever addressed)

- `log` shows the history of one revision, not limited to paths (DD 3.5.4): `log -- f`,
  `log f` (an existing file) and a second revision are refused (128) with that cause, where
  git limits the history or joins the histories (exit 0). Tests in `tests/unit/test_log.py`;
  the command lines git and pygit both run are compared in `tests/compat/test_compat_log.py`.
- No combined diff (DD 3.5.4): while a path is unmerged, `pygit diff` prints
  `* Unmerged path <path>` for it, git a `diff --cc` patch (test in
  `tests/compat/test_compat_merge.py`). With `--numstat` both print `0\t0\t<path>`, and
  git then a second line: the change from stage 2 ("ours") to the worktree file.
- `checkout` refuses every path with exit 1 (DD 1.1). git refuses some of them itself,
  with 128: a word before `--` that is no revision (`checkout f.txt --`: "invalid
  reference") and a path outside the repository after the target; pygit answers 1.
- `commit` takes no paths, so a `--` with none after it (`commit -m x --`) is a usage error
  (129), where git commits (0).
- `commit` prints no summary of the change (`1 file changed, 1 insertion(+)`), and
  `checkout` no list of the local changes it keeps (`M\tf.txt`); git prints both on stdout.
- No pathspec patterns (DD 3.5.4): a path with `*`, `?`, `[` or `\` is a glob to git
  (`\` escapes the next character), and one starting with `:` is magic (`:/f`, `:!f`);
  git takes every path it fits. `add` and `diff` refuse it (128, `PathspecPatternError` in
  `core/worktree.py`, `names.is_pathspec_pattern`) before reading or writing anything,
  even when a file has that very name (it is still reached through its directory or
  `add .`); `checkout` refuses it naming the cause (1); `log` refuses it as a path. A word
  git first tries as a revision (`:f.txt`) is refused as revision syntax without `--`.
  Tests in `tests/unit/test_add.py`, `tests/unit/test_diff.py`, `tests/unit/test_checkout.py`,
  `tests/unit/test_log.py`.
- A trailing `/` (DD 3.5.4): git matches `x/` only to a directory (`add f.txt/` is refused,
  `add lnk/` is beyond a symlink, `diff -- f.txt/` shows nothing); pygit reads the path
  without it (it stages f.txt, the symlink lnk, and shows f.txt's diff).
- Detached HEAD in `branch` and `branch -v` (DD 3.5.4): no `* (no branch)` row (git with a
  reflog: `* (HEAD detached at <sha>)`); only branches are listed.
- `checkout` of the current branch with the index file deleted (DD 3.5.4): git takes it for
  a first checkout and refuses (1), the branch's files being untracked in the worktree;
  pygit reads the missing index as empty, writes it so, keeps every file and exits 0 (test
  in `tests/unit/test_checkout.py`).

- Not in the DD: myers_diff does not slide a change past equal lines as git's xdiff does: for
  `0 x z` -> `x z z` git adds the second `z` after the first, pygit before it (an equally short,
  different patch). `pygit diff` then differs from `git diff`, and merge3 from git where a file
  repeats lines; the merge-file differential test generates files without repeated lines for
  this reason.
- Not in the DD: `log` decodes a message by its `encoding` header with Python's codecs,
  git with iconv, and the two differ at the edges: a codec only Python has
  (`unicode_escape`) is decoded where git prints the bytes, SHIFT_JIS 0x5C and 0x7E are
  `\` and `~` for Python and `¥` and `‾` for iconv, and a UTF-16 message git cuts at
  its first NUL is printed as bytes. The encoding tests use encodings where both agree.
- Not in the DD: terminal widths (`branch -v` padding, tabs in `log`) come from Python's
  Unicode database, git's from its own table; where their Unicode versions differ, so
  can a width (a character Python's version does not assign yet, such as U+2FFC, is
  one column for pygit and two for a newer git). The tests use assigned characters.
