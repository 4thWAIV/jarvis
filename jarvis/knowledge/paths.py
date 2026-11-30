"""An item's path: the one key to all of its streams (UDS, one path).

A path is absolute and slash-separated: `/work/w-1.work`. Its parent is the
path up to its last slash (`/` for a top-level item), its name the last
segment, and its type the suffix of that name after the last dot (`work`);
a name with no suffix is a folder's, and its type is `FOLDER`. Folders are
implicit: an item needs no item at its parent.

One spelling per path, so two spellings never name two items: Unicode NFC,
no empty, `.` or `..` segment, no trailing slash, no control character,
at most `PATH_MAX_BYTES` in UTF-8 and `SEGMENT_MAX_BYTES` a segment.
"""
from __future__ import annotations

import unicodedata
from typing import Optional

PATH_MAX_BYTES = 1024
SEGMENT_MAX_BYTES = 255
FOLDER = "folder"
TYPE_MAX = 32


class PathError(ValueError):
    """Not an item path; the words say why."""


def problem(path) -> Optional[str]:
    """Why `path` is not an item path, or None when it is one."""
    if not isinstance(path, str):
        return "a path is text"
    if not path.startswith("/"):
        return "a path starts with /"
    if path == "/":
        return "/ is the root, not an item"
    if path.endswith("/"):
        return "a path does not end with /"
    if len(path) > PATH_MAX_BYTES or len(path.encode("utf-8")) > PATH_MAX_BYTES:
        # (A character is at least a byte: long text is refused unread.)
        return f"a path is at most {PATH_MAX_BYTES} bytes"
    if unicodedata.normalize("NFC", path) != path:
        return "a path is written in Unicode NFC"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        return "a path holds no control character"
    for segment in path[1:].split("/"):
        if segment in ("", ".", ".."):
            return "a path has no empty, . or .. segment"
        if len(segment.encode("utf-8")) > SEGMENT_MAX_BYTES:
            return f"a path segment is at most {SEGMENT_MAX_BYTES} bytes"
    return None


def check(path) -> str:
    found = problem(path)
    if found is not None:
        raise PathError(f"{found}: {path!r}"[:300])
    return path


def is_path(value) -> bool:
    return problem(value) is None


def parent(path: str) -> str:
    head = path.rsplit("/", 1)[0]
    return head or "/"


def name(path: str) -> str:
    return path.rsplit("/", 1)[1]


def type_of(path: str) -> str:
    """The type suffix of the path's name, lowercased, or `FOLDER`. A name
    that starts with its only dot (`.env`) has no suffix."""
    leaf = name(path)
    stem, dot, suffix = leaf.rpartition(".")
    if not dot or not stem or not suffix or len(suffix) > TYPE_MAX:
        return FOLDER
    return suffix.lower()


def ancestors(path: str) -> list[str]:
    """Every folder above the item, nearest the root first, `/` left out."""
    segments = path[1:].split("/")[:-1]
    return ["/" + "/".join(segments[:i]) for i in range(1, len(segments) + 1)]


def depth(path: str) -> int:
    return path.count("/")


def under_prefix(under: str) -> str:
    """The key prefix every item below the folder `under` starts with."""
    if under in ("", "/"):
        return "/"
    check(under)
    return under + "/"


def is_under(path: str, under: str) -> bool:
    return path.startswith(under_prefix(under))


# A package's evidence (workflow.yaml gather layout evidence_path): gathered
# once at the package level, `/work/<id>/packages/<package id>/evidence/`,
# or `/packages/<package id>/evidence/` for a package with no Work item. Its
# items are indexed urgently, ahead of the background build
# (vectors.build_rank), since a package's swarm waits on them.
EVIDENCE = "evidence"


def package_evidence_folder(work: Optional[str], package: str) -> str:
    """The evidence folder of one package, from its Work item's and its own
    path segments (records.segment, already made)."""
    return (f"/work/{work}/packages/{package}/{EVIDENCE}" if work
            else f"/packages/{package}/{EVIDENCE}")


# The mark step's output (`mark/<stored file>.json`) is under the evidence
# folder but is words only for the run, read back by program: its vectors
# are background work (`is_urgent_evidence`).
MARK_OUTPUT = "mark"


def _evidence_parts(path: str) -> Optional[tuple[str, list[str]]]:
    """The package's evidence folder an item is in, and the path segments
    below it; None for any other item."""
    s = path[1:].split("/")
    if len(s) >= 6 and s[0] == "work" and s[2] == "packages" and s[4] == EVIDENCE:
        return "/" + "/".join(s[:5]), s[5:]
    if len(s) >= 4 and s[0] == "packages" and s[2] == EVIDENCE:
        return "/" + "/".join(s[:3]), s[3:]
    return None


def is_package_evidence(path: str) -> bool:
    """Whether the item is in a package's evidence folder."""
    return _evidence_parts(path) is not None


def is_urgent_evidence(path: str) -> bool:
    """Whether a package's run waits for the item's vectors: in its
    evidence folder, but not the mark step's output."""
    found = _evidence_parts(path)
    return found is not None and not (len(found[1]) > 1 and found[1][0] == MARK_OUTPUT)


def evidence_folder_of(path: str) -> Optional[str]:
    """The evidence folder (one package's) an item is in, else None."""
    found = _evidence_parts(path)
    return found[0] if found else None
