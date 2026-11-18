"""
Git object formatting, hashing, reading, and crash-safe writing.
Supports blob, tree, and commit object types.
"""

import hashlib
import os
import tempfile
import zlib
from pathlib import Path
from typing import Tuple

from pygit.storage.fs import fsync_dir, fsync_file, write_all

VALID_OBJECT_TYPES = {"blob", "tree", "commit"}


class ObjectError(Exception):
    """Base exception for object storage operations."""
    pass


class ObjectNotFoundError(ObjectError, FileNotFoundError):
    """Raised when an object cannot be found in the repository storage."""
    pass


class CorruptObjectError(ObjectError, ValueError):
    """Raised when an object fails SHA-1 checksum or header validation."""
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
    if len(sha1) != 40:
        raise ValueError(f"Invalid SHA-1 length: {len(sha1)}. Expected 40 hex characters.")
    return Path(repo_dir) / ".pygit" / "objects" / sha1[:2] / sha1[2:]


def write_object(repo_dir: Path, obj_type: str, data: bytes) -> str:
    """
    Write a Git object to .pygit/objects using the append-only, crash-safe strategy (DD Section 4.1):
    1. Compute SHA-1 and destination path.
    2. If object already exists, return immediately (content-addressing idempotency).
    3. Compress the payload with zlib.
    4. Write compressed data to a temporary file in the object's subdirectory (same filesystem).
    5. fsync the temporary file.
    6. Atomically replace the temporary file to the final destination path via os.replace.
    7. fsync the subdirectory to persist the directory entry.
    
    Returns:
        str: 40-character SHA-1 hex string.
    """
    sha1, payload = hash_object(obj_type, data)
    final_path = get_object_path(repo_dir, sha1)
    
    # 2. Content-addressing idempotency
    if final_path.is_file():
        return sha1

    subdir = final_path.parent
    subdir.mkdir(parents=True, exist_ok=True)

    compressed_data = zlib.compress(payload)

    # 3. Write into tmp_obj_<random> in the same subdir
    fd, tmp_file_path = tempfile.mkstemp(prefix="tmp_obj_", dir=subdir)
    try:
        try:
            write_all(fd, compressed_data)
            # 4. fsync file
            fsync_file(fd)
        finally:
            os.close(fd)

        # 5. Atomic rename to final path
        os.replace(tmp_file_path, final_path)
        # 6. fsync directory
        fsync_dir(subdir)
    except Exception:
        if os.path.exists(tmp_file_path):
            try:
                os.unlink(tmp_file_path)
            except OSError:
                pass
        raise

    return sha1


def read_object(repo_dir: Path, sha1: str) -> Tuple[str, bytes]:
    """
    Read and decompress an object by its SHA-1 hash, verifying data integrity.
    
    Returns:
        tuple[str, bytes]: (object_type, object_content)
    Raises:
        ObjectNotFoundError: If the object file does not exist.
        CorruptObjectError: If checksum or formatting is invalid.
    """
    obj_path = get_object_path(repo_dir, sha1)
    if not obj_path.is_file():
        raise ObjectNotFoundError(f"Object {sha1} not found at {obj_path}")

    try:
        fd = os.open(str(obj_path), os.O_RDONLY)
        try:
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            compressed = b"".join(chunks)
        finally:
            os.close(fd)
        payload = zlib.decompress(compressed)
    except Exception as exc:
        raise CorruptObjectError(f"Failed to read/decompress object {sha1}: {exc}") from exc

    # Verify SHA-1 integrity
    computed_sha = hashlib.sha1(payload).hexdigest()
    if computed_sha != sha1:
        raise CorruptObjectError(
            f"Object SHA-1 mismatch for {sha1}: computed {computed_sha}"
        )

    # Parse header: "<type> <size>\0<content>"
    null_idx = payload.find(b"\x00")
    if null_idx == -1:
        raise CorruptObjectError(f"Corrupt object {sha1}: missing null-byte delimiter")

    header_bytes = payload[:null_idx]
    content = payload[null_idx + 1:]

    try:
        header_str = header_bytes.decode("ascii")
        obj_type, size_str = header_str.split(" ", 1)
        expected_size = int(size_str)
    except Exception as exc:
        raise CorruptObjectError(f"Corrupt header '{header_bytes!r}' in object {sha1}: {exc}") from exc

    if len(content) != expected_size:
        raise CorruptObjectError(
            f"Object {sha1} size mismatch: header specifies {expected_size} bytes, got {len(content)}"
        )

    return obj_type, content
