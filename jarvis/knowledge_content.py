"""Content: the files in his folders, and in JARVIS's own, indexed where
they are (UDS round 2; docs/planning/knowledge-engine/plan-uds.md, "Content
stays on disk; the engine indexes it").

The engine never holds a file's bytes. For every file under a watched
folder it holds one item at the file's path: `/folders/<folder id>/<rel>`
for a registered folder, `/jarvis/<area>/<rel>` for JARVIS's own, and
`/work/<id>/<rel>` and `/packages/<package id>/<rel>` for a Work item's and
a package's files (`jarvis_roots`).
The item's data is its path entry (the file as it is: `file`, `size`,
`mtime`, `inode`, `sha256`) and what the reader found (title, format,
media type, pages, headings, notes, `state`); its content is the extracted
text and its sections, with the file's reference (`jref`). Vectors follow
in the engine.

Which files: a registered folder read under the FILES reader, on this Mac
and available, under its projects' index scope (`scope_of`: the widest of
its project links; `off` on every link keeps it out; a folder in no
project is `docs`), every entry through the folder catalog's rule
(`repo_read.sensitive_reason`), and what the ignore files say (`.gitignore`
and `.deniceignore`, `ignore_rules`; JARVIS's default one first: the
folders and run bookkeeping once hard-coded here) passed over or kept from
some stores, and JARVIS's own data folder never read from inside a registered
one. A file whose name has no suffix is not indexed: its path would name
a folder.

How changes are found, cheapest first, none ever lost:
- the watcher (`fs_watch.Watcher`, one FSEvents stream over every root)
  starts from the last event ID handled, kept in the engine's watermarks
  (`WATERMARK`) only once its batch is recorded, so FSEvents replays what
  changed while JARVIS was away; an event that says changes were dropped
  or coalesced scans that subtree;
- the backup scan (`fs_watch.scan`, stat only) compares every root with
  what the engine holds: at start, after the Mac wakes, every six hours
  (`fs_watch.ScanClock`), and over a root when it is added.

Two lanes: finding a change and writing its path entry (`state:
pending`) is cheap and never waits; reading, extracting and sectioning
(`Indexer.extract`) is the background lane, and stops while the pace
holds (`hold` and `free` on stdin from `knowledge_runtime`). A file whose
bytes did not change (same SHA-256) is not read again. What is pending is
on record, so a restart picks it up (`Indexer.pending`).

It runs as one long-lived child, `python -m jarvis.knowledge_content`,
started and paced by `knowledge_runtime.ContentScheduler`, at background
priority, never in the server process: reading and extracting is
CPU-bound Python that would hold the GIL against the voice path. It writes
its state for Diagnostics to `data_paths.data_dir()/knowledge-content.json`.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import queue
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from jarvis import closed_files, content_sections, data_paths, folder_readers, fs_watch, ignore_rules, workspace_ref
from jarvis.brain_notes import BRAIN, BRAIN_NOTES
from jarvis.knowledge import paths as item_paths
from jarvis.knowledge.uds import Caller, EngineUDS, Stream, Transaction

log = logging.getLogger("jarvis.knowledge_content")

WRITER = Caller("tim")                  # JARVIS indexes his files for him, with his rights
WATERMARK = "content"
ROOTS_EVERY_SEC = 60.0
STATE_EVERY_SEC = 5.0
SKIP_FRESH_SEC = 60.0
HEADINGS_KEPT = 50
NOTES_KEPT = 10
WRITE_BATCH = 200


def state_path() -> Path:
    return data_paths.data_dir() / "knowledge-content.json"


@dataclass(frozen=True)
class Root:
    prefix: str                  # the item path the root's files go under
    path: str                    # the folder on disk, canonical
    scope: str                   # docs or text
    trust: str                   # own (his) or untrusted (an agent's or another person's)
    folder_id: Optional[str] = None
    only: tuple = ()             # when given, the only top-level names indexed in the root
    # Logs that grow: a file is indexed only once its writer has closed it
    # (closed_files), so it is read once, whole, never while it grows.
    closed_only: bool = False
    # Files kept as their summary fields only, no text and so no vectors:
    # given the file's relative path and bytes, its fields, or None for a
    # file read as any other.
    summarise: Optional[Callable[[str, bytes], Optional[dict]]] = None
    # The prefix also holds JARVIS's records (a Work item at
    # /work/<id>/<id>.work, a package's at /packages/...): only the content
    # child's own file items (those with `file`) are written or removed
    # there, never a record at a file's path.
    shares: bool = False

    @property
    def area(self) -> str:
        return self.folder_id or self.prefix.rsplit("/", 1)[-1]


def scope_of(scopes: Iterable[str]) -> str:
    """A folder's index scope from its project links: the widest; off only
    when every link says off; docs when it is in no project."""
    found = set(scopes)
    if not found:
        return "docs"
    if "text" in found:
        return "text"
    if "docs" in found:
        return "docs"
    return "off"


def jarvis_roots() -> list[Root]:
    """JARVIS's own folders: the brain's notes (its memory, journal,
    project notes, topics and the knowledge settings note, `BRAIN`; never
    the rest of its home), the answers to agents, the packages, the files
    people sent once downloaded, the runs' output streams and the voice
    record. Needs boards live in the project folders and come with them.
    The runs' streams and the voice record grow, so each file is read once
    its writer has closed it (a run's when the run ends, a voice file when
    its half hour has and the next is made), never while it grows: nothing
    is read again and again while he talks. A voice samples file has
    nothing to search (a second's numbers): it is kept as its summary
    fields only (`voice_diagnostics.samples_summary`), with no text; the
    events files are read as text. A Work item's files (`data_paths.work_dir`)
    are under its own folder of records, `/work/<id>/`, and a package's made
    for no Work item (`data_paths.package_dir`) under `/packages/<package
    id>/`: both hold what agents and people wrote, read as text, beside
    records (`shares`)."""
    found = [Root(BRAIN, str(data_paths.brain_home()), "docs", "own", only=BRAIN_NOTES),
             Root("/jarvis/answers", str(data_paths.answers_dir()), "docs", "own"),
             Root("/jarvis/packages", str(data_paths.packages_dir()), "docs", "untrusted"),
             Root("/jarvis/received", str(data_paths.messaging_downloads_dir()), "docs", "untrusted"),
             Root("/work", str(data_paths.work_dir()), "text", "untrusted", shares=True),
             Root("/packages", str(data_paths.package_dir()), "text", "untrusted", shares=True),
             # Each run's output stream (run_store.py): JSON lines, the agent's words.
             Root("/jarvis/runs", str(data_paths.runs_dir()), "text", "untrusted", closed_only=True),
             # The voice record (voice_diagnostics.py): counts, timings and
             # the lines of text the page showed.
             Root("/jarvis/voice", str(data_paths.voice_dir()), "text", "own", closed_only=True,
                  summarise=voice_summary)]
    for r in found:
        if r.prefix in ("/jarvis/runs", "/jarvis/voice") and os.path.isdir(r.path):
            # Kept by its words, not embedded by meaning: JARVIS's own
            # .deniceignore, made where it is missing (a person's is kept).
            ignore_rules.write_own(Path(r.path), ignore_rules.BY_WORDS)
    for r in found:
        if r.prefix in ("/work", "/packages") and os.path.isdir(r.path):
            _keep_run_rules(Path(r.path), r.prefix == "/work")
    return [dataclasses.replace(r, path=os.path.realpath(r.path)) for r in found if os.path.isdir(r.path)]


def _keep_run_rules(root: Path, with_items: bool) -> None:
    """The one `.deniceignore` at the top of a package root that leaves the
    run folders' program output out of the index, made or brought current
    (a person's edit is kept), and the per-folder files JARVIS wrote in the
    run folders before it taken away, once a process."""
    ignore_rules.keep_current(root, ignore_rules.WORK_ROOT if with_items else ignore_rules.PACKAGE_ROOT,
                              past=_PAST_RUN_RULES[with_items])
    if root in _TIDIED:
        return
    _TIDIED.add(root)
    pattern = "*/packages/*/runs/*" if with_items else "*/runs/*"
    for run in root.glob(pattern):
        ignore_rules.remove_own(run, ignore_rules.RUN_FOLDER)


_TIDIED: set[Path] = set()
_PAST_RUN_RULES: dict[bool, tuple[str, ...]] = {True: (), False: ()}    # earlier texts of the root files


def voice_summary(rel: str, data: bytes) -> Optional[dict]:
    """A voice samples file's summary fields; None for the events files."""
    from jarvis import voice_diagnostics
    return voice_diagnostics.samples_summary(data) if voice_diagnostics.is_samples_file(rel) else None


def folder_roots(service=None, scopes: Optional[dict[str, list[str]]] = None) -> list[Root]:
    """Every registered folder JARVIS may read whole (the FILES reader), on
    this Mac and available, with its index scope."""
    if service is None:
        from jarvis import folder_service, folder_store
        service = folder_service.FolderService(folder_store.FolderStore(), data_paths.node_id)
    if scopes is None:
        from jarvis import project_store
        scopes = project_store.ProjectStore().index_scopes()
    out = []
    cursor = None
    while True:
        listing = service.list_folders(cursor=cursor)
        for f in listing["folders"]:
            access = f.get("access") or {}
            loc = f.get("location") or {}
            if access.get("reader") != "files" or not loc.get("local") or loc.get("availability") != "available":
                continue
            scope = scope_of(scopes.get(f["id"], ()))
            if scope == "off":
                continue
            out.append(Root(f"/folders/{f['id']}", os.path.realpath(loc["canonical_path"]), scope, "own", f["id"]))
        cursor = listing.get("next_cursor")
        if not cursor:
            return out


def all_roots() -> list[Root]:
    return jarvis_roots() + folder_roots()


def item_path(root: Root, rel: str) -> Optional[str]:
    """The item path of a file, or None when no item path can name it (a
    name with no suffix, too long a name, a character a path cannot hold)."""
    path = root.prefix + "/" + unicodedata.normalize("NFC", rel)
    if item_paths.problem(path) is not None or item_paths.type_of(path) == item_paths.FOLDER:
        return None
    return path


class Skipper:
    """What the walk passes over in one root, and what each file it keeps
    is kept for. A call is the `skip` of `fs_watch.scan`: the folder
    catalog's rule (`repo_read.sensitive_reason`, which no ignore file
    overrides), JARVIS's own data inside a registered folder, files out of
    scope or with no item path, and every path the ignore files do not keep
    for the index (`ignore_rules.Ignores`, the default file first, then
    each folder's `.gitignore` and `.deniceignore`). `stores` says which of
    the other stores keep a file (`-vectors`, `-graph`). It reads the ignore
    files as it walks, so make a new one to read them again."""

    def __init__(self, root: Root) -> None:
        self.root = root
        self.ignores = ignore_rules.for_root(root.path)
        data = os.path.realpath(data_paths.data_dir())
        self.inside = os.path.relpath(data, root.path) if root.folder_id and \
            (data + "/").startswith(root.path.rstrip("/") + "/") else None
        self.seen: dict[str, ignore_rules.Stores] = {}

    def __call__(self, rel: str, is_dir: bool) -> bool:
        from jarvis import repo_read
        root = self.root
        name = rel.rsplit("/", 1)[-1]
        if root.only and rel.split("/", 1)[0] not in root.only:
            return True
        if self.inside is not None and (rel == self.inside or rel.startswith(self.inside + "/")):
            return True
        if repo_read.sensitive_reason(Path(rel), named_dotfiles=root.folder_id is not None) is not None:
            return True
        if is_dir:
            return self.ignores.prunes(rel)
        stores = self.ignores.stores(rel)
        if not stores.index or not content_sections.in_scope(name, root.scope) or item_path(root, rel) is None:
            return True
        self.seen[rel] = stores
        return False

    def stores(self, rel: str) -> ignore_rules.Stores:
        """Which stores keep this file now."""
        held = self.seen.get(rel)
        return held if held is not None else self.ignores.stores(rel)


def skipper(root: Root) -> Skipper:
    return Skipper(root)


def wanted(root: Root, rel: str, is_dir: bool = False,
           skip: Optional[Callable[[str, bool], bool]] = None) -> bool:
    """Whether a path inside the root is indexed: none of its folders and
    not itself passed over."""
    skip = skip or skipper(root)
    parts = rel.split("/")
    return not any(skip("/".join(parts[:i]), True) for i in range(1, len(parts))) and not skip(rel, is_dir)


def read_file(root: Root, rel: str) -> tuple[bytes, os.stat_result]:
    """The file's bytes and its stat, through the folder catalog's reader
    (component by component, no link followed); at most FILE_MAX_BYTES."""
    with folder_readers.opened_file(Path(root.path), Path(rel)) as (fd, info):
        if info.st_size > content_sections.FILE_MAX_BYTES:
            return b"", info
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > content_sections.FILE_MAX_BYTES:
                break
        return b"".join(chunks), info


def store_fields(stores: ignore_rules.Stores) -> dict:
    """What an item's data says of the stores that do not keep it: no
    vectors (found by words, not by meaning) and no graph (no links, no
    code symbols). The engine reads them (`items.embedded_summary`, the
    linker); the index itself is the item being there at all."""
    return {"no_vectors": not stores.vectors, "no_graph": not stores.graph}


def _stat_fields(stat: fs_watch.Stat) -> dict:
    return {"size": stat.size, "mtime": stat.mtime_ns / 1e9, "mtime_ns": stat.mtime_ns, "inode": stat.inode}


def _is_file_item(data) -> bool:
    """An item this child wrote for a file (its path entry names the file)."""
    return isinstance((data or {}).get("file"), str)


def _known_stat(data: dict) -> Optional[fs_watch.Stat]:
    try:
        return fs_watch.Stat(int(data["size"]), int(data["mtime_ns"]), int(data["inode"]))
    except (KeyError, TypeError, ValueError):
        return None


@dataclass
class Counters:
    noted: int = 0
    indexed: int = 0
    unchanged: int = 0
    unreadable: int = 0
    removed: int = 0
    scans: int = 0
    last_scan_at: Optional[float] = None
    last_scan_reason: Optional[str] = None
    last_scan_sec: Optional[float] = None
    index_sec: float = 0.0
    errors: list = field(default_factory=list)

    def error(self, words: str) -> None:
        self.errors = (self.errors + [words])[-5:]


class Indexer:
    """The work, without threads: what is on disk against what the engine
    holds, one root at a time."""

    def __init__(self, uds: EngineUDS, counters: Optional[Counters] = None) -> None:
        self.uds = uds
        self.counters = counters or Counters()
        self._skips: dict[str, tuple[float, Callable[[str, bool], bool]]] = {}

    def skip_of(self, root: Root, fresh: bool = False) -> Callable[[str, bool], bool]:
        """The root's skip rule, made again (git asked again) at most every
        `SKIP_FRESH_SEC`, or at once for a scan."""
        held = self._skips.get(root.prefix)
        if fresh or held is None or time.monotonic() - held[0] > SKIP_FRESH_SEC:
            held = (time.monotonic(), skipper(root))
            self._skips[root.prefix] = held
        return held[1]

    # -- what the engine holds --------------------------------------------------
    def known(self, root: Root, under: str = "") -> dict[str, dict]:
        """Every item under the root (or a subtree of it), by its file's
        relative path: its data."""
        prefix = root.prefix + ("/" + unicodedata.normalize("NFC", under) if under else "")
        out = {}
        for item in self.uds.scan(WRITER, prefix, streams={Stream.DATA}, limit=1000):
            rel = (item.data or {}).get("file")
            if isinstance(rel, str):
                out[rel] = {**item.data, "_path": item.path, "_version": item.version}
        return out

    def pending(self, root: Root) -> list[str]:
        return [i.data["file"] for i in self.uds.scan(WRITER, root.prefix, where=[["state", "=", "pending"]],
                                                       streams={Stream.DATA}, limit=1000)
                if isinstance((i.data or {}).get("file"), str)]

    # -- the cheap lane: path entries -------------------------------------------
    def note(self, root: Root, rel: str, stat: fs_watch.Stat, held: Optional[dict] = None,
             tx: Optional[Transaction] = None) -> bool:
        """The file as it is now, recorded at once as its path entry (`state:
        pending` until it is read again). Whether it waits to be read: a
        file already recorded as it is now is not written again (pending,
        it still waits; else it was read), so an event and a scan for one
        change never put a file read meanwhile back to pending."""
        path = item_path(root, rel)
        if path is None:
            return False
        if held is not None and _known_stat(held) == stat:
            return held.get("state") == "pending"
        flags = store_fields(self.skip_of(root).stores(rel))
        if held is None and root.shares and self._record_at(path):
            return False
        own = tx is None
        tx = tx if tx is not None else Transaction()
        if held is None:
            tx.put(path, {"file": rel, "source": root.area, "trust": root.trust, "state": "pending",
                          **_stat_fields(stat), **flags}, content=None)
        else:
            tx.merge(path, {**_stat_fields(stat), "state": "pending", **flags})
        if own:
            self.uds.transaction(WRITER, tx, change="file changed", summary=rel[:200])
        self.counters.noted += 1
        return True

    def _record_at(self, path: str) -> bool:
        """Whether a record that is no file item of this child is at `path`."""
        item = self.uds.get(WRITER, path, {Stream.DATA})
        return item is not None and not _is_file_item(item.data)

    def remove(self, root: Root, rels: Iterable[str]) -> int:
        paths = [p for p in (item_path(root, r) for r in rels) if p]
        for i in range(0, len(paths), WRITE_BATCH):
            tx = Transaction()
            for p in paths[i:i + WRITE_BATCH]:
                tx.delete(p)
            self.uds.transaction(WRITER, tx, change="file gone")
        self.counters.removed += len(paths)
        return len(paths)

    def scan(self, root: Root, under: str = "", budget_sec: Optional[float] = None,
             reason: str = "scan") -> list[str]:
        """The backup scan of a root (or a subtree): stat only. New and
        changed files get their path entries now; files gone (or now passed
        over) leave the engine. The files to read are returned."""
        started = time.monotonic()
        held = self.known(root, under)
        skip = self.skip_of(root, fresh=True)
        if under and not wanted(root, under, is_dir=True, skip=skip):
            self.remove(root, list(held))          # a subtree passed over holds nothing
            return []
        known = {rel: s for rel, s in ((rel, _known_stat(d)) for rel, d in held.items()) if s is not None}
        found = fs_watch.scan(root.path, known, under=under, skip=skip, budget_sec=budget_sec)
        todo: list[str] = []
        changed = list(found.added) + list(found.changed)
        for i in range(0, len(changed), WRITE_BATCH):
            tx = Transaction()
            for rel in changed[i:i + WRITE_BATCH]:
                full = os.path.join(root.path, rel)
                if root.closed_only and not closed_files.closed(full):
                    continue                   # still being written: read once closed
                stat = fs_watch.stat_of(full)
                if stat is not None and self.note(root, rel, stat, held.get(rel), tx):
                    todo.append(rel)
            if tx.writes:
                self.uds.transaction(WRITER, tx, change="files changed", summary=f"{root.prefix} {reason}")
        self.restore_stores(root, held, skip, set(changed) | set(found.removed))
        if found.complete:
            gone = list(found.removed) + [rel for rel in held if rel not in known]
            self.remove(root, gone)
        todo += [rel for rel, d in held.items() if d.get("state") == "pending" and rel not in todo
                 and rel not in found.removed]
        c = self.counters
        c.scans += 1
        c.last_scan_at, c.last_scan_reason = time.time(), reason
        c.last_scan_sec = round(time.monotonic() - started, 3)
        return todo

    def restore_stores(self, root: Root, held: dict[str, dict], skip: "Skipper", except_: set) -> int:
        """A file kept as it was whose ignore files now keep it from the
        vectors or the graph (or no longer do) says so in its data, at
        once: the engine takes its vectors or its links away, or builds
        them. Nothing is read again. The files changed."""
        todo = []
        for rel, data in held.items():
            stores = skip.seen.get(rel)
            if stores is None or rel in except_:
                continue
            flags = store_fields(stores)
            if any(bool(data.get(k)) != v for k, v in flags.items()):
                todo.append((rel, flags))
        for i in range(0, len(todo), WRITE_BATCH):
            tx = Transaction()
            for rel, flags in todo[i:i + WRITE_BATCH]:
                path = item_path(root, rel)
                if path is not None:
                    tx.merge(path, flags)
            if tx.writes:
                self.uds.transaction(WRITER, tx, change="ignore files changed", summary=root.prefix)
        return len(todo)

    def changed(self, root: Root, rel: str) -> Optional[str]:
        """One path an event named: its path entry now. The relative path
        to read, or None (gone, passed over, unchanged)."""
        full = os.path.join(root.path, rel)
        path = item_path(root, rel)
        stat = fs_watch.stat_of(full)
        if stat is None or path is None or not wanted(root, rel, skip=self.skip_of(root)):
            if path is not None and _is_file_item(
                    getattr(self.uds.get(WRITER, path, {Stream.DATA}), "data", None)):
                self.remove(root, [rel])
            return None
        if root.closed_only and not closed_files.closed(full):
            return None                        # still being written: read once closed
        item = self.uds.get(WRITER, path, {Stream.DATA})
        if item is not None and not _is_file_item(item.data):
            return None                        # a record at this path, never a file's
        held = None if item is None else {**(item.data or {}), "_version": item.version}
        return rel if self.note(root, rel, stat, held) or (held or {}).get("state") == "pending" else None

    # -- the background lane: reading ------------------------------------------------
    def extract(self, root: Root, rel: str) -> str:
        """Read one file and write its data and content in one write: the
        text and sections its reader gives, or why it has none. A file whose
        bytes have not changed is only marked indexed again."""
        path = item_path(root, rel)
        if path is None:
            return "skipped"
        started = time.monotonic()
        item = self.uds.get(WRITER, path, {Stream.DATA})
        held = (item.data or {}) if item is not None else {}
        if held.get("state") not in (None, "pending") and \
                _known_stat(held) == fs_watch.stat_of(os.path.join(root.path, rel)):
            # Wanted twice (a scan and an event for one change) and read
            # already: nothing to read again.
            return "current"
        try:
            data, info = read_file(root, rel)
        except (folder_readers.FolderError, OSError):
            if item is not None:
                self.remove(root, [rel])
            return "gone"
        if root.closed_only and not closed_files.is_closed(info.st_mode):
            return "open"                      # reopened meanwhile: read once closed again
        import hashlib
        stat = fs_watch.Stat(info.st_size, info.st_mtime_ns, info.st_ino)
        sha = hashlib.sha256(data).hexdigest()
        flags = store_fields(self.skip_of(root).stores(rel))
        base = {"file": rel, "source": root.area, "trust": root.trust, **_stat_fields(stat), "sha256": sha, **flags}
        expect = item.version if item is not None else 0
        tx = Transaction()
        if held.get("sha256") == sha and ("format" in held or "reason" in held):
            tx.merge(path, {**_stat_fields(stat), "state": "unreadable" if held.get("reason") else "indexed",
                            **flags}, expect_version=expect)
            outcome = "unchanged"
        elif info.st_size > content_sections.FILE_MAX_BYTES:
            tx.put(path, {**base, "state": "unreadable", "reason": "too_large"}, content=None,
                   expect_version=expect)
            outcome = "unreadable"
        elif (summary := root.summarise(rel, data) if root.summarise else None) is not None:
            tx.put(path, {**base, "state": "indexed", "format": "summary", **summary}, content=None,
                   expect_version=expect)
            outcome = "indexed"
        else:
            found = content_sections.extract(data, rel.rsplit("/", 1)[-1], root.scope)
            if isinstance(found, content_sections.Unreadable):
                tx.put(path, {**base, "state": "unreadable", "reason": found.reason}, content=None,
                       expect_version=expect)
                outcome = "unreadable"
            else:
                fields = {**base, "state": "indexed", "title": found.title, "format": found.format,
                          "media_type": found.media_type, "headings": list(found.headings[:HEADINGS_KEPT]),
                          "notes": list(found.notes[:NOTES_KEPT])}
                if found.pages is not None:
                    fields["pages"] = found.pages
                content = {"text": found.text, "title": found.title, "format": found.format,
                           "media_type": found.media_type, "ref": self.ref(root, rel),
                           "sections": [content_sections.section_json(s) for s in found.sections]}
                tx.put(path, fields, content=content, expect_version=expect)
                outcome = "indexed"
        try:
            self.uds.transaction(WRITER, tx, change="file read", summary=rel[:200])
        except Exception as e:  # noqa: BLE001 - a newer change came meanwhile: it is read again
            from jarvis.knowledge.uds import Conflict
            if isinstance(e, Conflict):
                return "raced"
            raise
        c = self.counters
        setattr(c, outcome, getattr(c, outcome) + 1)
        c.index_sec += time.monotonic() - started
        return outcome

    @staticmethod
    def ref(root: Root, rel: str) -> str:
        """The file's reference: a registered folder's file by its folder,
        a brain note as the note it is (`note:<folder>/<name>`, what topic
        files name it by), else its place on disk."""
        if root.prefix == BRAIN and "/" in rel:
            folder, name = rel.split("/", 1)
            try:
                return workspace_ref.format(workspace_ref.ref("note", folder, name))
            except workspace_ref.RefError:
                pass
        if root.folder_id:
            try:
                return workspace_ref.format(workspace_ref.ref("folder_file", root.folder_id, rel))
            except workspace_ref.RefError:
                pass
        return "file://" + os.path.join(root.path, rel)

    def forget_root(self, prefix: str) -> int:
        """Every file item under a root that is no longer watched (a folder
        unregistered, or its scope turned off); a record there stays."""
        paths = [i.path for i in self.uds.scan(WRITER, prefix, streams={Stream.DATA}, limit=1000)
                 if _is_file_item(i.data)]
        for i in range(0, len(paths), WRITE_BATCH):
            tx = Transaction()
            for p in paths[i:i + WRITE_BATCH]:
                tx.delete(p)
            self.uds.transaction(WRITER, tx, change="folder left", summary=prefix)
        self.counters.removed += len(paths)
        return len(paths)


# Package evidence is read while the pace holds, as its meaning is already
# embedded (vectors.URGENT_THREADS): a package's run waits for its words
# (package_evidence._wait_for), so it is never left to the background lane
# (construction-drafts.md "The author's material in tiers", point 7, Tim
# 2026-12-02). Measured on job-c4cd11547bd7's mark step: the run's own read
# of mark/files/marking-labels.md.json lost its write to the watcher's rescan
# of the new mark/ folder 0.02 s later ("raced"), and the file then waited
# 530 s on the held reader. Read evidence first, with no rest, on at most
# the same two threads as the urgent vectors.
EVIDENCE_READERS = 2


def is_evidence(root: "Root", rel: str) -> bool:
    """A file of a package's evidence folder (the mark step's output too:
    its words are waited for)."""
    path = item_path(root, rel)
    return path is not None and item_paths.is_package_evidence(path)


class ContentService:
    """The watcher, the backup scans and the reading lane over every root."""

    def __init__(self, uds: EngineUDS, *, roots: Callable[[], list[Root]] = all_roots,
                 marks: Optional["Marks"] = None, latency: float = 0.3,
                 clock: Optional[fs_watch.ScanClock] = None, watch: bool = True) -> None:
        self.uds = uds
        self.counters = Counters()
        self.indexer = Indexer(uds, self.counters)
        self.roots_of = roots
        self.marks = marks or Marks(uds)
        self.latency = latency
        self.clock = clock or fs_watch.ScanClock()
        self.watch = watch and fs_watch.available()
        self.roots: list[Root] = []
        self.watcher: Optional[fs_watch.Watcher] = None
        self.events: queue.Queue = queue.Queue()
        self.todo: dict[tuple[str, str], Root] = {}
        # The keys of `todo` that are package evidence, read first and while
        # the pace holds (`is_evidence`).
        self._evidence: set[tuple[str, str]] = set()
        self._todo_cond = threading.Condition()
        self.paused = False
        self.stopping = threading.Event()
        self.handled_event_id: Optional[int] = None
        self._roots_at = 0.0
        self._threads: list[threading.Thread] = []
        self.watched_since: Optional[float] = None

    # -- the two lanes ------------------------------------------------------------
    def set_paused(self, paused: bool) -> None:
        with self._todo_cond:
            self.paused = paused
            self._todo_cond.notify_all()

    def _want(self, root: Root, rels: Iterable[str]) -> None:
        with self._todo_cond:
            for rel in rels:
                self.todo[(root.prefix, rel)] = root
                if is_evidence(root, rel):
                    self._evidence.add((root.prefix, rel))
            self._todo_cond.notify_all()

    def start(self) -> None:
        self._threads = [threading.Thread(target=self._main, name="content-main", daemon=True),
                         threading.Thread(target=self._reader, name="content-read", daemon=True)]
        self._threads += [threading.Thread(target=self._reader, args=(True,),
                                           name=f"content-evidence-{n}", daemon=True)
                          for n in range(1, EVIDENCE_READERS)]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self.stopping.set()
        with self._todo_cond:
            self._todo_cond.notify_all()
        for t in self._threads:
            t.join(timeout=10)
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None

    def _next(self, evidence_only: bool) -> Optional[tuple[tuple[str, str], "Root", bool]]:
        """The next file to read (under the lock): package evidence first,
        whatever the pace; anything else only while it is free and not on
        an evidence-only reader. None: nothing to read now."""
        for key in list(self._evidence):
            self._evidence.discard(key)
            if key in self.todo:
                return key, self.todo.pop(key), True
        if evidence_only or self.paused or not self.todo:
            return None
        key = next(iter(self.todo))
        return key, self.todo.pop(key), False

    def _reader(self, evidence_only: bool = False) -> None:
        """One reading thread: the first reads everything, held while the
        pace holds and resting to the build's share; the others
        (`evidence_only`) read package evidence alone. Evidence is read at
        normal priority with no rest (`EVIDENCE_READERS`)."""
        from jarvis.knowledge import lanes
        if not evidence_only:
            lanes.background()
        while not self.stopping.is_set():
            with self._todo_cond:
                found = self._next(evidence_only)
                while not self.stopping.is_set() and found is None:
                    self._todo_cond.wait(1.0)
                    found = self._next(evidence_only)
                if self.stopping.is_set():
                    return
            key, root, evidence = found
            began = time.thread_time()
            try:
                if evidence:
                    with lanes.foreground():
                        self.indexer.extract(root, key[1])
                else:
                    self.indexer.extract(root, key[1])
            except Exception as e:  # noqa: BLE001 - one file never stops the rest
                log.warning("reading %s/%s failed: %s", root.prefix, key[1], e)
                self.counters.error(f"{root.prefix}/{key[1]}: {type(e).__name__}")
            if not evidence:
                # The build's share of one core (lanes.BUILD_SHARE), as embedding keeps.
                self.stopping.wait(lanes.rest_for(time.thread_time() - began))

    def _main(self) -> None:
        try:
            self.refresh_roots(start=True)
        except Exception as e:  # noqa: BLE001
            log.warning("content roots: %s", e)
            self.counters.error(f"roots: {e}")
        while not self.stopping.is_set():
            try:
                self.step()
            except Exception as e:  # noqa: BLE001 - logged, tried again next time
                log.warning("content: %s", e)
                self.counters.error(f"{type(e).__name__}: {e}")
                self.stopping.wait(1.0)

    def step(self, wait: float = 0.5) -> None:
        """One turn of the main lane: the events that came, a backup scan
        when one is due, the roots again now and then."""
        try:
            batch = [self.events.get(timeout=wait)]
        except queue.Empty:
            batch = []
        while True:
            try:
                batch.append(self.events.get_nowait())
            except queue.Empty:
                break
        if batch:
            self.handle(batch)
        reason = self.clock.due()
        if reason is not None:
            self.backup_scan(reason)
        if time.monotonic() - self._roots_at >= ROOTS_EVERY_SEC:
            self.refresh_roots()

    # -- roots ------------------------------------------------------------------------
    def refresh_roots(self, start: bool = False) -> None:
        self._roots_at = time.monotonic()
        new = self.roots_of()
        old = {r.prefix: r for r in self.roots}
        now = {r.prefix: r for r in new}
        added = [r for p, r in now.items() if p not in old or old[p] != r]
        for prefix in old:
            if prefix not in now and not self._only_unavailable(prefix):
                self.indexer.forget_root(prefix)
        self.roots = new
        if start:
            mark = self.marks.read()
            since = mark.get("event_id") if mark.get("roots") == sorted(now) else None
            if self.watch:
                self.watcher = fs_watch.Watcher([r.path for r in new], self._on_events, since=since,
                                                latency=self.latency)
                self.watcher.start()
                self.watched_since = time.time()
            for r in new:
                self._want(r, self.indexer.pending(r))
            self._save_mark()
            return
        if added or len(now) != len(old):
            if self.watcher is not None:
                self.watcher.restart([r.path for r in new])
            for r in added:
                self._want(r, self.indexer.scan(r, reason="added"))
            self._save_mark()

    def _only_unavailable(self, prefix: str) -> bool:
        """A registered folder that is only unavailable now (a drive away)
        keeps its items; one unregistered or turned off loses them."""
        if not prefix.startswith("/folders/"):
            return False
        folder_id = prefix.rsplit("/", 1)[-1]
        try:
            from jarvis import folder_service, folder_store
            service = folder_service.FolderService(folder_store.FolderStore(), data_paths.node_id)
            f = service.detail(folder_id)
        except Exception:  # noqa: BLE001 - gone from the catalog
            return False
        folder = f.get("folder") or f
        return folder.get("lifecycle") == "active" and \
            (folder.get("location") or {}).get("availability") != "available"

    # -- events -------------------------------------------------------------------------
    def _on_events(self, events: list) -> None:
        for e in events:
            self.events.put(e)

    def handle(self, events: list) -> None:
        """A batch of FSEvents: each path named gets its path entry now; a
        subtree whose changes were dropped is scanned; then the batch's
        last event ID is kept, so a restart replays from there."""
        roots = {r.path: r for r in self.roots}
        for root_path, under in fs_watch.scan_requests(events, list(roots)):
            root = roots.get(root_path)
            if root is not None:
                self._want(root, self.indexer.scan(root, under=under, reason="dropped events"))
        seen: set[tuple[str, str]] = set()
        for e in events:
            if e.must_scan or e.root_changed or e.history_done:
                continue
            found = fs_watch.locate(e.path, list(roots))
            if found is None:
                continue
            root = roots[found[0]]
            rel = found[1]
            if not rel or (root.prefix, rel) in seen:
                continue
            seen.add((root.prefix, rel))
            if not e.is_dir and rel.rsplit("/", 1)[-1] in ignore_rules.FILES:
                # An ignore file changed: its folder is scanned again, so
                # what it now keeps out leaves the stores and what it
                # brings back comes in.
                self._want(root, self.indexer.scan(root, under=rel.rpartition("/")[0], reason="ignore file changed"))
                continue
            if e.is_dir:
                if e.renamed or e.removed or e.created:
                    self._want(root, self.indexer.scan(root, under=rel, reason="folder moved"))
                continue
            todo = self.indexer.changed(root, rel)
            if todo is not None:
                self._want(root, [todo])
        ids = [e.event_id for e in events if e.event_id]
        if ids:
            self.handled_event_id = max(ids + [self.handled_event_id or 0])
            self._save_mark()

    def backup_scan(self, reason: str) -> None:
        for root in list(self.roots):
            if self.stopping.is_set():
                return
            try:
                self._want(root, self.indexer.scan(root, reason=reason))
            except Exception as e:  # noqa: BLE001
                log.warning("backup scan of %s: %s", root.prefix, e)
                self.counters.error(f"scan {root.prefix}: {type(e).__name__}")

    def _save_mark(self) -> None:
        event_id = self.handled_event_id
        if event_id is None and self.watcher is not None:
            event_id = self.watcher.last_event_id
        if event_id is not None:
            self.marks.write({"event_id": int(event_id), "roots": sorted(r.prefix for r in self.roots)})

    def idle(self) -> bool:
        return self.events.empty() and not self.todo

    def health(self) -> dict:
        c = self.counters
        return {"roots": len(self.roots), "watching": self.watcher is not None, "paused": self.paused,
                "waiting": len(self.todo), "noted": c.noted, "indexed": c.indexed, "unchanged": c.unchanged,
                "unreadable": c.unreadable, "removed": c.removed, "scans": c.scans,
                "last_scan_at": c.last_scan_at, "last_scan_reason": c.last_scan_reason,
                "last_scan_sec": c.last_scan_sec,
                "index_ms_per_file": round(1000 * c.index_sec / max(c.indexed + c.unreadable + c.unchanged, 1), 1),
                "event_id": self.handled_event_id, "errors": list(c.errors), "at": time.time()}


class Marks:
    """The watcher's position, kept in the engine's watermarks."""

    def __init__(self, uds: EngineUDS) -> None:
        self.uds = uds

    def read(self) -> dict:
        try:
            status, found = self.uds.transport.request("GET", "/v1/watermarks", None, self.uds.deadline)
        except Exception:  # noqa: BLE001
            return {}
        return ((found or {}).get("watermarks") or {}).get(WATERMARK) or {} if status == 200 else {}

    def write(self, mark: dict) -> None:
        self.uds.transport.request("POST", "/v1/txn", {"watermarks": {WATERMARK: mark}}, self.uds.deadline)


def _write_state(service: ContentService) -> None:
    target = state_path()
    partial = target.with_name(target.name + ".partial")
    try:
        partial.write_text(json.dumps(service.health()))
        os.replace(partial, target)
    except OSError:
        pass


def main() -> int:
    """The child: {pid, token} (the engine's) on the first line of stdin, then `hold`,
    `free` and `scan` lines from the server; ends when stdin closes."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        os.setpriority(getattr(os, "PRIO_DARWIN_PROCESS", os.PRIO_PROCESS), 0,
                       getattr(os, "PRIO_DARWIN_BG", 19))
    except (OSError, AttributeError):
        pass
    given = json.loads(sys.stdin.readline())
    from jarvis.knowledge_client import HTTPTransport
    pid, token = int(given["pid"]), str(given["token"])
    uds = EngineUDS(HTTPTransport(lambda: pid, lambda: token), deadline=30.0)
    service = ContentService(uds)
    service.start()

    def report() -> None:
        while not service.stopping.wait(STATE_EVERY_SEC):
            _write_state(service)
    threading.Thread(target=report, name="content-state", daemon=True).start()
    for line in sys.stdin:
        word = line.strip()
        if word in ("hold", "free"):
            service.set_paused(word == "hold")
        elif word == "scan":
            service.clock = fs_watch.ScanClock()
    service.stop()
    _write_state(service)
    return 0


if __name__ == "__main__":
    sys.exit(main())
