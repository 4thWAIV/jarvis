"""The package's evidence in tiers, ordered by source (construction-drafts.md
"The author's material in tiers, ordered by source", approved by Tim
2026-12-02 as a stop gap until the document language replaces the evidence
format). It replaces the working set's question filter, which dropped every
sentence bearing on no single question.

Every marked sentence and fact of the evidence is one `Item`, in source
order (each file's items together in the file's own order, the files in
the evidence's order), keeping its labels, its scores against the
handoff's questions, its file's knowledge state, and one tier (`tier_of`);
none is cut:

  high    Tim's own record on the work (Part 1 of jarvis/tim.md);
          anything bearing on a decision question unless it has a remove
          label; anything with a keep or fix label (background included)
  medium  unlabelled prose; facts the program read (logs, CI, test
          results); a question-bearing sentence with a remove label
  low     a remove-labelled sentence bearing on no question

A tier comes only from the labels and the questions, never from the
knowledge state. The knowledge state stays on every item as a separate
mark (an earlier package counts as had access at most,
package_evidence._package_state).

The sender's request (handoff.json) is given whole, as the sender's, at
the top of every participant's first message (package_swarm.sender_request)
and is never tiered: its items read as `SENDER`. The sender's own files
are tiered and marked from the sender (`File.from_sender`).

Every participant reads the evidence through one tagged interface, its
tools on its role's own tool server (role_mcp.py): `evidence_overview`
(the map), `evidence_items` (by tier, file, question or label, in source
order), `evidence_search` and `evidence_around`; every answer carries each
item's tier, labels, scores and state. A labelled file read with
read_package_file or found with search_package_files comes back tagged,
never as plain text (`Evidence.tagged`, role_files.py). A participant's
share of what Tim knows (sessions.SHARES; Tim's reader: knows and had
access only) holds for its tools too (`--share`).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from jarvis import briefing_labels, pages, package_evidence as pe, roles

HIGH, MEDIUM, LOW = "high", "medium", "low"
TIERS = (HIGH, MEDIUM, LOW)
# The sender's request (handoff.json): given whole, never tiered.
SENDER = "sender_request"
# Classification's own score for an item bearing on no question
# (sessions.BACKGROUND): never a question.
BACKGROUND = "background"
# A score counts at this or more (the marking and classification floor).
BEARS = 0.5
# What the map says of the sending session's whole transcript, kept and
# never marked (package_mark.NOT_MARKED).
TRANSCRIPT_NOTE = ("the sending session's whole transcript, never marked whole: what JARVIS "
                   "found in it is jarvis/sender-session-found.md; read the rest with "
                   "find_in_sender_transcript and read_sender_transcript")
# A page of items a tool gives, and the characters of a tagged window.
ITEMS_PAGE = 100
WINDOW_CHARS = 48 * 1024
SUMMARY_CHARS = 160
# The most of one file read to tag it (an evidence file is bounded by
# content_sections; this only keeps a bad file from taking the server).
READ_MAX_BYTES = 16 * 1024 * 1024

_HEADING = re.compile(r"[ \t]{0,3}#{1,6}[ \t]+(.*?\S)[ \t]*#*[ \t]*")
_SENTENCE = re.compile(r"(.+?[.!?])(?:\s|$)", re.DOTALL)


def summary_line(text: str) -> str:
    """A file's one line: its first heading, else its first sentence."""
    lines = (text or "").splitlines()
    heading = next((match for line in lines if (match := _HEADING.fullmatch(line))), None)
    if heading:
        line = heading.group(1)
    else:
        lines = [l.strip() for l in lines if re.search(r"[^\W\d_]", l)]
        first = " ".join(lines[:3])
        found = _SENTENCE.match(first)
        line = found.group(1) if found else first
    line = " ".join(line.split())
    return line if len(line) <= SUMMARY_CHARS else line[:SUMMARY_CHARS - 1] + "…"


def _tag(tag: str, text: str, **attrs) -> str:
    """sessions._tag (sessions imports the role server, which imports this)."""
    from jarvis import sessions
    return sessions._tag(tag, text, **attrs)


def _kinds() -> dict[str, str]:
    return {label.name: label.kind for label in briefing_labels.LABELS}


# ── the items ─────────────────────────────────────────────────────────────

@dataclass
class File:
    """One stored file of the evidence, as its heading says it."""
    stored: str
    type: str
    size: Optional[int]
    state: str
    from_sender: bool
    summary: str = ""
    marked: bool = False

    @property
    def is_request(self) -> bool:
        return self.stored == pe.HANDOFF


@dataclass
class Item:
    """One marked sentence or fact, in its file, with its tier."""
    file: str
    id: str
    text: str
    start: Optional[int]
    end: Optional[int]
    state: str
    labels: dict = field(default_factory=dict)       # each label at BEARS or more
    questions: dict = field(default_factory=dict)    # each handoff question at BEARS or more
    fact: bool = False
    tier: str = MEDIUM
    from_sender: bool = False

    @property
    def key(self) -> str:
        return f"{self.file}#{self.id}"

    def json(self) -> dict:
        """The item as every tool answer carries it."""
        out = {"file": self.file, "id": self.id, "tier": self.tier, "labels": self.labels,
               "questions": self.questions, "state": self.state,
               "kind": "fact" if self.fact else "sentence", "text": self.text,
               "position": {"start": self.start, "end": self.end}}
        if self.from_sender:
            out["from"] = "the sender"
        return out

    def attrs(self) -> dict:
        """Its tags, inline in a tagged file."""
        return {"id": self.id, "tier": self.tier,
                "labels": _scores(self.labels) or None,
                "questions": _scores(self.questions) or None, "state": self.state}


def _scores(scores: dict) -> str:
    return " ".join(f"{k} {v:g}" for k, v in sorted(scores.items(), key=lambda kv: -kv[1]))


def tier_of(item: Item, own_record: bool, kinds: dict[str, str]) -> str:
    """The item's tier (the approved rules, in this order), from its
    labels and questions only, never its knowledge state: Tim's own record
    on the work is high; bearing on a decision question, high, or medium
    with a remove label; a remove label bearing on no question, low; a keep
    or fix label, high; the rest (unlabelled prose, the program's facts)
    medium."""
    if own_record:
        return HIGH
    found = {kinds.get(label) for label in item.labels}
    remove = briefing_labels.REMOVE in found
    if item.questions:
        return MEDIUM if remove else HIGH
    if remove:
        return LOW
    if found & {briefing_labels.KEEP, briefing_labels.FIX}:
        return HIGH
    return MEDIUM


def _own_record_ends(text: str) -> int:
    """Where Tim's own record on the work ends in jarvis/tim.md: at its
    Part 2 (what he said elsewhere), else the whole file."""
    from jarvis import package_gather
    at = text.find(package_gather.ELSEWHERE_PART)
    return at if at >= 0 else len(text)


def _items_of(entry: dict, f: File, asked: set[str]) -> list[Item]:
    marks = entry.get("marks") or {}
    bears = {q.get("item"): {k: v for k, v in (q.get("scores") or {}).items()
                             if k in asked and isinstance(v, (int, float)) and v >= BEARS}
             for q in marks.get("questions") or []}
    out = []
    for p in marks.get("parts") or []:
        pos = p.get("position") or {}
        labels = {k: v for k, v in (p.get("scores") or {}).items()
                  if isinstance(v, (int, float)) and v >= BEARS}
        out.append(Item(f.stored, str(p.get("id")), p.get("segment") or "", pos.get("start"),
                        pos.get("end"), f.state, labels, bears.get(p.get("id")) or {},
                        from_sender=f.from_sender))
    for x in marks.get("facts") or []:
        pos = x.get("position") or {}
        text = (f"{x.get('field')}: {x.get('value')}" if x.get("field") else str(x.get("value")))
        out.append(Item(f.stored, str(x.get("id")), text, pos.get("start"), pos.get("end"),
                        f.state, {}, bears.get(x.get("id")) or {}, fact=True,
                        from_sender=f.from_sender))
    out = [i for i in out if i.text.strip()]
    out.sort(key=lambda i: (i.start if i.start is not None else 1 << 62, i.end or 0))
    return out


class Evidence:
    """The gathered evidence's files and items, tiered, in source order;
    `states`, a participant's share (None: every state)."""

    def __init__(self, rows, texts: dict[str, str], marked: dict, question_order: list[str],
                 states: Optional[tuple[str, ...]] = None):
        self.questions = list(question_order)
        self.asks = {q.get("id"): q.get("asks") for q in marked.get("questions") or []}
        self.texts = texts
        kinds = _kinds()
        by_file = {e.get("file"): e for e in marked.get("files") or []}
        self.files: list[File] = []
        self.items: list[Item] = []
        asked = set(self.questions)
        for r in pe.gathered_rows(list(rows)):
            if not r.stored or (states is not None and r.knowledge_state not in states):
                continue
            f = File(r.stored, r.file_type or r.type, r.size, r.knowledge_state,
                     getattr(r, "origin", "") in ("handoff", "sender")
                     or r.stored == pe.HANDOFF,
                     summary_line(texts.get(r.stored, "")), r.stored in by_file)
            self.files.append(f)
            if not f.marked:
                continue
            items = _items_of(by_file[r.stored], f, asked)
            ends = (_own_record_ends(texts.get(r.stored, "")) if r.stored == pe.TIM_RECORD
                    else -1)
            for i in items:
                i.tier = (SENDER if f.is_request else
                          tier_of(i, i.start is not None and i.start < ends, kinds))
            self.items.extend(items)
        self._file = {f.stored: f for f in self.files}

    @classmethod
    def load(cls, folder: Path, states: Optional[tuple[str, ...]] = None) -> "Evidence":
        """The evidence in a package's evidence folder, as its manifest, the
        mark step's output and the handoff give it (the role's tool server
        reads it so). Every file is read through folder_readers."""
        from jarvis import package_mark
        folder = Path(folder)
        try:
            rows = [pe.Row(**r) for r in json.loads(_read(folder, pe.MANIFEST))
                    if isinstance(r, dict)]
        except (OSError, ValueError):
            rows = []
        marked = package_mark.marked_in(folder, lambda rel: _read(folder, rel)) or {}
        try:
            handoff = json.loads(_read(folder, pe.HANDOFF))
        except (OSError, ValueError):
            handoff = {}
        order = [q.get("id") for q in handoff.get("questions") or [] if q.get("id")]
        if not order:
            order = [q.get("id") for q in marked.get("questions") or []
                     if q.get("id") and q.get("id") != BACKGROUND]
        texts = {}
        for r in rows:
            if r.stored:
                try:
                    texts[r.stored] = _read(folder, r.stored)
                except (OSError, ValueError):
                    continue
        return cls(rows, texts, marked, order, states)

    # -- reads -----------------------------------------------------------------
    def file(self, stored: str) -> Optional[File]:
        return self._file.get(stored)

    def tiered(self) -> list[Item]:
        """Every item but the sender's request's."""
        return [i for i in self.items if i.tier != SENDER]

    def of_tier(self, tier: str) -> list[Item]:
        return [i for i in self.items if i.tier == tier]

    def question_id(self, name: str) -> Optional[str]:
        """A question by its id, or its short name in a mark (q1, q2 ...)."""
        if name in self.questions:
            return name
        found = re.fullmatch(r"q(\d+)", name or "")
        if found and 0 < int(found.group(1)) <= len(self.questions):
            return self.questions[int(found.group(1)) - 1]
        return None

    def map(self) -> dict:
        """What each tier holds, per file and per question: its items and
        their tokens (the first turn's map, and evidence_overview)."""
        def counts(items):
            out = {}
            for t in TIERS:
                said = [i for i in items if i.tier == t]
                out[t] = {"items": len(said), "tokens": sum(pages.tokens(i.text) for i in said)}
            return out
        tiered = self.tiered()
        files = []
        for f in self.files:
            entry = {"file": f.stored, "type": f.type, "size": f.size, "state": f.state,
                     "summary": f.summary}
            if f.from_sender:
                entry["from"] = "the sender"
            if f.is_request:
                entry["given"] = "whole, as the sender's request"
            elif f.marked:
                entry["tiers"] = counts([i for i in tiered if i.file == f.stored])
            else:
                entry["tiers"] = None
                if f.stored == pe.SENDER_SESSION:
                    entry["not_marked"] = TRANSCRIPT_NOTE
            files.append(entry)
        questions = [{"question": q, "asks": self.asks.get(q) or q,
                      "tiers": counts([i for i in tiered if q in i.questions])}
                     for q in self.questions]
        questions.append({"question": None, "asks": "bearing on no question",
                          "tiers": counts([i for i in tiered if not i.questions])})
        return {"files": files, "questions": questions, "tiers": counts(tiered)}

    def select(self, tier: Optional[str] = None, file: Optional[str] = None,
               question: Optional[str] = None, label: Optional[str] = None) -> list[Item]:
        """The items matching every filter given, in source order."""
        q = self.question_id(question) if question else None
        if question and q is None and question not in ("none", "background"):
            raise ValueError(f"No question {question!r}; the questions are "
                             + ", ".join(self.questions) + ".")
        out = []
        for i in self.items:
            if tier and i.tier != tier:
                continue
            if file and i.file != file:
                continue
            if question:
                if q is not None and q not in i.questions:
                    continue
                if q is None and i.questions:
                    continue
            if label and label not in i.labels:
                continue
            out.append(i)
        return out

    def around(self, file: str, item_id: str, before: int = 5, after: int = 5) -> list[Item]:
        mine = [i for i in self.items if i.file == file]
        at = next((n for n, i in enumerate(mine) if i.id == item_id), None)
        if at is None:
            raise ValueError(f"No item {item_id!r} in {file}.")
        return mine[max(0, at - before):at + after + 1]

    def search(self, words: str) -> list[Item]:
        wanted = words.casefold()
        return [i for i in self.items if wanted in i.text.casefold()]

    # -- a labelled file, tagged ------------------------------------------------
    def tagged(self, stored: str, offset: int = 0) -> Optional[dict]:
        """One window of a labelled file with each of its items tagged in
        place (its id, tier, labels, scores and state), from character
        `offset`; None when the file has no marks here. A window ends at a
        line's end and never inside an item; an item overlapping one
        already tagged is given beside the text (`also`)."""
        f = self.file(stored)
        if f is None or not f.marked or stored not in self.texts:
            return None
        text = self.texts[stored]
        offset = max(0, min(offset, len(text)))
        end = min(len(text), offset + WINDOW_CHARS)
        if end < len(text):
            nl = text.rfind("\n", offset, end)
            end = nl + 1 if nl > offset else end
        mine = [i for i in self.items if i.file == stored and i.start is not None
                and i.end is not None]
        for i in mine:
            if i.start < end < i.end:
                end = i.end
        rendered, also, at = [], [], offset
        for i in mine:
            if i.end <= offset or i.start >= end:
                continue
            if i.start < at:
                also.append(i.json())
                continue
            rendered.append(text[at:i.start])
            rendered.append(_tag("s", text[i.start:i.end], **i.attrs()))
            at = i.end
        rendered.append(text[at:end])
        out = {"file": stored, "tagged": True, "state": f.state, "type": f.type,
               "text": "".join(rendered), "next_offset": end if end < len(text) else None}
        if f.from_sender:
            out["from"] = "the sender"
        if f.is_request:
            out["tier"] = SENDER
        if also:
            out["also"] = also
        return out

    def tagged_line(self, stored: str, line: int) -> Optional[list[dict]]:
        """The items on one line of a labelled file (1-based), for a search
        hit there; None when the file has no marks here."""
        f = self.file(stored)
        if f is None or not f.marked or stored not in self.texts:
            return None
        text = self.texts[stored]
        start = 0
        for _ in range(max(0, line - 1)):
            nl = text.find("\n", start)
            if nl < 0:
                return []
            start = nl + 1
        nl = text.find("\n", start)
        end = len(text) if nl < 0 else nl
        return [i.json() for i in self.items if i.file == stored and i.start is not None
                and i.end is not None and i.start < max(end, start + 1) and i.end > start]


def _read(folder: Path, relative: str) -> str:
    """A file of the evidence folder, whole, read through folder_readers
    (no link followed)."""
    from jarvis import folder_readers
    from jarvis.folder_contract import FolderError
    try:
        with folder_readers.opened_file(Path(folder), Path(relative)) as (fd, info):
            data = folder_readers.pread(fd, min(info.st_size, READ_MAX_BYTES), 0)
    except FolderError as e:
        raise OSError(f"{relative}: {e}") from None
    return data.decode("utf-8", "replace")


# ── the tools (role_mcp.py) ───────────────────────────────────────────────

NAMES: tuple[str, ...] = roles.EVIDENCE_TOOLS
OVERVIEW, ITEMS, SEARCH, AROUND = NAMES

_TIER = {"type": "string", "enum": list(TIERS) + [SENDER],
         "description": "high, medium or low (sender_request: the sender's request, given "
                        "whole)."}
_FILE = {"type": "string", "description": "A stored file of the evidence, as the map names it "
                                          "(such as files/plan.md)."}
_AFTER = {"type": "integer", "minimum": 0,
          "description": "The `next` of the page before."}

SPECS: list[dict] = [
    {"name": OVERVIEW,
     "description": ("The map of the package's evidence: each file with its knowledge state "
                     "and how many items (and tokens) each tier holds in it, the same per "
                     "question, and the questions. Read only."),
     "inputSchema": {"type": "object", "properties": {}, "required": [],
                     "additionalProperties": False}},
    {"name": ITEMS,
     "description": ("The evidence's items (sentences and facts) in source order, each with "
                     "its tier, labels, scores against the questions and knowledge state; "
                     "filtered by any of tier, file, question (its id or q1, q2 ...; none for "
                     "items bearing on no question) and label. Read only."),
     "inputSchema": {"type": "object", "properties": {
         "tier": _TIER, "file": _FILE,
         "question": {"type": "string"},
         "label": {"type": "string", "enum": [l.name for l in briefing_labels.LABELS]},
         "after": _AFTER},
         "required": [], "additionalProperties": False}},
    {"name": SEARCH,
     "description": ("The items holding these words (not case sensitive), in source order, "
                     "each tagged as evidence_items gives it; optionally in one tier or file. "
                     "Read only."),
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "The words to find, as written."},
         "tier": _TIER, "file": _FILE, "after": _AFTER},
         "required": ["text"], "additionalProperties": False}},
    {"name": AROUND,
     "description": ("The items before and after one item in its file, in source order, each "
                     "tagged. Read only."),
     "inputSchema": {"type": "object", "properties": {
         "file": _FILE, "id": {"type": "string", "description": "The item's id (s4, f2 ...)."},
         "before": {"type": "integer", "minimum": 0, "maximum": 50},
         "after": {"type": "integer", "minimum": 0, "maximum": 50}},
         "required": ["file", "id"], "additionalProperties": False}},
]


class Tools:
    """The tagged tools over one evidence folder and a share of it (the
    role server's `--evidence` and `--share`), loaded when first asked."""

    def __init__(self, folder: Optional[Path] = None,
                 states: Optional[tuple[str, ...]] = None):
        self.folder = Path(os.path.abspath(folder)) if folder else None
        self.states = states
        self._evidence: Optional[Evidence] = None

    def evidence(self) -> Evidence:
        if self.folder is None:
            raise ValueError("You were given no evidence to read.")
        if self._evidence is None:
            self._evidence = Evidence.load(self.folder, self.states)
        return self._evidence

    def stored_of(self, path: Path) -> Optional[str]:
        """A path's stored name in the evidence folder, else None."""
        if self.folder is None:
            return None
        try:
            return Path(os.path.normpath(path)).relative_to(self.folder).as_posix()
        except ValueError:
            return None

    def tagged(self, path: Path, offset: int = 0) -> Optional[dict]:
        stored = self.stored_of(path)
        return None if stored is None else self.evidence().tagged(stored, offset)

    def tagged_line(self, path: Path, line: int) -> Optional[list[dict]]:
        stored = self.stored_of(path)
        return None if stored is None else self.evidence().tagged_line(stored, line)


def _page(items: list[Item], after: int) -> dict:
    shown = items[after:after + ITEMS_PAGE]
    nxt = after + len(shown)
    return {"items": [i.json() for i in shown], "total": len(items),
            "next": nxt if nxt < len(items) else None}


def call(tools: Tools, tool: str, arguments: dict) -> tuple[bool, str]:
    """One tagged tool's answer, as JSON text, or why it was refused."""
    try:
        ev = tools.evidence()
        after = int(arguments.get("after") or 0)
        if tool == OVERVIEW:
            body = {"asked": [{"id": q, "short": f"q{n}", "asks": ev.asks.get(q) or q}
                              for n, q in enumerate(ev.questions, 1)], **ev.map()}
        elif tool == ITEMS:
            body = _page(ev.select(arguments.get("tier"), arguments.get("file"),
                                   arguments.get("question"), arguments.get("label")), after)
        elif tool == SEARCH:
            words = str(arguments.get("text") or "").strip()
            if not words:
                return False, "Give the words to find."
            found = [i for i in ev.search(words)
                     if (not arguments.get("tier") or i.tier == arguments["tier"])
                     and (not arguments.get("file") or i.file == arguments["file"])]
            body = {"text": words, **_page(found, after)}
        elif tool == AROUND:
            body = {"items": [i.json() for i in ev.around(
                str(arguments.get("file") or ""), str(arguments.get("id") or ""),
                int(arguments.get("before", 5)), int(arguments.get("after", 5)))]}
        else:
            return False, f"No evidence tool called {tool!r}."
    except (ValueError, TypeError, OSError) as e:
        return False, str(e) or type(e).__name__
    return True, json.dumps(body, ensure_ascii=False)
