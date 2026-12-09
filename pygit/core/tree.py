"""
Git Tree object formatting, serialization, parsing, and hierarchical builder (DD Section 3.4).
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from pygit.core.index import Index, is_unsafe_name
from pygit.errors import PygitError
from pygit.storage.objects import ObjectError, get_object_path, read_object, write_object


@dataclass
class TreeEntry:
    mode: int  # 0o100644, 0o100755, 0o120000, 0o040000
    name: str  # basename (e.g. "app.py" or "src")
    sha1: str  # 40-character hex string

    @property
    def is_dir(self) -> bool:
        """Check if entry represents a subdirectory tree."""
        return (self.mode & 0o170000) == 0o040000

    def sort_key(self) -> bytes:
        """
        Canonical Git tree sort key:
        Directories are compared as if their name ends with '/' (DD Section 3.4).
        """
        suffix = "/" if self.is_dir else ""
        return (self.name + suffix).encode("utf-8")

    def to_bytes(self) -> bytes:
        """
        Serialize single entry: "<mode> <name>\0" + 20-byte raw sha.
        Mode is in octal without leading zero (e.g. '100644', '40000').
        """
        mode_str = f"{self.mode:o}"
        raw_sha = bytes.fromhex(self.sha1)
        return f"{mode_str} {self.name}\x00".encode("utf-8") + raw_sha


def serialize_tree(entries: List[TreeEntry]) -> bytes:
    """
    Sort entries using Git's canonical rule and concatenate their serialized bytes.
    """
    sorted_entries = sorted(entries, key=lambda e: e.sort_key())
    payload = bytearray()
    for entry in sorted_entries:
        payload.extend(entry.to_bytes())
    return bytes(payload)


class TreeCorruptError(ObjectError):
    """A tree object cannot be parsed, or holds an entry pygit must not write to disk."""
    pass


def parse_tree(data: bytes) -> List[TreeEntry]:
    """
    Parse raw tree object payload into a list of TreeEntry objects.
    Names must be UTF-8 (pygit's paths are text) and safe to check out.
    """
    entries: List[TreeEntry] = []
    curr = 0
    total = len(data)

    while curr < total:
        space_idx = data.find(b" ", curr)
        if space_idx == -1:
            raise TreeCorruptError(f"Corrupt tree payload: missing space at offset {curr}")
        try:
            mode = int(data[curr:space_idx].decode("ascii"), 8)
        except ValueError as exc:  # UnicodeDecodeError is a ValueError too
            raise TreeCorruptError(f"Corrupt tree payload: bad mode at offset {curr}") from exc

        null_idx = data.find(b"\x00", space_idx)
        if null_idx == -1:
            raise TreeCorruptError(f"Corrupt tree payload: missing null byte at offset {space_idx}")
        try:
            name = data[space_idx + 1 : null_idx].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise TreeCorruptError(f"Corrupt tree payload: entry name is not UTF-8 at offset {space_idx + 1}") from exc
        if is_unsafe_name(name):
            raise TreeCorruptError(f"Corrupt tree: unsafe entry name {name!r}")

        sha_start = null_idx + 1
        sha_end = sha_start + 20
        if sha_end > total:
            raise TreeCorruptError(f"Corrupt tree payload: truncated SHA-1 at offset {sha_start}")
        sha1 = data[sha_start:sha_end].hex()

        entries.append(TreeEntry(mode=mode, name=name, sha1=sha1))
        curr = sha_end

    return entries


class _TreeNode:
    """Internal helper to organize flat index paths into hierarchical directory trees."""

    def __init__(self):
        self.files: Dict[str, Tuple[int, str]] = {}  # name -> (mode, blob_sha)
        self.subdirs: Dict[str, "_TreeNode"] = {}    # name -> _TreeNode


class InvalidIndexObjectError(PygitError):
    """
    An index entry names a blob that is not in the object store (git: "invalid object",
    error, exit 1). A tree written from it would point at nothing: the commit would
    record content that cannot be read back.
    """
    exit_code = 1

    def __init__(self, mode: int, sha: str, path: str):
        super().__init__(f"invalid object {mode:06o} {sha} for '{path}'\nerror: Error building trees")


def build_tree_from_index(repo_root: Path, index: Index) -> str:
    """
    Write the tree objects for the staged (stage 0) entries; returns the root tree SHA.
    An index with conflicts cannot be written as a tree, nor one that names a missing
    blob (checked as git does: the object file exists; it is not read).
    """
    if index.has_conflicts():
        raise ValueError("Cannot write tree with unmerged index entries")
    for entry in index.entries.values():
        if not get_object_path(repo_root, entry.sha1).is_file():
            raise InvalidIndexObjectError(entry.mode, entry.sha1, entry.path)
    return write_tree(repo_root, {e.path: (e.mode, e.sha1) for e in index.entries.values()})


def write_tree(repo_root: Path, files: Dict[str, Tuple[int, str]]) -> str:
    """
    Construct hierarchical Git tree objects bottom-up from flat paths -> (mode, blob sha)
    (the inverse of flatten_tree). Writes every tree object; returns the root tree SHA.
    """
    root_node = _TreeNode()

    # 1. Populate hierarchical tree structure from the flat paths
    for path, (mode, blob_sha) in files.items():
        parts = path.split("/")
        current = root_node
        for dir_name in parts[:-1]:
            current = current.subdirs.setdefault(dir_name, _TreeNode())
        current.files[parts[-1]] = (mode, blob_sha)

    # 2. Recursively write tree objects in post-order (bottom-up)
    def write_node(node: _TreeNode) -> str:
        tree_entries: List[TreeEntry] = []

        # Recursively process subdirectories first
        for dir_name, subdir_node in node.subdirs.items():
            subdir_sha = write_node(subdir_node)
            tree_entries.append(TreeEntry(mode=0o040000, name=dir_name, sha1=subdir_sha))

        # Add files in this directory
        for file_name, (mode, blob_sha) in node.files.items():
            tree_entries.append(TreeEntry(mode=mode, name=file_name, sha1=blob_sha))

        # Serialize and write tree object
        tree_bytes = serialize_tree(tree_entries)
        return write_object(repo_root, "tree", tree_bytes)

    return write_node(root_node)


def flatten_tree(
    repo_root: Path,
    tree_sha: str,
    prefix: str = "",
) -> Dict[str, Tuple[int, str]]:
    """
    Recursively traverse a Git tree object and return a flat dictionary mapping:
        relative_path -> (mode, blob_sha)
    for all non-directory entries (blobs, symlinks, executables).

    Inverse of write_tree (DD Section 3.4).
    """
    if not tree_sha:
        return {}

    obj_type, data = read_object(repo_root, tree_sha)
    if obj_type != "tree":
        raise TreeCorruptError(f"Object {tree_sha} is a {obj_type}, expected tree")

    entries = parse_tree(data)
    result: Dict[str, Tuple[int, str]] = {}

    for entry in entries:
        current_path = f"{prefix}{entry.name}"
        if entry.is_dir:
            sub_entries = flatten_tree(repo_root, entry.sha1, prefix=f"{current_path}/")
            result.update(sub_entries)
        else:
            result[current_path] = (entry.mode, entry.sha1)

    return result

