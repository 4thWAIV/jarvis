"""The vector index: exact scan through Accelerate (design sections 7.5,
7.10, 7.11 and 7.17.4).

One space per embedder ID. A vector row belongs to one document's one
embedded property and refers to it by ordinal. Rows are logged like any
write (family `VECS`, key `<space>\\0<ordinal><property>`, raw float32), and
each generation's rows are two files of their own, not key-value segments:
`vec/<space>/<gen>-0.f32` (L2-normalised float32 rows, so a dot product is
the cosine) and `.ids` (per row: ordinal, property, flags and LSN, 16
bytes). Only the `.f32` files are memory-mapped, `ACCESS_COPY` because
`ctypes` refuses a read-only buffer; nothing writes through the mapping.

Each space keeps a resident map from ordinal to the one row that is that
document's current vector (8 bytes a row, rebuilt at start from the `.ids`
files), and each file a penalty vector: 0 for current rows, -1e30 for rows
a newer version, a delete or a changed text has made stale. A search adds
the penalty to the scores, so a stale row is never returned; compaction
drops them.

A document whose embedded text changes has its rows deleted in the same
transaction, then embedded again in the background: a vector never answers
for text it was not made from. With no embedder (the default until one is
chosen) nothing is embedded and a search says so.

A search scans every file and answers in full: nothing on the search path
is stopped by a timer (construction-drafts "Knowledge search: no deadline
that drops results"). A question is embedded on the searching thread
itself, never queued behind a build batch on the embedding thread.
"""
from __future__ import annotations

import ctypes
import hashlib
import heapq
import json
import logging
import mmap
import os
import struct
import threading
import time
from array import array
from collections import deque
from ctypes import c_float
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

from jarvis.knowledge import embedder as emb
from jarvis.knowledge import items as item_texts
from jarvis.knowledge import kinds, lanes, paths, vecmath
from jarvis.knowledge.documents import DOC_HEAD, DocumentStore, decode_doc
from jarvis.knowledge.encoding import canonical
from jarvis.knowledge.segment import Version
from jarvis.knowledge.store import CONTENT, DOCS, META, Store, newest_only
from jarvis.knowledge.oscompat import O_BINARY, O_NOFOLLOW
from jarvis.knowledge.wal import Op, fsync_dir, full_fsync

log = logging.getLogger("jarvis.knowledge.vectors")

VECS = 5
IDS = struct.Struct("<IIQ")              # ordinal, property id | flags, lsn
DELETED = 0x80000000
ORD = struct.Struct(">I")
GATHER_MAX = 4096
NONE = 0
WHOLE = 0                       # an item's whole-item row; section i is prop i + 1
ITEM_SPACE_SUFFIX = "#items"
WHERE_SECTIONS = 3              # the sections a vector hit names as where it matched
# The build goes in passes (Tim, 2026-11-12: coverage rises over time to
# every section of every item, nothing capped). Pass one gives every item its
# whole-item vector, so every item is found by meaning early; each pass after
# it gives every item that has them its next SECTION_BAND sections (1-16 of
# all, then 17-32 of all, ...), until every section has its vector.
SECTION_BAND = 16
# The build commits its vectors this many texts at a time (several items'
# in one commit while they are short), with its progress, so a restart goes
# on from the last commit.
COMMIT_EVERY = 64
# The time left is worked out at the rate of the build's last commits (texts
# and seconds spent), since a record of a few short texts and a spreadsheet
# section of 500 tokens take very different times; until there are any, at
# the rate kept in the engine over the whole build.
RATE_COMMITS = 32
# The build's own progress, in META, written in the same commit as the
# vectors it counts, so a restart goes on from it.
BUILD_KEY = b"build"
# While a package's evidence waits (its run waits on it), the build embeds
# it on this many threads at once and without the background lane's rests,
# then goes back to `lanes.BUILD_SHARE` once no urgent job is queued.
# onnxruntime runs one session's calls side by side, so each thread runs a
# batch of INGEST_BATCH texts on its own one-thread call. Measured on a
# 16-core Mac with the real model, a 130-section package: 18.2 s on the one
# rested thread, 8.1 s with one thread and no rest, 4.6 s on two threads,
# 2.6 s on four, 2.0 s on eight. Two (2026-12-01): on four the engine sat at
# 450% CPU and record reads (the Inbox) took 6-14 s while evidence indexed.
URGENT_THREADS = 2
# Urgent jobs are queued and nothing urgent has been committed for this
# long: the watchdog looks again for items that lack vectors, as the start
# scan does (a stalled build was only ever helped by a restart).
WATCHDOG_SEC = 90.0
WATCHDOG_LOOK_SEC = 5.0
# A batch the embedding thread has not answered in this long is noticed and
# logged; if that thread has died it is started again and the batch given
# to it again. A thread that is only slow is waited for, never abandoned.
EMBED_STUCK_SEC = 120.0


def vec_key(space: str, ordinal: int, prop: str) -> bytes:
    return space.encode() + b"\x00" + ORD.pack(ordinal) + prop.encode()


def parse_vec_key(key: bytes) -> tuple[str, int, str]:
    space, _, rest = key.partition(b"\x00")
    return space.decode(), ORD.unpack_from(rest, 0)[0], rest[4:].decode()


def prop_id(prop: str) -> int:
    """A row's prop as stored: an item row's own number (`#0` the whole
    item, `#<i + 1>` section i), a chunk-era property's hash."""
    if prop[:1] == "#" and prop[1:].isdigit():
        return int(prop[1:])
    return int.from_bytes(hashlib.blake2b(prop.encode(), digest_size=4).digest(), "little") & 0x7FFFFFFF


def item_prop(p: int) -> str:
    return f"#{p}"


def item_space(embedder_id: str) -> str:
    """The space an embedder's item rows live in, apart from chunk rows."""
    return embedder_id + ITEM_SPACE_SUFFIX


def is_item_space(name: str) -> bool:
    return name.endswith(ITEM_SPACE_SUFFIX)


def embedded_prop(kind_name: str) -> Optional[str]:
    """The one embedded property of a kind (the schema keeps it to one).
    An item has none yet: its whole-item and section vectors are round 2."""
    if kind_name == kinds.ITEM:
        return None
    found = kinds.kind_of(kind_name).embedded
    return found[0] if found else None


def _safe_space(space: str) -> str:
    if not space or "/" in space or space.startswith(".") or "\x00" in space:
        raise ValueError(f"not a space name: {space!r}")
    return space


def _write_file(path: Path, data_parts: Iterable[bytes]) -> str:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    sha = hashlib.sha256()
    fd = os.open(str(partial), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | O_BINARY, 0o600)
    try:
        for data in data_parts:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            sha.update(data)
        full_fsync(fd)
    finally:
        os.close(fd)
    os.replace(partial, path)
    fsync_dir(path.parent)
    return sha.hexdigest()


@dataclass
class Row:
    ordinal: int
    prop: int
    lsn: int
    vector: bytes            # float32 little-endian; zeros when deleted
    deleted: bool


def _rows_of(versions: Iterator[Version]) -> dict[str, list[Row]]:
    """The newest row of each key, by space."""
    out: dict[str, list[Row]] = {}
    for v in newest_only(versions):
        space, o, prop = parse_vec_key(v.key)
        out.setdefault(space, []).append(Row(o, prop_id(prop), v.lsn, v.value or b"", v.value is None))
    return out


def _write_rows(directory: Path, gen: int, space: str, rows: list[Row], dim: int) -> dict:
    rel = Path("vec") / _safe_space(space)
    zero = bytes(4 * dim)
    rows.sort(key=lambda r: (r.ordinal, r.prop))
    f32 = _write_file(directory / rel / f"{gen:08d}-0.f32",
                      (r.vector if not r.deleted else zero for r in rows))
    ids = _write_file(directory / rel / f"{gen:08d}-0.ids",
                      (IDS.pack(r.ordinal, r.prop | (DELETED if r.deleted else 0), r.lsn) for r in rows))
    return {"files": [str(rel / f"{gen:08d}-0.f32"), str(rel / f"{gen:08d}-0.ids")],
            "space": space, "rows": len(rows), "dim": dim, "sha256": f32, "ids_sha256": ids,
            "bytes": len(rows) * (4 * dim + IDS.size)}


def _read_rows(directory: Path, entry: dict) -> list[Row]:
    f32 = (directory / entry["files"][0]).read_bytes()
    ids = (directory / entry["files"][1]).read_bytes()
    dim = int(entry["dim"])
    out = []
    for i in range(int(entry["rows"])):
        o, p, lsn = IDS.unpack_from(ids, i * IDS.size)
        out.append(Row(o, p & ~DELETED, lsn, f32[i * 4 * dim:(i + 1) * 4 * dim], bool(p & DELETED)))
    return out


class VectorPart:
    """Owns the `VECS` family's files at flush and compaction."""
    name = "vectors"
    families: dict = {}
    owns = {VECS: "vec"}

    def build(self, gen, newest, write, read_family) -> None:
        return None

    def write_family(self, directory: Path, gen: int, family: int,
                     versions: Iterator[Version]) -> list[dict]:
        entries = []
        for space, rows in _rows_of(versions).items():
            live = [r for r in rows if not r.deleted]
            dim = len(live[0].vector) // 4 if live else 0
            entries.append(_write_rows(directory, gen, space, rows, dim))
        return entries

    def compact_family(self, directory: Path, family: int, inputs: list[dict], out_gen: int,
                       purge: set[bytes], drop_tombstones: bool) -> list[dict]:
        by_space: dict[str, dict[tuple[int, int], Row]] = {}
        dims: dict[str, int] = {}
        gone = {(s, o, prop_id(p)) for s, o, p in (parse_vec_key(k) for k in purge)}
        for entry in inputs:
            space = entry["space"]
            if entry["dim"]:
                dims[space] = int(entry["dim"])
            table = by_space.setdefault(space, {})
            for row in _read_rows(directory, entry):
                if (space, row.ordinal, row.prop) in gone:
                    continue
                held = table.get((row.ordinal, row.prop))
                if held is None or row.lsn > held.lsn:
                    table[(row.ordinal, row.prop)] = row
        out = []
        for space, table in by_space.items():
            rows = [r for r in table.values() if not (r.deleted and drop_tombstones)]
            out.append(_write_rows(directory, out_gen, space, rows, dims.get(space, 0)))
        return out

    def holds(self, directory: Path, entry: dict, keys: set[bytes]) -> bool:
        wanted = {(s, o, prop_id(p)) for s, o, p in (parse_vec_key(k) for k in keys)}
        if not any(s == entry["space"] for s, _, _ in wanted):
            return False
        ids = (directory / entry["files"][1]).read_bytes()
        for i in range(int(entry["rows"])):
            o, p, _ = IDS.unpack_from(ids, i * IDS.size)
            if (entry["space"], o, p & ~DELETED) in wanted:
                return True
        return False


class SpaceFile:
    """One generation's rows of one space, mapped."""

    def __init__(self, directory: Path, entry: dict) -> None:
        self.gen = int(entry["gen"])
        self.n = int(entry["rows"])
        self.d = int(entry["dim"])
        raw = (directory / entry["files"][1]).read_bytes()
        self.ordinals = array("I", (IDS.unpack_from(raw, i * IDS.size)[0] for i in range(self.n)))
        self.flags = array("I", (IDS.unpack_from(raw, i * IDS.size)[1] for i in range(self.n)))
        self.lsns = array("Q", (IDS.unpack_from(raw, i * IDS.size)[2] for i in range(self.n)))
        self.penalty = (c_float * max(self.n, 1))(*([vecmath.REFUSED] * self.n))
        self._fh = None
        self.mm = None
        self.rows = None
        if self.n and self.d:
            self._fh = open(directory / entry["files"][0], "rb")
            self.mm = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_COPY)
            self.rows = (c_float * (self.n * self.d)).from_buffer(self.mm)

    def whole_mask(self):
        """0 for whole-item rows, refused for section rows: an item search
        ranks items by their whole-item vectors alone."""
        if getattr(self, "_whole", None) is None:
            self._whole = (c_float * max(self.n, 1))(
                *[0.0 if (self.flags[i] & ~DELETED) == WHOLE else vecmath.REFUSED for i in range(self.n)])
        return self._whole

    def warm(self) -> None:
        if self.mm is not None and hasattr(mmap, "MADV_WILLNEED"):
            try:
                self.mm.madvise(mmap.MADV_WILLNEED)
            except OSError:
                pass


class Space:
    """The resident map of one space: (ordinal, prop) -> (slot << 32 | row)
    + 1, with the LSN of that row, the props each ordinal has a current row
    for, and the files by slot. A chunk-era document has one prop; an item
    has its whole-item row (prop 0) and one per section (prop i + 1)."""

    def __init__(self, name: str, dim: int = 0) -> None:
        self.name = name
        self.dim = dim
        self.where: dict[tuple[int, int], int] = {}
        self.lsn: dict[tuple[int, int], int] = {}
        self.props: dict[int, set[int]] = {}
        self.files: dict[int, SpaceFile] = {}
        self.mem: dict[tuple[int, int], tuple[int, bytes]] = {}   # unflushed rows

    def has(self, o: int, p: int) -> bool:
        return (o, p) in self.where or (o, p) in self.mem

    def has_any(self, o: int) -> bool:
        return bool(self.props.get(o))

    def _mark(self, key: tuple[int, int]) -> None:
        o, p = key
        if key in self.where or key in self.mem:
            self.props.setdefault(o, set()).add(p)
        else:
            found = self.props.get(o)
            if found is not None:
                found.discard(p)
                if not found:
                    del self.props[o]

    def _refuse_old(self, key: tuple[int, int]) -> None:
        loc = self.where.pop(key, 0)
        if loc:
            slot, row = (loc - 1) >> 32, (loc - 1) & 0xFFFFFFFF
            f = self.files.get(slot)
            if f is not None and row < f.n:
                f.penalty[row] = vecmath.REFUSED

    def set_mem(self, o: int, p: int, lsn: int, vector: Optional[bytes]) -> None:
        key = (o, p)
        if lsn < self.lsn.get(key, 0):
            return
        self._refuse_old(key)
        self.lsn[key] = lsn
        if vector is None:
            self.mem.pop(key, None)
        else:
            self.mem[key] = (lsn, vector)
            self.dim = len(vector) // 4
        self._mark(key)

    def add_file(self, f: SpaceFile) -> None:
        self.files[f.gen] = f
        if f.d:
            self.dim = f.d
        for row in range(f.n):
            key = (f.ordinals[row], f.flags[row] & ~DELETED)
            lsn = f.lsns[row]
            held_lsn = self.lsn.get(key, 0)
            if lsn < held_lsn or (lsn == held_lsn and key in self.where):
                continue           # a newer row is current, or this one is placed
            self._refuse_old(key)
            self.lsn[key] = lsn
            held = self.mem.get(key)
            if held is not None and held[0] <= lsn:
                del self.mem[key]  # flushed: the file row takes over
            if not f.flags[row] & DELETED:
                self.where[key] = ((f.gen << 32) | row) + 1
                f.penalty[row] = 0.0
            self._mark(key)

    def drop_files(self, gens: Iterable[int]) -> None:
        for gen in gens:
            f = self.files.pop(gen, None)
            if f is None:
                continue
            for row in range(f.n):
                key = (f.ordinals[row], f.flags[row] & ~DELETED)
                loc = self.where.get(key)
                if loc and ((loc - 1) >> 32) == gen:
                    del self.where[key]
                    self._mark(key)

    def rows(self) -> int:
        return len(self.where) + sum(1 for k in self.mem if k not in self.where)

    def items(self) -> int:
        """Ordinals with a whole-item row: the items embedded."""
        return sum(1 for props in self.props.values() if WHOLE in props)


URGENT = -1


def build_rank(doc: dict, first_of=None) -> tuple:
    """Where an item waits in the build, best first (Tim's order,
    2026-11-12): the records that hold people's words, newest first; then
    the brain's notes; then JARVIS's own other files (answers, packages,
    received files, the voice log), newest first; then registered folders'
    files, most recently changed first; then anything else. A package's
    evidence is ahead of all of it (`URGENT`): it is indexed urgently, ahead
    of the background work, its vectors included, since the package's swarm
    waits on it (workflow.yaml gather index). Urgent evidence is first come,
    first served by package: it ranks by its package's first write
    (`first_of(path, at)`, the index's own record of it; the item's own
    write with none), so a newer package or a later write never pushes an
    older package's vectors back. The mark step's output in the same
    folder is background work, ranked as JARVIS's other files."""
    path = str(doc.get("_key") or "")
    at = float(doc.get("_at") or 0.0)
    if paths.is_urgent_evidence(path):
        return (URGENT, first_of(path, at) if first_of is not None else at, at)
    if paths.is_package_evidence(path):
        return (2, -at)
    if item_texts.is_record(doc):
        return (0, -at)
    if path.startswith("/jarvis/brain/"):
        return (1, -at)
    if path.startswith("/jarvis/"):
        return (2, -at)
    if path.startswith("/folders/"):
        mtime = doc.get("mtime")
        return (3, -(float(mtime) if isinstance(mtime, (int, float)) else at))
    return (4, -at)


def next_stage(space: Optional["Space"], o: int, sections: int) -> Optional[int]:
    """The build's next stage for an item with `sections` sections, from
    the rows it has: 0 while it has no whole-item row; else the band of its
    first section with none (band b holds sections (b - 1) * SECTION_BAND + 1
    to b * SECTION_BAND, as props); None once every section has its row."""
    if space is None or not space.has(o, WHOLE):
        return 0
    held = space.props.get(o, ())
    if len(held) > sections:
        return None
    for p in range(1, sections + 1):
        if p not in held:
            return (p - 1) // SECTION_BAND + 1
    return None


def band_props(stage: int, sections: int) -> range:
    """The props a stage gives an item: its whole-item row, or a band of
    its sections."""
    if stage == 0:
        return range(WHOLE, WHOLE + 1)
    return range((stage - 1) * SECTION_BAND + 1, min(stage * SECTION_BAND, sections) + 1)


@dataclass(frozen=True)
class Job:
    """One item's next stage of the build."""
    o: int
    path: str
    sha: str
    rank: tuple
    stage: int
    sections: int

    @property
    def texts(self) -> int:
        return len(band_props(self.stage, self.sections))


def urgent(job: "Job") -> bool:
    """A job of an item indexed urgently (`build_rank`'s URGENT)."""
    return job.rank[0] == URGENT


class BuildQueue:
    """The items with vectors still to make, best first: an urgent item's
    every stage before any other item's (`urgent`), then every item's
    whole-item row (stage 0) before any section's, then the sections a band
    at a time across all items (stage b), each stage in `build_rank` order.
    One entry an item, at the stage it has reached and holding only its
    newest content (a heap with the stale entries passed over). Guarded by
    its owner's lock."""

    def __init__(self) -> None:
        self._heap: list[tuple] = []
        self._held: dict[int, Job] = {}

    @staticmethod
    def _order(job: Job) -> tuple:
        """Where a job sorts: an urgent one by its package's first write,
        then its stage (a package's whole set at each stage before the next
        package's), then its own write; any other by stage, then rank."""
        if urgent(job):
            return (0, 0, (job.rank[1], job.stage, job.rank[2]))
        return (1, job.stage, job.rank)

    @staticmethod
    def _entry(job: Job) -> tuple:
        return (*BuildQueue._order(job), job.o, job.sha)

    def put(self, job: Job) -> None:
        self._held[job.o] = job
        heapq.heappush(self._heap, self._entry(job))
        if len(self._heap) > 2 * len(self._held) + 1024:
            self._heap = [self._entry(j) for j in self._held.values()]
            heapq.heapify(self._heap)

    def again(self, job: Job) -> None:
        """An item's next stage after one done, unless newer content of it
        waits already (its write queued it at stage 0)."""
        held = self._held.get(job.o)
        if held is None or held.sha == job.sha:
            self.put(job)

    def discard(self, o: int) -> None:
        self._held.pop(o, None)

    def _top(self) -> Optional[Job]:
        while self._heap:
            held = self._held.get(self._heap[0][3])
            if held is not None and self._entry(held) == self._heap[0]:
                return held
            heapq.heappop(self._heap)
        return None

    def pop(self) -> Optional[Job]:
        """The best job waiting, or None."""
        job = self._top()
        if job is not None:
            heapq.heappop(self._heap)
            del self._held[job.o]
        return job

    def stage(self) -> Optional[int]:
        """The stage the build is at: the best job's."""
        job = self._top()
        return job.stage if job is not None else None

    def urgent_count(self) -> int:
        """How many jobs waiting are urgent."""
        return sum(1 for j in self._held.values() if urgent(j))

    def urgent_first(self) -> bool:
        """Whether the best job waiting is an urgent one."""
        job = self._top()
        return job is not None and urgent(job)

    def __len__(self) -> int:
        return len(self._held)


class VectorIndex:
    def __init__(self, docs: DocumentStore, embedder: Optional[emb.Embedder] = None) -> None:
        self.docs = docs
        self.store: Store = docs.store
        self.embedder = embedder
        self.queue = emb.EmbeddingQueue(embedder) if embedder is not None else None
        self.spaces: dict[str, Space] = {}
        self._lock = threading.RLock()
        self._todo: dict[int, tuple[str, str]] = {}       # ordinal -> (key, _hash) waiting to embed
        self._items_todo = BuildQueue()                    # items' next stages, best first
        # Every item with words to embed: path -> (ordinal, sections), and
        # the sections they hold in all, so the build says how far it is.
        self._sizes: dict[str, tuple[int, int]] = {}
        self._sections_total = 0
        self._stage: Optional[int] = None       # the stage being embedded now
        self._todo_cond = threading.Condition()
        self.paused = False
        # The pace holds the background build while the conversation needs
        # the machine; urgent items (a package's evidence) are not
        # background work and go on (workflow.yaml gather index). `paused`
        # (indexing paused in Settings) stops both.
        self.held = False
        self._stop = False
        self.embedded = 0
        self.items_embedded = 0
        self._working = False
        # Since the build's progress was last committed (or its item began):
        # the CPU its batches took and the time it was held, so the time it
        # spent building is the time since, less the holds.
        self._spent = {"cpu_sec": 0.0, "held_sec": 0.0}
        self._since = time.monotonic()
        self._recent: deque = deque(maxlen=RATE_COMMITS)       # (texts, seconds) a commit
        # What the build is doing and for how long, so a stall can say why
        # (build_health): the last commit, the last one that held urgent
        # work, what the build thread waits on, and the watchdog's looks.
        self._first_writes: dict[str, float] = {}    # a package's evidence folder -> its first write
        self._first_lock = threading.Lock()
        self._started = time.monotonic()
        self._last_commit: Optional[float] = None
        self._last_commit_wall: Optional[float] = None
        self._last_urgent_commit: Optional[float] = None
        self._urgent_commits = 0
        self._urgent_inflight = False
        self._urgent_idle_at = time.monotonic()
        self._wait: Optional[tuple[str, float]] = None
        self._watch_fires = 0
        self._last_fire = 0.0
        self._stuck_waits = 0
        self._watcher: Optional[threading.Thread] = None
        self.build = self._read_build()
        self._load()
        self.store.listeners.append(self._on_apply)
        self.store.generation_listeners.append(self._on_generation)
        docs.put_hooks.append(self._put_ops)
        docs.delete_hooks.append(self._delete_ops)
        docs.forget_hooks.append(self._forget_keys)
        self._worker = None
        if self.queue is not None:
            self._start()

    def _start(self) -> None:
        self._worker = threading.Thread(target=self._embed_loop, name="knowledge-vectors", daemon=True)
        self._worker.start()
        self._watcher = threading.Thread(target=self._watch, name="knowledge-vectors-watch", daemon=True)
        self._watcher.start()
        self._queue_missing()

    def attach(self, embedder: Optional[emb.Embedder]) -> bool:
        """Start embedding with `embedder` once one exists (a model installed
        while the engine runs): every document waiting is queued and taken
        under the pace, as at start. True when it was attached now."""
        if embedder is None or self.embedder is not None or self._stop:
            return False
        with self._lock:
            self.embedder = embedder
            self.queue = emb.EmbeddingQueue(embedder)
        self._start()
        return True

    @property
    def space_id(self) -> Optional[str]:
        return self.embedder.id if self.embedder is not None else None

    @property
    def item_space_id(self) -> Optional[str]:
        return item_space(self.embedder.id) if self.embedder is not None else None

    def _space(self, name: str) -> Space:
        if name not in self.spaces:
            self.spaces[name] = Space(name)
        return self.spaces[name]

    # -- the resident maps ---------------------------------------------------
    def _load(self) -> None:
        for entry in sorted(self.store.external_entries(VECS), key=lambda e: int(e["gen"])):
            self._space(entry["space"]).add_file(SpaceFile(self.store.directory, entry))
        mems, _ = self.store._sources(VECS)
        for mem in mems:
            for v in newest_only(mem.all_versions(VECS)):
                space, o, prop = parse_vec_key(v.key)
                self._space(space).set_mem(o, prop_id(prop), v.lsn, v.value)

    def _on_apply(self, lsn: int, ops: list[Op]) -> None:
        with self._lock:
            for op in ops:
                if op.family == VECS:
                    space, o, prop = parse_vec_key(op.key)
                    self._space(space).set_mem(o, prop_id(prop), lsn, op.value)
            if self.queue is None:
                return
            # Documents after the rows: a changed text's rows are deleted in
            # the same transaction, so it is seen as missing and queued.
            space = self.spaces.get(self.space_id)
            items = self.spaces.get(self.item_space_id)
            for op in ops:
                if op.family != DOCS:
                    continue
                if op.value is None:
                    gone = self._size(op.key.decode("utf-8", "replace"), None)
                    if gone is not None:
                        with self._todo_cond:
                            self._items_todo.discard(gone)
                    continue
                o, doc = decode_doc(op.value)
                if doc["_kind"] == kinds.ITEM:
                    job = self._job(o, doc, items)
                    with self._todo_cond:
                        if job is not None:
                            self._items_todo.put(job)
                            self._todo_cond.notify()
                        else:
                            self._items_todo.discard(o)
                    continue
                prop = embedded_prop(doc["_kind"])
                if prop and doc.get(prop) and not (space is not None and space.has_any(o)):
                    with self._todo_cond:
                        self._todo[o] = (doc["_key"], doc["_hash"])
                        self._todo_cond.notify()

    def _size(self, path: str, size: Optional[tuple[int, int]]) -> Optional[int]:
        """Keep an item's (ordinal, sections), or forget it with None; the
        ordinal it had, if any."""
        old = self._sizes.pop(path, None)
        if old is not None:
            self._sections_total -= old[1]
        if size is not None:
            self._sizes[path] = size
            self._sections_total += size[1]
        return old[0] if old is not None else None

    def _job(self, o: int, doc: dict, items: Optional[Space]) -> Optional[Job]:
        """An item's next stage of the build, its size kept; None when it
        has nothing to embed or every vector it can have."""
        summary = item_texts.embedded_summary(doc)
        if not summary:
            self._size(doc["_key"], None)
            return None
        sections = int(summary.get("sections") or 0)
        self._size(doc["_key"], (o, sections))
        stage = next_stage(items, o, sections)
        if stage is None:
            return None
        return Job(o, doc["_key"], summary["sha256"], build_rank(doc, self._first_write), stage, sections)

    def _on_generation(self, gen: int, replaced: list[int]) -> None:
        entries = [e for e in self.store.external_entries(VECS) if int(e["gen"]) == gen]
        with self._lock:
            for space in self.spaces.values():
                space.drop_files(replaced)
            for entry in entries:
                self._space(entry["space"]).add_file(SpaceFile(self.store.directory, entry))

    # -- keeping vectors true to their text -------------------------------------
    def _put_ops(self, raw: dict, stored: dict, ordinal: int, pending: dict) -> list[Op]:
        prop = embedded_prop(stored["_kind"])
        if not prop:
            return []
        before = self.docs.get(stored["_key"])
        if before is not None and before.get("_hash") == stored.get("_hash"):
            return []
        return self._tombstones(ordinal, prop)

    def _delete_ops(self, key: bytes, ordinal: Optional[int]) -> list[Op]:
        if ordinal is None:
            return []
        v = self.store.newest(DOCS, key, live=True)
        doc = None if v is None else decode_doc(v.value)[1]
        if doc is not None and doc["_kind"] == kinds.ITEM:
            return self.item_tombstones(ordinal)
        prop = embedded_prop(doc["_kind"]) if doc else None
        return self._tombstones(ordinal, prop) if prop else []

    def _tombstones(self, ordinal: int, prop: str) -> list[Op]:
        p = prop_id(prop)
        with self._lock:
            return [Op(VECS, vec_key(name, ordinal, prop), None) for name, space in self.spaces.items()
                    if not is_item_space(name) and space.has(ordinal, p)]

    def item_tombstones(self, ordinal: int) -> list[Op]:
        """Every row an item has in every item space: written with a change
        of its content (or its delete), so an old vector never answers for
        new text, and the item counts as waiting until it is embedded again."""
        with self._lock:
            return [Op(VECS, vec_key(name, ordinal, item_prop(p)), None)
                    for name, space in self.spaces.items() if is_item_space(name)
                    for p in sorted(space.props.get(ordinal, ()))]

    def item_embedded(self, ordinal: int) -> bool:
        """Whether the item's vectors exist for its current content."""
        items = self.spaces.get(self.item_space_id or "")
        return items is not None and items.has(ordinal, WHOLE)

    def item_rows(self, ordinal: int) -> int:
        """How many vectors the item has for its current content."""
        items = self.spaces.get(self.item_space_id or "")
        return len(items.props.get(ordinal, ())) if items is not None else 0

    def item_complete(self, ordinal: int, sections: int) -> bool:
        """Whether every vector the item can have exists for its current
        content: its whole-item row and one per section."""
        return next_stage(self.spaces.get(self.item_space_id or ""), ordinal, sections) is None

    def _forget_keys(self, keys: set[bytes]) -> dict[int, set[bytes]]:
        out: set[bytes] = set()
        for key in keys:
            o = self.docs._ord_from_store(key)
            if o is None:
                continue
            v = self.store.newest(DOCS, key, live=True)
            if v is None:
                continue
            kind_name = decode_doc(v.value)[1]["_kind"]
            if kind_name == kinds.ITEM:
                out |= {vec_key(name, o, item_prop(p)) for name, space in self.spaces.items()
                        if is_item_space(name) for p in space.props.get(o, ())}
                continue
            prop = embedded_prop(kind_name)
            if prop:
                out |= {vec_key(name, o, prop) for name in self.spaces if not is_item_space(name)}
                if self.space_id:
                    out.add(vec_key(self.space_id, o, prop))
        return {VECS: out}

    # -- embedding in the background --------------------------------------------
    def _queue_missing(self) -> None:
        """At start, every live document with embedded text and no row in the
        current space is queued, and every item with content (or a record's
        words) and no whole-item row."""
        space = self.spaces.get(self.space_id)
        for kind in kinds.KINDS.values():
            if not kind.embedded:
                continue
            for doc in self.docs.find(kinds_=[kind.name], limit=1 << 30):
                o = doc["_ord"]
                if doc.get(kind.embedded[0]) and not (space and space.has_any(o)):
                    self._todo[o] = (doc["_key"], doc["_hash"])
        # Read without the lock (a long scan must not hold up writes); an
        # item written meanwhile was sized and queued by its write, which is
        # newer than what the scan read, so the scan leaves it be.
        found = []
        with self.store.reading() as lsn:
            for v in self.store.scan(DOCS, b"/", b"0", lsn):
                if v.value is None:
                    continue
                o, doc = decode_doc(v.value)
                summary = item_texts.embedded_summary(doc) if doc.get("_kind") == kinds.ITEM else None
                if summary:
                    found.append((o, doc, summary["sha256"], int(summary.get("sections") or 0)))
        with self._lock:
            items = self.spaces.get(self.item_space_id)
            jobs = []
            # Every package's first write is known before any rank is made.
            for _, doc, _, _ in found:
                build_rank(doc, self._first_write)
            for o, doc, sha, sections in found:
                path = doc["_key"]
                if path in self._sizes:
                    continue
                self._size(path, (o, sections))
                stage = next_stage(items, o, sections)
                if stage is not None:
                    jobs.append(Job(o, path, sha, build_rank(doc, self._first_write), stage, sections))
            with self._todo_cond:
                for job in jobs:
                    self._items_todo.again(job)
                self._todo_cond.notify_all()

    def _first_write(self, path: str, at: float) -> float:
        """The first write of the package whose evidence `path` is in: the
        earliest any of its items has been seen written (first come, first
        served)."""
        folder = paths.evidence_folder_of(path)
        if folder is None:
            return at
        with self._first_lock:
            held = self._first_writes.get(folder)
            if held is None or at < held:
                self._first_writes[folder] = held = at
            return held

    def _set_wait(self, what: Optional[str]) -> None:
        """Record what the build thread waits on now (None: nothing), the
        time kept while it is the same thing."""
        if what is None:
            self._wait = None
        elif self._wait is None or self._wait[0] != what:
            self._wait = (what, time.monotonic())

    def requeue_urgent(self) -> int:
        """Look again for the urgent evidence items that lack vectors and
        have no job waiting, as the start scan does for every item, and
        queue them. How many were queued that were not already waiting."""
        found = []
        with self.store.reading() as lsn:
            for lo, hi in ((b"/work/", b"/work0"), (b"/packages/", b"/packages0")):
                for v in self.store.scan(DOCS, lo, hi, lsn):
                    if v.value is None:
                        continue
                    o, doc = decode_doc(v.value)
                    if doc.get("_kind") != kinds.ITEM or not paths.is_urgent_evidence(str(doc.get("_key"))):
                        continue
                    summary = item_texts.embedded_summary(doc)
                    if summary:
                        found.append((o, doc, summary["sha256"], int(summary.get("sections") or 0)))
        queued = 0
        with self._lock:
            items = self.spaces.get(self.item_space_id or "")
            jobs = []
            for _, doc, _, _ in found:
                build_rank(doc, self._first_write)
            for o, doc, sha, sections in found:
                self._size(doc["_key"], (o, sections))
                stage = next_stage(items, o, sections)
                if stage is not None:
                    jobs.append(Job(o, doc["_key"], sha, build_rank(doc, self._first_write), stage, sections))
            with self._todo_cond:
                for job in jobs:
                    held = self._items_todo._held.get(job.o)
                    if held is None or held.sha != job.sha:
                        queued += 1
                    self._items_todo.again(job)
                self._todo_cond.notify_all()
        return queued

    def _watch(self) -> None:
        while True:
            with self._todo_cond:
                if self._stop:
                    return
                self._todo_cond.wait(WATCHDOG_LOOK_SEC)
                if self._stop:
                    return
            try:
                self.look_for_stall()
            except Exception:
                log.exception("the vector build's watchdog failed")

    def look_for_stall(self, now: Optional[float] = None) -> bool:
        """The watchdog's one look: urgent jobs are queued (or being
        embedded) and nothing urgent has been committed for WATCHDOG_SEC, so
        the items that lack vectors are looked for again, as at start, and
        the build's state logged. True when it did."""
        now = time.monotonic() if now is None else now
        with self._todo_cond:
            waiting = self._items_todo.urgent_count() + (1 if self._urgent_inflight else 0)
            if self.paused or waiting == 0:
                self._urgent_idle_at = now
                return False
            since = max(self._last_urgent_commit or 0.0, self._urgent_idle_at)
            if now - since < WATCHDOG_SEC or now - self._last_fire < WATCHDOG_SEC:
                return False
            self._last_fire = now
            self._watch_fires += 1
            state = self.stall_state(now)
        queued = self.requeue_urgent()
        log.warning("the vector build has committed nothing urgent for %.0f s with %d urgent job(s) "
                    "waiting (%s); looked again for evidence missing vectors and queued %d",
                    now - since, waiting, state, queued)
        return True

    def stall_state(self, now: Optional[float] = None) -> str:
        """In words: the last commit and what the build thread waits on."""
        now = time.monotonic() if now is None else now
        last = ("no commit since the engine started" if self._last_commit is None
                else f"last commit {now - self._last_commit:.0f} s ago")
        if self._wait is not None:
            on = f"the build thread has waited {now - self._wait[1]:.0f} s on {self._wait[0]}"
        elif self._working:
            on = "the build thread is embedding"
        else:
            on = "the build thread waits on nothing queued"
        return f"{last}; {on}"

    def set_paused(self, paused: bool) -> None:
        with self._todo_cond:
            self.paused = paused
            self._todo_cond.notify_all()

    def set_held(self, held: bool) -> None:
        """The pace's hold: the background build waits; urgent items go on."""
        with self._todo_cond:
            self.held = held
            self._todo_cond.notify_all()

    def _waits(self) -> bool:
        """Whether the build waits now (under `_todo_cond`): paused, or held
        with nothing urgent first."""
        return self.paused or (self.held and not self._items_todo.urgent_first())

    def pending(self) -> int:
        return len(self._todo) + len(self._items_todo)

    def _embed_loop(self) -> None:
        lanes.background()
        while True:
            with self._todo_cond:
                while not self._stop and (self._waits() or not (self._todo or self._items_todo)):
                    self._set_wait("the pace hold" if self._waits() and (self._todo or self._items_todo)
                                   else "Settings, indexing paused" if self.paused else "nothing queued")
                    self._todo_cond.wait(1.0)
                self._set_wait(None)
                if self._stop:
                    return
                # Jobs in the queue's order, several short ones together,
                # up to COMMIT_EVERY texts.
                jobs: list[Job] = []
                while sum(j.texts for j in jobs) < COMMIT_EVERY:
                    job = self._items_todo.pop()
                    if job is None:
                        break
                    jobs.append(job)
                batch = []
                if jobs and urgent(jobs[0]):
                    # An urgent commit holds urgent jobs only, so a hold
                    # never waits behind background work taken with them.
                    for job in [j for j in jobs if not urgent(j)]:
                        self._items_todo.put(job)
                    jobs = [j for j in jobs if urgent(j)]
                if not jobs:
                    for o in list(self._todo)[:emb.INGEST_BATCH]:
                        batch.append((o, *self._todo.pop(o)))
                self._stage = jobs[0].stage if jobs else None
                self._urgent_inflight = bool(jobs) and urgent(jobs[0])
                self._working = True
            try:
                if jobs:
                    self._since, self._spent = time.monotonic(), {"cpu_sec": 0.0, "held_sec": 0.0}
                    self._embed_jobs(jobs, urgent_only=urgent(jobs[0]))
                else:
                    self._embed_batch(batch)
            except Exception:
                log.exception("embedding failed")
            finally:
                self._working = False
                self._urgent_inflight = False
                self._set_wait(None)
                self._stage = None

    def _embedded(self, batch: list[str], workers: int) -> list[array]:
        """One batch's vectors from the embedding thread. The wait has no
        end of its own, so it is looked at every EMBED_STUCK_SEC: logged,
        and when the embedding thread has died it is started again and the
        batch given to it again (the first answer is the one kept). A thread
        that is only slow is waited for, never abandoned."""
        box: dict = {}
        done = threading.Event()

        def finished(vectors, error):
            if not done.is_set():
                box["v"], box["e"] = vectors, error
                done.set()
        self.queue.submit(batch, emb.INGEST, "passage", finished, workers=workers)
        began = time.monotonic()
        self._set_wait("the embedding queue")
        while not done.wait(min(EMBED_STUCK_SEC, 1.0)):
            if self._stop:
                raise _Closing()
            if time.monotonic() - began < EMBED_STUCK_SEC:
                continue
            began = time.monotonic()
            self._stuck_waits += 1
            alive = self.queue.alive()
            log.warning("the build has waited %.0f s or more on the embedding queue (%s); %s",
                        EMBED_STUCK_SEC, "the embedding thread is running" if alive else
                        "the embedding thread is gone", "waiting on" if alive else "starting it again")
            if not alive:
                self.queue.revive()
                self.queue.submit(batch, emb.INGEST, "passage", finished, workers=workers)
        self._set_wait(None)
        if box.get("e") is not None:
            raise box["e"]
        return box["v"]

    def _embed_texts(self, texts: list[str], urgent_only: bool = False) -> list[array]:
        """Every text's vector, as ingest batches behind any query, each
        followed by its rest (`lanes.BUILD_SHARE`), waiting while the pace holds;
        `_Closing` when the engine closes meanwhile. The rest is this
        thread's, never the embedding thread's, so a query never waits
        behind it. Urgent texts (a package's evidence) are embedded
        URGENT_THREADS batches at once with no rest: the build is back to
        its share the moment no urgent job is queued."""
        out: list[array] = []
        workers = URGENT_THREADS if urgent_only else 1
        step = emb.INGEST_BATCH * workers
        for i in range(0, len(texts), step):
            before = self.queue.ingest_cpu
            out.extend(self._embedded(texts[i:i + step], workers))
            cpu = max(0.0, self.queue.ingest_cpu - before)
            rest_until = time.monotonic() + (0.0 if urgent_only else lanes.rest_for(cpu))
            self._spent["cpu_sec"] += cpu
            with self._todo_cond:
                while not self._stop and (self.paused or (self.held and not urgent_only)
                                          or time.monotonic() < rest_until):
                    held, waited = self.paused or (self.held and not urgent_only), time.monotonic()
                    self._set_wait("the pace hold" if held else "its rest (the background share)")
                    self._todo_cond.wait(1.0 if held else max(0.0, rest_until - time.monotonic()))
                    if held:
                        self._spent["held_sec"] += time.monotonic() - waited
                self._set_wait(None)
                if self._stop:
                    raise _Closing()
        return out

    # -- the build's progress ----------------------------------------------------
    def _read_build(self) -> dict:
        found = self.store.get(META, BUILD_KEY)
        try:
            held = json.loads(found.value) if found is not None and found.value else {}
        except ValueError:
            held = {}
        return {"texts": int(held.get("texts") or 0), "items": int(held.get("items") or 0),
                "cpu_sec": float(held.get("cpu_sec") or 0.0),
                "busy_sec": float(held.get("busy_sec") or 0.0)}

    def build_health(self) -> dict:
        """How far the build is: items with their whole-item vector of all
        items with words to embed, sections with theirs of all sections, the
        pass it is on (1, every item's whole-item vector; p > 1, sections
        (p - 2) * SECTION_BAND + 1 to (p - 1) * SECTION_BAND of every item)
        of the passes the largest item needs, what the build has done (kept
        in the engine across restarts), and the time left for every text
        still waiting at the rate the build has kept while it was free to
        work. `state` is building, paused (indexing paused in Settings) or
        done; `off` with no embedder."""
        with self._lock:
            space = self.spaces.get(self.item_space_id or "")
            items_total = len(self._sizes)
            sections_total = self._sections_total
            largest = max((n for _, n in self._sizes.values()), default=0)
            whole = space.items() if space is not None else 0
            rows = space.rows() if space is not None else 0
        with self._todo_cond:
            stage = self._items_todo.stage()
            if self._stage is not None:
                stage = self._stage if stage is None else min(stage, self._stage)
            working = bool(self._items_todo) or bool(self._todo) or self._working
            legacy = len(self._todo)
        items_embedded = min(whole, items_total)
        sections_embedded = max(0, min(rows - whole, sections_total))
        texts = (items_total - items_embedded) + (sections_total - sections_embedded) + legacy
        done = self.build
        # Measured: the texts made over the time the build spent on them,
        # its rests included and every hold left out (`RATE_COMMITS`).
        recent = list(self._recent)
        texts_done, spent = ((sum(t for t, _ in recent), sum(b for _, b in recent)) if recent
                             else (done["texts"], done["busy_sec"]))
        rate = texts_done / spent if spent > 0 and texts_done else None
        state = ("off" if self.embedder is None else "done" if not working
                 else "paused" if self.paused or self.held else "building")
        return {"state": state,
                "items_embedded": items_embedded, "items_total": items_total,
                "items_waiting": items_total - items_embedded,
                "sections_embedded": sections_embedded, "sections_total": sections_total,
                "sections_waiting": sections_total - sections_embedded,
                "texts_waiting": texts if working else 0,
                "pass": (stage + 1) if working and stage is not None else None,
                "passes": 1 + -(-largest // SECTION_BAND), "band": SECTION_BAND,
                "items_done": done["items"], "texts_done": done["texts"], "share": lanes.BUILD_SHARE,
                "texts_per_sec": round(rate, 2) if rate else None,
                "seconds_left": 0 if not working else (round(texts / rate) if rate else None)}

    def stall_report(self) -> dict:
        """Why a stalled build is stalled: its last commit, what the build
        thread waits on and for how long, the urgent jobs waiting, and the
        watchdog's looks. Kept apart from `build_health` (what Settings
        shows), since its times change with every look."""
        with self._todo_cond:
            urgent_waiting = self._items_todo.urgent_count() + (1 if self._urgent_inflight else 0)
            now = time.monotonic()
            wait = self._wait
            working = self._working
        return {"last_commit_at": self._last_commit_wall,
                "last_commit_age_sec": (round(now - self._last_commit, 1)
                                        if self._last_commit is not None else None),
                "urgent_waiting": urgent_waiting, "urgent_commits": self._urgent_commits,
                "waiting_on": wait[0] if wait else ("embedding" if working else "nothing queued"),
                "waiting_sec": round(now - wait[1], 1) if wait else None,
                "watchdog_fires": self._watch_fires, "stuck_waits": self._stuck_waits}

    def _texts_of(self, job: Job) -> Optional[list[tuple[int, str]]]:
        """The (prop, text) a job embeds, those already embedded for this
        content passed over; None when the item is gone or its content is
        no longer the job's (its write queued it again)."""
        doc = self.docs.get(job.path)
        summary = item_texts.embedded_summary(doc or {}) or {}
        if doc is None or doc["_ord"] != job.o or summary.get("sha256") != job.sha:
            return None
        if doc.get("_content") is None:
            every = [emb.prepare(t) for t in item_texts.record_texts(doc)]
            text = lambda p: every[p] if p < len(every) else None    # noqa: E731
        else:
            raw = self.store.get(CONTENT, job.path.encode())
            if raw is None or raw.value is None:
                return None
            content = json.loads(raw.value)
            title = item_texts.title_of(doc, content)
            sections = content.get("sections") or []

            def text(p: int) -> Optional[str]:
                if p == WHOLE:
                    return emb.prepare(item_texts.whole_text(title, content))
                return emb.prepare(item_texts.embedded_text(title, sections[p - 1])) if p <= len(sections) else None
        held = self.spaces.get(self.item_space_id or "")
        out = []
        for p in band_props(job.stage, job.sections):
            if held is not None and held.has(job.o, p):
                continue
            t = text(p)
            if t is not None:
                out.append((p, t))
        return out

    def _embed_jobs(self, jobs: list[Job], urgent_only: bool = False) -> None:
        """One step of the build: each job's vectors (an item's whole-item
        row, or a band of its sections), embedded together and committed in
        one write with the build's progress, each only while its item's
        content is still what they were made from; then each item that has
        more to embed waits for its next stage, behind every item still on
        this one (breadth-first). An item changed meanwhile was queued again
        at stage 0 by its write, holding only its newest content, so many
        changes before the build reaches it cost one embedding."""
        planned = []
        for job in jobs:
            found = self._texts_of(job)
            if found is not None:
                planned.append((job, found))
        texts = [t for _, found in planned for _, t in found]
        if texts:
            try:
                vectors = self._embed_texts(texts, urgent_only)
            except _Closing:
                return
            for vector in vectors:
                if len(vector) != self.embedder.dim:
                    raise ValueError(f"the embedder gave {len(vector)} dimensions, not {self.embedder.dim}")
            it = iter(vectors)
            rows = [(job, [(p, next(it)) for p, _ in found]) for job, found in planned]
            written = self._commit_jobs(self.item_space_id, rows)
        else:
            written = {job.o for job, _ in planned}
        with self._lock:
            items = self.spaces.get(self.item_space_id or "")
            follow = []
            for job, _ in planned:
                if job.o not in written:
                    continue
                if job.stage == WHOLE and self.item_embedded(job.o):
                    self.items_embedded += 1
                stage = next_stage(items, job.o, job.sections)
                if stage is not None and stage > job.stage:
                    follow.append(Job(job.o, job.path, job.sha, job.rank, stage, job.sections))
        with self._todo_cond:
            for job in follow:
                self._items_todo.again(job)
            self._todo_cond.notify_all()

    def _commit_jobs(self, space: str, rows: list[tuple[Job, list]]) -> set[int]:
        """One commit of the jobs' rows with the build's progress, each
        job's only while its item's content is still what they were made
        from. The ordinals written."""
        progress: dict = {}
        written: set[int] = set()

        def prepare(lsn: int) -> list[Op]:
            self._set_wait("committing")
            written.clear()
            ops = []
            for job, made in rows:
                now = self.docs.get(job.path)
                if now is None or now["_ord"] != job.o or \
                        ((item_texts.embedded_summary(now) or {}).get("sha256")) != job.sha:
                    continue
                written.add(job.o)
                ops += [Op(VECS, vec_key(space, job.o, item_prop(p)), v.tobytes()) for p, v in made]
            if not ops:
                return []
            texts = sum(len(made) for job, made in rows if job.o in written)
            wholes = sum(1 for job, made in rows if job.o in written and any(p == WHOLE for p, _ in made))
            spent = max(0.0, time.monotonic() - self._since - self._spent["held_sec"])
            progress.update({"texts": self.build["texts"] + texts,
                             "items": self.build["items"] + wholes,
                             "cpu_sec": round(self.build["cpu_sec"] + self._spent["cpu_sec"], 6),
                             "busy_sec": round(self.build["busy_sec"] + spent, 6)})
            return ops + [Op(META, BUILD_KEY, canonical(progress))]
        self._set_wait("the store's commit lock")
        with lanes.foreground():
            self.store.commit(prepare=prepare)
        self._set_wait(None)
        if not progress:
            return set()
        self._committed(urgent_rows=any(job.o in written and urgent(job) for job, _ in rows))
        self._recent.append((progress["texts"] - self.build["texts"], progress["busy_sec"] - self.build["busy_sec"]))
        self.build = progress
        self._since, self._spent = time.monotonic(), {"cpu_sec": 0.0, "held_sec": 0.0}
        return written

    def _committed(self, urgent_rows: bool = False) -> None:
        """A commit of vectors landed."""
        self._last_commit, self._last_commit_wall = time.monotonic(), time.time()
        if urgent_rows:
            self._last_urgent_commit = self._last_commit
            self._urgent_commits += 1

    def _embed_batch(self, batch: list[tuple[int, str, str]]) -> None:
        docs = []
        for o, key, digest in batch:
            doc = self.docs.get(key)
            prop = embedded_prop(doc["_kind"]) if doc else None
            if doc is None or prop is None or doc.get("_hash") != digest or doc["_ord"] != o:
                continue
            docs.append((o, prop, digest, key, emb.prepare(str(doc.get(prop) or ""))))
        if not docs:
            return
        try:
            vectors = self._embed_texts([d[4] for d in docs])
        except _Closing:
            return
        ops = []
        for (o, prop, digest, key, _), vector in zip(docs, vectors):
            if len(vector) != self.embedder.dim:
                raise ValueError(f"the embedder gave {len(vector)} dimensions, not {self.embedder.dim}")
            current = self.docs.get(key)
            if current is None or current.get("_hash") != digest:
                continue             # the text changed meanwhile; it is queued again
            ops.append(Op(VECS, vec_key(self.space_id, o, prop), vector.tobytes()))
        if ops:
            self.store.commit(ops)
            self._committed()
            self.embedded += len(ops)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """For tests and rebuilds: until nothing waits to be embedded."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self._todo and not self._items_todo and (self.queue is None or self.queue._q.empty()):
                time.sleep(0.05)
                if not self._todo and not self._items_todo and not self._busy():
                    return True
            time.sleep(0.02)
        return False

    def _busy(self) -> bool:
        return self._working or (self.queue is not None and not self.queue._q.empty())

    # -- searching -----------------------------------------------------------
    def embed_query(self, text: str) -> Optional[array]:
        """The question's vector, embedded here on the searching thread (the
        fast lane): onnxruntime runs one session's calls side by side, so a
        question never waits for the build's batch on the embedding
        thread. None with no model."""
        embedder = self.embedder
        if self.queue is None or embedder is None:
            return None
        return embedder.embed([emb.prepare(text)], "query")[0]

    def search(self, query: array, k: int = 50, within: Optional[set[int]] = None,
               space_name: Optional[str] = None) -> dict:
        """The top `k` ordinals by cosine to `query` in one space; refused
        and stale rows never come back."""
        space = self.spaces.get(space_name or self.space_id or "")
        if space is None or not space.dim:
            return {"hits": [], "partial": False, "space": space_name or self.space_id}
        d = space.dim
        q = (c_float * d)(*query)
        hits: list[tuple[float, int]] = []
        with self._lock:
            files = list(space.files.values())
            mem = dict(space.mem)
        if within is not None and len(within) <= GATHER_MAX:
            hits = self._gathered(space, files, mem, q, d, within, k)
            return {"hits": [(o, s) for s, o in hits], "partial": False, "space": space.name}
        for f in files:
            if not f.n or f.rows is None:
                continue
            scores = (c_float * f.n)()
            vecmath.MATH.gemv(f.rows, f.n, d, q, scores)
            if within is None:
                vecmath.MATH.add(scores, f.penalty, f.n)
            else:
                mask = (c_float * f.n)(*f.penalty)
                for row in range(f.n):
                    if f.ordinals[row] not in within:
                        mask[row] = vecmath.REFUSED
                vecmath.MATH.add(scores, mask, f.n)
            for s, row in vecmath.top_k(scores, f.n, k):
                hits.append((s, f.ordinals[row]))
        if mem:
            hits.extend(self._score_mem(mem, q, d, within))
        hits.sort(key=lambda h: (-h[0], h[1]))
        return {"hits": [(o, s) for s, o in hits[:k]], "partial": False, "space": space.name}

    def search_items(self, query: array, k: int = 50, within: Optional[set[int]] = None) -> dict:
        """Items by meaning: ranked by their whole-item vectors, one hit an
        item, each naming the sections whose vectors come closest (where in
        the item it matched): (ordinal, score, [section index, ...])."""
        space = self.spaces.get(self.item_space_id or "")
        if space is None or not space.dim:
            return {"hits": [], "partial": False, "space": self.item_space_id}
        d = space.dim
        q = (c_float * d)(*query)
        with self._lock:
            files = list(space.files.values())
            mem = dict(space.mem)
        whole_mem = {key: v for key, v in mem.items() if key[1] == WHOLE}
        ranked: list[tuple[float, int]] = []
        if within is not None and len(within) <= GATHER_MAX:
            ranked = self._gathered(space, files, whole_mem, q, d, within, k, props=(WHOLE,))
        else:
            for f in files:
                if not f.n or f.rows is None:
                    continue
                scores = (c_float * f.n)()
                vecmath.MATH.gemv(f.rows, f.n, d, q, scores)
                vecmath.MATH.add(scores, f.penalty, f.n)
                vecmath.MATH.add(scores, f.whole_mask(), f.n)
                if within is not None:
                    mask = (c_float * f.n)()
                    for row in range(f.n):
                        if f.ordinals[row] not in within:
                            mask[row] = vecmath.REFUSED
                    vecmath.MATH.add(scores, mask, f.n)
                for s, row in vecmath.top_k(scores, f.n, k):
                    ranked.append((s, f.ordinals[row]))
            ranked.extend(self._score_mem(whole_mem, q, d, within))
        ranked.sort(key=lambda h: (-h[0], h[1]))
        hits = []
        for s, o in ranked[:k]:
            if s <= vecmath.REFUSED / 2:
                continue
            where = sorted(self._section_scores(space, files, mem, q, d, o), key=lambda h: (-h[0], h[1]))
            hits.append((o, s, [p - 1 for _, p in where[:WHERE_SECTIONS]]))
        return {"hits": hits, "partial": False, "space": space.name}

    def _section_scores(self, space: Space, files: list[SpaceFile], mem: dict, q, d: int,
                        o: int) -> list[tuple[float, int]]:
        """One item's section rows scored against the query: (score, prop)."""
        by_gen = {f.gen: f for f in files}
        picked: list[tuple[int, object, int]] = []
        held: list[tuple[int, bytes]] = []
        for p in space.props.get(o, ()):
            if p == WHOLE:
                continue
            if (o, p) in mem:
                held.append((p, mem[(o, p)][1]))
                continue
            loc = space.where.get((o, p), 0)
            f = by_gen.get((loc - 1) >> 32) if loc else None
            if f is not None and f.rows is not None:
                picked.append((p, f, (loc - 1) & 0xFFFFFFFF))
        n = len(picked) + len(held)
        if not n:
            return []
        buf = (c_float * (n * d))()
        for i, (_, f, row) in enumerate(picked):
            ctypes.memmove(ctypes.addressof(buf) + 4 * d * i, ctypes.addressof(f.rows) + 4 * d * row, 4 * d)
        for j, (_, vec) in enumerate(held):
            ctypes.memmove(ctypes.addressof(buf) + 4 * d * (len(picked) + j), vec, 4 * d)
        scores = (c_float * n)()
        vecmath.MATH.gemv(buf, n, d, q, scores)
        props = [p for p, _, _ in picked] + [p for p, _ in held]
        return [(scores[i], props[i]) for i in range(n)]

    def _score_mem(self, mem: dict, q, d: int, within: Optional[set[int]]) -> list[tuple[float, int]]:
        items = [(o, vec) for (o, _), (_, vec) in mem.items() if within is None or o in within]
        if not items:
            return []
        buf = (c_float * (len(items) * d))()
        for i, (_, vec) in enumerate(items):
            ctypes.memmove(ctypes.addressof(buf) + 4 * d * i, vec, 4 * d)
        scores = (c_float * len(items))()
        vecmath.MATH.gemv(buf, len(items), d, q, scores)
        return [(scores[i], o) for i, (o, _) in enumerate(items)]

    def _gathered(self, space: Space, files: list[SpaceFile], mem: dict, q, d: int,
                  within: set[int], k: int, props: Optional[tuple] = None) -> list[tuple[float, int]]:
        """A small allowed set: copy its current rows into one block and
        score only those (all of an ordinal's props, or the ones named)."""
        by_gen = {f.gen: f for f in files}
        picked: list[tuple[int, object, int]] = []
        for o in within:
            for p in (props if props is not None else space.props.get(o, ())):
                if (o, p) in mem:
                    continue
                loc = space.where.get((o, p), 0)
                if not loc:
                    continue
                f = by_gen.get((loc - 1) >> 32)
                if f is not None and f.rows is not None:
                    picked.append((o, f, (loc - 1) & 0xFFFFFFFF))
        out = self._score_mem({key: v for key, v in mem.items()
                               if props is None or key[1] in props}, q, d, within)
        if picked:
            buf = (c_float * (len(picked) * d))()
            for i, (_, f, row) in enumerate(picked):
                ctypes.memmove(ctypes.addressof(buf) + 4 * d * i,
                               ctypes.addressof(f.rows) + 4 * d * row, 4 * d)
            scores = (c_float * len(picked))()
            vecmath.MATH.gemv(buf, len(picked), d, q, scores)
            out.extend((scores[i], o) for i, (o, _, _) in enumerate(picked))
        out.sort(key=lambda h: (-h[0], h[1]))
        return out[:k]

    def warm(self) -> None:
        for space in self.spaces.values():
            for f in space.files.values():
                f.warm()

    def health(self) -> dict:
        return {"embedder": self.space_id, "math": vecmath.MATH.name,
                "spaces": {name: {"dim": s.dim, "rows": s.rows(), "files": len(s.files),
                                  **({"items": s.items()} if is_item_space(name) else {})}
                           for name, s in self.spaces.items()},
                "waiting": self.pending(), "embedded": self.embedded,
                "items_embedded": self.items_embedded, "build": self.build_health(),
                "stall": self.stall_report()}

    def close(self) -> None:
        with self._todo_cond:
            self._stop = True
            self._todo_cond.notify_all()
        if self._worker is not None:
            self._worker.join(timeout=5)
        if self.queue is not None:
            self.queue.close()


class _Closing(Exception):
    """The engine closed while an item was being embedded."""
