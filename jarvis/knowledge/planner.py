"""The cost-based query planner: the one way the engine selects documents
(#210, the spec's part 2; replaces the three separate selection paths the
list, the owner's count and search each had).

A read asks for the documents under a path, with a parent, of some types,
meeting conditions on fields, that a reader may see. There are five ways to
answer it:

* `point`   the condition names one path: one read of one record;
* `path`    the path index alone: the children, subtree or type sets, cut to
            what the reader may see, nothing read but the records returned;
* `field`   the general index's posting lists for the conditions, each
            candidate's place and rights checked from its resident path;
* `both`    the posting lists intersected with the path index's set;
* `range`   a scan of the path range, decoding each record and checking the
            conditions on it.

The planner estimates each from the index's statistics (counts the path index
and the posting lists give without reading a record), prices the steps in
seconds from `Costs` (measured on this machine, kept with the measurement in
`planner-costs.json`, never a constant cut-off) and takes the cheapest. The
choice is cached by the query's shape; it is made again when the data has
moved by a quarter (`STATS_MOVE`) or when a read costs `REPLAN_FACTOR` times
more records than the plan estimated. Every answer can carry its plan
(`Plan.explain`: estimated and actual records candidate, read and decoded,
and seconds), and the engine's route times keep the same for five minutes.

What a plan reads is its own business and nothing else's: an exact plan (the
conditions answered exactly by the index, the rest by the path index) decodes
only the records it returns; a plan with a field the index cannot answer
exactly (`residual`) decodes the candidates to check it, and says so.
"""
from __future__ import annotations

import json
import logging
import math
import os
import platform
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

from jarvis.knowledge import encoding, kinds
from jarvis.knowledge.documents import DocumentStore, Predicate, decode_doc
from jarvis.knowledge.pathindex import PathIndex, Reader
from jarvis.knowledge.rights import OWNER, Rights
from jarvis.knowledge.store import DOCS, prefix_end

log = logging.getLogger("jarvis.knowledge.planner")

POINT, PATH, FIELD, BOTH, RANGE = "point", "path", "field", "both", "range"
METHODS = (POINT, PATH, FIELD, BOTH, RANGE)
STATS_MOVE = 0.25            # the data has moved by this share since a plan was made: plan again
REPLAN_FACTOR = 4.0          # a read of this many times the records estimated: plan again
REPLAN_FLOOR = 200           # ... once it read at least this many (a small miss is no reason)
CACHE_MAX = 512
GONE_EVERY = 256             # a read looks whether its caller has gone once per this many records
COSTS_FORMAT = 1
CALIBRATE_EVERY_SEC = 7 * 86400   # the costs are measured again after a week, or when the store doubles
COSTS_FILE = "planner-costs.json"
SYSTEM_PREFIX = "_"


class Cancelled(Exception):
    """The caller of a read has gone; it stops at its next look."""


def never_gone() -> bool:
    return False


# -- costs ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Costs:
    """Seconds per step. `path_step`: one ordinal taken from a path-index set
    or tested against a resident path; `posting_entry`: one entry of a
    posting list turned into an ordinal; `decode`: one record fetched by its
    ordinal and decoded; `scan_record`: one record decoded in a sequential
    scan; `sort_item`: one ordinal ordered by its path. `measured` says how
    and where they were made."""
    path_step: float = 3e-7
    posting_entry: float = 5e-7
    decode: float = 9e-5
    scan_record: float = 4.5e-5
    sort_item: float = 9e-7
    measured: dict = field(default_factory=lambda: {"how": "defaults"})

    def to_json(self) -> dict:
        return {"format": COSTS_FORMAT, "path_step": self.path_step, "posting_entry": self.posting_entry,
                "decode": self.decode, "scan_record": self.scan_record, "sort_item": self.sort_item,
                "measured": self.measured}

    @classmethod
    def from_json(cls, raw: dict) -> "Costs":
        if raw.get("format") != COSTS_FORMAT:
            raise ValueError("costs of another format")
        values = {k: float(raw[k]) for k in ("path_step", "posting_entry", "decode", "scan_record", "sort_item")}
        if not all(v > 0 and math.isfinite(v) for v in values.values()):
            raise ValueError("costs are positive")
        return cls(**values, measured=dict(raw.get("measured") or {}))


def _best_of(runs: int, fn: Callable[[], int]) -> float:
    """Seconds per unit of the fastest of `runs` runs of `fn` (which returns
    how many units it worked)."""
    best = math.inf
    for _ in range(runs):
        started = time.perf_counter()
        n = fn()
        if n:
            best = min(best, (time.perf_counter() - started) / n)
    return best if math.isfinite(best) else 0.0


def measure(docs: DocumentStore, index: PathIndex, *, samples: int = 400) -> Costs:
    """The step costs on this machine, by reading the engine's own data: no
    record is written. Each is the fastest of a few runs over a real sample
    (the repeated read of a hot record is not what a plan pays, so the
    decode sample is of records spread across the store)."""
    now = time.time()
    ordinals = index.order
    n = len(ordinals)
    rng = random.Random(7)
    sample = [ordinals[rng.randrange(n)] for _ in range(min(samples, n))] if n else []
    # decode: records fetched by ordinal, each read once per run
    decode = 0.0
    if sample:
        def fetch() -> int:
            got = 0
            for o in sample:
                if docs.by_ordinal(o) is not None:
                    got += 1
            return got
        decode = _best_of(3, fetch)
    # scan: a sequential run of the records
    scan_record = 0.0
    if n:
        def scan() -> int:
            got = 0
            for v in docs.store.scan(DOCS):
                if v.value is not None:
                    decode_doc(v.value)
                    got += 1
                    if got >= samples * 5:
                        break
            return got
        scan_record = _best_of(3, scan)
    # path step: members of a resident set tested against their resident paths
    path_step = 0.0
    if n:
        pool = set(ordinals[:200000])
        probe = index.placed

        def steps() -> int:
            got = 0
            for o in pool:
                probe(o, "/", None, None)
                got += 1
            return got
        path_step = _best_of(3, steps)
    # posting entry: the largest posting list the index has, turned into ordinals
    posting_entry = 0.0
    type_name = max(index.by_type, key=lambda t: len(index.by_type[t]), default=None)
    if type_name is not None:
        pred = Predicate("_type", "=", type_name)

        def posting() -> int:
            found = docs.answer(pred, [kinds.ITEM])
            return 0 if found is None else len(found[0])
        posting_entry = _best_of(3, posting)
    # sort: ordinals ordered by their resident path
    sort_item = 0.0
    if sample:
        big = list(pool) if n else []

        def order() -> int:
            sorted(big, key=index.key)
            return len(big)
        sort_item = _best_of(3, order)
    fallback = Costs()
    pick = lambda v, d: v if v > 0 else d      # noqa: E731
    return Costs(path_step=pick(path_step, fallback.path_step),
                 posting_entry=pick(posting_entry, fallback.posting_entry),
                 decode=pick(decode, fallback.decode), scan_record=pick(scan_record, fallback.scan_record),
                 sort_item=pick(sort_item, fallback.sort_item),
                 measured={"how": "measured", "at": now, "items": n, "samples": len(sample),
                           "host": platform.node(), "machine": platform.machine(),
                           "python": platform.python_version(), "cpus": os.cpu_count()})


# -- the query and its plan -------------------------------------------------------------------

@dataclass
class Query:
    """What a read asks for. `preds` are the conditions on the item's own
    fields (never the system fields `_parent` and `_type`: those are `parent`
    and `types`)."""
    reader: Reader
    prefix: str = "/"
    parent: Optional[str] = None
    types: Optional[list[str]] = None
    preds: list[Predicate] = field(default_factory=list)
    after: Optional[str] = None        # only paths after this one
    keys: Optional[list[str]] = None   # exactly these paths (a point read)

    def user_fields(self) -> list[str]:
        return [p.path for p in self.preds if not p.path.startswith(SYSTEM_PREFIX)]

    def shape(self, path_bucket: int) -> tuple:
        return (self.prefix != "/", self.parent is not None, tuple(sorted(self.types or ())) or None,
                tuple((p.path, p.op) for p in self.preds), self.reader.unrestricted,
                self.keys is not None, path_bucket)


@dataclass
class Estimate:
    candidates: int = 0       # the ordinals the plan expects to hold before the last checks
    read: int = 0             # the records it expects to decode
    seconds: float = 0.0


@dataclass
class Actual:
    candidates: int = 0
    read: int = 0             # records fetched and decoded by the plan itself
    decoded: int = 0          # of them, those it did not return
    returned: int = 0
    seconds: float = 0.0


@dataclass
class Plan:
    method: str
    estimate: Estimate
    shape: Optional[tuple] = None
    used: list[int] = field(default_factory=list)   # which preds the index answers (positions)
    residual: list[int] = field(default_factory=list)   # which preds must be checked on the record
    cached: bool = False
    actual: Actual = field(default_factory=Actual)
    why: dict = field(default_factory=dict)         # each way's estimated seconds, for EXPLAIN
    costs: str = "defaults"

    def explain(self) -> dict:
        e, a = self.estimate, self.actual
        return {"method": self.method, "cached": self.cached,
                "estimated": {"candidates": e.candidates, "read": e.read, "seconds": round(e.seconds, 6)},
                "actual": {"candidates": a.candidates, "read": a.read, "decoded_not_returned": a.decoded,
                           "returned": a.returned, "seconds": round(a.seconds, 6)},
                "index_answers": self.used, "checked_on_record": self.residual,
                "considered": {k: round(v, 6) for k, v in self.why.items()}, "costs": self.costs}


@dataclass
class Probe:
    """One condition's answer from the general index: how many entries,
    whether they are exactly the matches, and how to get them."""
    estimate: int
    exact: bool
    build: Callable[[], set[int]]
    minus: bool = False       # the set to take away (`!=`, `exists: false`)


class Planner:
    def __init__(self, docs: DocumentStore, index: PathIndex, rights: Rights,
                 directory: Optional[Path] = None) -> None:
        self.docs = docs
        self.index = index
        self.rights = rights
        self.directory = directory
        self.costs = Costs()
        self._cache: dict[tuple, tuple[Plan, int]] = {}      # shape -> (plan, items when planned)
        self._lock = threading.Lock()
        self.planned = self.replanned = self.reused = 0
        self.point_reads = 0
        if directory is not None:
            self.load()

    # -- the measured costs -----------------------------------------------------------
    def load(self) -> bool:
        try:
            raw = json.loads((self.directory / COSTS_FILE).read_text())
            self.costs = Costs.from_json(raw)
            return True
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def calibrate(self, *, samples: int = 400) -> Costs:
        """Measure the costs on this machine and keep them with the
        measurement; plans made before are forgotten."""
        costs = measure(self.docs, self.index, samples=samples)
        self.set_costs(costs)
        if self.directory is not None:
            tmp = self.directory / (COSTS_FILE + ".tmp")
            tmp.write_text(json.dumps(costs.to_json(), indent=1))
            os.replace(tmp, self.directory / COSTS_FILE)
        return costs

    def due(self, now: Optional[float] = None) -> bool:
        """Whether the costs should be measured (again): never measured on
        this machine, or last measured over `CALIBRATE_EVERY_SEC` ago, or on
        a store that has since grown past twice what was measured."""
        measured = self.costs.measured
        if measured.get("how") != "measured":
            return len(self.index) > 0
        now = time.time() if now is None else now
        grown = len(self.index) > 2 * max(1, int(measured.get("items") or 0))
        return grown or now - float(measured.get("at") or 0) >= CALIBRATE_EVERY_SEC

    def set_costs(self, costs: Costs) -> None:
        with self._lock:
            self.costs = costs
            self._cache.clear()

    @property
    def calibrated(self) -> bool:
        return self.costs.measured.get("how") == "measured"

    # -- probing the index -------------------------------------------------------------
    def probe(self, pred: Predicate) -> Optional[Probe]:
        """The general index's answer to one condition on items, or None
        when it cannot answer it (the record must be checked)."""
        docs = self.docs
        item = [kinds.ITEM]
        if pred.op == "!=" or (pred.op == "exists" and pred.value is False):
            opposite = Predicate(pred.path, "=", pred.value) if pred.op == "!=" else Predicate(pred.path, "exists", True)
            found = self._probe_one(opposite, item)
            if found is not None and found.exact:
                return Probe(found.estimate, True, found.build, minus=True)
            return None
        return self._probe_one(pred, item)

    def _probe_one(self, pred: Predicate, item: list[str]) -> Optional[Probe]:
        docs = self.docs
        if not docs._usable(pred, item):
            return None
        fid = docs.fields.get(pred.path)
        if fid is None:
            if docs.fields_full or pred.op == "!=" or (pred.op == "exists" and pred.value is False):
                return None
            return Probe(0, True, set)               # nobody has ever had this field
        plan = pred.index_plan(fid, docs._is_date(pred, item))
        if plan is None:
            return None
        ranges, exact = plan
        if not ranges:
            return Probe(0, exact, set)
        estimate, build = docs._range_sources(ranges)
        return Probe(estimate, exact, build)

    # -- planning --------------------------------------------------------------------------
    def _path_estimate(self, q: Query) -> tuple[int, bool]:
        """How many ordinals the path index alone gives for the place and
        reader, and whether a set to intersect with is resident already
        (children and type sets are; a subtree or a reader's subtrees are
        made)."""
        index = self.index
        counts: list[int] = []
        resident = False
        if q.parent is not None:
            counts.append(len(index.children(q.parent)))
            resident = True
        if q.types is not None:
            counts.append(index.type_count(q.types))
            resident = True
        if q.prefix != "/":
            counts.append(index.under_count(q.prefix))
        if not q.reader.unrestricted and not q.reader.everything:
            seen = sum(index.under_count(s.root + "/") + 1 for s in q.reader.data)
            counts.append(seen)
        return (min(counts) if counts else len(index)), resident

    def plan(self, q: Query) -> Plan:
        n_path, _ = self._path_estimate(q)
        bucket = n_path.bit_length()
        shape = q.shape(bucket)
        items_now = len(self.index)
        with self._lock:
            held = self._cache.get(shape)
        if held is not None:
            plan, items_then = held
            if abs(items_now - items_then) <= max(64, items_then * STATS_MOVE):
                self.reused += 1
                return Plan(plan.method, plan.estimate, shape, list(plan.used), list(plan.residual),
                            cached=True, why=plan.why, costs=plan.costs)
            self.replanned += 1
        plan = self._choose(q, shape)
        with self._lock:
            if len(self._cache) >= CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[shape] = (plan, items_now)
        self.planned += 1
        return plan

    def _choose(self, q: Query, shape: tuple) -> Plan:
        c = self.costs
        label = self.costs.measured.get("how", "defaults")
        if q.keys is not None:
            n = len(q.keys)
            return Plan(POINT, Estimate(n, n, n * c.decode), shape, [], list(range(len(q.preds))),
                        why={POINT: n * c.decode}, costs=label)
        n_path, resident = self._path_estimate(q)
        n_all = len(self.index)
        span = self.index.under_count(q.prefix) if q.prefix != "/" else n_all
        # what building the path set costs (children and type sets are resident)
        build_path = 0 if resident else n_path * c.path_step
        probes: list[tuple[int, Probe]] = []
        residual: list[int] = []
        for i, p in enumerate(q.preds):
            found = self.probe(p)
            if found is None:
                residual.append(i)
            else:
                probes.append((i, found))
        inexact = [i for i, pr in probes if not pr.exact]
        plus = [(i, pr) for i, pr in probes if not pr.minus]
        needs_check = residual + inexact
        options: dict[str, Plan] = {}
        why: dict[str, float] = {}
        # the path index alone: every candidate is checked on its record when
        # a condition has no index answer; else nothing but the place is checked
        if not probes:
            read = n_path if residual else 0
            sec = n_path * c.path_step + n_path * c.sort_item + read * c.decode
            options[PATH] = Plan(PATH, Estimate(n_path, read, sec), shape, [], residual)
            why[PATH] = sec
        if plus:
            smallest = min(pr.estimate for _, pr in plus)
            posting = sum(pr.estimate for _, pr in probes) * c.posting_entry
            checked = smallest if needs_check else 0
            cand = smallest
            sec_field = posting + cand * c.path_step + cand * c.sort_item + checked * c.decode
            options[FIELD] = Plan(FIELD, Estimate(cand, checked, sec_field), shape,
                                  [i for i, _ in probes], needs_check)
            why[FIELD] = sec_field
            both_cand = min(smallest, n_path)
            sec_both = (posting + build_path + min(smallest, n_path) * c.path_step
                        + both_cand * c.sort_item + (both_cand if needs_check else 0) * c.decode)
            options[BOTH] = Plan(BOTH, Estimate(both_cand, both_cand if needs_check else 0, sec_both), shape,
                                 [i for i, _ in probes], needs_check)
            why[BOTH] = sec_both
        elif probes:        # only conditions that take items away
            sec = n_path * c.path_step + sum(pr.estimate for _, pr in probes) * c.posting_entry \
                + n_path * c.sort_item + (n_path if needs_check else 0) * c.decode
            options[PATH] = Plan(PATH, Estimate(n_path, n_path if needs_check else 0, sec), shape,
                                 [i for i, _ in probes], needs_check)
            why[PATH] = sec
        if residual and not plus and PATH not in options:
            sec = n_path * c.path_step + n_path * c.decode
            options[PATH] = Plan(PATH, Estimate(n_path, n_path, sec), shape, [], residual)
            why[PATH] = sec
        # a scan of the path range decodes each record and checks everything on it
        scan_sec = span * c.scan_record
        options[RANGE] = Plan(RANGE, Estimate(span, span, scan_sec), shape, [], list(range(len(q.preds))))
        why[RANGE] = scan_sec
        best = min(options.values(), key=lambda p: p.estimate.seconds)
        best.why, best.costs = why, label
        return best

    # -- running a plan ----------------------------------------------------------------------
    def _path_ordinals(self, q: Query) -> Iterable[int]:
        """The ordinals the path index gives for the place and the reader,
        not yet in path order unless they come from a subtree."""
        index, reader = self.index, q.reader
        types = None if q.types is None else set(q.types)
        sets: list[set[int]] = []
        if q.parent is not None:
            sets.append(index.children(q.parent))
        if types is not None:
            sets.append(index.of_types(types) if len(types) > 1 else index.by_type.get(next(iter(types)), set()))
        if sets:
            base = min(sets, key=len)
            wanted = q.prefix
            return [o for o in base if index.placed(o, wanted, q.parent, types)
                    and (reader.unrestricted or reader.sees(index.path_of(o)))]
        if not reader.unrestricted and not reader.everything:
            return list(index.visible(reader, q.prefix))
        return index.under(q.prefix)

    def ordinals(self, q: Query, plan: Optional[Plan] = None, *,
                 gone: Callable[[], bool] = never_gone) -> tuple[list[int], Plan]:
        """The ordinals that meet the query, in path order, with the plan
        (its actuals filled in). Records are decoded only where the plan says
        a condition must be checked on them."""
        plan = plan or self.plan(q)
        started = time.perf_counter()
        stats = plan.actual = Actual()
        try:
            if plan.method == RANGE:
                out = [o for o, _ in self._range_rows(q, stats, gone, None)]
            else:
                out = self._check(q, plan, self._candidates(q, plan, stats, gone), stats, gone,
                                  all_preds=plan.method == POINT)
        finally:
            stats.seconds = time.perf_counter() - started
        stats.returned = len(out)
        self._feedback(plan)
        return out, plan

    def stream(self, q: Query, lsn: int, gone: Callable[[], bool] = never_gone,
               plan: Optional[Plan] = None) -> Iterator[dict]:
        """The documents that meet the query, in path order, each decoded
        only as it is taken (a cursor): a consumer that stops early reads no
        more. `plan` is filled in as it goes (`plan.actual`)."""
        plan = plan or self.plan(q)
        started = time.perf_counter()
        stats = plan.actual = Actual()
        try:
            if plan.method == RANGE:
                for _, doc in self._range_rows(q, stats, gone, lsn):
                    stats.returned += 1
                    yield doc
                return
            wanted = [q.preds[i] for i in (range(len(q.preds)) if plan.method == POINT else plan.residual)]
            for n, o in enumerate(self._candidates(q, plan, stats, gone)):
                if n % GONE_EVERY == 0 and gone():
                    raise Cancelled()
                doc = self.docs.by_ordinal(o, lsn)
                stats.read += 1
                if doc is None or not all(p.matches(doc, False) for p in wanted):
                    continue
                stats.returned += 1
                yield doc
        finally:
            stats.seconds = time.perf_counter() - started
            self._feedback(plan)

    def _candidates(self, q: Query, plan: Plan, stats: Actual, gone: Callable[[], bool]) -> list[int]:
        """The ordinals the index and the path index give, in path order,
        before the conditions they cannot answer exactly are checked."""
        index, reader = self.index, q.reader
        types = None if q.types is None else set(q.types)
        after = None if q.after is None else q.after.encode()
        key = index.key
        if plan.method == POINT:
            found = []
            for path in q.keys or ():
                o = self.docs._ord_from_store(path.encode())
                if o is not None and index.has(o) and (reader.unrestricted or reader.sees(path)):
                    found.append(o)
            stats.candidates = len(found)
            return sorted(found, key=key)
        sets: Optional[set[int]] = None
        minus: list[Probe] = []
        if plan.used:
            probes = [(i, self.probe(q.preds[i])) for i in plan.used]
            plus = sorted(((i, p) for i, p in probes if p is not None and not p.minus),
                          key=lambda ip: ip[1].estimate)
            minus = [p for _, p in probes if p is not None and p.minus]
            for _, p in plus:
                got = p.build()
                sets = got if sets is None else sets & got
                if not sets:
                    break
        if plan.method == PATH:
            base = self._path_ordinals(q)
            ordered = base if sets is None else [o for o in base if o in sets]
        elif plan.method == BOTH:
            path_set = set(self._path_ordinals(q))
            ordered = [o for o in (sets or set()) if o in path_set]
        else:       # FIELD: each candidate's place and rights from its resident path
            ordered = [o for o in (sets or set())
                       if index.placed(o, q.prefix, q.parent, types)
                       and (reader.unrestricted or reader.sees(index.path_of(o)))]
        for p in minus:
            take = p.build()
            ordered = [o for o in ordered if o not in take]
        if not isinstance(ordered, list):
            ordered = list(ordered)
        # a subtree (and the whole index) is already in path order
        if plan.method != PATH or q.parent is not None or q.types is not None \
                or (not reader.unrestricted and not reader.everything):
            ordered.sort(key=key)
        if after is not None:
            ordered = [o for o in ordered if key(o) > after]
        stats.candidates = len(ordered)
        if reader.hiding and q.user_fields():
            ordered = [o for o in ordered if self._sees_fields(q, o)]
        return ordered

    def _sees_fields(self, q: Query, o: int) -> bool:
        """A condition on a field hidden from the reader matches nothing."""
        fields = q.user_fields()
        if not fields or q.reader.everything:
            return True
        access = self.rights.access(q.reader.person, self.index.path_of(o))
        return all(access.sees_field(f) for f in fields)

    def _check(self, q: Query, plan: Plan, ordinals: list[int], stats: Actual,
               gone: Callable[[], bool], all_preds: bool = False) -> list[int]:
        """The ordinals whose records meet the conditions the index did not
        answer exactly (all of them for a point read)."""
        wanted = [q.preds[i] for i in (range(len(q.preds)) if all_preds else plan.residual)]
        if not wanted:
            return ordinals
        kept = []
        for n, o in enumerate(ordinals):
            if n % GONE_EVERY == 0 and gone():
                raise Cancelled()
            doc = self.docs.by_ordinal(o)
            stats.read += 1
            if doc is not None and all(p.matches(doc, False) for p in wanted):
                kept.append(o)
            else:
                stats.decoded += 1
        return kept

    def _range_rows(self, q: Query, stats: Actual, gone: Callable[[], bool],
                    lsn: Optional[int]) -> Iterator[tuple[int, dict]]:
        """The path range scanned: every record decoded and every condition
        checked on it, in path order, lazily."""
        index = self.index
        types = None if q.types is None else set(q.types)
        start = q.prefix.encode()
        if q.after is not None:
            start = max(start, q.after.encode() + b"\x00")
        n = 0
        for v in self.docs.store.scan(DOCS, start, prefix_end(q.prefix.encode()), lsn):
            if n % GONE_EVERY == 0 and gone():
                raise Cancelled()
            n += 1
            stats.candidates = n
            if v.value is None:
                continue
            o, doc = decode_doc(v.value)
            stats.read += 1
            if (doc.get("_kind") != kinds.ITEM or not index.has(o)
                    or not index.placed(o, q.prefix, q.parent, types)
                    or not (q.reader.unrestricted or q.reader.sees(doc["_key"]))
                    or not all(p.matches(doc, False) for p in q.preds)
                    or (q.reader.hiding and not self._sees_fields(q, o))):
                continue
            doc["_lsn"], doc["_ord"] = v.lsn, o
            yield o, doc

    def _feedback(self, plan: Plan) -> None:
        """A read that decoded far more records than estimated (the records
        it returns are not a miss): the next one of its shape is planned
        again."""
        a, e = plan.actual, plan.estimate
        if plan.shape is not None and a.read >= REPLAN_FLOOR and a.read > max(1, e.read, a.returned) * REPLAN_FACTOR:
            with self._lock:
                self._cache.pop(plan.shape, None)

    # -- the documents that are not items (legacy kinds) -------------------------------------------
    def documents(self, preds: list[Predicate], kind_names: Optional[list[str]], *,
                  at: Optional[int], within: Optional[set[int]],
                  stats: Optional[Actual] = None) -> tuple[list[int], str]:
        """The ordinals of live documents (of any kind) meeting `preds`: the
        smallest answering list of the general index checked on its records,
        or every live document when nothing answers it. Costed as the others
        are (a scan of all records against the index's candidates)."""
        c = self.costs
        docs = self.docs
        best: Optional[tuple[int, Callable[[], set[int]]]] = None
        for pred in preds:
            if not docs._usable(pred, kind_names):
                continue
            fid = docs.fields.get(pred.path)
            if fid is None:
                if pred.op in ("!=",) or (pred.op == "exists" and pred.value is False) or docs.fields_full:
                    continue
                return [], "point"
            ranges = pred.ranges(fid, docs._is_date(pred, kind_names))
            if ranges is None:
                continue
            estimate, build = docs._range_sources(ranges)
            if best is None or estimate < best[0]:
                best = (estimate, build)
        if docs.extra_lookup is not None:
            extra = docs.extra_lookup(preds, kind_names)
            if extra is not None and (best is None or extra[0] < best[0]):
                best = extra
        live = len(docs.columns.src)
        if best is not None and best[0] * (c.posting_entry + c.decode) < live * c.scan_record:
            found = best[1]()
            if within is not None:
                found &= within
            method = FIELD
        else:
            found = set(docs.columns.live()) if within is None else set(within)
            method = RANGE
        if stats is not None:
            stats.candidates = len(found)
        return sorted(found), method

    def estimate_documents(self, preds: list[Predicate], kind_names: Optional[list[str]]) -> int:
        """How many documents the smallest answering list names, or every
        live document when no condition can use the index (statistics only:
        nothing is decoded)."""
        docs = self.docs
        best: Optional[int] = None
        if docs.extra_lookup is not None:
            extra = docs.extra_lookup(preds, kind_names)
            if extra is not None:
                best = extra[0]
        for pred in preds:
            if not docs._usable(pred, kind_names):
                continue
            fid = docs.fields.get(pred.path)
            if fid is None:
                if pred.op in ("!=",) or (pred.op == "exists" and pred.value is False) or docs.fields_full:
                    continue
                return 0
            ranges = pred.ranges(fid, docs._is_date(pred, kind_names))
            if ranges is None:
                continue
            estimate = docs._range_sources(ranges)[0]
            best = estimate if best is None else min(best, estimate)
        return best if best is not None else sum(1 for _ in docs.columns.live())

    def point(self, key: str, at: Optional[int] = None) -> Optional[dict]:
        """One record by its path or key: the point plan, the way a graph
        walk reads each node it reaches (the walk's reads are counted here,
        so the engine's health tells what walks cost)."""
        self.point_reads += 1
        return self.docs.get(key, at)

    def health(self) -> dict:
        return {"planned": self.planned, "replanned": self.replanned, "reused": self.reused,
                "plans_cached": len(self._cache), "point_reads": self.point_reads, "costs": self.costs.to_json()}
