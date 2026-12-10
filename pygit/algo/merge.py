"""
Three-Way Line Merge (merge3) Algorithm.
Implements Design Document Section 5.1, Section 5.3, and Section 6.3.
Provides pure line-level 3-way merge using Myers Diff, conflict marker generation,
and binary file conflict detection.
"""

from dataclasses import dataclass
from typing import List, Optional, Tuple

from pygit import names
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
    conflict_count: int
    is_binary: bool


def extract_changes(edits: List[Edit]) -> List[Change]:
    """
    Group contiguous sequence of 'delete' and 'insert' edits from Myers diff
    into discrete Change records against the base sequence.
    """
    changes: List[Change] = []
    i = 0
    n = len(edits)
    # Base index right after the last equal line: where the next change starts. Two
    # changes always have an equal line between them (the inner loop takes every
    # insert and delete in a row), so only equal lines need to move it.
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


@dataclass(frozen=True)
class Unchanged:
    """Lines ours and theirs have in common: base lines neither side changed, or a
    change both sides made the same way."""
    lines: List[bytes]


@dataclass(frozen=True)
class Resolved:
    """A region only one side changed: that side's version is taken. The region's
    length in ours and in theirs tells where the next chunk starts in each side."""
    lines: List[bytes]
    ours_length: int
    theirs_length: int


@dataclass(frozen=True)
class Conflict:
    """A region both sides changed differently: ours and theirs versions of it."""
    ours: List[bytes]
    theirs: List[bytes]


Chunk = Unchanged | Resolved | Conflict

# Conflicts at most this many lines apart are shown as one, as git's merge does: a
# short run of common lines between two conflicts is easier to resolve inside one.
_JOIN_DISTANCE = 3


def _refine_conflict(ours: List[bytes], theirs: List[bytes]) -> List[Chunk]:
    """
    Split a conflict into the parts where ours and theirs really differ: lines both
    sides have in common (by a diff of ours against theirs) are taken as they are, so
    the conflict markers enclose only the differing lines (git's "zealous" merge).
    """
    chunks: List[Chunk] = []
    o_run: List[bytes] = []
    t_run: List[bytes] = []
    for edit in myers_diff(ours, theirs):
        if edit.op == "equal":
            if o_run or t_run:
                chunks.append(Conflict(o_run, t_run))
                o_run, t_run = [], []
            chunks.append(Unchanged([edit.line]))
        elif edit.op == "delete":
            o_run.append(edit.line)
        else:
            t_run.append(edit.line)
    if o_run or t_run:
        chunks.append(Conflict(o_run, t_run))
    return chunks


def _join_close_conflicts(chunks: List[Chunk]) -> List[Chunk]:
    """
    Join two conflicts separated only by at most _JOIN_DISTANCE common lines, as git
    does. A change taken from one side between them keeps them apart.
    """
    # Adjacent unchanged chunks are one gap.
    merged: List[Chunk] = []
    for chunk in chunks:
        if isinstance(chunk, Unchanged) and merged and isinstance(merged[-1], Unchanged):
            merged[-1] = Unchanged(merged[-1].lines + chunk.lines)
        else:
            merged.append(chunk)

    out: List[Chunk] = []
    for chunk in merged:
        if (
            isinstance(chunk, Conflict)
            and len(out) >= 2
            and isinstance(out[-1], Unchanged)
            and isinstance(out[-2], Conflict)
            and len(out[-1].lines) <= _JOIN_DISTANCE
        ):
            gap = out.pop().lines
            first = out.pop()
            chunk = Conflict(first.ours + gap + chunk.ours, first.theirs + gap + chunk.theirs)
        out.append(chunk)
    return out


def _conflict_lines(conflict: Conflict, ours_label: str, theirs_label: str, eol: bytes) -> List[bytes]:
    """The conflict between git's markers, each marker line ended with eol."""
    return [
        names.to_bytes(f"<<<<<<< {ours_label}") + eol,  # a label names a branch: any bytes
        *_ending_in_newline(conflict.ours, eol),
        b"=======" + eol,
        *_ending_in_newline(conflict.theirs, eol),
        names.to_bytes(f">>>>>>> {theirs_label}") + eol,
    ]


def _ending_in_newline(lines: List[bytes], eol: bytes) -> List[bytes]:
    """A side whose last line has no line break gets one (the markers' eol), so the
    marker after it starts a line of its own (git does the same)."""
    if lines and not lines[-1].endswith(b"\n"):
        return [*lines, eol]
    return lines


def _ends_in_crlf(lines: List[bytes], i: int) -> Optional[bool]:
    """
    Whether line i of a file ends in CRLF (git's is_eol_crlf); None when the file
    cannot tell: it is empty, or the line has no line break. The lines asked about
    (base's first line, a side's line before a conflict or its first line) lack a
    break only when they are the file's only line: a side's last line without a break
    is never followed by a conflict, which would need lines after it on that side. So
    git's rule for a last line without a break (take the line before it) never applies.
    """
    if not lines or not lines[i].endswith(b"\n"):
        return None
    return lines[i].endswith(b"\r\n")


def _marker_line_end(base: List[bytes], ours: List[bytes], ours_at: int,
                     theirs: List[bytes], theirs_at: int) -> bytes:
    """
    How the marker lines of a conflict that starts at line ours_at of ours and
    theirs_at of theirs end (DD Section 5.3; git's is_cr_needed): CRLF when ours' and
    theirs' line before the conflict (their first line, for a conflict at the start)
    do not end in LF only and base's first line ends in CRLF; LF otherwise. A file that
    cannot tell (see _ends_in_crlf) leaves the answer to the next one; base's answer
    decides.
    """
    answer = _ends_in_crlf(ours, max(ours_at - 1, 0))
    if answer is not False:
        answer = _ends_in_crlf(theirs, max(theirs_at - 1, 0))
    if answer is not False:
        answer = _ends_in_crlf(base, 0)
    return b"\r\n" if answer else b"\n"


def merge3_lines(
    base: List[bytes],
    ours: List[bytes],
    theirs: List[bytes],
    ours_label: str,
    theirs_label: str,
) -> Tuple[List[bytes], bool, int]:
    """
    Perform 3-way line merge across line sequences (DD 5.3), shaped like the line merge
    of `git merge` (xdiff's "zealous" level):
    1. diff(base, ours) and diff(base, theirs); overlapping or touching changes form one
       region. A region changed by one side, or the same way by both, is taken as is.
    2. A region both changed differently is a conflict, refined by a diff of ours against
       theirs: lines the two sides share stay outside the conflict markers.
    3. Conflicts separated by at most 3 common lines are joined into one. (`git merge-file`
       also joins conflicts apart by any number of lines without a letter or digit;
       `git merge` does not.)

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

    # Both sides differ from base (the shortcuts above), so both diffs have changes.
    all_ranges: List[Tuple[int, int]] = []
    for c in changes_o:
        all_ranges.append((c.base_start, c.base_end))
    for c in changes_t:
        all_ranges.append((c.base_start, c.base_end))
    all_ranges.sort()  # by start, then end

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

    # 1. Each region becomes a chunk: taken cleanly from one side (or both), or a conflict.
    chunks: List[Chunk] = []
    curr_base_idx = 0
    for reg_s, reg_e in merged_regions:
        if reg_s > curr_base_idx:
            chunks.append(Unchanged(base[curr_base_idx:reg_s]))

        base_slice = base[reg_s:reg_e]
        o_ch = [c for c in changes_o if not (c.base_end < reg_s or c.base_start > reg_e)]
        t_ch = [c for c in changes_t if not (c.base_end < reg_s or c.base_start > reg_e)]
        o_content = _apply_changes_to_slice(base_slice, reg_s, o_ch)
        t_content = _apply_changes_to_slice(base_slice, reg_s, t_ch)

        if o_content == t_content:
            chunks.append(Unchanged(o_content))  # the same change on both sides: common text now
        elif t_content == base_slice:
            chunks.append(Resolved(o_content, len(o_content), len(t_content)))  # only ours changed
        elif o_content == base_slice:
            chunks.append(Resolved(t_content, len(o_content), len(t_content)))  # only theirs changed
        else:
            chunks.extend(_refine_conflict(o_content, t_content))
        curr_base_idx = reg_e
    if curr_base_idx < len(base):
        chunks.append(Unchanged(base[curr_base_idx:]))

    # 2. Conflicts close together become one, then everything is written out.
    out_lines: List[bytes] = []
    conflict_count = 0
    ours_at = theirs_at = 0  # where the next chunk starts in ours and in theirs
    for chunk in _join_close_conflicts(chunks):
        if isinstance(chunk, Conflict):
            conflict_count += 1
            eol = _marker_line_end(base, ours, ours_at, theirs, theirs_at)
            out_lines.extend(_conflict_lines(chunk, ours_label, theirs_label, eol))
            ours_at += len(chunk.ours)
            theirs_at += len(chunk.theirs)
        elif isinstance(chunk, Resolved):
            out_lines.extend(chunk.lines)
            ours_at += chunk.ours_length
            theirs_at += chunk.theirs_length
        else:
            out_lines.extend(chunk.lines)
            ours_at += len(chunk.lines)
            theirs_at += len(chunk.lines)
    return out_lines, conflict_count > 0, conflict_count


def merge3(
    base: bytes,
    ours: bytes,
    theirs: bytes,
    ours_label: str,
    theirs_label: str,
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
