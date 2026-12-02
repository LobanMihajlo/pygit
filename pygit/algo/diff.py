"""
Myers Diff Algorithm Core and Unified Diff Formatter (DD Section 5.1 & 6.3).
Implements Eugene Myers' 1986 O(ND) greedy shortest-edit-script algorithm on byte streams.
"""

from dataclasses import dataclass
from typing import List, Literal, Optional, Tuple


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
    Computes the Shortest Edit Script (SES) between sequences a and b
    using Eugene Myers' 1986 O(ND) Difference Algorithm.

    Includes an O(N) leading-prefix and trailing-suffix optimization to prune
    identical lines prior to the O(ND) search loop.
    """
    n = len(a)
    m = len(b)

    # 1. Prefix trimming (O(N))
    prefix_len = 0
    min_len = min(n, m)
    while prefix_len < min_len and a[prefix_len] == b[prefix_len]:
        prefix_len += 1

    # 2. Suffix trimming (O(N))
    suffix_len = 0
    max_suffix = min_len - prefix_len
    while suffix_len < max_suffix and a[n - 1 - suffix_len] == b[m - 1 - suffix_len]:
        suffix_len += 1

    # Build leading prefix edits
    prefix_edits: List[Edit] = [
        Edit(op="equal", line=a[i], a_idx=i, b_idx=i)
        for i in range(prefix_len)
    ]

    # Middle slices
    a_mid = a[prefix_len : n - suffix_len]
    b_mid = b[prefix_len : m - suffix_len]
    n_mid = len(a_mid)
    m_mid = len(b_mid)

    middle_edits: List[Edit]  # every branch below sets it

    # Handle fast paths where middle slice of A or B is empty
    if n_mid == 0 and m_mid == 0:
        middle_edits = []
    elif n_mid == 0:
        # All insertions
        middle_edits = [
            Edit(op="insert", line=b_mid[j], a_idx=None, b_idx=prefix_len + j)
            for j in range(m_mid)
        ]
    elif m_mid == 0:
        # All deletions
        middle_edits = [
            Edit(op="delete", line=a_mid[i], a_idx=prefix_len + i, b_idx=None)
            for i in range(n_mid)
        ]
    else:
        # Run O(ND) Myers core on middle slice
        middle_edits = _myers_core(a_mid, b_mid, a_offset=prefix_len, b_offset=prefix_len)

    # Build trailing suffix edits
    suffix_edits: List[Edit] = [
        Edit(
            op="equal",
            line=a[n - suffix_len + k],
            a_idx=n - suffix_len + k,
            b_idx=m - suffix_len + k,
        )
        for k in range(suffix_len)
    ]

    return prefix_edits + middle_edits + suffix_edits


def _myers_core(
    a: List[bytes],
    b: List[bytes],
    a_offset: int,
    b_offset: int,
) -> List[Edit]:
    """
    Core greedy O(ND) search on middle slices.
    a_offset and b_offset are used to assign correct absolute line indices.
    """
    n = len(a)
    m = len(b)
    max_d = n + m

    # V-array mapping diagonal k -> furthest x coordinate reached.
    # Initial state: on diagonal k=1 at x=0 (y = x - k = -1).
    v: dict[int, int] = {1: 0}
    trace: List[dict[int, int]] = []

    for d in range(max_d + 1):
        trace.append(dict(v))

        for k in range(-d, d + 1, 2):
            # Decide whether to take a vertical step (DOWN, insert) or horizontal step (RIGHT, delete).
            # Inside the band (k != -d, d) both neighbours k-1 and k+1 were set in step d-1.
            if k == -d or (k != d and v[k - 1] < v[k + 1]):
                prev_k = k + 1
                x = v[prev_k]      # Down from k+1: x is same, y increases by 1
            else:
                prev_k = k - 1
                x = v[prev_k] + 1  # Right from k-1: x increases by 1, y is same

            y = x - k

            # Snake: slide along matching diagonals for free (zero edits)
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1

            v[k] = x

            # Check if we reached (N, M)
            if x >= n and y >= m:
                return _backtrack(a, b, trace, d, k, a_offset, b_offset)

    # d = n + m edits (delete all of a, insert all of b) always reach (n, m).
    raise AssertionError("unreachable: the search ends by d = n + m")


def _backtrack(
    a: List[bytes],
    b: List[bytes],
    trace: List[dict[int, int]],
    final_d: int,
    final_k: int,
    a_offset: int,
    b_offset: int,
) -> List[Edit]:
    """
    Walks backwards from (N, M) at step final_d down to (0, 0)
    reconstructing the exact sequence of Equal, Insert, and Delete edits.
    """
    edits: List[Edit] = []
    x = len(a)
    y = len(b)
    k = final_k

    for d in range(final_d, 0, -1):
        v_prev = trace[d]

        # Determine whether we arrived from k+1 (Down/Insert) or k-1 (Right/Delete)
        if k == -d or (k != d and v_prev[k - 1] < v_prev[k + 1]):
            prev_k = k + 1
        else:
            prev_k = k - 1

        prev_x = v_prev[prev_k]
        prev_y = prev_x - prev_k

        # Collect diagonal matches (snake) taken at the end of this edit step
        while x > prev_x and y > prev_y:
            x -= 1
            y -= 1
            edits.append(
                Edit(op="equal", line=a[x], a_idx=a_offset + x, b_idx=b_offset + y)
            )

        # Collect the non-diagonal edit move itself
        if prev_k == k + 1:
            # Arrived from above via DOWN step -> Insertion from B
            y -= 1
            edits.append(
                Edit(op="insert", line=b[y], a_idx=None, b_idx=b_offset + y)
            )
        else:
            # Arrived from left via RIGHT step -> Deletion from A
            x -= 1
            edits.append(
                Edit(op="delete", line=a[x], a_idx=a_offset + x, b_idx=None)
            )

        k = prev_k

    # Any remaining leading diagonal matches before D=1
    while x > 0 and y > 0:
        x -= 1
        y -= 1
        edits.append(
            Edit(op="equal", line=a[x], a_idx=a_offset + x, b_idx=b_offset + y)
        )

    edits.reverse()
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

        hunks.append(
            Hunk(
                a_start=a_start,
                a_count=a_count,
                b_start=b_start,
                b_count=b_count,
                edits=hunk_edits,
            )
        )

    return hunks


def format_hunk_header(hunk: Hunk) -> str:
    """
    Format standard Git unified hunk header:
    @@ -a_start[,a_count] +b_start[,b_count] @@
    Git rule: omits count if count == 1.
    """
    if hunk.a_count == 1:
        a_part = f"-{hunk.a_start}"
    else:
        a_part = f"-{hunk.a_start},{hunk.a_count}"

    if hunk.b_count == 1:
        b_part = f"+{hunk.b_start}"
    else:
        b_part = f"+{hunk.b_start},{hunk.b_count}"

    return f"@@ {a_part} {b_part} @@\n"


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
