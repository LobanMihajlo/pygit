"""
Git object formatting, hashing, reading, and crash-safe writing.
Supports blob, tree, and commit object types.
"""

import hashlib
import os
from pathlib import Path
import re
from typing import Tuple
import zlib

from pygit.errors import PygitError
from pygit.storage.fs import atomic_write

VALID_OBJECT_TYPES = {"blob", "tree", "commit"}  # git's tag objects are out of scope
_SHA = re.compile(r"[0-9a-f]{40}")
# git's default abbreviation: the first 7 hex digits of a sha (core.abbrev).
SHORT_SHA_LENGTH = 7


def is_sha(text: str) -> bool:
    """Whether text is an object name as pygit stores it: 40 lowercase hex digits."""
    return _SHA.fullmatch(text) is not None


def short(sha: str) -> str:
    """The abbreviated sha git prints in messages, log and diff index lines."""
    return sha[:SHORT_SHA_LENGTH]
_HEADER = re.compile(rb"(blob|tree|commit) ([0-9]+)")
OBJECT_TMP_PREFIX = "tmp_obj_"  # temporary files of object writes; gc removes stale ones


class ObjectError(PygitError):
    """Base exception for object storage operations: the repository cannot be read, fatal."""
    pass


class ObjectNotFoundError(ObjectError, FileNotFoundError):
    """Raised when an object cannot be found in the repository storage."""
    pass


class CorruptObjectError(ObjectError, ValueError):
    """Raised when an object fails SHA-1 checksum or header validation."""
    pass


class ObjectReadError(ObjectError):
    """The object file exists but cannot be read: an I/O error, not corruption."""
    pass


def hash_object(obj_type: str, data: bytes) -> Tuple[str, bytes]:
    """
    Format Git object data with header and calculate its SHA-1 digest.
    
    Header format: "<type> <size>\0<content>"
    SHA-1 is calculated over the uncompressed stream.
    
    Returns:
        tuple[str, bytes]: (sha1_hex, uncompressed_payload)
    """
    if obj_type not in VALID_OBJECT_TYPES:
        raise ValueError(f"Invalid object type: '{obj_type}'. Valid types: {VALID_OBJECT_TYPES}")

    header = f"{obj_type} {len(data)}\x00".encode("ascii")
    payload = header + data
    sha1 = hashlib.sha1(payload).hexdigest()
    return sha1, payload


def get_object_path(repo_dir: Path, sha1: str) -> Path:
    """Resolve the path of an object in .pygit/objects/<2-chars>/<38-chars>."""
    if not is_sha(sha1):
        raise ValueError(f"Invalid SHA-1 '{sha1}': expected 40 lowercase hex characters")
    return Path(repo_dir) / ".pygit" / "objects" / sha1[:2] / sha1[2:]


def write_object(repo_dir: Path, obj_type: str, data: bytes) -> str:
    """
    Write a Git object to .pygit/objects using the append-only, crash-safe strategy (DD Section 4.1):
    1. Compute SHA-1 and destination path.
    2. If object already exists, refresh its mtime and return (content-addressing
       idempotency; the new mtime restarts gc's grace period).
    3. Compress the payload with zlib.
    4. atomic_write: tmp_obj_<random> in the object's subdirectory, fsync, os.replace
       to the final path, fsync the subdirectory.

    Returns:
        str: 40-character SHA-1 hex string.
    """
    sha1, payload = hash_object(obj_type, data)
    final_path = get_object_path(repo_dir, sha1)
    if final_path.is_file():
        # Freshen (DD 4.3): gc's grace period counts from the file's mtime, and the caller
        # is about to refer to this object again. An old unreachable object reused by a
        # new commit must not be pruned before the commit's ref is updated.
        try:
            os.utime(final_path)
            return sha1
        except OSError:
            pass  # the mtime cannot be updated in place: a fresh copy has a new mtime
    atomic_write(final_path, zlib.compress(payload), tmp_prefix=OBJECT_TMP_PREFIX)
    return sha1


def read_object(repo_dir: Path, sha1: str) -> Tuple[str, bytes]:
    """
    Read and decompress an object by its SHA-1 hash, verifying data integrity.

    Returns:
        tuple[str, bytes]: (object_type, object_content)
    Raises:
        ObjectNotFoundError: If the object file does not exist.
        ObjectReadError: If the file exists but cannot be read.
        CorruptObjectError: If checksum or formatting is invalid.
    """
    obj_path = get_object_path(repo_dir, sha1)
    try:
        fd = os.open(str(obj_path), os.O_RDONLY)
    except FileNotFoundError:
        raise ObjectNotFoundError(f"Object {sha1} not found at {obj_path}") from None
    except OSError as exc:
        raise ObjectReadError(f"Cannot read object {sha1}: {exc}") from exc
    try:
        chunks = []
        while chunk := os.read(fd, 65536):
            chunks.append(chunk)
    except OSError as exc:
        raise ObjectReadError(f"Cannot read object {sha1}: {exc}") from exc
    finally:
        os.close(fd)

    try:
        payload = zlib.decompress(b"".join(chunks))
    except zlib.error as exc:
        raise CorruptObjectError(f"Failed to decompress object {sha1}: {exc}") from exc

    # Verify SHA-1 integrity
    computed_sha = hashlib.sha1(payload).hexdigest()
    if computed_sha != sha1:
        raise CorruptObjectError(
            f"Object SHA-1 mismatch for {sha1}: computed {computed_sha}"
        )

    # Header: "<type> <size>\0", a known type and a decimal size. The message shows at
    # most the first 32 bytes: enough to see the header, never the whole object.
    header_bytes, nul, content = payload.partition(b"\x00")
    header = _HEADER.fullmatch(header_bytes) if nul else None
    if header is None:
        raise CorruptObjectError(f"Corrupt header in object {sha1}: {payload[:32]!r}")
    obj_type, expected_size = header.group(1).decode("ascii"), int(header.group(2))
    if len(content) != expected_size:
        raise CorruptObjectError(
            f"Object {sha1} size mismatch: header specifies {expected_size} bytes, got {len(content)}"
        )
    return obj_type, content
