"""
Three-Way Line Merge (merge3) Algorithm.
Implements Design Document Section 5.1, Section 5.3, and Section 6.3.
Provides pure line-level 3-way merge using Myers Diff, conflict marker generation,
and binary file conflict detection.
"""

from dataclasses import dataclass
from typing import List, Tuple

from pygit.algo.diff import Edit, is_binary, myers_diff, split_lines


@dataclass(frozen=True)
class Change:
    """Represents a contiguous block of modifications to base lines."""
    base_start: int  # 0-based start index in base lines
    base_end: int    # 0-based exclusive end index in base lines
    lines: List[bytes]


@dataclass(frozen=True)
class Merge3Result:
    """Result of a 3-way merge operation."""
    content: bytes
    is_conflict: bool
    conflict_count: int = 0
    is_binary: bool = False


def extract_changes(edits: List[Edit]) -> List[Change]:
    """
    Group contiguous sequence of 'delete' and 'insert' edits from Myers diff
    into discrete Change records against the base sequence.
    """
    changes: List[Change] = []
    i = 0
    n = len(edits)
    curr_a = 0

    while i < n:
        if edits[i].op == "equal":
            if edits[i].a_idx is not None:
                curr_a = edits[i].a_idx + 1
            i += 1
            continue

        # Found a non-equal edit (insert or delete).
        c_start = curr_a
        c_end = curr_a
        new_lines: List[bytes] = []

        while i < n and edits[i].op != "equal":
            e = edits[i]
            if e.op == "delete":
                if e.a_idx is not None:
                    c_end = e.a_idx + 1
                    curr_a = c_end
            elif e.op == "insert":
                new_lines.append(e.line)
            i += 1

        changes.append(Change(base_start=c_start, base_end=c_end, lines=new_lines))

    return changes


def _apply_changes_to_slice(base_slice: List[bytes], slice_start: int, changes: List[Change]) -> List[bytes]:
    """Apply a subset of changes to a specific base slice."""
    res: List[bytes] = []
    curr = slice_start
    for ch in changes:
        if ch.base_start > curr:
            res.extend(base_slice[curr - slice_start : ch.base_start - slice_start])
        res.extend(ch.lines)
        curr = ch.base_end

    if curr < slice_start + len(base_slice):
        res.extend(base_slice[curr - slice_start :])

    return res


def merge3_lines(
    base: List[bytes],
    ours: List[bytes],
    theirs: List[bytes],
    ours_label: str = "HEAD",
    theirs_label: str = "branch",
) -> Tuple[List[bytes], bool, int]:
    """
    Perform 3-way line merge across line sequences.

    Returns:
        (merged_lines, is_conflict, conflict_count)
    """
    # Fast-paths for identity
    if ours == theirs:
        return list(ours), False, 0
    if ours == base:
        return list(theirs), False, 0
    if theirs == base:
        return list(ours), False, 0

    diff_o = myers_diff(base, ours)
    diff_t = myers_diff(base, theirs)
    changes_o = extract_changes(diff_o)
    changes_t = extract_changes(diff_t)

    all_ranges: List[Tuple[int, int]] = []
    for c in changes_o:
        all_ranges.append((c.base_start, c.base_end))
    for c in changes_t:
        all_ranges.append((c.base_start, c.base_end))

    if not all_ranges:
        return list(base), False, 0

    all_ranges.sort(key=lambda r: (r[0], r[1]))

    # Merge touching or overlapping ranges into disjoint unified regions
    merged_regions: List[Tuple[int, int]] = []
    for r in all_ranges:
        if not merged_regions:
            merged_regions.append(r)
            continue
        last_s, last_e = merged_regions[-1]
        cur_s, cur_e = r
        if cur_s <= last_e:  # Touching or overlapping
            merged_regions[-1] = (last_s, max(last_e, cur_e))
        else:
            merged_regions.append(r)

    out_lines: List[bytes] = []
    curr_base_idx = 0
    is_conflict = False
    conflict_count = 0

    for reg_s, reg_e in merged_regions:
        # Emit untouched base lines before this region
        if reg_s > curr_base_idx:
            out_lines.extend(base[curr_base_idx:reg_s])

        base_slice = base[reg_s:reg_e]
        o_ch = [c for c in changes_o if not (c.base_end < reg_s or c.base_start > reg_e)]
        t_ch = [c for c in changes_t if not (c.base_end < reg_s or c.base_start > reg_e)]

        o_content = _apply_changes_to_slice(base_slice, reg_s, o_ch)
        t_content = _apply_changes_to_slice(base_slice, reg_s, t_ch)

        if o_content == t_content:
            # Clean merge: both sides produced identical content for this region
            out_lines.extend(o_content)
        elif o_content == base_slice:
            # Clean merge: only theirs modified this region
            out_lines.extend(t_content)
        elif t_content == base_slice:
            # Clean merge: only ours modified this region
            out_lines.extend(o_content)
        else:
            # Conflict! Both sides modified this region differently
            is_conflict = True
            conflict_count += 1
            out_lines.append(f"<<<<<<< {ours_label}\n".encode("utf-8"))
            out_lines.extend(o_content)
            if o_content and not o_content[-1].endswith(b"\n"):
                out_lines.append(b"\n")
            out_lines.append(b"=======\n")
            out_lines.extend(t_content)
            if t_content and not t_content[-1].endswith(b"\n"):
                out_lines.append(b"\n")
            out_lines.append(f">>>>>>> {theirs_label}\n".encode("utf-8"))

        curr_base_idx = reg_e

    # Emit trailing untouched base lines
    if curr_base_idx < len(base):
        out_lines.extend(base[curr_base_idx:])

    return out_lines, is_conflict, conflict_count


def merge3(
    base: bytes,
    ours: bytes,
    theirs: bytes,
    ours_label: str = "HEAD",
    theirs_label: str = "branch",
) -> Merge3Result:
    """
    Perform 3-way merge on raw byte buffers.
    Handles binary detection, newline normalization, and conflict marker emission.
    """
    # 1. Binary file detection (first 8000 bytes contain NUL byte)
    if is_binary(base) or is_binary(ours) or is_binary(theirs):
        if ours == theirs:
            return Merge3Result(content=ours, is_conflict=False, conflict_count=0, is_binary=True)
        if ours == base:
            return Merge3Result(content=theirs, is_conflict=False, conflict_count=0, is_binary=True)
        if theirs == base:
            return Merge3Result(content=ours, is_conflict=False, conflict_count=0, is_binary=True)
        # Differing binary changes: file-level conflict
        return Merge3Result(content=ours, is_conflict=True, conflict_count=1, is_binary=True)

    # 2. Text line merge
    base_lines = split_lines(base)
    ours_lines = split_lines(ours)
    theirs_lines = split_lines(theirs)

    merged_lines, is_conflict, conflict_count = merge3_lines(
        base=base_lines,
        ours=ours_lines,
        theirs=theirs_lines,
        ours_label=ours_label,
        theirs_label=theirs_label,
    )

    return Merge3Result(
        content=b"".join(merged_lines),
        is_conflict=is_conflict,
        conflict_count=conflict_count,
        is_binary=False,
    )
