"""JARVIS's records in the document engine: the one way every store reads
and writes them (round 3, `records-as-documents`, of
docs/planning/knowledge-engine/plan-uds.md).

SQLite is gone. Each store keeps its public functions; inside, it reads
and writes documents at paths through this module, over the UDS interface
(`knowledge/uds.py`). One record is one document holding its current state
and its small children; the changes that were event rows are the
document's versions, each tagged with who wrote it, the kind of change and
its summary, with the event's own fields (its original time among them,
since the engine stamps write times itself) in the version's data.

Which engine: the one `bind` was given (the server binds the engine it
started and waits for); else, when JARVIS starts its engine itself
(`knowledge_client.autostart`), the engine at its recorded address; else
(tests, CI, an isolated JARVIS with autostart off) an engine opened in this
process over `data_paths.knowledge_dir()`, opened when first used and kept
per directory until `close_all`. Its lock is the engine's own: if another
process holds it, the recorded address is used instead.

Writing is `atomic(fn)`: `fn(unit)` reads through the unit and stages
writes; at the end every staged write and every document it read goes to
the engine as one transaction with conditions (each document read must
still be at the version read, each read as missing still missing), so a
read-modify-write of several documents lands whole or not at all. When a
condition fails nothing was written and `fn` runs again from the start
(at most `RETRIES` times), so `fn` must do nothing but read and stage
through the unit; what is announced after the write goes to `unit.after`,
which runs once the transaction has landed (write before notify).
"""
from __future__ import annotations

import contextlib
import copy as _copy
import logging
import random
import threading
import time
import urllib.parse
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, TypeVar

from jarvis import data_paths
from jarvis.knowledge.uds import KEEP, Caller, Conflict, EngineUDS, Stream, Transaction, Version
from jarvis.knowledge_client import EngineUnavailable

log = logging.getLogger("jarvis.records")

JARVIS = Caller(person="tim", agent="jarvis")
"""JARVIS writing its own records (Tim's records, written for him)."""
TIM = Caller(person="tim")
"""Tim's own act (an answer, an approval)."""

RETRIES = 50
DEADLINE_SEC = 10.0
DATA = frozenset({Stream.ENTRY, Stream.DATA})
SCAN_PAGE = 1000

T = TypeVar("T")


class RecordsUnavailable(EngineUnavailable):
    """The engine holding JARVIS's records cannot be reached."""


class TooContended(RuntimeError):
    """A unit's conditions failed `RETRIES` times in a row."""


def by(principal: Optional[str], *, model: Optional[str] = None) -> Caller:
    """Tim's records written by `principal` (an agent's `agent:<session>`,
    an access key's `key:<label>`, `jarvis`, ...): the person is always
    Tim, whose records these are; the agent says who acted."""
    if not principal or principal in ("tim", "user", "his"):
        return TIM if model is None else Caller("tim", model=model)
    return Caller(person="tim", agent=str(principal)[:200], model=model)


# -- which engine -------------------------------------------------------------

_lock = threading.RLock()
_bound: Optional[EngineUDS] = None
_opened: dict[Path, tuple[Any, EngineUDS]] = {}


def bind(uds: Optional[EngineUDS]) -> None:
    """The engine every record goes to from now on (None: unbind)."""
    global _bound
    with _lock:
        _bound = uds


def _in_process(directory: Path) -> EngineUDS:
    from jarvis.knowledge.engine import Engine
    from jarvis.knowledge_client import InProcessTransport
    found = _opened.get(directory)
    if found is not None:
        return found[1]
    engine = Engine.open(directory)
    engine.compact_in_child = False
    engine.store.compact_in_child = False
    uds = EngineUDS(InProcessTransport(engine), deadline=DEADLINE_SEC)
    _opened[directory] = (engine, uds)
    return uds


def _recorded() -> EngineUDS:
    from jarvis.knowledge import address
    from jarvis.knowledge_client import HTTPTransport
    if address.running() is None:
        raise RecordsUnavailable("no knowledge engine is running to hold JARVIS's records")
    return EngineUDS(HTTPTransport(lambda: getattr(address.running(), "pid", None)),
                     deadline=DEADLINE_SEC)


def uds() -> EngineUDS:
    """The UDS interface to the engine holding JARVIS's records."""
    from jarvis import knowledge_client
    with _lock:
        if _bound is not None:
            return _bound
        if knowledge_client.autostart():
            return _recorded()
        directory = data_paths.knowledge_dir().resolve()
        from jarvis.knowledge.engine import EngineLocked
        try:
            return _in_process(directory)
        except EngineLocked:
            return _recorded()


def engine_key() -> str:
    """Which engine records go to now, as a key for what a process holds in
    memory about them, so what was read from one engine is never taken for
    another's (a test's engine, the server's bound one)."""
    from jarvis import knowledge_client
    with _lock:
        if _bound is not None:
            return f"bound:{id(_bound)}"
    if knowledge_client.autostart():
        return "recorded"
    return str(data_paths.knowledge_dir().resolve())


def in_process() -> bool:
    """Whether records are read in this process (no other process to wait
    on): no engine bound and none started by JARVIS."""
    from jarvis import knowledge_client
    with _lock:
        return _bound is None and not knowledge_client.autostart()


@contextlib.contextmanager
def opened_at(directory: Path) -> Iterator[EngineUDS]:
    """Records in the engine over `directory`, opened in this process and
    bound for this block only (an isolated JARVIS's folder, written before
    its own server starts there); closed after, and the binding before it
    put back. The engine's lock refuses it while any process runs there."""
    global _bound
    from jarvis.knowledge.engine import Engine
    from jarvis.knowledge_client import InProcessTransport
    engine = Engine.open(Path(directory))
    engine.compact_in_child = False
    engine.store.compact_in_child = False
    with _lock:
        before = _bound
        _bound = EngineUDS(InProcessTransport(engine), deadline=DEADLINE_SEC)
        here = _bound
    try:
        yield here
    finally:
        with _lock:
            _bound = before
        engine.close()


def opened_here() -> list[Any]:
    """The engines this process opened for its records (tests)."""
    with _lock:
        return [e for e, _ in _opened.values()]


def close_all() -> None:
    """Close every engine this process opened for its records."""
    with _lock:
        found = list(_opened.values())
        _opened.clear()
    for engine, _ in found:
        try:
            engine.close()
        except Exception:  # pragma: no cover - closing is best effort
            log.exception("records: closing an engine")


# -- paths --------------------------------------------------------------------

_KEEP_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-:@+=,~")
SEGMENT_KEEP_BYTES = 200


def segment(value: Any) -> str:
    """Any id as one path segment, one spelling each: letters, digits and
    `_-:@+=,~` kept, every other character percent-encoded in UTF-8 (so a
    `/` or `.` in an id never splits a path or names a type); one longer
    than `SEGMENT_KEEP_BYTES` is its first part and a hash."""
    text = str(value)
    out = "".join(c if c in _KEEP_CHARS else "".join(f"%{b:02X}" for b in c.encode("utf-8"))
                  for c in text)
    if not out:
        out = "%00"
    if len(out.encode("utf-8")) > SEGMENT_KEEP_BYTES:
        out = out[:120] + "~" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:40]
    return out


def unsegment(seg: str) -> str:
    """The id a `segment` was made from (not for hashed long ones)."""
    return "" if seg == "%00" else urllib.parse.unquote(seg)


# -- reading ------------------------------------------------------------------

@dataclass
class Rec:
    """One record as read: its path, version and data (a private copy)."""
    path: str
    version: int
    data: dict
    at: Optional[float] = None
    content: Optional[dict] = None

    @classmethod
    def of(cls, item) -> "Rec":
        return cls(item.path, item.version, _copy.deepcopy(dict(item.data or {})),
                   (item.entry or {}).get("at"), None if item.content is None else dict(item.content))


def get(path: str, *, version: Optional[int] = None, caller: Caller = JARVIS,
        streams=DATA) -> Optional[Rec]:
    item = uds().get(caller, path, streams, version=version)
    return None if item is None else Rec.of(item)


def scan(under: str, *, parent: Optional[str] = None, types: Optional[list[str]] = None,
         where: Optional[list] = None, order: Optional[tuple[str, str]] = None,
         limit: Optional[int] = None, caller: Caller = JARVIS, streams=DATA) -> Iterator[Rec]:
    """Every record under `under` (and with `parent`, of `types`, matching
    `where`: [[field, op, value], ...]) in path order, or by `order`
    (field, "asc"|"desc"); at most `limit`."""
    page_size = SCAN_PAGE if limit is None else max(1, min(limit, SCAN_PAGE))
    seen = 0
    for item in uds().scan(caller, under, parent=parent, types=types, where=where, order=order,
                           limit=page_size, streams=streams):
        yield Rec.of(item)
        seen += 1
        if limit is not None and seen >= limit:
            return


class Held:
    """The records under `under` (of `types`) held in memory and kept
    current by the engine's change notices, so a reader that asks again
    reads nothing while nothing changed (#210: the polling loops, the Work
    page, the Inbox).

    Loaded once by a streaming scan; after that each `records()` asks the
    engine only for the changes after the log number it last applied
    (`uds.changes`, with each item's data): none, and nothing else is read;
    some, and only those items are replaced or dropped. Notices are applied
    idempotently by version, so the load and the first look overlap safely,
    and a write of this process is in the next look (the engine answers up
    to its latest commit): read your writes. A different engine (a restart
    that moved it, a test's), a notice that cannot be applied or a failed
    look reloads the set whole at the next ask.

    The records are shared, never copied: a caller reads them and writes
    only through `atomic`."""

    LOOK_LIMIT = 500

    def __init__(self, under: str, *, types: Optional[list[str]] = None,
                 caller: Caller = JARVIS, keep: Optional[Callable[[dict], bool]] = None,
                 where: Optional[list] = None) -> None:
        """`keep` says which records are held (checked on each notice as well
        as on the load); `where` is the same cut as conditions the engine's
        index answers, so the load reads only the records held and not
        every record under `under`."""
        self.under, self.types, self.caller, self.keep, self.where = under, types, caller, keep, where
        self.revision = 0              # moves whenever the held records change
        self._lock = threading.RLock()
        self._held: dict[str, Rec] = {}
        self._cursor: Optional[int] = None
        self._engine: Optional[str] = None
        self.loads = 0                 # whole reads of the set (a test counts them)
        self.looks = 0                 # asks of the engine for changes

    def _wanted(self, data: dict) -> bool:
        return self.keep is None or bool(self.keep(data))

    def _load(self) -> None:
        started = uds().changes(self.caller, 1 << 62, limit=1)["lsn"]
        held: dict[str, Rec] = {}
        for rec in scan(self.under, types=self.types, where=self.where, caller=self.caller):
            if self._wanted(rec.data):
                held[rec.path] = rec
        self._held, self._cursor, self._engine = held, started, engine_key()
        self.loads += 1
        self.revision += 1

    def _look(self) -> None:
        self.looks += 1
        while True:
            body = uds().changes(self.caller, self._cursor, limit=self.LOOK_LIMIT, under=[self.under],
                                 types=self.types, include=["data"])
            if body["lsn"] < self._cursor:              # an engine that began again
                self._load()
                return
            for n in body["notices"]:
                self._apply(n)
            self._cursor = body["next"]
            if len(body["changes"]) < self.LOOK_LIMIT:
                return

    def _apply(self, n: dict) -> None:
        self.revision += 1
        path = n["path"]
        now = n.get("new")
        if n["kind"] == "deleted" or (n["kind"] == "moved" and now is None):
            self._held.pop(path, None)
            return
        held = self._held.get(path)
        version = int(n.get("version") or 0)
        if held is not None and held.version >= version:
            return                                      # a version already held
        if now is None:                                 # a notice without data: read it
            rec = get(path, caller=self.caller)
            if rec is None:
                self._held.pop(path, None)
                return
        else:
            rec = Rec(path, version, _copy.deepcopy(now), n.get("at"))
        if self._wanted(rec.data):
            self._held[path] = rec
        else:
            self._held.pop(path, None)

    def current(self) -> dict[str, Rec]:
        """The records as they are now, by path (do not edit them)."""
        with self._lock:
            try:
                if self._cursor is None or self._engine != engine_key():
                    self._load()
                self._look()
            except Exception:
                self._cursor = None                     # reloaded at the next ask
                raise
            return self._held

    def records(self) -> list[Rec]:
        return list(self.current().values())

    def reset(self) -> None:
        with self._lock:
            self._cursor = None


def matches(data: dict, where: Optional[list]) -> bool:
    """A record's data against `where` as the engine reads it, for the
    operators JARVIS's own held sets use: `=`, `!=` and `in`."""
    for field, op, value in where or []:
        have = data.get(field)
        if op == "=" and have != value:
            return False
        if op == "!=" and have == value:
            return False
        if op == "in" and have not in value:
            return False
        if op not in ("=", "!=", "in"):
            raise ValueError(f"held sets answer =, != and in, not {op}")
    return True


def all_of(under: str, **kw) -> list[Rec]:
    return list(scan(under, **kw))


def count(under: str, *, where: Optional[list] = None, types: Optional[list[str]] = None,
          parent: Optional[str] = None, group_by: Optional[str] = None, caller: Caller = JARVIS):
    return uds().count(caller, under, where=where, types=types, parent=parent, group_by=group_by)


def history(path: str, *, fields: Optional[list[str]] = None, limit: int = 10000,
            caller: Caller = JARVIS) -> list[Version]:
    """The record's versions, oldest first, each with `fields` of its data
    as they stood then."""
    return list(reversed(uds().history(caller, path, limit=limit, fields=fields)))


HISTORY_PAGE = 1000
"""How many versions `versions` reads from the engine a call."""


def versions(path: str, *, caller: Caller = JARVIS) -> list[Version]:
    """Every version of the record, oldest first, however many (a page of
    the engine's history at a time)."""
    return list(reversed(uds().versions(caller, path, page=HISTORY_PAGE)))


def changes(since: int = 0, *, under: Optional[str] = None, limit: int = 1000,
            caller: Caller = JARVIS) -> dict:
    return uds().changes(caller, since, limit=limit, under=under)


# -- writing ------------------------------------------------------------------

_MISSING = object()


@dataclass
class _Staged:
    op: str                         # put or delete
    data: Optional[dict] = None
    content: Any = KEEP
    change: Optional[str] = None
    summary: Optional[str] = None


class Unit:
    """One atomic write being gathered: reads remembered with their
    versions, writes staged. See the module's words."""

    def __init__(self, caller: Caller, change: Optional[str], summary: Optional[str]) -> None:
        self.by = caller
        self.change = change
        self.summary = summary
        self.full_sync = False
        self._read: dict[str, int] = {}          # path -> version read (0: missing)
        self._cache: dict[str, Optional[Rec]] = {}
        self._staged: dict[str, _Staged] = {}
        self._after: list[Callable[[], None]] = []
        self.lsn: Optional[int] = None

    # reading, remembered
    def get(self, path: str) -> Optional[Rec]:
        staged = self._staged.get(path)
        if staged is not None:
            if staged.op == "delete":
                return None
            return Rec(path, self._read.get(path, 0), _copy.deepcopy(staged.data))
        if path not in self._cache:
            rec = get(path, caller=self.by)
            self._cache[path] = rec
            self._read.setdefault(path, 0 if rec is None else rec.version)
        rec = self._cache[path]
        return None if rec is None else Rec(rec.path, rec.version, _copy.deepcopy(rec.data), rec.at)

    def scan(self, under: str, *, watch: bool = True, **kw) -> list[Rec]:
        """Records under `under` (as `scan`); with `watch`, each one found
        is a condition of the write, like a `get`. Staged writes are seen."""
        out: list[Rec] = []
        for rec in scan(under, caller=self.by, **kw):
            if rec.path not in self._cache:
                self._cache[rec.path] = rec
                if watch:
                    self._read.setdefault(rec.path, rec.version)
            staged = self._staged.get(rec.path)
            if staged is not None:
                if staged.op == "delete":
                    continue
                out.append(Rec(rec.path, rec.version, _copy.deepcopy(staged.data), rec.at))
            else:
                out.append(Rec(rec.path, rec.version, _copy.deepcopy(rec.data), rec.at))
        return out

    def watch(self, path: str) -> None:
        """Make the record's current version a condition without using it."""
        self.get(path)

    # staging
    def put(self, path: str, data: dict, *, content: Any = KEEP, change: Optional[str] = None,
            summary: Optional[str] = None) -> None:
        self._staged[path] = _Staged("put", _copy.deepcopy(dict(data)), content, change, summary)

    def delete(self, path: str, *, change: Optional[str] = None, summary: Optional[str] = None) -> None:
        self._staged[path] = _Staged("delete", None, KEEP, change, summary)

    def after(self, callback: Callable[[], None]) -> None:
        """Run once the write has landed (notifications)."""
        self._after.append(callback)

    @property
    def writes(self) -> bool:
        return bool(self._staged)

    def _transaction(self) -> Transaction:
        tx = Transaction()
        for path, s in self._staged.items():
            expect = self._read.get(path)
            if s.op == "delete":
                if expect == 0:
                    continue              # read as missing, still to be missing: a check below
                tx.delete(path, expect_version=expect)
            else:
                tx.put(path, s.data, content=s.content, expect_version=expect)
            if s.change is not None or s.summary is not None:
                tx.tag(s.change, s.summary)
        for path, version in self._read.items():
            s = self._staged.get(path)
            if s is None or (s.op == "delete" and version == 0):
                if version == 0:
                    tx.check(path, absent=True)
                else:
                    tx.check(path, expect_version=version)
        return tx


def atomic(fn: Callable[[Unit], T], *, by: Caller = JARVIS, change: Optional[str] = None,
           summary: Optional[str] = None, full_sync: bool = False) -> T:
    """`fn(unit)` and its staged writes as one conditioned transaction,
    run again from the start when a condition failed; returns what `fn`
    returned. Nothing is sent when `fn` staged no write."""
    for attempt in range(RETRIES):
        unit = Unit(by, change, summary)
        unit.full_sync = full_sync
        result = fn(unit)
        if not unit.writes:
            for cb in unit._after:
                cb()
            return result
        tx = unit._transaction()
        if not any(w["op"] in ("put", "delete") for w in tx.writes):
            for cb in unit._after:
                cb()
            return result
        try:
            answer = uds().transaction(unit.by, tx, change=unit.change, summary=unit.summary,
                                       full_sync=unit.full_sync)
        except Conflict:
            time.sleep(min(0.05, 0.001 * (attempt + 1)) * random.random())
            continue
        unit.lsn = (answer or {}).get("lsn")
        for cb in unit._after:
            cb()
        return result
    raise TooContended(f"{getattr(fn, '__name__', 'a write')}: conditions failed {RETRIES} times")


def write(path: str, data: dict, *, by: Caller = JARVIS, change: Optional[str] = None,
          summary: Optional[str] = None, content: Any = KEEP) -> None:
    """One blind put (no condition): for a record only this writer writes."""
    tx = Transaction().put(path, data, content=content)
    uds().transaction(by, tx, change=change, summary=summary)


def update(path: str, fn: Callable[[Optional[dict]], Optional[dict]], *, by: Caller = JARVIS,
           change: Optional[str] = None, summary: Optional[str] = None,
           full_sync: bool = False) -> Optional[dict]:
    """Read-modify-write of one record: `fn(data or None)` gives the new
    data (None: leave it as it is); returns what was written."""
    def run(unit: Unit) -> Optional[dict]:
        rec = unit.get(path)
        new = fn(None if rec is None else rec.data)
        if new is not None:
            unit.put(path, new)
        return new
    return atomic(run, by=by, change=change, summary=summary, full_sync=full_sync)


def delete(path: str, *, by: Caller = JARVIS, change: Optional[str] = None,
           summary: Optional[str] = None) -> None:
    tx = Transaction().delete(path)
    uds().transaction(by, tx, change=change, summary=summary)


def write_many(writes: list[tuple[str, dict]], *, by: Caller = JARVIS, change: Optional[str] = None,
               summary: Optional[str] = None, batch: int = 500) -> int:
    """Blind puts in transactions of at most `batch` (a bulk load)."""
    n = 0
    for i in range(0, len(writes), batch):
        tx = Transaction()
        for path, data in writes[i:i + batch]:
            tx.put(path, data)
        uds().transaction(by, tx, change=change, summary=summary)
        n += len(writes[i:i + batch])
    return n


# -- moving a record ------------------------------------------------------------

FORGET_DEADLINE_SEC = 1800.0
"""How long forgetting a path a record moves to may take: it compacts what
held it, on a large engine minutes."""


class MoveFailed(RuntimeError):
    """A record could not be moved with its whole history."""


@dataclass(frozen=True)
class _Step:
    """One version of a record as moved: what was written and by whom."""
    op: str
    caller: Caller
    change: Optional[str]
    summary: Optional[str]
    data: Optional[dict]


def _steps(path: str) -> list[_Step]:
    """Every version of `path`, oldest first, as it was written."""
    out = []
    for v in versions(path):
        caller = Caller(person=v.by or JARVIS.person, agent=v.agent, model=v.model)
        data = None
        if v.op != "delete":
            rec = get(path, version=v.version)
            if rec is None:
                raise MoveFailed(f"{path}: version {v.version} cannot be read")
            data = rec.data
        out.append(_Step("delete" if v.op == "delete" else "put", caller, v.change, v.summary, data))
    return out


def _derived(path: str) -> list:
    """The links made by a model (not from the path or a field) at `path`,
    either way: they are carried to where it moves."""
    return [link for link in uds().links(JARVIS, path, origins=["derived"], limit=1000)]


def move(src: str, dst: str) -> int:
    """Move one record to `dst` with its whole history. The engine has no
    move, and a transaction has one writer and writes a path once, so the
    versions cannot be one write (construction-drafts section 4's other
    way): every version of `src` written to `dst` in order, each by whom
    it was written and with its change and summary (a delete as a delete),
    then `src` deleted (its versions stay until forgotten) with its
    derived links carried, in one write that lands only while `src` is
    still as it was copied. Checked: `dst` has as many versions as `src`
    and the same newest data. A copy stopped part way is taken up where it
    stopped (`dst` holding the first versions of `src`, exactly); a `dst`
    that was deleted (a move back) is forgotten first; any other `dst` is
    refused. Returns how many versions were moved: 0 when `src` is no
    record now and `dst` is (moved before)."""
    now = get(src, streams=DATA | {Stream.CONTENT})
    if now is None:
        if get(dst) is not None:
            return 0
        raise MoveFailed(f"{src} is no record to move")
    steps = _steps(src)
    there = _steps(dst) if history(dst, limit=1) else []
    if there != steps[:len(there)]:
        if get(dst) is not None:
            raise MoveFailed(f"{dst} holds another record; {src} was not moved")
        uds().forget(JARVIS, [dst], deadline=FORGET_DEADLINE_SEC)
        there = []
    for n, step in enumerate(steps[len(there):], start=len(there)):
        tx = Transaction()
        last = n == len(steps) - 1
        content = now.content if last and now.content is not None else KEEP
        if step.op == "delete":
            tx.delete(dst, expect_version=n)
        elif n == 0 or steps[n - 1].op == "delete":
            tx.put(dst, step.data, content=content, absent=True, moved_from=src if last else None)
        else:
            tx.put(dst, step.data, content=content, expect_version=n, moved_from=src if last else None)
        uds().transaction(step.caller, tx, change=step.change, summary=step.summary)
    moved = get(dst)
    if moved is None or len(versions(dst)) != len(steps) or moved.data != now.data:
        raise MoveFailed(f"{dst} is not {src} as it was: the move was checked and stopped")
    tx = Transaction().check(dst, expect_version=moved.version).delete(src, expect_version=now.version)
    links = _derived(src)
    for link in links:
        source = dst if link.source == src else link.source
        target = dst if link.target == src else link.target
        tx.link(source, link.kind, target, model=link.model or "moved", weight=link.weight)
    # A derived link written by an AI is only a proposal: carried links
    # were accepted already, so they are carried as the owner's.
    uds().transaction(TIM if links else JARVIS, tx, change="moved", summary=f"to {dst}")
    return len(steps)
