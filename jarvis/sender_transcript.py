"""The sending session's transcript as the gather step keeps it
(`jarvis/sender-session.md`), read by turn: the one reader of its layout,
the gather step's presearch of it and the role tool over it (the owner's
design of 2026-12-03, "the sender's session transcript").

The gather step writes the transcript turn by turn
(package_gather.sender_session_text, from session_transcript.py, which reads
Claude Code's and Codex's transcripts alike): each turn under a heading
naming its number and when it began (`turn_heading`), the commands it ran
with their results (`### <n>. <command>`, each result fenced), then its
final message (`final_heading`).

A long-running session's transcript is millions of characters (measured:
559 turns, 6.7 million characters, 1.69 million of prose), more than any
model call takes, so it is kept as evidence and indexed but never marked
whole (package_mark.NOT_MARKED). In its place:

  presearch   at gather, the transcript searched by the engine (words and
              meaning, as the research step searches) for each of the
              handoff's questions and the words of its evidence
              (package_gather.tim_terms); each turn found kept with the
              turns just before and after it, every excerpt naming its
              turns, its lines and characters in the whole transcript and
              what found it, in one evidence file, `jarvis/sender-session-
              found.md` (FOUND), which is marked as every other file is
  the tools   find_in_sender_transcript (by words, by turn number, by time)
              and read_sender_transcript (turns N to M, a page at a time),
              on a role's own tool server (role_mcp.py) over the package's
              evidence folder, for the author and the swarm

Imported by the role's tool server, so it imports nothing heavy at the top.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from jarvis import roles
from jarvis.evidence_structured import SENDER_SESSION as TRANSCRIPT
from jarvis.evidence_structured import SENDER_SESSION_FOUND as FOUND

LAYOUT = ("Each turn of the session in order: its number and when it began (UTC), the "
          "commands it ran with their results, then its final message.")
TIME_FORMAT = "%Y-%m-%d %H:%M:%S UTC"
NO_TIME = "time not recorded"
# A whole line, held with fullmatch: no line separator inside it.
_TURN = re.compile("## Turn (\\d+), ([^\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]+)")


def turn_heading(number: int, at: Optional[float]) -> str:
    when = time.strftime(TIME_FORMAT, time.gmtime(at)) if at is not None else NO_TIME
    return f"## Turn {number}, {when}"


def final_heading(number: int) -> str:
    return f"### Final message of turn {number}"


def _parse_when(said: str) -> Optional[float]:
    try:
        return float(calendar.timegm(time.strptime(said.strip(), TIME_FORMAT)))
    except ValueError:
        return None


# ── the turns ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Turn:
    """One turn of the transcript: its number, when it began, and where it
    is in the whole transcript (characters [start, end), lines first to
    last, 1-based)."""
    number: int
    at: Optional[float]
    start: int
    end: int
    first_line: int
    last_line: int

    @property
    def when(self) -> str:
        return time.strftime(TIME_FORMAT, time.gmtime(self.at)) if self.at is not None \
            else NO_TIME

    def where(self) -> dict:
        return {"turn": self.number, "began": self.when,
                "lines": f"{self.first_line}-{self.last_line}",
                "characters": f"{self.start}-{self.end}"}


_COMMAND = re.compile(r"### (\d+)\. ")
_FENCE_LINE = re.compile(r"`{3,}")


def scan(text: str, first_command: Optional[int] = 1
         ) -> tuple[list[tuple[int, int, Optional[float]]], list[tuple[int, int]]]:
    """The layout the gather step wrote, read a line at a time: each turn
    heading (offset, number, when it began) and each command's fenced
    result (its fence lines' start and end). A heading counts only as the
    next number and outside a result, so a result or message quoting one
    is never taken for it; a result's fence is the line under its command
    heading (the command's number the next, `first_command`, or any first
    with None) and it ends at the same fence. A final message is free text,
    its fences left alone: one it leaves open never hides a turn."""
    heads: list[tuple[int, int, Optional[float]]] = []
    fenced: list[tuple[int, int]] = []
    command = first_command
    fence: Optional[str] = None
    opened = 0
    waiting = False                     # under a command heading, before its fence
    pos = 0
    n = len(text)
    while pos < n:
        nl = text.find("\n", pos)
        end = n if nl < 0 else nl
        line = text[pos:end]
        if fence is not None:
            if line == fence:
                fenced.append((opened, end))
                fence = None
        elif waiting and not line.strip():
            pass
        elif waiting and _FENCE_LINE.fullmatch(line):
            fence, opened, waiting = line, pos, False
        else:
            waiting = False
            m = _TURN.fullmatch(line)
            c = _COMMAND.match(line) if m is None else None
            if m is not None and int(m.group(1)) == len(heads) + 1:
                heads.append((pos, int(m.group(1)), _parse_when(m.group(2))))
            elif c is not None and (command is None or int(c.group(1)) == command):
                command, waiting = int(c.group(1)) + 1, True
        pos = end + 1
    if fence is not None:
        fenced.append((opened, n))
    return heads, fenced


def turns(text: str) -> list[Turn]:
    """Every turn of a transcript the gather step wrote, in order (`scan`),
    with where each is in the whole transcript."""
    heads, _ = scan(text)
    out = []
    line, at = 1, 0
    for i, (start, number, when) in enumerate(heads):
        end = heads[i + 1][0] if i + 1 < len(heads) else len(text)
        line += text.count("\n", at, start)
        shown = text[start:end].rstrip("\n")
        out.append(Turn(number, when, start, end, line, line + shown.count("\n")))
        at = start
    return out


def turn_at(found: list[Turn], offset: int) -> Optional[Turn]:
    """The turn holding character `offset` of the transcript."""
    lo, hi = 0, len(found)
    while lo < hi:
        mid = (lo + hi) // 2
        if found[mid].start <= offset:
            lo = mid + 1
        else:
            hi = mid
    return found[lo - 1] if lo and offset < found[lo - 1].end else None


def _folded(text: str) -> list[str]:
    from jarvis import spoken_words
    return [w for w in spoken_words.folded_words(text or "") if len(w) > 1]


# ── where an engine section is in the transcript ──────────────────────────

def _words_pattern(text: str, words: int = 8) -> Optional[re.Pattern]:
    """The first words of a section's text as a pattern over the file: a
    section cut inside a long line joins its pieces with single spaces
    (content_sections), so the words are matched across any whitespace."""
    found = text.split()[:words]
    return re.compile(r"\s+".join(re.escape(w) for w in found)) if found else None


def section_offsets(text: str, sections: list[str]) -> list[Optional[int]]:
    """Where each of an item's sections (their texts, in order) starts in
    the file it was read from, found in order; None for one not found."""
    out: list[Optional[int]] = []
    cursor = 0
    for words in sections:
        pattern = _words_pattern(words)
        m = pattern.search(text, cursor) if pattern is not None else None
        if m is None:
            out.append(None)
            continue
        out.append(m.start())
        cursor = m.start()
    return out


# ── the presearch (the gather step) ───────────────────────────────────────

# The sections one search keeps, each way: the engine names the three
# sections its meaning came closest in (knowledge.vectors.WHERE_SECTIONS);
# by words, every section holding any word, ranked here by how many of the
# search's words each holds, the same three kept.
SECTIONS_KEPT = 3
def _found_max() -> int:
    """The found file's room, in characters: extraction takes a file whole in
    one call, so at most half the smallest model window (pages.py's rule for
    a page), counted at pages.tokens' bytes a token: 300,000 for Claude's
    200,000 tokens, well inside the 1,048,576 characters the call refused. A
    turn found but not given for room is still named, with where it is."""
    from jarvis import model_tiers, pages
    smallest = min(min(w.values()) for w in model_tiers.WINDOW.values())
    return smallest // 2 * pages.BYTES_PER_TOKEN


FOUND_MAX = _found_max()
# One turn's room in an excerpt, a fifth of the file's: a turn longer than
# this is given cut at a line, its whole place named, and read whole with
# the tool (measured on a real 1,134-turn transcript: 9 turns over it, the
# longest 411,334 characters).
TURN_MAX = FOUND_MAX // 5


@dataclass
class Found:
    """One turn a search found: the searches that found it and how."""
    turn: Turn
    by: dict                # search words -> ["meaning", "words"]

    @property
    def score(self) -> int:
        return sum(len(v) for v in self.by.values())


def hit_turns(text: str, all_turns: list[Turn], sections: list[str],
              looked: list[tuple[str, dict]]) -> dict[int, Found]:
    """The turns the searches found: each search (its words, and the engine's
    answer for the transcript: `meaning` and `words`, section indexes) mapped
    to turns through where its sections stand in the file."""
    from jarvis.knowledge import lexical
    offsets = section_offsets(text, sections)

    def turn_of(index: int) -> Optional[Turn]:
        at = offsets[index] if 0 <= index < len(offsets) else None
        return turn_at(all_turns, at) if at is not None else None
    found: dict[int, Found] = {}
    for words, answer in looked:
        wanted = set(lexical.terms(words))
        by_words = sorted(answer.get("words") or [], key=lambda i: (
            -len(wanted & set(lexical.terms(sections[i]))) if 0 <= i < len(sections) else 0, i))
        for how, indexes in (("meaning", (answer.get("meaning") or [])[:SECTIONS_KEPT]),
                             ("words", by_words[:SECTIONS_KEPT])):
            for i in indexes:
                t = turn_of(i)
                if t is None:
                    continue
                f = found.setdefault(t.number, Found(t, {}))
                hows = f.by.setdefault(words, [])
                if how not in hows:
                    hows.append(how)
    return found


def _cut(text: str, t: Turn) -> tuple[str, bool]:
    """A turn's text in an excerpt: whole, or cut at a line within TURN_MAX
    with any fenced result closed (True when cut)."""
    body = text[t.start:t.end].rstrip("\n")
    if len(body) <= TURN_MAX:
        return body, False
    cut = body.rfind("\n", 0, TURN_MAX)
    cut = cut if cut > 0 else TURN_MAX
    part = body[:cut]
    _, fenced = scan(body, first_command=None)
    opened = [a for a, b in fenced if a < cut < b]
    close = ""
    if opened:
        close = "\n" + body[opened[0]:body.find("\n", opened[0])]
    return part + close, True


def found_text(text: str, all_turns: list[Turn], found: dict[int, Found],
               searched: list[str], failed: list[str]) -> tuple[str, int]:
    """The found file: what was searched, every turn found (with where it
    is and what found it), and each found turn with the turns just before
    and after it, whole turns as the transcript has them, the turns found
    by most searches first given room (FOUND_MAX), in transcript order.
    (its text, how many excerpts)."""
    by_number = {t.number: t for t in all_turns}
    ranked = sorted(found.values(), key=lambda f: (-f.score, f.turn.number))
    given: set[int] = set()
    room = FOUND_MAX
    left_out: list[Found] = []
    for f in ranked:
        wanted = [n for n in (f.turn.number - 1, f.turn.number, f.turn.number + 1)
                  if n in by_number and n not in given]
        cost = sum(min(by_number[n].end - by_number[n].start, TURN_MAX) for n in wanted)
        if cost > room:
            left_out.append(f)
            continue
        room -= cost
        given.update(wanted)
    head = [f"# What JARVIS found in the sending session's transcript", "",
            f"Source: {TRANSCRIPT}, the whole transcript ({len(all_turns)} turns, "
            f"{len(text)} characters), kept as evidence and read with "
            f"find_in_sender_transcript and read_sender_transcript.", "",
            "JARVIS searched the whole transcript by words and by meaning for each of the "
            "handoff's questions and the words of its evidence, and kept each turn found with "
            "the turns just before and after it. Every excerpt names its turns and where they "
            "are in the whole transcript.", "",
            "## What was searched", ""]
    head += [f"- {json.dumps(s, ensure_ascii=False)}" for s in searched] or ["- nothing"]
    head += [f"- could not be searched: {e}" for e in failed]
    head += ["", "## The turns found", ""]
    for f in sorted(found.values(), key=lambda f: f.turn.number):
        w = f.turn.where()
        why = "; ".join(f"{json.dumps(s, ensure_ascii=False)} ({', '.join(h)})"
                        for s, h in f.by.items())
        shown = "" if f.turn.number in given else " Not given here for room: read it with " \
                                                  "read_sender_transcript."
        head.append(f"- Turn {w['turn']}, {w['began']}, lines {w['lines']}, characters "
                    f"{w['characters']}: found for {why}.{shown}")
    if not found:
        head.append("- none")
    head.append("")
    excerpts = []
    run: list[int] = []
    for n in sorted(given) + [None]:
        if run and (n is None or n != run[-1] + 1):
            excerpts.append(run)
            run = []
        if n is not None:
            run.append(n)
    body = []
    for k, numbers in enumerate(excerpts, 1):
        first, last = by_number[numbers[0]], by_number[numbers[-1]]
        hit = [n for n in numbers if n in found]
        why = "; ".join(f"turn {n}: " + "; ".join(
            f"{json.dumps(s, ensure_ascii=False)} ({', '.join(h)})"
            for s, h in found[n].by.items()) for n in hit)
        body += [f"## Excerpt {k}: turns {first.number} to {last.number}, lines "
                 f"{first.first_line}-{last.last_line} and characters {first.start}-{last.end} "
                 f"of {TRANSCRIPT}", "", f"Found for: {why}.", ""]
        for n in numbers:
            part, cut = _cut(text, by_number[n])
            body += [part, ""]
            if cut:
                w = by_number[n].where()
                body += [f"(Turn {n} is cut here for room: the whole turn is lines {w['lines']}; "
                         f"read it with read_sender_transcript.)", ""]
    return "\n".join(head + body), len(excerpts)


# ── the tools (role_mcp.py) ───────────────────────────────────────────────

NAMES: tuple[str, ...] = roles.TRANSCRIPT_TOOLS
FIND, READ = NAMES
# A page the tools give: turns found, and the characters of a reading.
TURNS_PAGE = 20
PAGE_CHARS = 48 * 1024
LINES_SHOWN = 3
LINE_CHARS = 300
READ_MAX_BYTES = 64 * 1024 * 1024

SPECS: list[dict] = [
    {"name": FIND,
     "description": ("Find turns of the sending session's transcript (the whole of it, kept as "
                     "evidence): by words (`words`, the turns holding the most of them first, "
                     "with the lines that hold them), by turn number (`turn`) or by time "
                     "(`at`, UTC, such as 2026-11-30 14:02: the turn under way then). Each turn "
                     "with when it began and its lines and characters in the transcript. Read "
                     "only. Give `after` from the answer before for the next page."),
     "inputSchema": {"type": "object", "properties": {
         "words": {"type": "string", "description": "The words to find."},
         "turn": {"type": "integer", "minimum": 1},
         "at": {"type": "string", "description": "A time, UTC: 2026-11-30 14:02[:05]."},
         "after": {"type": "integer", "minimum": 0,
                   "description": "The `next` of the page before."}},
         "required": [], "additionalProperties": False}},
    {"name": READ,
     "description": ("Read turns `first` to `last` of the sending session's transcript, as it "
                     "is kept: each turn's commands with their results and its final message, "
                     "a page at a time. Read only. Give `offset` from the answer before for "
                     "the next page."),
     "inputSchema": {"type": "object", "properties": {
         "first": {"type": "integer", "minimum": 1},
         "last": {"type": "integer", "minimum": 1},
         "offset": {"type": "integer", "minimum": 0,
                    "description": "The `next_offset` of the page before."}},
         "required": ["first"], "additionalProperties": False}},
]


def parse_at(said: str) -> Optional[float]:
    """A time as a role writes it, UTC unless it names its zone."""
    said = (said or "").strip().replace("UTC", "").strip()
    if not said:
        return None
    try:
        return float(said)
    except ValueError:
        pass
    try:
        when = datetime.fromisoformat(said.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


class Transcript:
    """The tools over one package's evidence folder (the role server's
    `--evidence`), its transcript read once when first asked, within the
    role's share of what Tim knows (`states`; None, all of it)."""

    def __init__(self, folder: Optional[Path] = None, states: Optional[tuple[str, ...]] = None,
                 read: Optional[Callable[[Path, str], str]] = None):
        self.folder = Path(os.path.abspath(folder)) if folder else None
        self.states = states
        self._read = read or _read
        self._text: Optional[str] = None
        self._turns: list[Turn] = []
        self._terms: dict[int, set] = {}

    def _load(self) -> None:
        if self._text is not None:
            return
        if self.folder is None:
            raise ValueError("You were given no evidence to read.")
        if self.states is not None and _state_of(self.folder, self._read) not in self.states:
            raise ValueError("The sending session's transcript is not in your share of the "
                             "evidence.")
        try:
            self._text = self._read(self.folder, TRANSCRIPT)
        except OSError:
            raise ValueError("This package's evidence holds no transcript of the sending "
                             "session.") from None
        self._turns = turns(self._text)

    @property
    def text(self) -> str:
        self._load()
        return self._text or ""

    @property
    def all(self) -> list[Turn]:
        self._load()
        return self._turns

    def _terms_of(self, t: Turn) -> set:
        if t.number not in self._terms:
            self._terms[t.number] = set(_folded(self.text[t.start:t.end]))
        return self._terms[t.number]

    def find(self, words: str = "", turn: Optional[int] = None, at: Optional[str] = None,
             after: int = 0) -> dict:
        all_turns = self.all
        base = {"transcript": TRANSCRIPT, "turns_in_all": len(all_turns),
                "characters_in_all": len(self.text)}
        if turn is not None:
            found = [t for t in all_turns if t.number == int(turn)]
            if not found:
                raise ValueError(f"No turn {turn}; the transcript has turns 1 to "
                                 f"{len(all_turns)}.")
            return {**base, "turns": [found[0].where()], "total": 1, "next": None}
        if at:
            when = parse_at(at)
            if when is None:
                raise ValueError(f"{at!r} is not a time; give one such as 2026-11-30 14:02.")
            under = [t for t in all_turns if t.at is not None and t.at <= when]
            if not under:
                return {**base, "turns": [], "total": 0, "next": None,
                        "said": "No turn had begun by then."}
            return {**base, "turns": [under[-1].where()], "total": 1, "next": None}
        wanted = list(dict.fromkeys(_folded(words)))
        if not wanted:
            raise ValueError("Give words, a turn or a time.")
        ranked = []
        for t in all_turns:
            held = [w for w in wanted if w in self._terms_of(t)]
            if held:
                ranked.append((-len(held), t.number, t, held))
        ranked.sort(key=lambda r: (r[0], r[1]))
        page = ranked[after:after + TURNS_PAGE]
        out = []
        for _, _, t, held in page:
            lines = []
            for i, line in enumerate(self.text[t.start:t.end].split("\n")):
                if set(_folded(line)) & set(held):
                    lines.append(f"{t.first_line + i}: {line[:LINE_CHARS]}")
                    if len(lines) >= LINES_SHOWN:
                        break
            out.append({**t.where(), "words_held": held, "lines_holding_them": lines})
        nxt = after + len(page)
        return {**base, "words": wanted, "turns": out, "total": len(ranked),
                "next": nxt if nxt < len(ranked) else None}

    def read(self, first: int, last: Optional[int] = None, offset: int = 0) -> dict:
        all_turns = self.all
        last = first if last is None else last
        if not all_turns:
            raise ValueError("The transcript has no turns.")
        if not 1 <= first <= last <= len(all_turns):
            raise ValueError(f"Give turns within 1 to {len(all_turns)}, first before last.")
        a, b = all_turns[first - 1], all_turns[last - 1]
        start = a.start + max(0, int(offset))
        if start >= b.end:
            raise ValueError("That offset is past these turns.")
        end = min(b.end, start + PAGE_CHARS)
        if end < b.end:
            nl = self.text.rfind("\n", start, end)
            end = nl + 1 if nl > start else end
        first_line = a.first_line + self.text.count("\n", a.start, start)
        chunk = self.text[start:end]
        return {"transcript": TRANSCRIPT, "turns": f"{first}-{last}",
                "lines": f"{first_line}-{first_line + max(0, chunk.count(chr(10)) - 1)}",
                "characters": f"{start}-{end}", "text": chunk,
                "next_offset": end - a.start if end < b.end else None}


def _read(folder: Path, relative: str) -> str:
    """A file of the evidence folder, whole, through folder_readers (no link
    followed)."""
    from jarvis import folder_readers
    from jarvis.folder_contract import FolderError
    try:
        with folder_readers.opened_file(Path(folder), Path(relative)) as (fd, info):
            data = folder_readers.pread(fd, min(info.st_size, READ_MAX_BYTES), 0)
    except FolderError as e:
        raise OSError(f"{relative}: {e}") from None
    return data.decode("utf-8", "replace")


def _state_of(folder: Path, read: Callable[[Path, str], str]) -> Optional[str]:
    """The transcript's knowledge state, as the evidence's manifest says."""
    from jarvis import package_evidence as pe
    try:
        rows = json.loads(read(folder, pe.MANIFEST))
    except (OSError, ValueError):
        return None
    return next((r.get("knowledge_state") for r in rows
                 if isinstance(r, dict) and r.get("stored") == TRANSCRIPT), None)


def call(tools: Transcript, tool: str, arguments: dict) -> tuple[bool, str]:
    """One transcript tool's answer, as JSON text, or why it was refused."""
    try:
        if tool == FIND:
            turn = arguments.get("turn")
            body = tools.find(str(arguments.get("words") or ""),
                              int(turn) if turn is not None else None,
                              arguments.get("at"), int(arguments.get("after") or 0))
        elif tool == READ:
            last = arguments.get("last")
            body = tools.read(int(arguments.get("first") or 0),
                              int(last) if last is not None else None,
                              int(arguments.get("offset") or 0))
        else:
            return False, f"No transcript tool called {tool!r}."
    except (ValueError, TypeError) as e:
        return False, str(e) or type(e).__name__
    return True, json.dumps(body, ensure_ascii=False)
