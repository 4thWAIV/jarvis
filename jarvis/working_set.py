"""What a swarm participant is given of the evidence in its first message
(construction-drafts.md "The author's material in tiers, ordered by
source", approved by Tim 2026-12-02; it replaces the working set's
question filter of 2026-11-21, which dropped every sentence bearing on no
single question).

The evidence is tiered by evidence_tiers.py: every sentence and fact in
one tier, none cut. A participant's first message holds its share's High
in source order and a map of what Medium and Low hold per file and per
question, never the evidence whole; Medium and Low, and every file, are
read through the tagged tools. In this order:

  legend   what a mark says: [s4 q1 .9 evidence .8] is sentence (or fact)
           s4, bearing on question q1 at .9 and marked evidence at .8;
           the handoff's questions numbered q1, q2 ... (only the handoff's
           own questions: classification's `background` is no question);
           every score shown is 0.5 or more (`evidence_tiers.BEARS`); and
           what each tier holds
  map      each stored file (its type, size, Tim's knowledge state, whether
           it is the sender's, a one-line summary) with how many items and
           tokens each tier holds in it, then the same per question
  high     each file's High items together in the file's own order, the
           files in the evidence's order, under the file's heading (its
           state, and the sender's when it is); an item's state only where
           it differs from its file's
  hits     the program's search results (the author's), each short
  note     what was given and how to read the rest
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from jarvis import evidence_tiers as et, pages, sessions

BEARS = et.BEARS
# The words of a search hit given.
HIT_CHARS = 280
# What the note saying what was left out may take.
NOTE_TOKENS = 400


# ── the room ──────────────────────────────────────────────────────────────

def room(budget: pages.Budget) -> int:
    """The most tokens a call's input may hold under this budget: never
    over half the window, and with the most the answer can take and the
    margin, inside it (pages.Budget.fits)."""
    most = budget.answer_most
    return max(0, min(budget.window // 2,
                      budget.window - budget.margin - budget.reserve(budget.window // 2, most)))


# ── the parts ─────────────────────────────────────────────────────────────

def _score(v: float) -> str:
    """A score in one or two figures: .7, .85, 1."""
    return "1" if v >= 1 else f"{v:.2f}".rstrip("0").rstrip(".").lstrip("0") or "0"


def numbered(question_order: list[str]) -> dict[str, str]:
    """The handoff's questions by their short names in a mark: q1, q2 ..."""
    return {q: f"q{n}" for n, q in enumerate(question_order, 1)}


def mark(item_id: str, questions: dict, labels: dict, names: dict[str, str]) -> str:
    """One sentence's (or fact's) mark: its id, each question it bears on
    and each label, at BEARS or more, highest first; its id alone when it
    has none."""
    said = [f"{names[q]} {_score(v)}" for q, v in
            sorted(questions.items(), key=lambda kv: -kv[1]) if q in names and v >= BEARS]
    said += [f"{k} {_score(v)}" for k, v in sorted(labels.items(), key=lambda kv: -kv[1])
             if isinstance(v, (int, float)) and v >= BEARS]
    return f"[{' '.join([item_id] + said)}]"


def line(item: et.Item, names: dict[str, str], file_state: str) -> str:
    """One item of High: its mark (its state where it differs from its
    file's) and its words."""
    shown = mark(item.id, item.questions, item.labels, names)
    if item.state != file_state:
        shown = shown[:-1] + f" state {item.state}]"
    return f"{shown} {' '.join(item.text.split())}"


# The tiers, in the program's words (the material's legend).
TIERS_SAID = (
    "The evidence is in three tiers; every sentence and fact is in one, none is cut. "
    "High (given here, in source order): the current user's own record on the work; "
    "anything bearing on a question unless it has a remove label; anything with a keep or "
    "fix label. Medium: unlabelled prose; the facts the program read from logs, CI and test "
    "results; a question-bearing sentence with a remove label. Low: a remove-labelled "
    "sentence bearing on no question. "
    "The map says what Medium and Low hold per file and per question; read them with "
    "evidence_items, evidence_search and evidence_around.")


def legend(names: dict[str, str], question_text: Optional[dict[str, str]] = None) -> str:
    """What a mark says, the questions by their short names, and what each
    tier holds."""
    said = "\n".join(f"{short}: {(question_text or {}).get(q) or q}" for q, short in names.items())
    return sessions._tag("marks", (
        "Each mark is the program's, never the file's words: [s4 q1 .9 evidence .8] is "
        "sentence s4, bearing on question q1 at .9 and marked evidence at .8. Every score "
        "shown is 0.5 or more.\n" + said + "\n" + TIERS_SAID))


def _tier_attrs(counts: dict, prefix: str = "") -> dict:
    return {f"{prefix}{t}": counts[t]["items"] for t in et.TIERS} | {
        f"{prefix}{t}_tokens": counts[t]["tokens"] for t in (et.MEDIUM, et.LOW)}


def map_text(evidence: et.Evidence, not_given: dict[str, int]) -> str:
    """The map: each file with what each tier holds in it, then each
    question; `not_given`, High items of a file the room did not hold."""
    shown = evidence.map()
    lines = []
    for f in shown["files"]:
        attrs = {"path": f["file"], "type": f["type"], "size": f["size"], "state": f["state"],
                 "from": f.get("from")}
        if f.get("given"):
            attrs["given"] = f["given"]
        elif f.get("tiers"):
            attrs |= _tier_attrs(f["tiers"])
        else:
            attrs["marked"] = "no"
            if f.get("not_marked"):
                attrs["why"] = f["not_marked"]
        if not_given.get(f["file"]):
            attrs["high_not_given"] = not_given[f["file"]]
        lines.append(sessions._tag("file", f["summary"], **attrs))
    names = numbered(evidence.questions)
    for q in shown["questions"]:
        lines.append(sessions._tag("question", q["asks"],
                                   id=names.get(q["question"], "none"),
                                   **_tier_attrs(q["tiers"])))
    return sessions._tag("map", "\n" + "\n".join(lines) + "\n")


def short_hits(looked: list[dict]) -> list[str]:
    """The program's search results, one short hit a line, each search's
    hits in its order, the searches in theirs."""
    out = []
    for q in looked:
        said = q["query"] if isinstance(q["query"], str) else json.dumps(
            q["query"], ensure_ascii=False, default=str)
        for h in q.get("hits") or []:
            words = h.get("text")
            words = words if isinstance(words, str) else json.dumps(h, ensure_ascii=False,
                                                                    default=str)
            path = (h.get("path") or h.get("key") or h.get("url") or h.get("number")
                    or h.get("databaseId") or "")
            out.append(sessions._tag("hit", " ".join(words.split())[:HIT_CHARS],
                                     tool=q["tool"], query=said, under=q.get("under"),
                                     path=path or None, score=h.get("score")))
    return out


# ── packing ───────────────────────────────────────────────────────────────

@dataclass
class WorkingSet:
    text: str
    tokens: int
    given: dict                 # how many of each part are in it (high, hits)
    total: dict                 # how many of each there were (high, medium, low, hits)
    tiers: dict                 # each tier's items and tokens, of this share
    left_out_tokens: int        # High and hits the room did not hold, counted as given

    @property
    def cut(self) -> bool:
        return any(self.given[k] < self.total[k] for k in self.given)


def build(rows, texts: dict[str, str], marked: dict, question_order: list[str],
          looked: list[dict], room_tokens: int, *, reads: str,
          states: Optional[tuple[str, ...]] = None) -> WorkingSet:
    """What a participant is given of the evidence in at most `room_tokens`:
    the legend, the map, its share's High in source order, then the
    search hits; never Medium, Low or a file whole (`reads`: how it reads
    them). High is never cut while the room holds it (measured: it fits
    the author's first turn in every package checked); past the room, what
    is left of it is counted in the map, and the note says so.
    `question_order` is the handoff's questions only."""
    evidence = et.Evidence(rows, texts, marked, question_order, states)
    names = numbered(question_order)
    head = legend(names, evidence.asks)
    high = evidence.of_tier(et.HIGH)
    hits = short_hits(looked)
    state_of = {f.stored: f for f in evidence.files}
    headings = {f.stored: sessions._tag("from", "\n\n", file=f.stored, state=f.state,
                                        whose="the sender's" if f.from_sender else None)
                for f in evidence.files}
    whole_map = map_text(evidence, {})
    budget = (room_tokens - NOTE_TOKENS - pages.tokens(head) - pages.tokens(whole_map) - 3)
    used, kept, opened = 0, [], set()
    for item in high:
        cost = pages.tokens(line(item, names, state_of[item.file].state)) + 1
        if item.file not in opened:
            cost += pages.tokens(headings[item.file]) + 1
        if used + cost > budget:
            break
        kept.append(item)
        opened.add(item.file)
        used += cost
    shown_hits = []
    for h in hits:
        cost = pages.tokens(h) + 1
        if len(kept) < len(high) or used + cost > budget:
            break
        shown_hits.append(h)
        used += cost
    not_given: dict[str, int] = {}
    for item in high[len(kept):]:
        not_given[item.file] = not_given.get(item.file, 0) + 1
    parts = [head, map_text(evidence, not_given) if not_given else whole_map]
    by_file: dict[str, list[et.Item]] = {}
    for item in kept:
        by_file.setdefault(item.file, []).append(item)
    if by_file:
        parts.append(sessions._tag("high", "\n" + "\n".join(
            sessions._tag("from", "\n" + "\n".join(line(i, names, state_of[f].state)
                                                    for i in said) + "\n",
                          file=f, state=state_of[f].state,
                          whose="the sender's" if state_of[f].from_sender else None)
            for f, said in by_file.items()) + "\n"))
    if shown_hits:
        parts.append(sessions._tag("hits", "\n" + "\n".join(shown_hits) + "\n"))
    tiers = evidence.map()["tiers"]
    left = (sum(pages.tokens(i.text) for i in high[len(kept):])
            + sum(pages.tokens(h) for h in hits[len(shown_hits):]))
    note = (f"Given here: the map of every file, {len(kept)} of {len(high)} High items"
            + (f" and {len(shown_hits)} of {len(hits)} search hits" if hits else "")
            + f". Medium ({tiers[et.MEDIUM]['items']} items, about "
            f"{tiers[et.MEDIUM]['tokens']:,} tokens) and Low ({tiers[et.LOW]['items']} items, "
            f"about {tiers[et.LOW]['tokens']:,} tokens) are not given here: the map says what "
            "they hold.")
    if not_given:
        note += (f" The room did not hold {len(high) - len(kept)} High items (about "
                 f"{left:,} tokens with the hits left out); the map names their files.")
    note += f" Read anything more you need: {reads}"
    parts.append(sessions._tag("left_out", note))
    text = "\n".join(parts)
    given = {"high": len(kept), "hits": len(shown_hits)}
    total = {"high": len(high), "medium": tiers[et.MEDIUM]["items"],
             "low": tiers[et.LOW]["items"], "hits": len(hits)}
    return WorkingSet(text, pages.tokens(text), given, total, tiers, left)
