"""Items at paths: the engine's side of the UDS interface (round 1 of the
plan in docs/planning/knowledge-engine/plan-uds.md).

An item lives at one path (`paths.py`) and the path is the key to all of
its streams. Its document (family DOCS, key the path) holds its path entry
and versioning fields (`kinds.ITEM_SYSTEM`) and its data: fields of any
shape, every one indexed. Its content stream (family CONTENT, same key)
holds its text, its sections and the reference to its file; the file's
bytes stay where they are. Both are written in one log transaction, so
they share one commit order and become visible together.

Every write is a version. A version records who wrote it (`_by`, the person
whose rights apply; `_agent` and `_model` when an AI wrote for him), what
kind of change it was (`_change`) and its summary, and when (`_at`, seconds,
never earlier than any write before it). Compaction keeps every version of
an item (store.HISTORY_FAMILIES), so `get` takes a version or a time and
`history` and `diff` read them; a delete is a version too (a tombstone) and
keeps the history; only `forget` erases it. Old versions are never in an
index: the indexes describe the newest state only.

A transaction writes several items at once, with conditions checked under
the store's commit lock: a write may name the version it expects (`0`:
the path is not taken) or say the path must not be taken (`absent`). A
condition that does not hold refuses the whole transaction
(`ConditionFailed`) and nothing is written. Each transaction that touches
an item adds one record to the change feed (family FEED, keyed by its LSN):
what changed, by whom and why, so a reader follows every write since a log
number.

Links: hierarchy (parent and children) is worked out from the paths and
never stored; a field whose value is an item path is a reference link,
written with the item (`graph.Graph._item_reference_ops`); a derived link is
written by a transaction's `link` operation and records the model that made
it and when. A link is shown only while both its ends are items.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import struct
import threading
import time
from typing import Any, Callable, Iterator, Optional

from jarvis import spoken_words
from jarvis.knowledge import encoding, kinds, paths, rights
from jarvis.knowledge.documents import (DOC_HEAD, FID, DocumentError, DocumentStore, Predicate,
                                        decode_doc, _sort_key)
from jarvis.knowledge.graph import (DERIVED, HIERARCHY, REFERENCE, SEP, Graph, edge_key,
                                    split_key)
from jarvis.knowledge.lexical import RECORD_TYPES as lexical_record_types, phrase_in as lexical_phrase_in, \
    record_parts as lexical_record_parts, record_text as lexical_record_text, terms as lexical_terms
from jarvis.knowledge.rights import FULL, OWNER, Access, Denied, Rights, caller_of, without_hidden
from jarvis.knowledge.store import CONTENT, DOCS, EDGES_IN, EDGES_OUT, FEED, prefix_end
from jarvis.knowledge.wal import Op

FEED_KEY = struct.Struct(">Q")
WRITES_MAX = 1000
DOC_MAX_BYTES = 16 << 20
TEXT_MAX_BYTES = 32 << 20
LIST_LIMIT_MAX = 1000
CHANGES_LIMIT_MAX = 1000
CHANGES_SCAN_MAX = 20000
LINKS_LIMIT_MAX = 1000
HISTORY_LIMIT_MAX = 10000
STREAM_BATCH_MAX = 1000
WORDS_MAX = 2000             # a change kind or a summary
STREAMS = ("entry", "data", "content", "sections", "vectors", "rights")
DEFAULT_STREAMS = ("entry", "data")
OPS = ("put", "merge", "delete", "check", "link", "unlink")
ITEM_OPS = ("put", "merge", "delete", "check")
CREATED, CHANGED, DELETED, MOVED = "created", "changed", "deleted", "moved"
NOTICE_KINDS = (CREATED, CHANGED, DELETED, MOVED)
WAIT_MAX_SEC = 60.0
INCLUDES = ("data",)
LINK_KIND_MAX = 200
SEARCH_LIMIT_MAX = 200
QUERY_TEXT_MAX = 2000
RRF_K = 60
SEARCH_READ_BATCH = 256    # documents read in one batched read while checking a phrase
PROPOSALS = "/proposals/links"
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


from jarvis.knowledge.planner import Cancelled, Plan, Query, never_gone    # noqa: E402,F401


class ConditionFailed(DocumentError):
    """A write's condition did not hold; nothing in its transaction was
    written. Answered 409 with the path and the version it found."""

    def __init__(self, path: str, expected: Any, found: int, words: str) -> None:
        super().__init__(words)
        self.path, self.expected, self.found = path, expected, found


def feed_key(lsn: int) -> bytes:
    return FEED_KEY.pack(lsn)


def split_sections(text: str) -> list[dict]:
    """The text cut at its Markdown headings, each section with its heading;
    text before the first heading is a section with no heading. Round 2
    makes sections for every readable format; this is the simple case."""
    sections: list[dict] = []
    heading, lines = "", []

    def close() -> None:
        body = "\n".join(lines).strip("\n")
        if body.strip() or heading:
            sections.append({"index": len(sections), "heading": heading, "text": body})

    for line in text.splitlines():
        found = _HEADING.match(line)
        if found:
            close()
            heading, lines = found.group(2), []
        else:
            lines.append(line)
    close()
    return sections


def _words(value, what: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > WORDS_MAX:
        raise DocumentError(f"{what} is text of at most {WORDS_MAX} characters")
    return value


def _changed_fields(before: Optional[dict], after: dict) -> list[str]:
    """The fields of an item's own data a write changed (every one of a new
    item), and `_content` when its content changed."""
    old = before or {}
    out = sorted(k for k in set(old) | set(after)
                 if not k.startswith("_") and old.get(k) != after.get(k))
    if (old.get("_content") or {}).get("sha256") != (after.get("_content") or {}).get("sha256"):
        out.append("_content")
    return out


def _writer(body: dict) -> dict:
    by = body.get("by")
    if not isinstance(by, dict) or not isinstance(by.get("person"), str) or not by["person"].strip():
        raise DocumentError("a write says whose it is: by.person")
    out = {"person": by["person"]}
    for k in ("agent", "model"):
        if by.get(k) is not None:
            if not isinstance(by[k], str) or not by[k]:
                raise DocumentError(f"by.{k} is text")
            out[k] = by[k]
    return out


def _data(value, what: str = "data") -> dict:
    if not isinstance(value, dict):
        raise DocumentError(f"{what} is an object")
    for k in value:
        if not isinstance(k, str) or not k:
            raise DocumentError(f"{what} field names are non-empty text")
        if k.startswith("_"):
            raise DocumentError(f"{k}: field names starting with _ are the engine's")
    return value


def _content(value) -> Optional[dict]:
    """A content stream as given: text (the extracted text the indexes
    read), optional sections, the file's reference, hash and media type."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise DocumentError("content is an object with text")
    text = value.get("text")
    if not isinstance(text, str):
        raise DocumentError("content.text is the item's text")
    if len(text.encode("utf-8")) > TEXT_MAX_BYTES:
        raise DocumentError(f"content.text is at most {TEXT_MAX_BYTES >> 20} MB")
    out: dict = {"text": text}
    for k in ("ref", "sha256", "media_type", "title", "format"):
        if value.get(k) is not None:
            if not isinstance(value[k], str) or not value[k]:
                raise DocumentError(f"content.{k} is text")
            out[k] = value[k]
    sections = value.get("sections")
    if sections is None:
        out["sections"] = split_sections(text)
    else:
        if not isinstance(sections, list):
            raise DocumentError("content.sections is a list")
        out["sections"] = []
        for i, s in enumerate(sections):
            if not isinstance(s, dict) or not isinstance(s.get("text"), str):
                raise DocumentError("a section has text")
            heading = s.get("heading") or ""
            if not isinstance(heading, str):
                raise DocumentError("a section's heading is text")
            section = {"index": i, "heading": heading, "text": s["text"]}
            trail = s.get("heading_path")
            if trail is not None:
                if not isinstance(trail, list) or not all(isinstance(h, str) for h in trail):
                    raise DocumentError("a section's heading_path is a list of headings")
                section["heading_path"] = trail
            page = s.get("page")
            if page is not None:
                if isinstance(page, bool) or not isinstance(page, int) or page < 1:
                    raise DocumentError("a section's page is a page number")
                section["page"] = page
            out["sections"].append(section)
    out.setdefault("sha256", hashlib.sha256(text.encode("utf-8")).hexdigest())
    return out


WHOLE_TEXT_MAX = 1501        # a section's 1,300 characters and its 200-character heading line:
HEADING_LINE_MAX = 200       # about multilingual-e5-small's 512 tokens
_PATH_JOIN = " › "


def title_of(doc: dict, content: dict) -> str:
    """An item's title: its data's, its content's, else its name."""
    for found in (doc.get("title"), content.get("title")):
        if isinstance(found, str) and found.strip():
            return found.strip()
    name = doc.get("_name") or ""
    stem = name.rpartition(".")[0]
    return stem or name


def heading_trail(section: dict) -> list[str]:
    """A section's heading path; a section that names none has its heading."""
    if "heading_path" in section:
        return [h for h in section["heading_path"] or () if h]
    return [section["heading"]] if section.get("heading") else []


def clip(text: str, limit: int) -> str:
    """At most `limit` characters, ending at a word's end."""
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    space = max(cut.rfind(" "), cut.rfind("\n"))
    return (cut[:space] if space > 0 else text[:limit]).rstrip()


def _heading_line(title: str, trail) -> str:
    parts = [title] if title else []
    parts += [p for n, p in enumerate(trail) if p and not (n == 0 and p == title)]
    return clip(" ".join(_PATH_JOIN.join(parts).split()), HEADING_LINE_MAX)


def embedded_text(title: str, section: dict, limit: int = WHOLE_TEXT_MAX) -> str:
    """The text a section's vector is made from: "Title › H1 › H2" (the
    title not said twice), then its text, within one embedding's budget.
    The one definition: content_sections gives the same for a file."""
    head = _heading_line(title, heading_trail(section))
    text = str(section.get("text") or "")
    return clip(f"{head}\n{text}" if head else text, limit)


def whole_text(title: str, content: dict, limit: int = WHOLE_TEXT_MAX) -> str:
    """The text the whole-item vector is made from: its title, the outline
    of its headings (`headings` when the content names them, else each
    section's), then the start of its text, within `limit`."""
    title = " ".join((title or "").split())
    headings = content.get("headings")
    if headings is None:
        headings = list(dict.fromkeys(h for s in content.get("sections") or () for h in heading_trail(s)[-1:]))
    outline = clip("; ".join(" ".join(h.split()) for h in headings if h and h != title), limit // 3)
    head = "\n".join(p for p in (title, outline) if p)
    room = limit - len(head) - 1
    start = clip((content.get("text") or "").strip(), room) if room > 0 else ""
    return clip("\n".join(p for p in (head, start) if p), limit)


RECORD_SECTION_MAX = 1300     # a record part longer than this is cut into sections of it


def record_texts(doc: dict) -> list[str]:
    """The texts a record's vectors are made from (a record of a type that
    holds people's words, `lexical.RECORD_TYPES`, which has no content):
    the whole record first (its title, then its words from the start),
    then, when it has several parts or a part too long for one, one per
    section: each part (`lexical.record_parts`), a long one cut at word
    ends into sections of at most `RECORD_SECTION_MAX` characters. Empty
    for any other item, or a record with no words."""
    if not is_record(doc):
        return []
    parts = lexical_record_parts(doc)
    if not parts:
        return []
    title = doc.get("title") if isinstance(doc.get("title"), str) else ""
    sections: list[dict] = []
    for heading, text in parts:
        while text:
            piece = clip(text, RECORD_SECTION_MAX) or text[:RECORD_SECTION_MAX]
            sections.append({"heading": heading, "text": piece})
            text = text[len(piece):].lstrip()
    whole = whole_text(title, {"headings": [], "text": "\n".join(t for _, t in parts)})
    if len(sections) < 2:
        return [whole]
    return [whole] + [embedded_text(title, s) for s in sections]


def is_record(doc: dict) -> bool:
    """An item of a type that holds people's words, with no content."""
    return doc.get("_content") is None and doc.get("_type") in lexical_record_types


def record_words_summary(texts: list[str]) -> dict:
    """What a record's document keeps of the texts its vectors are made
    from (`_words`): their hash, so a change of them makes the old vectors
    stale in the same write, and how many sections they hold; `none` for a
    record with no words, so a count tells it from one written before."""
    if not texts:
        return {"none": True}
    return {"sha256": hashlib.sha256(encoding.canonical(texts)).hexdigest(), "sections": len(texts) - 1}


def words_summary(doc: dict) -> Optional[dict]:
    """A record's `_words` when it has words to embed, else None; for one
    written before records had vectors (no `_words` yet), worked out from
    it as it is, so it is embedded and its first new write sees what its
    vectors were made from."""
    if not is_record(doc):
        return None
    found = doc.get("_words")
    if found is None:
        found = record_words_summary(record_texts(doc))
    return found if found and found.get("sha256") else None


def embedded_summary(doc: dict) -> Optional[dict]:
    """What an item's vectors are made from: its content's summary
    (`_content`), or a record's words' (`words_summary`); None when it
    has neither, and for an item whose data says `no_vectors` (an ignore
    file keeps it from the vectors: it is found by words, not by meaning)."""
    if doc.get("no_vectors") is True:
        return None
    return doc.get("_content") or words_summary(doc)


def _content_summary(content: dict) -> dict:
    summary = {"sha256": content["sha256"], "chars": len(content["text"]),
               "sections": len(content["sections"])}
    for k in ("ref", "media_type", "format"):
        if k in content:
            summary[k] = content[k]
    return summary


def _condition(w: dict) -> tuple[Optional[int], bool]:
    expect = w.get("expect_version")
    if expect is not None and (isinstance(expect, bool) or not isinstance(expect, int) or expect < 0):
        raise DocumentError("expect_version is a version number, 0 for a path not yet taken")
    absent = w.get("absent", False)
    if not isinstance(absent, bool):
        raise DocumentError("absent is true or false")
    return expect, absent


def item_view(doc: dict, content: Optional[dict], streams) -> dict:
    """An item as a reader gets it: the streams asked for."""
    out = {"path": doc["_key"], "type": doc["_type"], "version": doc["_version"], "lsn": doc.get("_lsn")}
    if "entry" in streams:
        out["entry"] = {"path": doc["_key"], "parent": doc["_parent"], "name": doc["_name"],
                        "type": doc["_type"], "ancestors": list(doc.get("_ancestors") or []),
                        "created": doc.get("_created"), "at": doc.get("_at"), "by": doc.get("_by"),
                        "agent": doc.get("_agent"), "model": doc.get("_model"),
                        "change": doc.get("_change"), "summary": doc.get("_summary"),
                        "content": doc.get("_content")}
    if "data" in streams:
        out["data"] = {k: v for k, v in doc.items() if not k.startswith("_")}
    if "content" in streams:
        out["content"] = None if content is None else {k: content[k] for k in content if k != "sections"}
    if "sections" in streams:
        out["sections"] = None if content is None else content.get("sections") or []
    return out


def _streams(raw) -> tuple:
    if raw is None:
        return DEFAULT_STREAMS
    if not isinstance(raw, list) or not all(s in STREAMS for s in raw):
        raise DocumentError(f"streams are some of {', '.join(STREAMS)}")
    return tuple(raw)


def _encode_cursor(value: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode()


def _decode_cursor(cursor) -> Any:
    try:
        return json.loads(base64.urlsafe_b64decode(str(cursor).encode()))
    except (ValueError, TypeError):
        raise DocumentError("not a cursor this engine gave")


def _data_view(doc: dict, access: Access) -> dict:
    """An item's own fields as a reader may see them (hidden ones out)."""
    data = {k: v for k, v in doc.items() if not k.startswith("_")}
    return without_hidden(data, access) if access.hidden else data


def diff_values(before: Any, after: Any, at: str = "") -> list[dict]:
    """Field by field: objects by name, lists by position."""
    if isinstance(before, dict) and isinstance(after, dict):
        out = []
        for k in sorted(set(before) | set(after)):
            p = f"{at}.{k}" if at else k
            if k not in before:
                out.append({"field": p, "after": after[k]})
            elif k not in after:
                out.append({"field": p, "before": before[k]})
            else:
                out.extend(diff_values(before[k], after[k], p))
        return out
    if isinstance(before, list) and isinstance(after, list):
        out = []
        for i in range(max(len(before), len(after))):
            p = f"{at}[{i}]"
            if i >= len(before):
                out.append({"field": p, "after": after[i]})
            elif i >= len(after):
                out.append({"field": p, "before": before[i]})
            else:
                out.extend(diff_values(before[i], after[i], p))
        return out
    if before == after and type(before) is type(after):
        return []
    return [{"field": at, "before": before, "after": after}]


class Items:
    def __init__(self, docs: DocumentStore, graph: Graph, rights: Rights, paths_index=None, planner=None) -> None:
        self.docs = docs
        self.paths = paths_index        # the path index with its rights (pathindex.py)
        self.planner = planner          # the one way a read selects documents (planner.py)
        self.graph = graph
        self.rights = rights
        self.store = docs.store
        self.vectors = None          # the vector index, set by the engine once it is open
        self.lexical = None          # the keyword index, likewise
        self.on_plan: Optional[Callable[[Plan], None]] = None    # told what each read cost (the route times)
        self._feed_cond = threading.Condition()
        self.feed_lsn = 0            # the newest change-feed record applied
        self.closed = False
        store = docs.store
        store.listeners.append(self._on_feed)
        self._clock_lock = threading.Lock()
        self.last_at = 0.0
        newest = self._newest_feed()
        if newest is not None:
            self.last_at = float(newest.get("at") or 0.0)

    def _on_feed(self, lsn: int, ops: list[Op]) -> None:
        """A write's change record is applied: wake the readers waiting for
        a change."""
        if any(op.family == FEED for op in ops):
            with self._feed_cond:
                self.feed_lsn = max(self.feed_lsn, lsn)
                self._feed_cond.notify_all()

    def close(self) -> None:
        """No more waiting: a reader waiting for a change is let go."""
        with self._feed_cond:
            self.closed = True
            self._feed_cond.notify_all()

    def _wait_for_change(self, after: int, seconds: float) -> None:
        with self._feed_cond:
            if self.feed_lsn <= after and not self.closed:
                self._feed_cond.wait(seconds)

    # -- the clock ------------------------------------------------------------
    def _now(self) -> float:
        """Write time, never earlier than any write before it, so a time
        names one point in every item's history."""
        with self._clock_lock:
            self.last_at = max(round(time.time(), 6), self.last_at)
            return self.last_at

    def _newest_feed(self) -> Optional[dict]:
        last = None
        for v in self.store.scan(FEED):
            last = v
        return None if last is None else json.loads(last.value)

    # -- the gate ---------------------------------------------------------------
    def _reader(self, body: dict) -> str:
        """The person whose rights a read applies: the caller's (an AI's is
        its person's, never wider)."""
        return caller_of(body.get("caller"))["person"]

    def access(self, person: str, path: str) -> Access:
        return self.rights.access(person, path)

    def _shown(self, doc: dict, content: Optional[dict], streams, access: Access) -> dict:
        """An item as this reader may see it: hidden fields out; content,
        sections and the content summary only with the content right."""
        view = item_view(doc, content if access.content else None, streams)
        if "data" in view and access.hidden:
            view["data"] = without_hidden(view["data"], access)
        if "entry" in view and not access.content:
            view["entry"]["content"] = None
        if "rights" in streams:
            view["rights"] = self.rights.on_path(doc["_key"]) if access is FULL else None
        return view

    # -- one item's versions --------------------------------------------------
    def _versions(self, path: str) -> Iterator:
        """Every version of the item's document, newest first, decoded only
        as they are taken (`Store.iter_versions`); read inside
        `store.reading()`, so no segment it walks is closed meanwhile."""
        return self.store.iter_versions(DOCS, path.encode())

    def _feed(self, lsn: int) -> Optional[dict]:
        v = self.store.get(FEED, feed_key(lsn))
        return None if v is None or v.value is None else json.loads(v.value)

    def _tombstone_entry(self, path: str, lsn: int) -> dict:
        record = self._feed(lsn) or {}
        for it in record.get("items") or []:
            if it.get("path") == path:
                return {"version": it.get("version"), "lsn": lsn, "at": record.get("at"),
                        "by": record.get("by"), "agent": record.get("agent"),
                        "model": record.get("model"), "change": record.get("change"),
                        "summary": record.get("summary"), "op": "delete"}
        return {"version": None, "lsn": lsn, "at": record.get("at"), "op": "delete"}

    def _current(self, path: str) -> tuple[Optional[dict], int]:
        """The live document and the item's newest version number (a
        tombstone's included), under the commit lock."""
        top = self.store.newest(DOCS, path.encode())
        if top is None:
            return None, 0
        if top.value is not None:
            o, doc = decode_doc(top.value)
            doc["_lsn"], doc["_ord"] = top.lsn, o
            return doc, int(doc.get("_version") or 0)
        number = self._tombstone_entry(path, top.lsn).get("version")
        if number is None:
            with self.store.reading():
                number = max((int(decode_doc(v.value)[1].get("_version") or 0)
                              for v in self._versions(path) if v.value is not None), default=0) + 1
        return None, int(number)

    # -- writing ----------------------------------------------------------------
    def transact(self, body: dict) -> dict:
        """One atomic transaction of puts, merges, deletes and links, with
        their conditions checked under the commit lock."""
        if not isinstance(body, dict):
            raise DocumentError("a transaction is an object")
        writer = _writer(body)
        change = _words(body.get("change"), "change")
        summary = _words(body.get("summary"), "summary")
        writes = body.get("writes")
        if not isinstance(writes, list) or not 0 < len(writes) <= WRITES_MAX:
            raise DocumentError(f"a transaction has 1 to {WRITES_MAX} writes")
        durable = body.get("durable")
        if durable not in (None, "full"):
            raise DocumentError("durable is full, or left out")
        seen: set[str] = set()
        for w in writes:
            if not isinstance(w, dict) or w.get("op") not in OPS:
                raise DocumentError(f"a write's op is one of {', '.join(OPS)}")
            if w["op"] in ITEM_OPS:
                path = paths.check(w.get("path"))
                if path in seen:
                    raise DocumentError(f"{path} is written once a transaction")
                seen.add(path)
                if w["op"] == "check":
                    if not self.access(writer["person"], path).data:
                        raise Denied(f"{path} is not {writer['person']}'s to read")
                elif not self.access(writer["person"], path).write:
                    raise Denied(f"{path} is not {writer['person']}'s to write")
                _words(w.get("change"), "a write's change")
                _words(w.get("summary"), "a write's summary")
                if w.get("moved_from") is not None:
                    paths.check(w["moved_from"])
        return self._commit(writes, writer, change, summary, durable == "full")

    def _commit(self, writes: list[dict], writer: dict, change, summary, full: bool,
                proposal: Optional[dict] = None) -> dict:
        result: dict = {}

        def prepare(lsn: int) -> list[Op]:
            ops, done = self._plan(writes, writer, change, summary, lsn, proposal)
            result.update(done)
            return ops

        lsn = self.store.commit(prepare=prepare, full=full)
        if not result:
            return {"lsn": lsn, "at": None, "items": [], "links": 0}
        return {"lsn": lsn, **result}

    def _plan(self, writes: list[dict], writer: dict, change, summary, lsn: int,
              proposal: Optional[dict] = None) -> tuple[list[Op], dict]:
        at = self._now()
        puts: list[dict] = []
        deletes: list[str] = []
        content_ops: list[Op] = []
        vector_ops: list[Op] = []
        changed: list[dict] = []
        made: dict[str, Optional[dict]] = {}     # path -> its document after this write
        for w in writes:
            op = w["op"]
            if op not in ITEM_OPS:
                continue
            path = w["path"]
            expect, absent = _condition(w)
            doc, number = self._current(path)
            live_version = number if doc is not None else 0
            if expect is not None and live_version != expect:
                raise ConditionFailed(path, expect, live_version,
                                      f"{path} is at version {live_version}, not {expect}")
            if absent and doc is not None:
                raise ConditionFailed(path, 0, live_version, f"{path} is taken (version {live_version})")
            if op == "check":
                continue
            if op == "delete":
                if doc is None:
                    continue
                deletes.append(path)
                if doc.get("_content") is not None:
                    content_ops.append(Op(CONTENT, path.encode(), None))
                changed.append({"path": path, "op": "delete", "version": number + 1, "type": doc["_type"],
                                "kind": DELETED, "previous": number})
                made[path] = None
                continue
            if op == "put":
                fields = dict(_data(w.get("data", {})))
            else:
                if doc is None:
                    raise ConditionFailed(path, "an item", 0, f"{path} is not an item to merge into")
                fields = {k: v for k, v in doc.items() if not k.startswith("_")}
                fields.update(_data(w.get("set", {}), "set"))
                unset = w.get("unset") or []
                if not isinstance(unset, list) or not all(isinstance(k, str) for k in unset):
                    raise DocumentError("unset is a list of field names")
                for k in unset:
                    fields.pop(k, None)
            kind = paths.type_of(path)
            new = {"_key": path, "_kind": kinds.ITEM, "_type": kind, "_parent": paths.parent(path),
                   "_name": paths.name(path), "_ancestors": paths.ancestors(path),
                   "_depth": paths.depth(path), "_version": number + 1,
                   "_created": doc.get("_created", at) if doc is not None else at,
                   "_at": at, "_by": writer["person"], **fields}
            for k in ("agent", "model"):
                if k in writer:
                    new["_" + k] = writer[k]
            # A write may name its own change and summary (one item's event
            # in a transaction that writes several); else the transaction's.
            own_change = w["change"] if w.get("change") is not None else change
            own_summary = w["summary"] if w.get("summary") is not None else summary
            if own_change is not None:
                new["_change"] = own_change
            if own_summary is not None:
                new["_summary"] = own_summary
            before = (doc or {}).get("_content")
            if "content" in w:
                content = _content(w["content"])
                if content is not None and kind == paths.FOLDER:
                    raise DocumentError(f"{path} is a folder, and a folder has no content")
                if content is None:
                    if before is not None:
                        content_ops.append(Op(CONTENT, path.encode(), None))
                else:
                    new["_content"] = _content_summary(content)
                    content_ops.append(Op(CONTENT, path.encode(), encoding.canonical(content)))
            elif before is not None:
                # Kept content is written again beside the new document, so
                # an item's document and content always share a commit (and
                # a generation, which the keyword index reads them by).
                new["_content"] = before
                held = self.store.get(CONTENT, path.encode())
                if held is not None and held.value is not None:
                    content_ops.append(Op(CONTENT, path.encode(), held.value))
            after = new.get("_content")
            stale = before is not None and (after is None or after["sha256"] != before["sha256"])
            # An ignore file now keeps the item from the vectors: the rows it
            # has go in the same write (`no_vectors`; it is not queued again).
            stale = stale or (doc is not None and embedded_summary(doc) is not None
                              and embedded_summary(new) is None)
            if stale:
                vector_ops += self._stale_vectors(path)
            # A record's words are embedded as an item's content is: the
            # old vectors go in the same write as a change of its words.
            if is_record(new):
                new["_words"] = record_words_summary(record_texts(new))
            held_words = words_summary(doc) if doc is not None else None
            if not stale and held_words is not None and held_words != words_summary(new):
                vector_ops += self._stale_vectors(path)
            if len(encoding.canonical(new)) > DOC_MAX_BYTES:
                raise DocumentError(f"{path}: an item's document is at most {DOC_MAX_BYTES >> 20} MB")
            puts.append(new)
            made[path] = new
            entry = {"path": path, "op": op, "version": number + 1, "type": kind,
                     "kind": CREATED if doc is None else CHANGED,
                     "fields": _changed_fields(doc, new)}
            if doc is not None:
                entry["previous"] = number
            if w.get("moved_from") is not None:
                entry["kind"], entry["from"] = MOVED, paths.check(w["moved_from"])
            changed.append(entry)
        for e in changed:
            if e.get("from") is not None:
                for gone_entry in changed:       # the path it left, in the same write, is moved too
                    if gone_entry["path"] == e["from"] and gone_entry["op"] == "delete":
                        gone_entry["kind"], gone_entry["to"] = MOVED, e["path"]
        link_ops, links = self._link_ops(writes, writer, at, made, proposal)
        rights_ops = []
        for w in writes:
            if w["op"] == "rights":
                rights_ops += self.rights.set_ops(w["path"], w.get("grants") or [], writer["person"], at)
        if not changed and not links and not rights_ops:
            return [], {}
        ops, reserved = self.docs.plan(puts, deletes)
        self.docs.release(reserved)
        record = {"lsn": lsn, "at": at, "by": writer["person"], "items": changed}
        for k in ("agent", "model"):
            if k in writer:
                record[k] = writer[k]
        if change is not None:
            record["change"] = change
        if summary is not None:
            record["summary"] = summary
        if links:
            record["links"] = links
        if rights_ops:
            record["rights"] = [w["path"] for w in writes if w["op"] == "rights"]
        feed = Op(FEED, feed_key(lsn), encoding.canonical(record))
        return (vector_ops + ops + content_ops + link_ops + rights_ops + [feed],
                {"at": at, "items": changed, "links": len(links)})

    def _stale_vectors(self, path: str) -> list[Op]:
        """The item's vector rows, deleted with a change of its content."""
        if self.vectors is None:
            return []
        o = self.docs._ord_from_store(path.encode())
        return [] if o is None else self.vectors.item_tombstones(o)

    def _is_item(self, path: str, made: dict) -> bool:
        if path in made:
            return made[path] is not None
        v = self.store.get(DOCS, path.encode())
        return v is not None and v.value is not None

    def _link_ops(self, writes: list[dict], writer: dict, at: float, made: dict,
                  proposal: Optional[dict] = None) -> tuple[list[Op], list[dict]]:
        ops: list[Op] = []
        links: list[dict] = []
        for w in writes:
            if w["op"] not in ("link", "unlink"):
                continue
            src, dst, kind = w.get("from"), w.get("to"), w.get("kind")
            paths.check(src)
            paths.check(dst)
            if not isinstance(kind, str) or not kind or len(kind) > LINK_KIND_MAX or "\x00" in kind:
                raise DocumentError(f"a link's kind is text of at most {LINK_KIND_MAX} characters")
            mine = self.access(writer["person"], src)
            if not mine.write or not self.access(writer["person"], dst).data:
                raise Denied(f"a link from {src} to {dst} is not {writer['person']}'s to write")
            if w["op"] == "unlink":
                ops += self.graph._edge_ops(src, kind, dst, None)
                links.append({"op": "unlink", "from": src, "kind": kind, "to": dst})
                continue
            if "agent" in writer and proposal is None:
                raise DocumentError("a link an AI makes is a proposal until the owner accepts it: "
                                    "propose it")
            origin = w.get("origin", DERIVED)
            if origin != DERIVED:
                raise DocumentError("a written link is derived; references come from fields and "
                                    "hierarchy from paths")
            model = w.get("model") or writer.get("model")
            if not isinstance(model, str) or not model:
                raise DocumentError("a derived link records the model that made it")
            for end in (src, dst):
                if not self._is_item(end, made):
                    raise ConditionFailed(end, "an item", 0, f"{end} is not an item to link")
            weight = w.get("weight", 1.0)
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0.0 <= weight <= 1.0:
                raise DocumentError("weight is 0 to 1")
            value = {"origin": DERIVED, "weight": float(weight), "model": model, "at": at,
                     "by": writer["person"]}
            if "agent" in writer:
                value["agent"] = writer["agent"]
            if proposal is not None:
                value.update({"proposal": proposal["path"], "proposed_at": proposal["at"],
                              "proposed_by": proposal["person"]})
                if proposal.get("agent"):
                    value["agent"] = proposal["agent"]
            ops += self.graph._edge_ops(src, kind, dst, value)
            links.append({"op": "link", "from": src, "kind": kind, "to": dst, "model": model})
        return ops, links

    def forget(self, body: dict) -> dict:
        """Erase every version of items already deleted, as if they had
        never been written (the owner's act): their documents and content
        with every edge and vector row that hangs on them. An item still
        live is refused, so its indexes are always cleared by its delete
        first. Used to clear a records move stopped part way
        (knowledge_move.clear_interrupted), whose half-written histories
        must not stay behind a new copy."""
        writer = _writer(body)
        if writer["person"] != OWNER:
            raise Denied("only the owner forgets items")
        wanted = body.get("paths")
        if not isinstance(wanted, list) or not all(isinstance(p, str) for p in wanted):
            raise DocumentError("paths is a list of item paths")
        for path in wanted:
            paths.check(path)
            if self._current(path)[0] is not None:
                raise DocumentError(f"{path} is an item; delete it before forgetting it")
        keys = {p.encode() for p in wanted}
        if not keys:
            return {"documents": 0}
        return self.docs.forget_keys(keys, also={CONTENT: set(keys)})

    def set_rights(self, body: dict) -> dict:
        """The grants on one path, set by the owner (empty clears them)."""
        writer = _writer(body)
        path = body.get("path")
        if path != "/":
            paths.check(path)
        if writer["person"] != OWNER:
            raise Denied("only the owner sets rights")
        rights.check_grants(body.get("grants") or [])
        return self._commit([{"op": "rights", "path": path, "grants": body.get("grants") or []}],
                            writer, _words(body.get("change"), "change") or "rights",
                            _words(body.get("summary"), "summary"), False)

    # -- reading one item -------------------------------------------------------
    def get(self, path: str, *, version: Optional[int] = None, at: Optional[float] = None,
            streams=None, person: str = OWNER) -> Optional[dict]:
        """The item now, at a version, or as it stood at a time; None when
        it is not (or was not then) an item, or the reader may not see it."""
        paths.check(path)
        streams = _streams(streams)
        if version is not None and at is not None:
            raise DocumentError("a version or a time, not both")
        access = self.access(person, path)
        if not access.data:
            return None
        with self.store.reading() as now:
            found = None
            # The item now is its newest version alone, read without its
            # history (a record rewritten thousands of times has one).
            versions = [self.store.newest(DOCS, path.encode(), now)] \
                if version is None and at is None else self._versions(path)
            for v in versions:
                if v is None or v.lsn > now:
                    continue
                if version is None and at is None:
                    found = v
                    break
                if v.value is None:
                    entry = self._tombstone_entry(path, v.lsn)
                    if version is not None and entry.get("version") == version:
                        return None
                    if at is not None and entry.get("at") is not None and entry["at"] <= at:
                        return None
                    continue
                doc = decode_doc(v.value)[1]
                if version is not None and doc.get("_version") == version:
                    found = v
                    break
                if at is not None and float(doc.get("_at") or 0) <= at:
                    found = v
                    break
            if found is None or found.value is None:
                return None
            o, doc = decode_doc(found.value)
            doc["_lsn"], doc["_ord"] = found.lsn, o
            content = None
            if doc.get("_content") is not None and access.content and \
                    ("content" in streams or "sections" in streams):
                c = self.store.get(CONTENT, path.encode(), found.lsn)
                content = None if c is None or c.value is None else json.loads(c.value)
            view = self._shown(doc, content, streams, access)
            if "vectors" in streams:
                view["vectors"] = self._vector_state(o, doc, access) if version is None and at is None \
                    else None
            return view

    def _vector_state(self, o: int, doc: dict, access: Access) -> Optional[dict]:
        """Whether the item's vectors exist for its current content: the
        whole-item vector and one per section, or waiting; `complete` once
        every section has its vector too; `off` with no embedding model."""
        summary = embedded_summary(doc)
        if summary is None or not (access.content if doc.get("_content") is not None else access.data):
            return None
        if self.vectors is None or self.vectors.embedder is None:
            return {"state": "off", "sections": 0, "complete": False}
        sections = int(summary.get("sections") or 0)
        embedded = self.vectors.item_embedded(o)
        return {"state": "embedded" if embedded else "waiting",
                "sections": sections if embedded else 0,
                "complete": embedded and self.vectors.item_complete(o, sections)}

    def history(self, path: str, *, limit: int = 100, before: Optional[int] = None,
                person: str = OWNER, fields: Optional[list] = None) -> dict:
        """Each version, newest first: its number, when, by whom, what kind
        of change and its summary; a delete is a version too. With
        `fields`, each version also carries those top-level fields of its
        data as they stood then (`data`), so a record's events are read
        from its history in one call."""
        paths.check(path)
        if not 0 < limit <= HISTORY_LIMIT_MAX:
            raise DocumentError(f"limit is 1 to {HISTORY_LIMIT_MAX}")
        if fields is not None and (not isinstance(fields, list) or not all(
                isinstance(f, str) and f and not f.startswith("_") for f in fields)):
            raise DocumentError("fields is a list of data field names")
        access = self.access(person, path)
        if not access.data:
            return {"path": path, "versions": [], "before": None}
        out = []
        with self.store.reading():
            for v in self._versions(path):
                if v.value is None:
                    entry = self._tombstone_entry(path, v.lsn)
                else:
                    doc = decode_doc(v.value)[1]
                    entry = {"version": doc.get("_version"), "lsn": v.lsn, "at": doc.get("_at"),
                             "by": doc.get("_by"), "agent": doc.get("_agent"), "model": doc.get("_model"),
                             "change": doc.get("_change"), "summary": doc.get("_summary"), "op": "put"}
                    if fields is not None:
                        shown = {f: doc[f] for f in fields if f in doc}
                        entry["data"] = without_hidden(shown, access) if access.hidden else shown
                if before is not None and (entry.get("version") or 0) >= before:
                    continue
                out.append(entry)
                if len(out) > limit:
                    break
        more = len(out) > limit
        out = out[:limit]
        return {"path": path, "versions": out,
                "before": out[-1]["version"] if more and out else None}

    def diff(self, path: str, a: int, b: Optional[int] = None, person: str = OWNER) -> dict:
        """What changed in the item's data between version `a` and version
        `b` (the current one when left out), and whether its content did."""
        first = self.get(path, version=a, streams=["entry", "data"], person=person)
        second = self.get(path, streams=["entry", "data"], person=person) if b is None else \
            self.get(path, version=b, streams=["entry", "data"], person=person)
        if first is None or second is None:
            raise DocumentError(f"{path} has no such version")
        content_a = (first["entry"].get("content") or {}).get("sha256")
        content_b = (second["entry"].get("content") or {}).get("sha256")
        return {"path": path, "from": first["version"], "to": second["version"],
                "changes": diff_values(first["data"], second["data"]),
                "content_changed": content_a != content_b}

    # -- reading many -------------------------------------------------------------
    def _preds(self, body: dict) -> tuple[list[Predicate], str, Optional[str], Optional[list[str]]]:
        """The conditions on the item's own fields, the place (`under`,
        `parent`) and the types a read asks for; the planner takes each its
        own way (the place and types from the path index)."""
        where = body.get("where") or []
        if isinstance(where, dict):
            where = [[k, "=", v] for k, v in where.items()]
        if not isinstance(where, list):
            raise DocumentError("where is a list of [field, op, value]")
        preds = [Predicate.parse(w) for w in where]
        under = body.get("under") or "/"
        prefix = paths.under_prefix(under)
        parent = body.get("parent")
        if parent is not None and parent != "/":
            paths.check(parent)
        types = body.get("types")
        if types is not None:
            if not isinstance(types, list) or not all(isinstance(t, str) and t for t in types):
                raise DocumentError("types is a list of type suffixes")
            types = [t.lower() for t in types]
        return preds, prefix, parent, types

    def _query(self, person: str, preds, prefix, parent, types, after: Optional[str] = None) -> Query:
        return Query(self.paths.reader(person), prefix, parent, types, preds, after)

    def _render(self, docs: list[dict], person: str, streams, lsn: int) -> list[dict]:
        """Items as this reader may see them, with the streams asked for."""
        items = []
        for doc in docs:
            access = self.access(person, doc["_key"])
            content = None
            if doc.get("_content") is not None and access.content and \
                    ("content" in streams or "sections" in streams):
                c = self.store.get(CONTENT, doc["_key"].encode(), lsn)
                content = None if c is None or c.value is None else json.loads(c.value)
            view = self._shown(doc, content, streams, access)
            if "vectors" in streams:
                view["vectors"] = self._vector_state(doc["_ord"], doc, access)
            items.append(view)
        return items

    def _ordered(self, docs: list[dict], order, cursor, limit: int, person: str) -> tuple[list[dict], Optional[str]]:
        """`docs` ordered by a field, the page after `cursor`, and the next
        cursor. Ordering needs the matched set's field values, so the set is
        read; the planner has already cut it to what matches."""
        if (not isinstance(order, list) or len(order) != 2 or not isinstance(order[0], str)
                or order[1] not in ("asc", "desc")):
            raise DocumentError("order is [field, asc or desc]")
        field, direction = order
        if person != OWNER:
            docs = [d if self.access(person, d["_key"]).sees_field(field)
                    else {k: v for k, v in d.items() if k != field.split(".")[0].split("[")[0]}
                    for d in docs]

        def key(d: dict):
            return (_sort_key(d, field), d["_key"])
        docs.sort(key=key, reverse=direction == "desc")
        if cursor:
            after = _decode_cursor(cursor)
            if not isinstance(after, list) or len(after) != 2:
                raise DocumentError("not a cursor this engine gave")
            mark = (_sort_key({field: after[0]} if after[0] is not None else {}, field), after[1])
            docs = [d for d in docs if (key(d) > mark if direction == "asc" else key(d) < mark)]
        more = len(docs) > limit
        out = docs[:limit]
        if more and out:
            values = [v for p, v in kinds.flatten(out[-1]) if p == field]
            return out, _encode_cursor([values[0] if values else None, out[-1]["_key"]])
        return out, None

    def list(self, body: dict, gone: Callable[[], bool] = never_gone) -> dict:
        """A page of items under a folder (or with a parent), matching the
        conditions, in path order or by a field, with a cursor for the next
        page; only the items the reader may see. The planner chooses how it
        is read (`explain: true` answers with its plan) and the records are
        decoded only as the page takes them."""
        person = self._reader(body)
        preds, prefix, parent, types = self._preds(body)
        limit = body.get("limit", 100)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= LIST_LIMIT_MAX:
            raise DocumentError(f"limit is 1 to {LIST_LIMIT_MAX}")
        streams = _streams(body.get("streams"))
        order = body.get("order")
        cursor = body.get("cursor")
        with self.store.reading() as lsn:
            if order is None:
                after = _decode_cursor(cursor) if cursor else None
                if after is not None and not isinstance(after, str):
                    raise DocumentError("not a cursor this engine gave")
                q = self._query(person, preds, prefix, parent, types, after)
                plan = self.planner.plan(q)
                reading = self.planner.stream(q, lsn, gone, plan)
                out: list[dict] = []
                try:
                    for doc in reading:
                        out.append(doc)
                        if len(out) > limit:
                            break
                finally:
                    reading.close()
                more = len(out) > limit
                out = out[:limit]
                next_cursor = _encode_cursor(out[-1]["_key"]) if more and out else None
            else:
                q = self._query(person, preds, prefix, parent, types)
                plan = self.planner.plan(q)
                docs = list(self.planner.stream(q, lsn, gone, plan))
                out, next_cursor = self._ordered(docs, order, cursor, limit, person)
            result = {"items": self._render(out, person, streams, lsn), "cursor": next_cursor, "lsn": lsn}
        if body.get("explain"):
            result["plan"] = plan.explain()
        self._plan_seen(plan)
        return result

    def stream(self, body: dict, gone: Callable[[], bool] = never_gone) -> Iterator[dict]:
        """The same read as `list`, as a cursor: batches of items
        (`batch`, at most STREAM_BATCH_MAX) one after another from one plan
        and one view of the store, each carrying the cursor to resume from,
        each record decoded only as its batch is taken. It stops when its
        caller has gone (`gone`; the generator is closed, a closed
        connection raises Cancelled) and, when the caller sets
        `time_limit_sec`, ends `partial` with the cursor to go on from. The
        last answer is `{"done": true, ...}` with the plan under `explain`."""
        person = self._reader(body)
        preds, prefix, parent, types = self._preds(body)
        batch = body.get("batch", 100)
        if isinstance(batch, bool) or not isinstance(batch, int) or not 0 < batch <= STREAM_BATCH_MAX:
            raise DocumentError(f"batch is 1 to {STREAM_BATCH_MAX}")
        limit_s = body.get("time_limit_sec")
        if limit_s is not None and (isinstance(limit_s, bool) or not isinstance(limit_s, (int, float)) or limit_s <= 0):
            raise DocumentError("time_limit_sec is a number of seconds above 0")
        total = body.get("limit")
        if total is not None and (isinstance(total, bool) or not isinstance(total, int) or total <= 0):
            raise DocumentError("limit is a number of items above 0")
        streams = _streams(body.get("streams"))
        order = body.get("order")
        cursor = body.get("cursor")
        after = _decode_cursor(cursor) if cursor and order is None else None
        if after is not None and not isinstance(after, str):
            raise DocumentError("not a cursor this engine gave")
        return self._batches(person, preds, prefix, parent, types, batch, limit_s, total, streams, order,
                             cursor, after, gone, bool(body.get("explain")))

    def _batches(self, person, preds, prefix, parent, types, batch, limit_s, total, streams, order, cursor,
                 after, gone, explain) -> Iterator[dict]:
        started = time.monotonic()
        with self.store.reading() as lsn:
            if order is None:
                q = self._query(person, preds, prefix, parent, types, after)
                plan = self.planner.plan(q)
                reading = self.planner.stream(q, lsn, gone, plan)
                held: list[dict] = []
                sent = 0
                partial = False
                try:
                    for doc in reading:
                        held.append(doc)
                        sent += 1
                        full = len(held) >= batch or (total is not None and sent >= total)
                        timed = limit_s is not None and time.monotonic() - started >= limit_s
                        if full or timed:
                            yield {"items": self._render(held, person, streams, lsn),
                                   "cursor": _encode_cursor(held[-1]["_key"]), "lsn": lsn}
                            held = []
                            if total is not None and sent >= total:
                                break
                            if timed:
                                partial = True
                                break
                    if held:
                        yield {"items": self._render(held, person, streams, lsn),
                               "cursor": _encode_cursor(held[-1]["_key"]), "lsn": lsn}
                finally:
                    reading.close()
                tail = {"done": True, "partial": partial, "lsn": lsn}
            else:
                q = self._query(person, preds, prefix, parent, types)
                plan = self.planner.plan(q)
                docs = list(self.planner.stream(q, lsn, gone, plan))
                page, nxt = self._ordered(docs, order, cursor, total or len(docs) or 1, person)
                for i in range(0, len(page), batch):
                    yield {"items": self._render(page[i:i + batch], person, streams, lsn), "cursor": None,
                           "lsn": lsn}
                tail = {"done": True, "partial": False, "lsn": lsn, "cursor": nxt}
        if explain:
            tail["plan"] = plan.explain()
        self._plan_seen(plan)
        yield tail

    def _plan_seen(self, plan: Plan) -> None:
        """What the read cost, for the route times (kept five minutes)."""
        if self.on_plan is not None:
            self.on_plan(plan)

    def count(self, body: dict, gone: Callable[[], bool] = never_gone) -> dict:
        """How many items match, each counted once; with `group_by`, how
        many have each value of that field (an item counted once per
        distinct value it holds; values `where` holds equal, text by its
        fold, are one group). Of the items with content the reader may
        read, `embedded` have their vectors for their current content and
        `waiting` do not yet.

        Every reader's count comes from the path index and the general
        index alone (the planner's `ordinals`), each item's rights from its
        resident path: a record is decoded only to check a condition the
        index cannot answer exactly (and `explain: true` says so)."""
        person = self._reader(body)
        preds, prefix, parent, types = self._preds(body)
        group_by = body.get("group_by")
        if group_by is not None and (not isinstance(group_by, str) or not group_by):
            raise DocumentError("group_by is a field")
        with self.store.reading() as lsn:
            q = self._query(person, preds, prefix, parent, types)
            matched, plan = self.planner.ordinals(q, gone=gone)
            out = self._counted(set(matched), q.reader, person, group_by, lsn)
        out["lsn"] = lsn
        if body.get("explain"):
            out["plan"] = plan.explain()
        self._plan_seen(plan)
        return out

    def _counted(self, matched: set[int], reader, person: str, group_by: Optional[str], lsn: int) -> dict:
        """The counts of the items the planner matched: from the postings
        of what has content or words and the vector index's own state."""
        docs = self.docs
        item_kind = [kinds.ITEM]
        out: dict = {"items": len(matched)}
        content_set: set[int] = set()
        found = docs.answer(Predicate("_content.sha256", "exists"), item_kind)
        if found is not None:
            content_set = matched & found[0]
            if not reader.everything:
                content_set = {o for o in content_set if reader.sees_content(self.paths.path_of(o))}
        with_content = set(content_set)
        found = docs.answer(Predicate("_words.sha256", "exists"), item_kind)
        if found is not None:
            with_content |= matched & found[0]
        # Records written before records had vectors hold no `_words` yet:
        # read one by one (none once each has been written again).
        records = docs.answer(Predicate("_type", "in", sorted(lexical_record_types)), item_kind)
        wordless = docs.answer(Predicate("_words.none", "exists"), item_kind)
        for o in (matched & records[0]) - with_content - (wordless[0] if wordless else set()) \
                if records is not None else ():
            doc = docs.by_ordinal(o, lsn)
            if doc is not None and words_summary(doc) is not None:
                with_content.add(o)
        off = docs.answer(Predicate("no_vectors", "=", True), item_kind)    # kept from the vectors by an ignore file
        if off is not None:
            with_content -= off[0]
        embedded = 0
        if self.vectors is not None and with_content:
            embedded = sum(1 for o in with_content if self.vectors.item_embedded(o))
        out["embedded"], out["waiting"] = embedded, len(with_content) - embedded
        if group_by is not None:
            grouped = matched
            if reader.hiding:
                grouped = {o for o in matched
                           if self.access(person, self.paths.path_of(o)).sees_field(group_by)}
            out["groups"] = self._groups_by_index(group_by, grouped, {}, lsn)
        return out

    def _groups_by_index(self, field: str, matched: set[int], held: dict[int, dict], lsn: int) -> list[dict]:
        """`group_by` from the field's index keys: each key's postings
        within the matching items. A number, bool or null is read back from
        its key; text is folded in the index, so one item of its group is
        read to show the value as written, and a key cut to the index's
        bound is split by reading its items."""
        docs = self.docs
        if not matched:
            return []
        groups: dict[str, list] = {}
        fid = docs.fields.get(field)
        if fid is None or not kinds.is_indexed(kinds.OPEN, field):
            if fid is None and not docs.fields_full and kinds.is_indexed(kinds.OPEN, field):
                return []                       # nobody has ever had this field
            for o in sorted(matched):
                _add_groups(groups, held.get(o) or docs.by_ordinal(o, lsn) or {}, field)
            return _ordered_groups(groups.values())

        def read(o: int) -> dict:
            if o not in held:
                held[o] = docs.by_ordinal(o, lsn) or {}
            return held[o]

        for key, ords in docs.by_key(FID.pack(fid), FID.pack(fid + 1)).items():
            ords = ords & matched
            if not ords:
                continue
            tag, payload = key[FID.size], key[FID.size + 1:]
            if tag == encoding.STRING:
                def same(v) -> bool:
                    return isinstance(v, str) and encoding.fold_string(v) == payload
                if encoding.is_cut(payload):
                    for o in sorted(ords):
                        _add_groups(groups, read(o), field, same)
                    continue
                value = None
                for o in sorted(ords):
                    value = next((v for p, v in kinds.flatten(read(o)) if p == field and same(v)), None)
                    if value is not None:
                        break
                if value is None:
                    continue
            elif tag == encoding.NUMBER:
                value = encoding.decode_number(payload)
                if value.is_integer() and abs(value) < 2 ** 53:
                    value = int(value)
            elif tag in (encoding.TRUE, encoding.FALSE):
                value = tag == encoding.TRUE
            elif tag == encoding.NULL:
                value = None
            else:
                continue
            groups.setdefault(_group_key(value), [value, 0])[1] += len(ords)
        return _ordered_groups(groups.values())

    def changes(self, body: dict, gone: Callable[[], bool] = never_gone) -> dict:
        """Every change after the log number `since`, oldest first, at most
        `limit`; `next` is where the following read starts, so a reader that
        keeps it misses nothing, however long it was away (the feed is
        kept). `wait` (seconds, at most WAIT_MAX_SEC) holds the call open
        until there is a change for it, or its caller has gone.

        A change record is one write: its items each say the path, type,
        `kind` (created, changed, deleted or moved, with `from` or `to`), the
        new `version` and `previous` one, the `fields` that changed, and the
        record says who wrote it (`by`, `agent`, `model`), when and why.
        `notices` is the same one item to a notice. A subscription is the
        conditions the read names: `under` (a path, or a list), `types`,
        `kinds`, and a live query, `where` (the item now meets the conditions
        or did before: `match` says `entered`, `left` or `still`); `include:
        ["data"]` carries the item's data as it is now (`new`) and was
        (`old`). The reader sees only what it may read: items it has the
        data right to, fields not hidden from it, links whose two ends it
        may read, a condition on a hidden field matching nothing."""
        person = self._reader(body)
        since = body.get("since", 0)
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise DocumentError("since is a log number")
        limit = body.get("limit", 100)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= CHANGES_LIMIT_MAX:
            raise DocumentError(f"limit is 1 to {CHANGES_LIMIT_MAX}")
        wait = body.get("wait", 0)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 <= wait <= WAIT_MAX_SEC:
            raise DocumentError(f"wait is 0 to {WAIT_MAX_SEC:g} seconds")
        under = body.get("under")
        unders = [under] if isinstance(under, str) else (under or [])
        if not isinstance(unders, list) or not all(isinstance(u, str) for u in unders):
            raise DocumentError("under is a path or a list of paths")
        prefixes = [paths.under_prefix(u) for u in unders] or None
        types = body.get("types")
        if types is not None and (not isinstance(types, list) or not all(isinstance(t, str) for t in types)):
            raise DocumentError("types is a list of type suffixes")
        types = None if types is None else {t.lower() for t in types}
        wanted_kinds = body.get("kinds")
        if wanted_kinds is not None:
            if not isinstance(wanted_kinds, list) or not set(wanted_kinds) <= set(NOTICE_KINDS):
                raise DocumentError(f"kinds are among {', '.join(NOTICE_KINDS)}")
            wanted_kinds = set(wanted_kinds)
        where = body.get("where")
        preds = [Predicate.parse(w) for w in where] if where else []
        include = body.get("include") or []
        if not isinstance(include, list) or not set(include) <= set(INCLUDES):
            raise DocumentError(f"include is among {', '.join(INCLUDES)}")
        reader = self.paths.reader(person)
        deadline = time.monotonic() + float(wait)

        def in_place(path: str) -> bool:
            return prefixes is None or any(path.startswith(p) for p in prefixes)

        def readable(path: str) -> bool:
            return reader.sees(path)

        def meets(doc: Optional[dict]) -> bool:
            return doc is not None and all(p.matches(doc, False) for p in preds)

        def of(item: dict, lsn: int, access: Access) -> Optional[dict]:
            """The item as a notice for this reader, or None when the
            subscription does not take it."""
            path = item["path"]
            if not readable(path) or not in_place(path):
                return None
            if types is not None and item["type"] not in types:
                return None
            if wanted_kinds is not None and item["kind"] not in wanted_kinds:
                return None
            out = dict(item)
            if access.hidden:
                out["fields"] = [f for f in item.get("fields") or [] if f == "_content" or access.sees_field(f)]
            if preds:
                if access.hidden and not all(access.sees_field(p.path) for p in preds if not p.path.startswith("_")):
                    return None
                after = None if item["kind"] == DELETED or (item["kind"] == MOVED and item["op"] == "delete") \
                    else self.docs.get(path, lsn)
                before = self._version_doc(path, item.get("previous"))
                now, was = meets(after), meets(before)
                if not now and not was:
                    return None
                out["match"] = "entered" if now and not was else "left" if was and not now else "still"
            if "data" in include:
                after = self.docs.get(path, lsn) if item["kind"] != DELETED else None
                before = self._version_doc(path, item.get("previous"))
                out["new"] = None if after is None else _data_view(after, access)
                out["old"] = None if before is None else _data_view(before, access)
            return out

        while True:
            out: list[dict] = []
            notices: list[dict] = []
            nxt = since
            scanned = 0
            with self.store.reading() as lsn:
                for v in self.store.scan(FEED, feed_key(since + 1), None, lsn):
                    scanned += 1
                    record = json.loads(v.value)
                    nxt = FEED_KEY.unpack(v.key)[0]
                    rec_items = record.get("items") or []
                    filtered = prefixes is not None or not reader.everything or types is not None \
                        or wanted_kinds is not None or preds or include
                    if filtered:
                        picked = []
                        for i in rec_items:
                            access = self.access(person, i["path"]) if not reader.everything else FULL
                            got = of(i, record["lsn"], access)
                            if got is not None:
                                picked.append(got)
                        links = [k for k in record.get("links") or []
                                 if (prefixes is None or any(k["from"].startswith(p) or k["to"].startswith(p)
                                                             for p in prefixes))
                                 and (reader.everything or (readable(k["from"]) and readable(k["to"])))
                                 and types is None and wanted_kinds is None and not preds]
                        if not picked and not links:
                            if scanned >= CHANGES_SCAN_MAX:
                                break
                            continue
                        record = {k: v for k, v in record.items() if k != "rights" or reader.everything}
                        record = {**record, "items": picked, **({"links": links} if links else {})}
                        if not links:
                            record.pop("links", None)
                    else:
                        picked = rec_items
                    out.append(record)
                    for i in picked:
                        notices.append({"lsn": record["lsn"], "at": record.get("at"), "by": record.get("by"),
                                        **{k: record[k] for k in ("agent", "model", "change", "summary")
                                           if k in record}, **i})
                    if len(out) >= limit or scanned >= CHANGES_SCAN_MAX:
                        break
                current = lsn
            ended = not (len(out) >= limit or scanned >= CHANGES_SCAN_MAX)
            # Every record through `current` was looked at when the scan
            # reached its end, so the next read may begin after it.
            reached = max(nxt, current) if ended else nxt
            if out or wait <= 0 or gone() or self.closed:
                break
            left = deadline - time.monotonic()
            if left <= 0:
                break
            since = reached
            self._wait_for_change(since, min(1.0, left))
        return {"changes": out, "notices": notices, "next": reached, "lsn": current, "closed": self.closed}

    def _version_doc(self, path: str, version) -> Optional[dict]:
        """The item as its version `version` held it (None: no such)."""
        if version is None:
            return None
        with self.store.reading():
            for v in self._versions(path):
                if v.value is None:
                    continue
                o, doc = decode_doc(v.value)
                if int(doc.get("_version") or 0) == version:
                    return doc
                if int(doc.get("_version") or 0) < version:
                    break
        return None

    # -- links ----------------------------------------------------------------------
    def links(self, body: dict) -> dict:
        """The item's links, each with its origin: its parent and children
        (hierarchy), and the references and derived links either way whose
        other end is an item now; only links whose two ends the reader may
        read."""
        person = self._reader(body)
        path = paths.check(body.get("path"))
        direction = body.get("direction", "both")
        if direction not in ("out", "in", "both"):
            raise DocumentError("direction is out, in or both")
        kind = body.get("kind")
        origins = body.get("origins")
        if origins is not None and (not isinstance(origins, list) or
                                    not all(o in (HIERARCHY, REFERENCE, DERIVED) for o in origins)):
            raise DocumentError("origins are some of hierarchy, reference, derived")
        limit = body.get("limit", 100)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= LINKS_LIMIT_MAX:
            raise DocumentError(f"limit is 1 to {LINKS_LIMIT_MAX}")
        out: list[dict] = []

        def wanted(origin: str, k: str) -> bool:
            return (origins is None or origin in origins) and (kind is None or k == kind)

        with self.store.reading() as lsn:
            def is_item(p: str) -> bool:
                if person != OWNER and not self.access(person, p).data:
                    return False
                v = self.store.get(DOCS, p.encode(), lsn)
                return v is not None and v.value is not None

            if not is_item(path):
                return {"path": path, "links": [], "lsn": lsn}
            parent = paths.parent(path)
            if direction in ("out", "both") and parent != "/" and wanted(HIERARCHY, "parent") and is_item(parent):
                out.append({"from": path, "kind": "parent", "to": parent, "origin": HIERARCHY})
            if direction in ("in", "both") and wanted(HIERARCHY, "parent"):
                reader = self.paths.reader(person)
                for o in sorted(self.paths.children(path), key=self.paths.key):
                    child = self.paths.path_of(o)
                    if not reader.sees(child):
                        continue
                    out.append({"from": child, "kind": "parent", "to": path, "origin": HIERARCHY})
                    if len(out) >= limit:
                        break
            for fam, d in ((EDGES_OUT, "out"), (EDGES_IN, "in")):
                if direction not in (d, "both") or len(out) >= limit:
                    continue
                prefix = path.encode() + SEP
                for v in self.store.scan(fam, prefix, prefix_end(prefix), lsn):
                    _, k, other = split_key(v.key)
                    body_ = json.loads(v.value)
                    origin = body_.get("origin")
                    if origin not in (REFERENCE, DERIVED) or not wanted(origin, k):
                        continue
                    if not kinds.is_item_key(other) or not is_item(other):
                        continue
                    link = {"from": path if d == "out" else other, "kind": k,
                            "to": other if d == "out" else path, **body_}
                    out.append(link)
                    if len(out) >= limit:
                        break
        return {"path": path, "links": out[:limit], "lsn": lsn}

    # -- search: four indexes, one hit an item -----------------------------------
    def search(self, body: dict, gone: Callable[[], bool] = never_gone) -> dict:
        """Items by meaning (the whole-item vectors, the sections saying
        where), by words and exact phrase (the full-text index over their
        content), by field values (the data index) and by links (the
        graph): one hit an item, `matched_by` naming every index that found
        it. `where`, `phrase`, `linked_to`, `under` and `types` are
        conditions every hit meets; `meaning` and `words` rank. Vectors and
        full text need the content right; a hidden field matches nothing.

        It runs to the end and answers in full, never stopped by a timer
        (construction-drafts "Knowledge search: no deadline that drops
        results"); `gone` says when its caller no longer needs it, checked
        between its stages and as it reads, and then it raises `Cancelled`.

        The standard way, so seconds is never normal: each index's
        candidates are judged first from the resident key column alone
        (place, type, the conditions, the reader's rights at the path), the
        lists are fused, and only the documents of the fused top hits are
        read, in one batched read (`DocumentStore.get_many`: sorted by key,
        one pass over the segments) and checked in full; a hit that fails
        leaves its lists and they are fused again, so the answer is the one
        a check of every candidate would give. An exact phrase is checked
        in batches the same way, and with nothing ranking it stops at the
        first `limit` hits in path order, which are the answer. `stages`
        gives each stage's seconds."""
        person = self._reader(body)
        limit = body.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= SEARCH_LIMIT_MAX:
            raise DocumentError(f"limit is 1 to {SEARCH_LIMIT_MAX}")
        meaning, phrase, words = (_query_text(body.get(k), k) for k in ("meaning", "phrase", "words"))
        linked_to = body.get("linked_to")
        if linked_to is not None:
            paths.check(linked_to)

        def check() -> None:
            if gone():
                raise Cancelled()
        stages: dict[str, float] = {}
        clock = [time.monotonic()]

        def lap(stage: str) -> None:
            now = time.monotonic()
            stages[stage] = round(stages.get(stage, 0.0) + now - clock[0], 4)
            clock[0] = now
        preds, prefix, _, types = self._preds(body)
        has_where = bool(body.get("where"))
        matched: dict[str, set] = {}
        where: dict[str, set] = {}
        ords: dict[str, int] = {}
        partial = False
        notes: list[str] = []
        with self.store.reading() as lsn:
            cond: Optional[set[str]] = None
            if preds or not (meaning or words or phrase or linked_to):
                cond = set()
                found_ords, _ = self.planner.ordinals(self._query(person, preds, prefix, None, types),
                                                      gone=gone)
                for o in found_ords:
                    path = self.paths.path_of(o)
                    cond.add(path)
                    ords[path] = o
                    if has_where:
                        matched.setdefault(path, set()).add("data")
            if linked_to is not None:
                found = {(k["to"] if k["from"] == linked_to else k["from"])
                         for k in self.links({"caller": {"person": person}, "path": linked_to,
                                              "limit": LINKS_LIMIT_MAX})["links"]}
                found = {p for p in found if p.startswith(prefix)}
                cond = found if cond is None else cond & found
                for p in found:
                    matched.setdefault(p, set()).add("graph")
            lap("conditions")

            type_set = None if types is None else set(types)

            def placed(o: int) -> Optional[str]:
                """The path of ordinal `o` unless the resident key column
                alone rules it out (not an item, outside `under`, not of
                `types`, outside the conditions, no right at the path that
                could let this reader see it); what passes is checked in
                full on its document (`readable`) before it is answered."""
                if candidates is not None and o not in candidates:
                    return None                   # without every indexed word of the phrase
                if not self.paths.placed(o, prefix, None, type_set):
                    return None
                path = self.paths.path_of(o)
                if cond is not None and path not in cond:
                    return None
                access = self.access(person, path)
                if not access.content and not (access.data and paths.type_of(path) in lexical_record_types):
                    return None
                return path

            def readable(doc: Optional[dict]) -> bool:
                """An item found by its content (the content right), or a
                record found by its own words (the data right)."""
                if doc is None or doc.get("_kind") != kinds.ITEM or not doc["_key"].startswith(prefix):
                    return False
                if types is not None and doc.get("_type") not in types:
                    return False
                if cond is not None and doc["_key"] not in cond:
                    return False
                access = self.access(person, doc["_key"])
                if doc.get("_content") is not None:
                    return access.content
                return access.data and doc.get("_type") in lexical_record_types

            def record_words(doc: dict) -> str:
                """A record's words as this reader may see them."""
                access = self.access(person, doc["_key"])
                return lexical_record_text(doc, access.sees_field if access.hidden else None)

            candidates: Optional[set[int]] = None
            phrase_seen: dict[str, bool] = {}
            if phrase:
                candidates = self.lexical.phrase_candidates(phrase) if self.lexical is not None else None
                if candidates is None:
                    notes.append("the phrase has no indexed word: items were read one by one")

            def phrase_check(wanted: list[str], held: Optional[dict[str, dict]] = None) -> None:
                """Whether each item holds the exact phrase, its documents
                and contents read in one batched read each (`held`: the
                documents already read); a hit's sections are kept."""
                todo = [p for p in wanted if p not in phrase_seen]
                if not todo:
                    return
                got = held if held is not None else self.docs.get_many(todo, lsn)
                batch = [got[p] for p in todo if readable(got.get(p))]
                for p in todo:
                    phrase_seen[p] = False
                sections = self._sections_many([d["_key"] for d in batch if d.get("_content") is not None], lsn)
                for doc in batch:
                    if doc.get("_content") is None:
                        found_in = lexical_phrase_in(phrase, record_words(doc))
                        at = []
                    else:
                        at = [s["index"] for s in sections.get(doc["_key"], [])
                              if lexical_phrase_in(phrase, f"{s.get('heading') or ''}\n{s.get('text') or ''}")]
                        found_in = bool(at)
                    if found_in:
                        phrase_seen[doc["_key"]] = True
                        ords[doc["_key"]] = doc["_ord"]
                        where.setdefault(doc["_key"], set()).update(at)
                        matched.setdefault(doc["_key"], set()).add("fulltext")

            if phrase and not (words or meaning):
                # Nothing ranks: the answer is the first `limit` hits in path
                # order, so the candidates are checked in path order, a batch
                # at a time, until that many are found.
                hits: set[str] = set()
                if candidates is None:
                    every, _ = self.planner.ordinals(self._query(person, [], prefix, None, types), gone=gone)
                    for i in range(0, len(every), SEARCH_READ_BATCH):
                        if len(hits) >= limit:
                            break
                        check()
                        part = [self.paths.path_of(o) for o in every[i:i + SEARCH_READ_BATCH]]
                        phrase_check(part)
                        hits.update(p for p in part if phrase_seen[p])
                else:
                    order = sorted(p for p in map(placed, candidates) if p is not None)
                    for i in range(0, len(order), SEARCH_READ_BATCH):
                        if len(hits) >= limit:
                            break
                        check()
                        part = order[i:i + SEARCH_READ_BATCH]
                        phrase_check(part)
                        hits.update(p for p in part if phrase_seen[p])
                cond = hits if cond is None else cond & hits
                lap("phrase")

            check()
            lists: list[tuple[str, list[str]]] = []      # each index's candidates, best first
            vector_at: dict[str, list] = {}
            query_terms = set(lexical_terms(words)) if words else set()
            if words and self.lexical is not None:
                ranked = []
                for o, _, _ in self.lexical.search(words, k=max(limit * 5, 50), items=True):
                    path = placed(o)
                    if path is not None:
                        ords[path] = o
                        ranked.append(path)
                lists.append(("fulltext", ranked))
                lap("words")
            check()
            if meaning:
                if self.vectors is None or self.vectors.embedder is None:
                    notes.append("no embedding model: nothing was searched by meaning")
                else:
                    vector = self.vectors.embed_query(meaning)
                    lap("embed")
                    check()
                    if vector is not None:
                        within = None
                        if cond is not None:
                            within = {ords.get(p) or self.docs._ord_from_store(p.encode()) for p in cond}
                            within.discard(None)
                        elif person != OWNER or prefix != "/" or types is not None:
                            within = self._placed_ordinals(prefix, types, person)
                        if candidates is not None:
                            within = candidates if within is None else within & candidates
                        want = max(limit * 5, 50)
                        k = want
                        while True:
                            found = self.vectors.search_items(vector, k=k, within=within)
                            partial |= bool(found.get("partial"))
                            ranked, at_of = [], {}
                            for o, _, at in found["hits"]:
                                path = placed(o)
                                if path is not None:
                                    ords[path] = o
                                    ranked.append(path)
                                    at_of[path] = at
                            if phrase:
                                # The nearest `want` holding the phrase: the
                                # nearest are checked, and more asked for
                                # while too few hold it and more are there.
                                phrase_check(ranked)
                                ranked = [p for p in ranked if phrase_seen[p]]
                                check()
                                if len(ranked) < want and len(found["hits"]) >= k:
                                    k *= 2
                                    continue
                            break
                        ranked = ranked[:want]
                        vector_at.update((p, at_of[p]) for p in ranked)
                        lists.append(("vector", ranked))
                        lap("meaning")

            removed: list[set[str]] = [set() for _ in lists]

            def fused() -> tuple[list[tuple[str, float]], dict[str, set]]:
                scores: dict[str, float] = {}
                found_by: dict[str, set] = {}
                for (name, ranked), out in zip(lists, removed):
                    rank = 0
                    for path in ranked:
                        if path in out:
                            continue
                        scores[path] = scores.get(path, 0.0) + 1.0 / (RRF_K + rank + 1)
                        found_by.setdefault(path, set()).add(name)
                        rank += 1
                if not lists:
                    scores = {p: 0.0 for p in (cond or set())}
                elif cond is not None:
                    scores = {p: s for p, s in scores.items() if p in cond}
                every = {"fulltext"} if phrase else set()   # every hit answered holds the phrase
                for p in scores:
                    scores[p] += len(matched.get(p, set()) | found_by.get(p, set()) | every) * 1e-6
                return sorted(scores.items(), key=lambda ps: (-ps[1], ps[0]))[:limit], found_by

            # Only the fused top is read, in one batched read, and checked in
            # full; a hit that fails leaves its lists and they are fused again.
            best, found_by = fused()
            checked: set[str] = set()
            while lists:
                todo = [p for p, _ in best if p not in checked]
                if not todo:
                    break
                check()
                docs = self.docs.get_many(todo, lsn)
                if phrase:
                    phrase_check(todo, docs)
                for path in todo:
                    checked.add(path)
                    doc = docs.get(path)
                    if not readable(doc) or (phrase and not phrase_seen[path]):
                        for out in removed:
                            out.add(path)
                        continue
                    if doc.get("_content") is None:
                        for (name, _), out in zip(lists, removed):
                            if name == "fulltext" and person != OWNER and \
                                    not query_terms & set(lexical_terms(record_words(doc))):
                                out.add(path)       # found only by a field hidden from this reader
                            elif name == "vector" and self.access(person, path).hidden:
                                out.add(path)       # a record's vectors hold every field, hidden ones too
                best, found_by = fused()
            lap("fuse_and_read")
            for p, _ in best:
                matched.setdefault(p, set()).update(found_by.get(p, ()))
                if "vector" in found_by.get(p, ()):
                    where.setdefault(p, set()).update(vector_at.get(p, ()))
            check()
            # Where a word matched, for the hits answered only.
            if query_terms:
                answered = [p for p, _ in best if "fulltext" in matched.get(p, ())]
                for p, sections in self._sections_many(answered, lsn).items():
                    for s in sections:
                        if query_terms & set(lexical_terms(f"{s.get('heading') or ''} {s.get('text') or ''}")):
                            where.setdefault(p, set()).add(s["index"])
                lap("sections")
        return {"hits": [{"path": p, "score": round(s, 6), "sections": sorted(where.get(p, ())),
                          "matched_by": sorted(matched.get(p, ()))} for p, s in best],
                "partial": partial, "notes": notes, "lsn": lsn, "stages": stages}

    def _sections_many(self, wanted: list[str], lsn: int) -> dict[str, list[dict]]:
        """The sections of each item's content, in one batched read."""
        found = self.store.newest_many(CONTENT, (p.encode() for p in wanted), lsn)
        return {k.decode(): json.loads(v.value).get("sections") or []
                for k, v in found.items() if v.value is not None}

    def _placed_ordinals(self, prefix: str, types: Optional[list[str]], person: str) -> set[int]:
        """The items under `prefix` of `types` this reader could see, for a
        meaning search to keep within: the path index and the reader's rights
        at each path (the content right, or the data right of a record found
        by its own words); nothing decoded."""
        found, _ = self.planner.ordinals(self._query(person, [], prefix, None, types))
        reader = self.paths.reader(person)
        if reader.everything:
            return set(found)
        return {o for o in found
                if reader.sees_content(self.paths.path_of(o))
                or (reader.sees(self.paths.path_of(o)) and self.paths.type_of(o) in lexical_record_types)}

    # -- proposals: what an AI suggests waits for the owner's yes ----------------
    def propose_link(self, body: dict) -> dict:
        """An AI's link, kept as a proposal (an item under `/proposals/links`)
        with the agent, the person, the model and the time, until the owner
        accepts or refuses it. It proposes only between items its person
        may read."""
        caller = caller_of(body.get("by"), "by")
        src, dst, kind = body.get("from"), body.get("to"), body.get("kind")
        paths.check(src)
        paths.check(dst)
        if not isinstance(kind, str) or not kind or len(kind) > LINK_KIND_MAX:
            raise DocumentError(f"a link's kind is text of at most {LINK_KIND_MAX} characters")
        model = body.get("model") or caller.get("model")
        if not isinstance(model, str) or not model:
            raise DocumentError("a proposal records the model that made it")
        weight = body.get("weight", 1.0)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0.0 <= weight <= 1.0:
            raise DocumentError("weight is 0 to 1")
        for end in (src, dst):
            if self.get(end, person=caller["person"]) is None:
                raise ConditionFailed(end, "an item", 0, f"{end} is not an item to link")
        ident = hashlib.sha256(f"{src}\x00{kind}\x00{dst}\x00{time.time_ns()}".encode()).hexdigest()[:16]
        path = f"{PROPOSALS}/{ident}.proposal"
        data = {"from": src, "kind": kind, "to": dst, "weight": float(weight), "model": model,
                "person": caller["person"], "state": "proposed", "at": self._now()}
        if caller.get("agent"):
            data["agent"] = caller["agent"]
        if caller.get("model") and caller["model"] != model:
            data["agent_model"] = caller["model"]
        why = _words(body.get("why"), "why")
        if why:
            data["why"] = why
        # The proposal is the record of the AI's act, written for it by the
        # engine whoever may write under /proposals.
        done = self._commit([{"op": "put", "path": path, "data": data, "absent": True}], caller,
                            "proposal", f"a {kind} link proposed", False)
        return {"path": path, "lsn": done["lsn"], **data}

    def proposals(self, body: dict) -> dict:
        """The proposals the reader may see (both ends readable), newest
        first, waiting ones unless `state` says otherwise."""
        person = self._reader(body)
        state = body.get("state", "proposed")
        out = []
        with self.store.reading() as lsn:
            q = self._query(person, [Predicate("state", "=", state)] if state else [],
                            PROPOSALS + "/", None, None)
            for doc in self.planner.stream(q, lsn):
                if person != OWNER and not (self.access(person, doc["from"]).data
                                            and self.access(person, doc["to"]).data):
                    continue
                out.append({"path": doc["_key"], **{k: v for k, v in doc.items() if not k.startswith("_")}})
        out.sort(key=lambda p: -float(p.get("at") or 0))
        return {"proposals": out, "lsn": lsn}

    def answer_proposal(self, body: dict) -> dict:
        """The owner's yes or no to a proposal: a yes writes the link,
        recording the model, the agent and the person that proposed it."""
        writer = _writer(body)
        if writer["person"] != OWNER:
            raise Denied("only the owner accepts or refuses a proposal")
        path = paths.check(body.get("path"))
        action = body.get("action")
        if action not in ("accept", "refuse"):
            raise DocumentError("action is accept or refuse")
        current = self.get(path)
        if current is None or not path.startswith(PROPOSALS + "/"):
            raise ConditionFailed(path, "a proposal", 0, f"{path} is not a proposal")
        p = current["data"]
        if p.get("state") != "proposed":
            raise ConditionFailed(path, "proposed", current["version"], f"{path} is already {p.get('state')}")
        writes = [{"op": "merge", "path": path, "set": {"state": "accepted" if action == "accept" else "refused",
                                                         "answered_at": self._now()},
                   "expect_version": current["version"]}]
        if action == "accept":
            writes.append({"op": "link", "from": p["from"], "kind": p["kind"], "to": p["to"],
                           "model": p["model"], "weight": p.get("weight", 1.0)})
        return self._commit(writes, writer, "proposal " + action, None, False,
                            proposal={"path": path, "at": p.get("at"), "person": p.get("person"),
                                      "agent": p.get("agent")})

    # -- what the engine's health says ------------------------------------------
    def health(self) -> dict:
        return {"last_write_at": self.last_at or None, "rights_paths": len(self.rights.grants),
                "path_index": self.paths.health() if self.paths else None,
                "planner": self.planner.health() if self.planner else None}


def _group_key(value: Any) -> str:
    """Values `where` holds equal are one group: text by its fold, a number
    by its value (3 and 3.0 alike)."""
    if isinstance(value, str):
        return "s" + spoken_words.fold(value)
    if isinstance(value, bool) or value is None:
        return "b" + json.dumps(value)
    if isinstance(value, (int, float)):
        return "n" + repr(float(value))
    return "o" + encoding.canonical(value).decode()


def _add_groups(groups: dict, doc: dict, field: str, keep=None) -> None:
    """The distinct values (by `_group_key`) the item holds at `field`, each
    counting it once."""
    values: dict[str, Any] = {}
    for p, v in kinds.flatten(doc):
        if p == field and (keep is None or keep(v)):
            values.setdefault(_group_key(v), v)
    for g, v in values.items():
        groups.setdefault(g, [v, 0])[1] += 1


def _ordered_groups(groups) -> list[dict]:
    return sorted(({"value": v, "items": n} for v, n in groups),
                  key=lambda g: (-g["items"], json.dumps(g["value"], sort_keys=True)))


def _query_text(value, what: str) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > QUERY_TEXT_MAX:
        raise DocumentError(f"{what} is text of at most {QUERY_TEXT_MAX} characters")
    return value
