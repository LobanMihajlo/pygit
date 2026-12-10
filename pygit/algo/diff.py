"""
Myers Diff Algorithm Core and Unified Diff Formatter (DD Section 5.1 & 6.3).
Implements Eugene Myers' 1986 O(ND) greedy shortest-edit-script algorithm on byte streams.
"""

from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple

from pygit import names


@dataclass(frozen=True)
class Edit:
    """Represents a single atomic edit operation on a line of bytes."""
    op: Literal["equal", "insert", "delete"]
    line: bytes
    a_idx: Optional[int]  # 0-based line index in sequence A (None for insert)
    b_idx: Optional[int]  # 0-based line index in sequence B (None for delete)


@dataclass(frozen=True)
class Hunk:
    """Represents a unified diff hunk with line numbering and edits."""
    a_start: int  # 1-based start line in A
    a_count: int  # line count in A for this hunk
    b_start: int  # 1-based start line in B
    b_count: int  # line count in B for this hunk
    edits: List[Edit]
    function: bytes = b""  # the function context printed after the header (DD Section 5.1)


# git cuts the function context to 80 bytes (xdiff's func_line buffer).
FUNCTION_CONTEXT_MAX = 80


def function_line(line: bytes) -> Optional[bytes]:
    """
    The function context a line gives, or None if it gives none: git's default rule
    (xdiff's def_ff). A line counts when its first byte is an ASCII letter, '_' or '$'.
    It is cut to 80 bytes, then loses its trailing space, tab, CR and LF (git's
    isspace: a vertical tab or form feed stays), and then ends before its first byte
    that is not UTF-8 as git reads it (names.utf8_prefix_length): git prints no broken
    character, neither one the 80-byte cut split nor an invalid byte (the blanks
    before such a byte stay).
    """
    if not line or not (line[:1].isalpha() or line[:1] in (b"_", b"$")):
        return None
    line = line[:FUNCTION_CONTEXT_MAX].rstrip(b" \t\r\n")
    return line[:names.utf8_prefix_length(line)]


def is_binary(data: bytes) -> bool:
    """
    Check if byte buffer contains binary data.
    Git heuristic: scans first 8000 bytes for a null byte (NUL \x00).
    """
    return b"\x00" in data[:8000]


def split_lines(data: bytes) -> List[bytes]:
    """
    Split data into lines strictly delimited by LF (\\n), preserving trailing line terminators.
    Bare carriage returns (\\r) are treated as regular characters within a line.
    """
    if not data:
        return []
    parts = data.split(b"\n")
    if parts[-1] == b"":
        parts.pop()
        return [p + b"\n" for p in parts]
    return [p + b"\n" for p in parts[:-1]] + [parts[-1]]


def compute_numstat(edits: List[Edit]) -> Tuple[int, int]:
    """
    Compute total line additions and deletions matching 'git diff --numstat'.
    Returns:
        (additions, deletions)
    """
    additions = sum(1 for e in edits if e.op == "insert")
    deletions = sum(1 for e in edits if e.op == "delete")
    return additions, deletions


def apply_patch(a_data: bytes | List[bytes], edits: List[Edit]) -> bytes:
    """
    Apply an edit script to original content A to mathematically reconstruct B.
    Strictly verifies that:
    1. Equal and delete operations match sequence A lines and indices exactly.
    2. Insert operations contain valid b_idx and no a_idx.
    3. All lines in sequence A are consumed in order.
    Mathematical invariant: apply_patch(A, myers_diff(split_lines(A), split_lines(B))) == B.
    """
    if isinstance(a_data, list):
        a_lines = a_data
    else:
        a_lines = split_lines(a_data)
    result = bytearray()
    cursor_a = 0
    cursor_b = 0

    for edit in edits:
        if edit.op == "equal":
            if cursor_a >= len(a_lines):
                raise ValueError(f"Edit script extends beyond sequence A (cursor_a={cursor_a}, len={len(a_lines)})")
            if edit.line != a_lines[cursor_a]:
                raise ValueError(f"Equal line mismatch at index {cursor_a}: expected {a_lines[cursor_a]!r}, got {edit.line!r}")
            if edit.a_idx != cursor_a:
                raise ValueError(f"Equal edit a_idx mismatch: expected {cursor_a}, got {edit.a_idx}")
            if edit.b_idx != cursor_b:
                raise ValueError(f"Equal edit b_idx mismatch: expected {cursor_b}, got {edit.b_idx}")
            result.extend(edit.line)
            cursor_a += 1
            cursor_b += 1
        elif edit.op == "delete":
            if cursor_a >= len(a_lines):
                raise ValueError(f"Delete edit extends beyond sequence A (cursor_a={cursor_a}, len={len(a_lines)})")
            if edit.line != a_lines[cursor_a]:
                raise ValueError(f"Delete line mismatch at index {cursor_a}: expected {a_lines[cursor_a]!r}, got {edit.line!r}")
            if edit.a_idx != cursor_a:
                raise ValueError(f"Delete edit a_idx mismatch: expected {cursor_a}, got {edit.a_idx}")
            if edit.b_idx is not None:
                raise ValueError(f"Delete edit must have b_idx=None, got {edit.b_idx}")
            cursor_a += 1
        elif edit.op == "insert":
            if edit.a_idx is not None:
                raise ValueError(f"Insert edit must have a_idx=None, got {edit.a_idx}")
            if edit.b_idx != cursor_b:
                raise ValueError(f"Insert edit b_idx mismatch: expected {cursor_b}, got {edit.b_idx}")
            result.extend(edit.line)
            cursor_b += 1
        else:
            raise ValueError(f"Unknown edit operation: {edit.op}")

    if cursor_a != len(a_lines):
        raise ValueError(f"Edit script did not consume all lines of sequence A: processed {cursor_a}/{len(a_lines)}")

    return bytes(result)


def myers_diff(a: List[bytes], b: List[bytes]) -> List[Edit]:
    """
    The Shortest Edit Script (SES) from a to b: Myers' O(ND) algorithm in linear space
    (DD Section 5.1), in the steps git's xdiff takes with --minimal, so that where
    several scripts are equally short pygit chooses the one git chooses (before git
    slides a change along equal lines, which pygit does not):

    1. the common prefix and suffix are equal lines;
    2. a middle line that occurs nowhere in the other file can match nothing: it is
       changed, and left out of the search;
    3. the remaining lines are compared by _mark_changes (the middle snake, divided in
       half recursively), which marks the lines of the shortest script as changed.

    Memory is O(N + M): no step keeps the search frontier of an earlier one, so a file
    rewritten as a whole (D close to N) needs no more memory than a small change.
    """
    n, m = len(a), len(b)
    prefix = 0
    while prefix < min(n, m) and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(n, m) - prefix and a[n - 1 - suffix] == b[m - 1 - suffix]:
        suffix += 1

    # Equal lines get equal numbers, so the search compares ints, not byte strings.
    numbers: Dict[bytes, int] = {}
    num_a = [numbers.setdefault(line, len(numbers)) for line in a]
    num_b = [numbers.setdefault(line, len(numbers)) for line in b]
    # Counted over the whole file, the common prefix and suffix included, as xdiff
    # counts its lines before it trims the ends: a middle line equal to a line of the
    # other file's prefix stays in the search.
    in_a = set(num_a)
    in_b = set(num_b)

    changed_a = [False] * n
    changed_b = [False] * m
    kept_a = []  # positions in a of the middle lines that may match
    for i in range(prefix, n - suffix):
        if num_a[i] in in_b:
            kept_a.append(i)
        else:
            changed_a[i] = True
    kept_b = []
    for j in range(prefix, m - suffix):
        if num_b[j] in in_a:
            kept_b.append(j)
        else:
            changed_b[j] = True

    kept_changed_a, kept_changed_b = _mark_changes([num_a[i] for i in kept_a], [num_b[j] for j in kept_b])
    for k, i in enumerate(kept_a):
        changed_a[i] = kept_changed_a[k]
    for k, j in enumerate(kept_b):
        changed_b[j] = kept_changed_b[k]
    return _edits_from_changes(a, b, changed_a, changed_b)


def _mark_changes(a: List[int], b: List[int]) -> Tuple[List[bool], List[bool]]:
    """
    Which lines of a and b the shortest edit script changes (git's xdl_recs_cmp). A box
    (a[off1:lim1] against b[off2:lim2]) loses its equal first and last lines; a box with
    one side empty is all insertions or all deletions; any other is cut at its middle
    snake into two smaller boxes. A stack of boxes, not recursion: no depth limit.
    """
    changed_a = [False] * len(a)
    changed_b = [False] * len(b)
    boxes = [(0, len(a), 0, len(b))]
    while boxes:
        off1, lim1, off2, lim2 = boxes.pop()
        while off1 < lim1 and off2 < lim2 and a[off1] == b[off2]:
            off1 += 1
            off2 += 1
        while off1 < lim1 and off2 < lim2 and a[lim1 - 1] == b[lim2 - 1]:
            lim1 -= 1
            lim2 -= 1
        if off1 == lim1:
            changed_b[off2:lim2] = [True] * (lim2 - off2)
        elif off2 == lim2:
            changed_a[off1:lim1] = [True] * (lim1 - off1)
        else:
            i1, i2 = _middle_snake(a, off1, lim1, b, off2, lim2)
            boxes.append((i1, lim1, i2, lim2))
            boxes.append((off1, i1, off2, i2))
    return changed_a, changed_b


def _middle_snake(a: List[int], off1: int, lim1: int, b: List[int], off2: int, lim2: int) -> Tuple[int, int]:
    """
    A point (i1, i2) on a shortest path through the box that splits it in two (git's
    xdl_split, as with --minimal). A forward search from the top-left corner and a
    backward one from the bottom-right take one edit step each in turn; each keeps, per
    diagonal k = i1 - i2, only its furthest point: two arrays of N + M + 3 entries.
    The two searches meet at the middle of a shortest path. Both corners differ (the
    caller removed equal first and last lines), and neither side is empty.
    """
    dmin, dmax = off1 - lim2, lim1 - off2  # the diagonals of the box
    fmid, bmid = off1 - off2, lim1 - lim2  # the diagonals of the two corners
    odd = (fmid - bmid) & 1  # an odd distance meets during a forward step, an even one backward
    shift = 1 - dmin  # kv[d + shift] holds diagonal d, for d from dmin - 1 to dmax + 1
    kvdf = [0] * (dmax - dmin + 3)  # furthest i1 of the forward search on each diagonal
    kvdb = [0] * (dmax - dmin + 3)  # smallest i1 of the backward search on each diagonal
    kvdf[fmid + shift] = off1
    kvdb[bmid + shift] = lim1
    fmin = fmax = fmid
    bmin = bmax = bmid
    beyond = lim1 + 1  # larger than any i1: a diagonal the backward search has not reached
    while True:
        # One forward step: the diagonals reached grow by one at each end, inside the box.
        if fmin > dmin:
            fmin -= 1
            kvdf[fmin - 1 + shift] = -1
        else:
            fmin += 1
        if fmax < dmax:
            fmax += 1
            kvdf[fmax + 1 + shift] = -1
        else:
            fmax -= 1
        for d in range(fmax, fmin - 1, -2):
            if kvdf[d - 1 + shift] >= kvdf[d + 1 + shift]:
                i1 = kvdf[d - 1 + shift] + 1  # a deletion from diagonal d - 1
            else:
                i1 = kvdf[d + 1 + shift]  # an insertion from diagonal d + 1
            i2 = i1 - d
            while i1 < lim1 and i2 < lim2 and a[i1] == b[i2]:
                i1 += 1
                i2 += 1
            kvdf[d + shift] = i1
            if odd and bmin <= d <= bmax and kvdb[d + shift] <= i1:
                return i1, i2
        # One backward step, the mirror image.
        if bmin > dmin:
            bmin -= 1
            kvdb[bmin - 1 + shift] = beyond
        else:
            bmin += 1
        if bmax < dmax:
            bmax += 1
            kvdb[bmax + 1 + shift] = beyond
        else:
            bmax -= 1
        for d in range(bmax, bmin - 1, -2):
            if kvdb[d - 1 + shift] < kvdb[d + 1 + shift]:
                i1 = kvdb[d - 1 + shift]  # an insertion, from diagonal d - 1
            else:
                i1 = kvdb[d + 1 + shift] - 1  # a deletion, from diagonal d + 1
            i2 = i1 - d
            while i1 > off1 and i2 > off2 and a[i1 - 1] == b[i2 - 1]:
                i1 -= 1
                i2 -= 1
            kvdb[d + shift] = i1
            if not odd and fmin <= d <= fmax and i1 <= kvdf[d + shift]:
                return i1, i2


def _edits_from_changes(a: List[bytes], b: List[bytes], changed_a: List[bool], changed_b: List[bool]) -> List[Edit]:
    """The edit script for the marked lines: the unchanged lines of a and b pair up in
    order as equal lines; between two of them, the deletions come before the insertions
    (git prints a change as its '-' lines, then its '+' lines)."""
    edits: List[Edit] = []
    i = j = 0
    while i < len(a) or j < len(b):
        if (i < len(a) and changed_a[i]) or (j < len(b) and changed_b[j]):
            while i < len(a) and changed_a[i]:
                edits.append(Edit(op="delete", line=a[i], a_idx=i, b_idx=None))
                i += 1
            while j < len(b) and changed_b[j]:
                edits.append(Edit(op="insert", line=b[j], a_idx=None, b_idx=j))
                j += 1
        else:
            edits.append(Edit(op="equal", line=a[i], a_idx=i, b_idx=j))
            i += 1
            j += 1
    return edits


def generate_unified_hunks(
    edits: List[Edit],
    context_lines: int = 3,
) -> List[Hunk]:
    """
    Groups edits into unified diff hunks with specified context lines (default: 3).
    Adjacent hunks within 2 * context_lines are automatically merged into a single hunk.
    """
    # 1. Identify indices of all change edits (insert / delete)
    change_indices = [i for i, e in enumerate(edits) if e.op != "equal"]
    if not change_indices:
        return []

    # 2. Group into contiguous ranges with context
    groups: List[Tuple[int, int]] = []
    current_start = max(0, change_indices[0] - context_lines)
    current_end = min(len(edits), change_indices[0] + context_lines + 1)

    for idx in change_indices[1:]:
        new_start = max(0, idx - context_lines)
        new_end = min(len(edits), idx + context_lines + 1)

        # Overlapping or adjacent within context -> merge
        if new_start <= current_end:
            current_end = max(current_end, new_end)
        else:
            groups.append((current_start, current_end))
            current_start = new_start
            current_end = new_end

    groups.append((current_start, current_end))

    # 3. Build Hunk objects with 1-based start lines and counts
    hunks: List[Hunk] = []
    a_all = [e.line for e in edits if e.op != "insert"]
    function = b""
    scanned = 0  # a_all[:scanned] has been searched for a function line
    for start_idx, end_idx in groups:
        hunk_edits = edits[start_idx:end_idx]

        # Calculate a_start, a_count, b_start, b_count
        # Find 1-based line numbers from edits
        a_lines = [e for e in hunk_edits if e.op in ("equal", "delete")]
        b_lines = [e for e in hunk_edits if e.op in ("equal", "insert")]

        a_count = len(a_lines)
        b_count = len(b_lines)

        if a_lines:
            assert a_lines[0].a_idx is not None
            a_start = a_lines[0].a_idx + 1
        else:
            # Pure insertion: line in A before the insertion point
            prev_a_idx = None
            for e in reversed(edits[:start_idx]):
                if e.a_idx is not None:
                    prev_a_idx = e.a_idx
                    break
            a_start = prev_a_idx + 1 if prev_a_idx is not None else 0

        if b_lines:
            assert b_lines[0].b_idx is not None
            b_start = b_lines[0].b_idx + 1
        else:
            # Pure deletion: line in B before the deletion point
            prev_b_idx = None
            for e in reversed(edits[:start_idx]):
                if e.b_idx is not None:
                    prev_b_idx = e.b_idx
                    break
            b_start = prev_b_idx + 1 if prev_b_idx is not None else 0

        # The function context is the nearest line of A before the hunk that gives
        # one (a pure insertion follows line a_start, so that line counts). Hunks come
        # in order, so only the lines since the previous hunk need a look; if none of
        # them gives one, the previous hunk's context still is the nearest (as git does).
        before = a_start - 1 if a_count else a_start
        for i in range(before - 1, scanned - 1, -1):
            found = function_line(a_all[i])
            if found is not None:
                function = found
                break
        scanned = max(scanned, before)

        hunks.append(
            Hunk(
                a_start=a_start,
                a_count=a_count,
                b_start=b_start,
                b_count=b_count,
                edits=hunk_edits,
                function=function,
            )
        )

    return hunks


def format_hunk_header(hunk: Hunk) -> str:
    """
    Format standard Git unified hunk header:
    @@ -a_start[,a_count] +b_start[,b_count] @@[ function]
    Git rule: omits count if count == 1; the function context, if any, follows a space.
    """
    if hunk.a_count == 1:
        a_part = f"-{hunk.a_start}"
    else:
        a_part = f"-{hunk.a_start},{hunk.a_count}"

    if hunk.b_count == 1:
        b_part = f"+{hunk.b_start}"
    else:
        b_part = f"+{hunk.b_start},{hunk.b_count}"

    # function_line keeps only bytes git reads as UTF-8, so the decode cannot fail.
    function = " " + hunk.function.decode("utf-8") if hunk.function else ""
    return f"@@ {a_part} {b_part} @@{function}\n"


def format_unified_diff(
    a_path: str,
    b_path: str,
    hunks: List[Hunk],
    a_label: Optional[str] = None,
    b_label: Optional[str] = None,
) -> str:
    """
    Format complete Git-compatible unified diff string with file headers and hunks.
    Properly formats '\\ No newline at end of file' lines.
    """
    if not hunks:
        return ""

    out: List[str] = []
    src = a_label if a_label is not None else f"a/{a_path}"
    dst = b_label if b_label is not None else f"b/{b_path}"

    out.append(f"--- {src}\n")
    out.append(f"+++ {dst}\n")

    for hunk in hunks:
        out.append(format_hunk_header(hunk))
        for edit in hunk.edits:
            prefix = " " if edit.op == "equal" else ("-" if edit.op == "delete" else "+")
            line_str = edit.line.decode("utf-8", errors="surrogateescape")
            out.append(f"{prefix}{line_str}")

            # Check if line had no trailing newline
            if not edit.line.endswith(b"\n"):
                out.append("\n\\ No newline at end of file\n")

    return "".join(out)
