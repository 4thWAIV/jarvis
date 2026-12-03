"""A package's evidence: where it is, its manifest, what Tim knows of each
item, its index and its links (workflow.yaml gather, plan layout and the
steps set_knowledge_state, index and scoped_search; tim_knowledge).

Evidence is gathered once at the package level and reused by every run of
the package (Tim's answer, 2026-11-19):

    /work/<id>/packages/<package id>/evidence/      (records, the engine)
    data/work/<id>/packages/<package id>/evidence/  (bytes, on disk)

or `/packages/<package id>/evidence/` and `data/package/<package id>/
evidence/` for a package with no Work item. The content root maps each
disk folder to its path (knowledge_content.jarvis_roots), so every stored
file is an item there, split into sections and indexed by words and
meaning. In it:

    handoff.json       the handoff as submitted, hashed
    files/             each file entry, copied in, its name kept
    retrieved/         each fetched reference, `<type>-<id>.md`
    given/             each content entry, `<n>.md`, as given
    jarvis/            what JARVIS gathers from its own records
    sender-answers/    the sender's answers, `<n>.md` a time it is asked
    manifest.json      one row per stored file (`Row`), each with its type
                       once marked
    mark/              what the mark step read, extracted, marked and
                       scored, `<stored file>.json` for each (package_mark)

Every row carries Tim's knowledge state, set here by a program from where
the item came, never guessed by a model (`knowledge_state`). The evidence is
indexed urgently (`index_now`: read into the engine by the content child's
own reader at once; its vectors ahead of the background build,
vectors.build_rank), and `wait_indexed` waits for every item, its vectors
included, as long as it makes progress (`_wait_for`), then the run is in Error. Once indexed,
the package's own record, `<package id>.evidence` in the package's folder,
names every stored file and every record gathered, which the engine makes
its reference links (`link`).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from jarvis import data_paths, records
from jarvis.evidence_structured import SENDER_SESSION_FOUND  # noqa: F401 - one spelling
from jarvis.knowledge import paths as item_paths

FILES, RETRIEVED, GIVEN, JARVIS, SENDER_ANSWERS = (
    "files", "retrieved", "given", "jarvis", "sender-answers")
HANDOFF, MANIFEST = "handoff.json", "manifest.json"
# What a row says came of it (gather layout manifest.json).
OK, NOT_FOUND, FAILED = "ok", "not_found", "failed"
# Tim's three knowledge states (tim_knowledge, 2026-11-19).
KNOWS, HAD_ACCESS, PROBABLY_NOT = "knows", "had_access", "probably_does_not_know"
STATES = (KNOWS, HAD_ACCESS, PROBABLY_NOT)
# The manifest's row types beside the fourteen handoff types.
JARVIS_TYPE, SENDER_ANSWER = "jarvis", "sender_answer"
# The wait for the evidence to be indexed is judged by progress, never by a
# fixed time (a 2,300-text package needs what it needs, a stalled engine
# should fail at once): it ends in Error, naming the engine's state, when
# nothing has moved for this long (no item gaining a vector or being read,
# and no urgent commit in the engine).
INDEX_STALL_SEC = 120.0
# A backstop only, against a wait that makes progress forever: the longest
# a run waits for its evidence in all, however it is moving.
INDEX_BOUND_SEC = 2 * 60 * 60.0
INDEX_LOOK_SEC = 1.0
RECORD_TYPE = "evidence"


@dataclass
class Row:
    """One stored file (or one reference that gave none)."""
    id: str
    type: str                       # one of the 14, or jarvis / sender_answer
    source: str                     # its path, label, address or record path
    stored: Optional[str] = None    # its path inside evidence/, None when not stored
    sha256: Optional[str] = None
    size: Optional[int] = None
    resolved: str = OK              # ok | not_found | failed
    reason: str = ""                # why not, when not ok
    knowledge_state: str = PROBABLY_NOT
    entry: Optional[dict] = None    # the typed entry it came from
    origin: str = "handoff"         # handoff, label <id>, work item <id>, jarvis
    why: str = ""                   # a label's entry: why it matches (RetrievalSession)
    record: Optional[str] = None    # the JARVIS record it read, an item path
    # Its type, given by the mark step's program (evidence_structured.type_of):
    # test_results, build_log, ci_run, diff, session_transcript, data, prose,
    # or "no reader"; None until marked, and for a row that stored nothing.
    file_type: Optional[str] = None


@dataclass(frozen=True)
class Place:
    """Where one package's evidence is: on disk and in the engine."""
    work: Optional[str]
    package: str

    @property
    def _segs(self) -> tuple[Optional[str], str]:
        return (records.segment(self.work) if self.work else None,
                records.segment(self.package))

    @property
    def folder(self) -> Path:
        """On disk."""
        work, package = self._segs
        base = data_paths.work_dir() / work / "packages" if work else data_paths.package_dir()
        return base / package / item_paths.EVIDENCE

    @property
    def path(self) -> str:
        """In the engine: the one evidence path every step, search and
        instruction names."""
        return item_paths.package_evidence_folder(*self._segs)

    @property
    def record(self) -> str:
        """The package's own record: what it gathered, linked."""
        return f"{item_paths.parent(self.path)}/{self._segs[1]}.{RECORD_TYPE}"

    def item(self, stored: str) -> str:
        """A stored file's item path."""
        return f"{self.path}/{stored}"

    def write(self, stored: str, data: bytes) -> tuple[str, int]:
        """A file written into the evidence: its SHA-256 and size."""
        return write_file(self.folder / stored, data)


def write_file(target: Path, data: bytes) -> tuple[str, int]:
    """A file written whole, in one rename: its SHA-256 and size. A file
    already holding exactly these bytes is left as it is (same modified
    time), so a rerun's gather of unchanged evidence changes nothing the
    engine would read again and its vectors stay."""
    sha = hashlib.sha256(data).hexdigest()
    try:
        if target.stat().st_size == len(data) and target.read_bytes() == data:
            return sha, len(data)
    except OSError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.part")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return hashlib.sha256(data).hexdigest(), len(data)


def place_of(doc: dict) -> Place:
    """The evidence of a run's package (package_jobs' job record)."""
    return Place(doc.get("work") or None, doc["package"])


# ── the manifest ──────────────────────────────────────────────────────────

def read_manifest(place: Place) -> list[Row]:
    try:
        rows = json.loads((place.folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [Row(**r) for r in rows if isinstance(r, dict)]


def written_after(row: Row) -> bool:
    """Whether a row was written into the evidence after the gather step
    (the sender's answers, his Reject words on earlier runs): kept when the
    evidence is gathered again, never an input of gather, mark or research."""
    return row.type == SENDER_ANSWER or row.stored == TIM_REJECTED


def gathered_rows(rows: list[Row]) -> list[Row]:
    """The rows the gather step made: every row but those written after it
    (`written_after`). The mark and research steps read these alone (their
    inputs, step_cache.py)."""
    return [r for r in rows if not written_after(r)]


def drop_unlisted(place: Place, stored: list[Optional[str]],
                  kept_beside: tuple[str, ...] = ()) -> list[str]:
    """Every file of the evidence not in `stored` removed: what an earlier
    gather wrote that the gather now does not (package_gather, gathering
    again in place). The manifest stays, and so does whatever is under a
    folder of `kept_beside` (the mark step's output), but for the marks of
    a file removed (`<folder>/<stored>.json`). The stored paths removed."""
    named = {s for s in stored if s} | {MANIFEST}
    removed = []
    for path in sorted(place.folder.rglob("*")):
        rel = path.relative_to(place.folder).as_posix()
        if not path.is_file() or rel in named \
                or any(rel.startswith(f"{k}/") for k in kept_beside):
            continue
        path.unlink()
        for k in kept_beside:
            (place.folder / k / f"{rel}.json").unlink(missing_ok=True)
        removed.append(rel)
    return removed


def write_manifest(place: Place, rows: list[Row]) -> None:
    place.write(MANIFEST, json.dumps([asdict(r) for r in rows], indent=2,
                                     ensure_ascii=False).encode("utf-8"))


def add_sender_correction(place: Place, n: int, words: str) -> Row:
    """The sender's correction to its running job (package_jobs.amend, the
    nth), kept for the record beside its answers as `sender-answers/<k>.md`.
    Like them it is written after the gather step, so it is never an input
    of gather, mark or research (`gathered_rows`)."""
    return add_sender_answers(place, n, [{"id": "correction", "question": "A correction the "
                                          "sender added while the run was going"}],
                              {"correction": words}, title=f"The sender's correction {n}")


# ── what Tim knows of each item ──────────────────────────────────────────

# The stored files of JARVIS's own records, by what they are.
TIM_RECORD = "jarvis/tim.md"
# His Reject words on the package's earlier runs, written after the package
# was gathered (package_gather.refresh_tim) as a file of its own, as the
# sender's answers are: what was gathered stays as it was gathered, so the
# steps that read it (mark, research) are reused (step_cache.py), and his
# words reach the run as the revision it is (package_swarm).
TIM_REJECTED = "jarvis/tim-rejected.md"
WORK_ITEM_RECORD = "jarvis/work-item"
SENDER_SESSION = "jarvis/sender-session.md"


def _package_state(inbox_id: str) -> str:
    """A package presented to him counts as had access at most, never
    knows: a package is never assumed to have been read (Tim 2026-12-02,
    construction-drafts.md "The author's material in tiers"). Opened,
    answered or signed off, he had access to it; never opened, he probably
    does not know it."""
    from jarvis import package_inbox
    row = package_inbox.get(inbox_id)
    if row is None:
        return PROBABLY_NOT
    return HAD_ACCESS if (row.opened_at or row.answered_at or row.signed_off_at) \
        else PROBABLY_NOT


def _message_state(message_id: str) -> str:
    """His own words he knows; a message to him read to him or answered he
    knows; one still new he probably does not."""
    from jarvis import conversation_log
    try:
        item = conversation_log.get(int(message_id))
    except (TypeError, ValueError):
        item = None
    if item is None:
        return PROBABLY_NOT
    if not item.inbound:
        return KNOWS
    return KNOWS if item.state not in (None, conversation_log.MessageState.NEW) else PROBABLY_NOT


def knowledge_state(row: Row) -> str:
    """Tim's knowledge state of one gathered item, from where it came
    (workflow.yaml tim_knowledge knowledge_state): knows what he supplied,
    said or acted on; had access to what was where he could see it (a Work
    item, a workflow, an opened package); probably does not know the rest
    (test results, CI logs, agent transcripts, an agent's own notes, the
    sender's words, what could not be determined)."""
    if row.resolved != OK:
        return PROBABLY_NOT
    if row.type == JARVIS_TYPE:
        if row.stored in (TIM_RECORD, TIM_REJECTED):
            return KNOWS
        if (row.stored or "").startswith(WORK_ITEM_RECORD):
            return HAD_ACCESS
        return PROBABLY_NOT
    if row.type in ("work_item", "workflow"):
        return HAD_ACCESS
    if row.type == "package" and row.entry:
        return _package_state(row.entry.get("id", ""))
    if row.type == "message" and row.entry:
        return _message_state(row.entry.get("id", ""))
    return PROBABLY_NOT


# ── the index ─────────────────────────────────────────────────────────────

def _root_and_rel(folder: Path):
    """The content root a folder of JARVIS's is under, and its path
    relative to it."""
    from jarvis import knowledge_content
    real = os.path.realpath(folder)
    for root in knowledge_content.jarvis_roots():
        base = os.path.realpath(root.path)
        if real.startswith(base + os.sep):
            return root, os.path.relpath(real, base)
    raise LookupError(f"no content root holds {folder}")


# How often a file is read again when its read lost its write to another
# writer of the same item (the content child's watcher noting the new file,
# knowledge_content.Indexer.extract's "raced").
READ_ATTEMPTS = 5


def read_now(indexer, root, rel: str) -> str:
    """One file read into the engine now, read again while its read raced
    another writer of its path entry (the watcher's note of a new folder
    lands within milliseconds of the run's own), so the run's own read
    never leaves a file to the background reader."""
    outcome = indexer.extract(root, rel)
    for _ in range(READ_ATTEMPTS - 1):
        if outcome != "raced":
            break
        outcome = indexer.extract(root, rel)
    return outcome


def index_folder(folder: Path, uds=None) -> list[str]:
    """Every file under a folder of JARVIS's read into the engine now by the
    content child's own reader (knowledge_content.Indexer), ahead of the
    background scan so writes are indexed immediately; returns the item
    paths of the files it holds. A file the reader
    passes over (no item path, a sensitive name) is not one."""
    from jarvis import knowledge_content
    root, rel = _root_and_rel(folder)
    indexer = knowledge_content.Indexer(uds or records.uds())
    for found in indexer.scan(root, under=rel, reason="indexed at once"):
        read_now(indexer, root, found)
    return sorted(d["_path"] for d in indexer.known(root, rel).values())


def index_now(place: Place, uds=None) -> list[str]:
    """The package's evidence read into the engine now (`index_folder`)."""
    return index_folder(place.folder, uds)


def index_files(paths, uds=None) -> list[str]:
    """These files of JARVIS's (a step's own writing: research.md, prep.md)
    read into the engine now, their text and sections, by the content
    child's own reader; their meaning vectors follow in the background and
    nothing waits on them (the swarm never waits on vectors for what it has
    just written). The item paths read; a file no content root holds, or
    the content child's rule passes over (knowledge_content.wanted: a run's
    bookkeeping, a sensitive name, out of scope), is not one."""
    from jarvis import fs_watch, knowledge_content
    from jarvis.knowledge.uds import Stream
    indexer = knowledge_content.Indexer(uds or records.uds())
    out = []
    for path in map(Path, paths):
        if not path.is_file():
            continue
        try:
            root, rel_dir = _root_and_rel(path.parent)
        except LookupError:
            continue
        rel = os.path.normpath(os.path.join(rel_dir, path.name))
        if not knowledge_content.wanted(root, rel):
            continue                       # the content child's own rule passes it over
        item = knowledge_content.item_path(root, rel)
        stat = fs_watch.stat_of(str(path))
        if item is None or stat is None:
            continue
        held = indexer.uds.get(knowledge_content.WRITER, item, {Stream.DATA})
        indexer.note(root, rel, stat, (held.data or {}) if held is not None else None)
        read_now(indexer, root, rel)
        out.append(item)
    return out


@dataclass
class Waiting:
    """What is still not indexed, and why it cannot be."""
    paths: list[str] = field(default_factory=list)
    off: bool = False               # no embedding model: said when the wait ends
    # What has been made so far (items read, items complete): with the
    # engine's count of urgent commits, the wait's progress is any change.
    progress: tuple = (0, 0)


def not_indexed(items: list[str], uds=None, text_only: tuple = (),
                vectors: bool = True) -> Waiting:
    """Of these items, those not yet indexed: their text not read yet, or a
    vector (whole or a section's) not made yet. An unreadable file has
    nothing to index and is done. An item under one of `text_only` is
    waited for only until its text is read: what the program reads back
    from its own file (the mark step's output) is never searched by meaning
    on the run's path, so its vectors are made in the background. With
    `vectors` False no item waits for its vectors."""
    from jarvis.knowledge.uds import Stream
    from jarvis.knowledge_content import WRITER
    uds = uds or records.uds()
    out = Waiting()
    read = complete = 0
    for path in items:
        item = uds.get(WRITER, path, {Stream.DATA, Stream.VECTORS})
        if item is None or (item.data or {}).get("state") == "pending":
            out.paths.append(path)
            continue
        read += 1
        made = item.vectors
        if made is not None and made.get("complete"):
            complete += 1
        if not vectors or made is None or any(part in path for part in text_only):
            continue
        if made.get("state") == "off":
            out.off = True
            out.paths.append(path)
        elif not made.get("complete"):
            out.paths.append(path)
    out.progress = (read, complete)
    return out


def engine_build(uds=None) -> dict:
    """The engine's vector build as `/v1/health` gives it (state, texts
    waiting, pass, with `stall`'s last commit, what its build thread waits
    on and its urgent commits, merged in); empty when it cannot be read."""
    try:
        status, payload = (uds or records.uds()).transport.request("GET", "/v1/health", None, 5.0)
    except Exception:  # noqa: BLE001 - a wait that cannot ask the engine goes by the items alone
        return {}
    vectors = (payload or {}).get("vectors") if status == 200 and isinstance(payload, dict) else None
    if not isinstance(vectors, dict) or not isinstance(vectors.get("build"), dict):
        return {}
    return {**vectors["build"], **(vectors.get("stall") or {})}


def build_state(build: dict) -> str:
    """The engine's build state in plain words, for an Error's reason."""
    if not build:
        return "The engine's index build could not be read."
    age = build.get("last_commit_age_sec")
    last = "it has made no commit since it started" if age is None else f"its last commit was {age:g} s ago"
    waits = build.get("waiting_sec")
    on = f"its build thread is waiting on {build.get('waiting_on')}" + (f" for {waits:g} s" if waits else "")
    return (f"The engine's index build is {build.get('state')}: {build.get('texts_waiting')} text(s) "
            f"waiting (pass {build.get('pass')}), {build.get('urgent_waiting')} urgent job(s) queued; "
            f"{last}; {on}.")


SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic


def wait_indexed(place: Place, step: str, uds=None, text_only: tuple = (),
                 vectors: bool = True) -> list[str]:
    """Index the evidence now and wait until every item is indexed, its
    vectors included unless `vectors` is False (a step after gather, which
    waited for every vector of the evidence it gathered: what was written
    since is waited for only until its text is read), at most
    as long as it is making progress (`_wait_for`); then the run is in Error
    (package_jobs.Blocked). The wait is timed in the step's report
    (run_report.wait). The items' paths."""
    from jarvis import run_report
    with run_report.wait("indexing", f"{step}: the evidence"
                         + ("" if vectors else ", words only")) as extra:
        return _wait_indexed(place, step, uds, text_only, vectors, extra)


def wait_lost_vectors(place: Place, step: str, items: list[str], uds=None) -> list[str]:
    """A reused gather's evidence (`items`, the package's record's
    `gathered`) given back the vectors it has lost since it was gathered (an
    engine rebuild, the embedding model installed again): waited for as a
    fresh gather waits for them (`_wait_for`), then the run is in Error;
    never research on evidence its meaning is missing from. The
    wait is named in the step's report (run_report.wait) only when there is
    one. The items that had lost their vectors."""
    from jarvis import run_report
    lost = not_indexed(list(items), uds).paths
    if lost:
        with run_report.wait("indexing", f"{step}: the evidence's meaning, lost since it "
                             f"was gathered", items=len(lost)) as extra:
            _wait_for(step, lost, uds, (), True, extra)
    return lost


def _wait_indexed(place: Place, step: str, uds, text_only: tuple, vectors: bool,
                  extra: Optional[dict] = None) -> list[str]:
    return _wait_for(step, index_now(place, uds), uds, text_only, vectors, extra)


def _wait_for(step: str, items: list[str], uds, text_only: tuple, vectors: bool,
              extra: Optional[dict] = None) -> list[str]:
    """Wait until every item is indexed. Judged by progress: the wait goes
    on while items are being read or completed, or the engine commits
    urgent vectors (the package may be behind an older one), and ends in
    Error (Blocked), naming the engine's build state (also kept in `extra`,
    the wait's record in timing.json), when none of that has moved for
    INDEX_STALL_SEC, or at INDEX_BOUND_SEC in all."""
    from jarvis.package_jobs import Blocked
    started = moved = CLOCK()
    last = None
    while True:
        waiting = not_indexed(items, uds, text_only, vectors)
        if not waiting.paths:
            return items
        now = CLOCK()
        build = engine_build(uds)
        mark = (waiting.progress, build.get("urgent_commits"))
        if mark != last:
            last, moved = mark, now
        stalled = now - moved >= INDEX_STALL_SEC
        if stalled or now - started >= INDEX_BOUND_SEC:
            state = build_state(build)
            cause = (f"nothing was indexed for {INDEX_STALL_SEC / 60:g} minutes" if stalled else
                     f"the evidence was still being indexed after {INDEX_BOUND_SEC / 3600:g} hours, "
                     f"the longest a run waits")
            if extra is not None:
                extra.update({"engine": build, "why": cause, "engine_state": state})
            off = (" No embedding model is installed, so their meaning is never indexed."
                   if waiting.off else "")
            raise Blocked(step, f"{len(waiting.paths)} of the package's {len(items)} evidence "
                          f"file(s) were not indexed: {cause}.{off} {state}",
                          f"JARVIS read the evidence into the knowledge engine at once and "
                          f"waited for its words{' and meaning' if vectors else ''} to be indexed, "
                          f"as long as the engine kept making progress "
                          f"(still waiting: {', '.join(waiting.paths[:5])}).",
                          "Install the embedding model (Settings, Knowledge), then a new run."
                          if waiting.off else
                          "Check Settings, Knowledge (indexing on, the engine running; the "
                          "state above says what its build waits on); once it indexes, a new run.")
        SLEEP(INDEX_LOOK_SEC)


# ── the package's links ──────────────────────────────────────────────────

def link(place: Place, items: list[str], rows: list[Row], key: str = "",
         code: Optional[dict] = None) -> str:
    """The package's own record, naming each stored file and each record it
    gathered: the engine makes a reference link from it to each (the first
    step of co-use), with the gather unit's key and the code that gathered
    it (`gather_code`, which a later run compares with its own). Its path."""
    gathered = list(dict.fromkeys(items))
    read = list(dict.fromkeys(r.record for r in rows if r.record and item_paths.is_path(r.record)))
    records.write(place.record, {"package": place.package, "work": place.work,
                                 "evidence": place.path, "gathered": gathered, "records": read,
                                 "rows": len(rows), "gathered_at": time.time(),
                                 "gather_key": key, "gather_code": code},
                  by=records.JARVIS, change="evidence gathered",
                  summary=f"{len(gathered)} file(s), {len(read)} record(s)")
    return place.record


def gathered(place: Place) -> Optional[dict]:
    """The package's record once its evidence is gathered, else None."""
    rec = records.get(place.record)
    return rec.data if rec is not None and rec.data.get("gathered_at") else None


# ── the sender's answers ─────────────────────────────────────────────────

def add_sender_answers(place: Place, round_no: int, questions: list[dict],
                       answers: dict, *, title: str = "") -> Row:
    """The sender's answers to one round of questions (`round_no`, its
    run's round), written as `sender-answers/<n>.md`, n counting every time
    the package's sender answered, across its runs (the evidence is the
    package's, so a later run's answers never overwrite an earlier run's):
    a row in the manifest and indexed as it is written (swarm ask_sender;
    gather index)."""
    heading = title or "The sender's answers, round " + str(round_no)
    lines = [f"# {heading}", ""]
    asked = {q.get("id"): q.get("question", "") for q in questions}
    for key, answer in answers.items():
        lines += [f"## {key}: {asked.get(key, '')}", "", str(answer), ""]
    rows = read_manifest(place)
    n = 1 + sum(1 for r in rows if r.type == SENDER_ANSWER)
    stored = f"{SENDER_ANSWERS}/{n}.md"
    sha, size = place.write(stored, "\n".join(lines).encode("utf-8"))
    rows = [r for r in rows if r.stored != stored]
    row = Row(id=f"answers-{n}", type=SENDER_ANSWER,
              source=f"round {round_no}" if not title else title.lower(),
              stored=stored, sha256=sha, size=size, origin="sender")
    row.knowledge_state = knowledge_state(row)
    write_manifest(place, rows + [row])
    try:
        index_now(place)
    except Exception:  # noqa: BLE001 - the content child reads it once the engine answers
        pass
    return row
