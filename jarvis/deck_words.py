"""Deck words: a wording change at the deck is the whole swarm's decision
(the deck-words design, approved 2026-12-04, every choice as proposed).

At the deck review a reviewer's edit of words JARVIS builds from the script
(an object's words or data, a slide's title: an edit the program would
write into script.yaml, script_visuals.script_edits) is never applied by
itself. It is a proposal put to the whole swarm: the author, Tim's reader,
the context owner, the structure and decision owner and the editor. The
line is the one the program already draws: an edit whose change lands in
script.yaml is a wording change; one that stays in the deck source (a
layout, a slot, the narration's cues and what each lights, the header, a
decision's recommendation, reason and option pictures) stays a reviewer's
direct edit (package_deck.DeckSource).

  raise      in a review pass turn only (`raising`): the slide, the passed
             words, the new words, why and the source. The program checks
             the old words are there and that the slide still builds and
             fits with the new ones, and refuses one that would not at once,
             saying why: it is never debated. Two proposals on the same
             words are joined into one, both wordings on the table. Words
             already decided in this run are refused, saying when and how.
  round 1    the other four answer at once: accept, keep the passed words,
             or a counter-wording, each with a reason.
  round 2    all five at once: back a wording on the table, or offer one
             counter of their own; any may call the vote; the proposer may
             withdraw, which keeps the passed words.
  round 3    all five at once, the last word: no new wordings, each backs
             one already on the table.
  agreement  after every round the program counts: all five back exactly
             the same wording (the passed words count as one) and it is
             decided there. No model judges whether they agree.
  vote       after round 2 when called, else after round 3: all five at
             once, the passed words or the challenger (the new wording most
             backed in the last round; a tie for challenger goes to the one
             raised first). Three of five for the challenger wins; a tie,
             or missing votes leaving no majority, keeps the passed words.
             Each vote gives its reason.
  close      the result recorded with every wording and who stood where in
             each round (and the tally); the decided words written into the
             script as a deck edit is written today and only that slide
             rebuilt (package_deck re-reviews it); words that do not check
             or build once written leave the passed words, said into the
             conversation, with no second debate. The words are closed for
             the rest of the run: any later edit or proposal on them is
             refused, and each reviewer's material marks them "decided by
             the swarm, not for review".

All proposals of one pass share the same rounds, one parallel turn a
participant a step answering every open one; each is decided on its own.
Every proposal ends within three rounds and a vote (19 turns at most a
pass). The sender is not asked about wording; its check message lists the
decisions (package_deliver, server._package_check_to_sender). Outside this
one case the swarm's rule that nobody votes stays.

Each step's answers are a unit of the step cache (`ROUND_KIND`, keyed by
the debate as it stood before the step and what the deck is reviewed
with), so a run that resumes with the same proposals reuses the rounds it
finished. Each slide's decisions are kept for the package (`KIND`), so a
later run, or this run after it went on, keeps them unless the sender's or
Tim's own words given since name that slide (`restore`).
"""
from __future__ import annotations

import copy
import json
import time
from typing import Callable, Optional

from jarvis import (package_evidence as pe, package_script, package_swarm as ps, sessions,
                    spoken_words, step_cache)

STATE = "deck_words"                   # in the deck step's kept state (swarm.json)
KIND = "deck-words"                    # step cache: a slide's decided words, for the package
ROUND_KIND = "deck-words-round"        # step cache: one step of a pass's debate
PROGRAM = sessions.PROGRAM
PASSED = "passed"                      # the passed words' id among the wordings
CHALLENGER = "challenger"
ROUNDS = 3
MAJORITY = 3                           # of five
AGREED, VOTED, WITHDRAWN, REFUSED = "agreed", "vote", "withdrawn", "refused"
ACCEPT, KEEP, COUNTER = "accept", "keep", "counter"

# Why an edit of the words is refused outside a review pass's turn.
NOT_IN_A_PASS = ("it changes words JARVIS builds from the script, which at the deck is the "
                 "whole swarm's decision: it is put to the swarm as a proposal only from a "
                 "review pass turn, never in the author's close or a re-check. Leave it as an "
                 "item instead.")


def _log(line: str) -> None:
    print(line, flush=True)


# ── where the words are ───────────────────────────────────────────────────

def field_text(script: dict, slide: str, field: str) -> Optional[str]:
    """A script field's words, as the owners edit them (package_script.units)."""
    for unit in package_script.units(script):
        if unit.slide == slide and unit.field == field:
            return unit.text
    return None


def _spans(text: str, words: str, at: Optional[int] = None) -> list[tuple[int, int]]:
    """Where `words` are in `text`: every place, or the one at `at`."""
    if not words:
        return [(at, at)] if at is not None and 0 <= at <= len(text) else []
    out, i = [], text.find(words)
    while i >= 0:
        out.append((i, i + len(words)))
        i = text.find(words, i + 1)
    return out


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    if a[0] == a[1] or b[0] == b[1]:
        return b[0] <= a[0] <= b[1] or a[0] <= b[0] <= a[1]
    return a[0] < b[1] and b[0] < a[1]


def _how(record: dict) -> str:
    """How a decision ended, in words."""
    end = record.get("end") or {}
    how = end.get("how")
    if how == AGREED:
        said = f"agreed by all five in round {end.get('round')}"
    elif how == VOTED:
        tally = (record.get("vote") or {}).get("tally") or {}
        said = (f"decided by vote, {tally.get(CHALLENGER, 0)} for the new words and "
                f"{tally.get(PASSED, 0)} for the passed words")
    elif how == WITHDRAWN:
        said = "withdrawn by its proposer, the passed words kept"
    else:
        said = str(how or "")
    return f"{said}, in pass {record.get('pass')}" + (
        f" of {record['run']}" if record.get("kept_from") else "")


def closed_why(kept: dict, script: dict, slide: str, field: str, start: int, end: int
               ) -> Optional[str]:
    """Why an edit of a script field's words at [start, end) is refused: it
    touches words the swarm decided in this run (closed for the rest of
    it); None when it does not."""
    text = field_text(script, slide, field)
    if text is None:
        return None
    for d in (kept.get(STATE) or {}).get("decided") or []:
        if d["slide"] != slide or d["field"] != field:
            continue
        for span in _spans(text, d["words"], d.get("start")):
            if _overlap((start, end), span):
                return (f"the words {d['words']!r} on slide {slide} ({field}) were decided by "
                        f"the swarm ({d['how']}); they are closed for the rest of the run.")
    return None


def slides_problems(kept: dict, before: dict, after: dict) -> list[str]:
    """What a change of whole script slides (the author's slides at the
    deck) does to decided words: each set of decided words the slide held
    and no longer does."""
    out = []
    for d in (kept.get(STATE) or {}).get("decided") or []:
        was, now = (field_text(before, d["slide"], d["field"]),
                    field_text(after, d["slide"], d["field"]))
        if was is not None and _spans(was, d["words"], d.get("start")) and not (
                now is not None and _spans(now, d["words"], d.get("start"))):
            out.append(f"slides: the words {d['words']!r} on slide {d['slide']} ({d['field']}) "
                       f"were decided by the swarm ({d['how']}); they are closed for the rest "
                       f"of the run, so keep them as they are.")
    return out


def marked_note(kept: dict) -> str:
    """What each reviewer's material says of the decided words."""
    decided = (kept.get(STATE) or {}).get("decided") or []
    if not decided:
        return ""
    return ("Decided by the swarm, not for review: these words are the passed script now. Do "
            "not edit them, propose other words for them or leave an item about them.\n"
            + "\n".join(f"- slide {d['slide']}, {d['field']}: {d['words']!r} ({d['how']})"
                        for d in decided))


def record(kept: dict) -> list[dict]:
    """Every proposal of the run's deck step, raised, refused, decided or
    kept from an earlier run, with every wording and who stood where."""
    return copy.deepcopy((kept.get(STATE) or {}).get("proposals") or [])


def decisions_text(proposals: list[dict]) -> str:
    """The wording decisions made in this run, one a line, as the sender's
    check message lists them (never one kept from an earlier run)."""
    lines = []
    for p in proposals:
        end = p.get("end") or {}
        if end.get("how") in (None, REFUSED) or p.get("kept_from"):
            continue
        words = end.get("words")
        changed = end.get("applied") and words != p["passed"]
        lines.append(f"- slide {p['slide']} ({p['field']}): "
                     + (f"{p['passed']!r} is now {words!r}" if changed else
                        f"{p['passed']!r} kept") + f"; {_how(p)}"
                     + (f". {end['note']}" if end.get("note") else ""))
    return "\n".join(lines)


def counts(proposals: list[dict]) -> dict:
    """How the proposals ended, for the run's quality report."""
    out = {"proposals": len(proposals)}
    for p in proposals:
        how = (p.get("end") or {}).get("how") or "open"
        key = "kept" if p.get("kept_from") else how
        out[key] = out.get(key, 0) + 1
    out["words_changed"] = sum(1 for p in proposals if (p.get("end") or {}).get("applied")
                               and (p.get("end") or {}).get("words") != p["passed"]
                               and not p.get("kept_from"))
    return out


# ── naming a slide ────────────────────────────────────────────────────────

def _within(part: list[str], whole: list[str]) -> bool:
    return bool(part) and any(whole[i:i + len(part)] == part
                              for i in range(len(whole) - len(part) + 1))


def names_slide(words: str, slide: dict, number: int) -> bool:
    """Whether someone's words name a slide: its id, "slide N" by its place
    in the script, or its title, word for word (folded)."""
    said = spoken_words.folded_words(words or "")
    return any(_within(part, said) for part in (
        spoken_words.folded_words(str(slide.get("id") or "").replace("-", " ")
                                  .replace("_", " ")),
        ["slide", str(number)],
        spoken_words.folded_words(str(slide.get("title") or ""))))


# ── the debate ────────────────────────────────────────────────────────────

def _wording(p: dict, wid: str) -> Optional[dict]:
    return next((w for w in p["wordings"] if w["id"] == wid), None)


def _new_wording(p: dict, words: str, by: str, round_no: int, why: str = "",
                 source: str = "") -> str:
    """A wording put on the table (or the one already there with exactly
    these words): its id."""
    for w in p["wordings"]:
        if w["words"] == words:
            return w["id"]
    wid = f"w{sum(1 for w in p['wordings'] if w['id'] != PASSED) + 1}"
    p["wordings"].append({"id": wid, "words": words, "by": by, "round": round_no,
                          "why": why, "source": source})
    return wid


def _table(p: dict, last: bool = True) -> str:
    """A proposal as the participants are given it: the passed words, every
    wording on the table and by whom, and who stood where last round."""
    lines = [f"Passed words ({PASSED}): {p['passed']!r}", "On the table:"]
    for w in p["wordings"]:
        if w["id"] == PASSED:
            lines.append(f"- {PASSED}: {w['words']!r}")
        else:
            lines.append(f"- {w['id']} (by {w['by']}, round {w['round']}): {w['words']!r}"
                         + (f" Why: {w['why']}" if w.get("why") else "")
                         + (f" Source: {w['source']}" if w.get("source") else ""))
    if last and p["rounds"]:
        r = p["rounds"][-1]
        lines.append(f"Round {r['round']}:")
        for name in ps.NAMES:
            pos = r["positions"].get(name)
            lines.append(f"- {name}: " + (f"backs {pos['backs']}. {pos.get('reason', '')}"
                                          if pos and pos.get("backs") else "no position."))
    return sessions._tag("proposal", "\n".join(lines), id=p["id"], slide=p["slide"],
                         field=p["field"], proposed_by=", ".join(p["proposers"]))


def _ids(ps_: list[dict]) -> dict:
    return {"type": "string", "enum": [p["id"] for p in ps_]}


def round_form(round_no: int, open_: list[dict]) -> dict:
    """One position on each proposal, in this round's form."""
    reason = {"type": "string", "description": "Why, in one or two sentences."}
    if round_no == 1:
        item = sessions._object({
            "proposal": _ids(open_),
            "stand": {"type": "string", "enum": [ACCEPT, KEEP, COUNTER]},
            "wording": {"type": "string", "description": "When stand is accept and more than "
                        "one wording is proposed: the id of the one you accept. Else empty."},
            "counter": {"type": "string", "description": "When stand is counter: your words "
                        "in place of the passed words. Else empty."},
            "reason": reason})
    elif round_no == 2:
        item = sessions._object({
            "proposal": _ids(open_),
            "backs": {"type": "string", "description": "The id of the wording you back "
                      f"({PASSED} or a w id on the table), or {COUNTER} when you offer one "
                      "of your own in `counter`."},
            "counter": {"type": "string", "description": "Your one counter-wording, in place "
                        "of the passed words, when backs is counter. Else empty."},
            "reason": reason,
            "call_vote": {"type": "boolean", "description": "True to have the swarm vote "
                          "after this round."},
            "withdraw": {"type": "boolean", "description": "Only for the proposal you raised: "
                         "true withdraws it and keeps the passed words."}})
    else:
        item = sessions._object({
            "proposal": _ids(open_),
            "backs": {"type": "string", "description": f"The id of one wording already on "
                      f"the table ({PASSED} or a w id). No new wordings."},
            "reason": reason})
    return _array(item)


def vote_form(voting: list[dict]) -> dict:
    return _array(sessions._object({
        "proposal": _ids(voting),
        "vote": {"type": "string", "enum": [PASSED, CHALLENGER]},
        "reason": {"type": "string", "description": "Why, in one or two sentences."}}))


def _array(item: dict) -> dict:
    return {"type": "array", "items": item}


ROUND_NOTES = {
    1: ("Round 1 of at most 3. For each proposal below that you did not raise, answer in "
        "`positions`, one entry a proposal: stand `accept` (you back the proposed words; when "
        "more than one wording is proposed, give the id of the one you accept in `wording`), "
        "`keep` (you back the passed words) or `counter` (your own words in place of the "
        "passed words, in `counter`), with your reason in one or two sentences. Leave "
        "`wording` and `counter` empty where they do not apply."),
    2: ("Round 2 of at most 3. You have read round 1. For each proposal below answer in "
        "`positions`, one entry a proposal: back one wording on the table by its id in "
        f"`backs` (`{PASSED}` for the passed words), or offer one counter-wording of your own "
        f"in `counter` and set `backs` to `{COUNTER}`; give your reason. Set `call_vote` true "
        "to have the swarm vote after this round between the passed words and the new "
        "wording most backed in it. Only the proposal you raised may you withdraw "
        "(`withdraw` true), which keeps the passed words."),
    3: ("Round 3, the last word. No new wordings. For each proposal below back one wording "
        "already on the table by its id in `backs`, with your reason. If all five do not "
        "back the same wording, the swarm votes."),
}
VOTE_NOTE = ("Vote. For each proposal below vote in `votes`: `passed` (the words the swarm "
             "passed) or `challenger` (the new wording most backed in the last round, named "
             "below), with your reason. Three of five votes for the challenger make it the "
             "words; a tie, or missing votes leaving no majority, keeps the passed words.")
AGREEMENT_RULE = ("After every round JARVIS counts: when all five back exactly the same "
                  "wording (the passed words count as one), that proposal is decided there.")


def raise_note(open_: list[dict], layout: Callable[[str], Optional[dict]]) -> str:
    """JARVIS's own turn when proposals were raised: what a proposal is,
    how it is decided, and each with its slide's layout data."""
    slides = list(dict.fromkeys(p["slide"] for p in open_))
    return "\n\n".join([
        "Wording proposals. In this pass reviewers proposed changing words the swarm passed "
        "in the script. At the deck a change of the passed words is the whole swarm's "
        "decision, not one reviewer's: the five of you (the author, Tim's reader, the "
        "context owner, the structure and decision owner and the editor) decide each one "
        "together, in at most three rounds and a vote. Each proposal below builds and fits "
        "with its new words; JARVIS checked. In round 1 the others answer each proposal; in "
        "round 2 all five reply, with at most one counter-wording each; in round 3, the last "
        "word, no new wordings. From round 2 any of you may call the vote: the passed words "
        "against the new wording most backed in the last round, three of five wins, and a "
        "tie keeps the passed words. " + AGREEMENT_RULE + " Once decided, the words are "
        "written into the script, that slide is rebuilt, and the words are closed for the "
        "rest of the run. The sender is not asked about wording.",
        *[_table(p, last=False) for p in open_],
        *[sessions._tag("layout", json.dumps(layout(sid), indent=1, ensure_ascii=False),
                        slide=sid) for sid in slides if layout(sid) is not None]])


def _positions(answer: dict, key: str) -> dict[str, dict]:
    """One entry a proposal (the first given), by proposal id."""
    out: dict[str, dict] = {}
    for item in (answer or {}).get(key) or []:
        if isinstance(item, dict) and isinstance(item.get("proposal"), str):
            out.setdefault(item["proposal"], item)
    return out


class DeckWords:
    """A deck step's wording proposals and decisions (their state in the
    step's kept state, `STATE`)."""

    def __init__(self, run: ps.Run, kept: dict, *, build: Callable[[], object],
                 tool: Callable[[], dict], layout: Callable[[str], Optional[dict]]):
        self.run, self.kept = run, kept
        self.state = kept.setdefault(STATE, {"proposals": [], "decided": []})
        self.raising = False
        self.pass_no = 0
        self._build = build
        self._tool = tool
        self._layout = layout

    @property
    def proposals(self) -> list[dict]:
        return self.state["proposals"]

    def open(self, pass_no: int) -> None:
        """A review pass's turn begins: an edit of the words is a proposal."""
        self.raising, self.pass_no = True, pass_no

    def shut(self) -> None:
        self.raising = False

    # ── raise ────────────────────────────────────────────────────────────
    def propose(self, by: str, edit: dict, moved: list[dict]) -> Optional[str]:
        """A reviewer's edit of words JARVIS builds from the script, as a
        proposal (one a script field it changes): None when raised (or
        joined), else why it is refused (decided words, or it would not
        check, build or fit)."""
        script = package_script.read(self.run.script) or {}
        whys = []
        raised = 0
        for m in moved:
            why = self._one(by, edit, m, script)
            if why:
                whys.append(why)
            else:
                raised += 1
        if raised and not whys:
            return None
        if raised:
            return "part raised as a proposal; the rest refused: " + " ".join(whys)
        return " ".join(whys)

    def _one(self, by: str, edit: dict, m: dict, script: dict) -> Optional[str]:
        slide, field = str(m.get("slide")), str(m.get("field"))
        text = field_text(script, slide, field)
        start, end, old = m.get("start"), m.get("end"), m.get("old")
        if text is None or not isinstance(old, str) or not isinstance(start, int) \
                or not isinstance(end, int) or text[start:end] != old:
            return f"its words are not exactly there in slide {slide}'s {field}."
        closed = closed_why(self.kept, script, slide, field, start, end)
        if closed:
            return closed
        new = str(m.get("new") or "")
        problem = self.write_words(slide, field, start, end, old, new, keep=False)
        if problem:
            self.proposals.append({
                "id": f"p{len(self.proposals) + 1}", "pass": self.pass_no, "slide": slide,
                "field": field, "passed": old, "proposers": [by],
                "wordings": [{"id": PASSED, "words": old, "by": None},
                             {"id": "w1", "words": new, "by": by, "round": 0,
                              "why": str(edit.get("reason") or ""),
                              "source": str(edit.get("source") or "")}],
                "proposed": {by: "w1"}, "rounds": [], "end": {"how": REFUSED, "why": problem},
                "run": self.run.doc.get("run")})
            return f"put to the swarm as a proposal, refused at once: {problem}"
        for p in self.proposals:
            if p["pass"] == self.pass_no and not p.get("end") and p["slide"] == slide \
                    and p["field"] == field and _overlap((start, end), tuple(p["at"])):
                self._join(p, by, edit, text, start, end, new)
                return None
        self.proposals.append({
            "id": f"p{len(self.proposals) + 1}", "pass": self.pass_no, "slide": slide,
            "field": field, "at": [start, end], "passed": old, "proposers": [by],
            "wordings": [{"id": PASSED, "words": old, "by": None},
                         {"id": "w1", "words": new, "by": by, "round": 0,
                          "why": str(edit.get("reason") or ""),
                          "source": str(edit.get("source") or "")}],
            "proposed": {by: "w1"}, "rounds": [], "vote_called_by": [], "withdrawn_by": [],
            "end": None,
            "run": self.run.doc.get("run")})
        return None

    def _join(self, p: dict, by: str, edit: dict, text: str, start: int, end: int,
              new: str) -> None:
        """A second proposal on the same words joined into the first: both
        wordings on the table, over the words both cover."""
        (was_s, was_e) = p["at"]
        s, e = min(was_s, start), max(was_e, end)
        for w in p["wordings"]:
            w["words"] = text[s:was_s] + w["words"] + text[was_e:e]
        p["at"], p["passed"] = [s, e], text[s:e]
        wid = _new_wording(p, text[s:start] + new + text[end:e], by, 0,
                           str(edit.get("reason") or ""), str(edit.get("source") or ""))
        if by not in p["proposers"]:
            p["proposers"].append(by)
            p["proposed"][by] = wid

    def write_words(self, slide: str, field: str, start: int, end: int, old: str,
                    new: str, keep: bool) -> Optional[str]:
        """The new words written into the script and the deck built with
        them: None when it checks, builds and fits, else why not. Put back
        as they were (the script and the deck source, the deck built again)
        unless it built and `keep`."""
        work = self.run.script_file(deck=_source(self.run))
        script_before = work.text()
        source = _source(self.run)
        source_before = source.read_text(encoding="utf-8") if source.is_file() else None
        _, done, _ = work.edit([{"slide": slide, "field": field, "start": start, "end": end,
                                 "old": old, "new": new}])
        if not done:
            return "with the new words the script would not check."
        built = self._build()
        problems = list((self.kept.get("deck") or {}).get("problems") or [])
        if built is not None and keep:
            return None
        pe.write_file(work.path, script_before.encode("utf-8"))
        if source_before is not None:
            pe.write_file(source, source_before.encode("utf-8"))
        self._build()
        if built is None:
            return ("with the new words the slide would not build or fit: "
                    + " ".join(problems)).strip()
        return None

    # ── the rounds ───────────────────────────────────────────────────────
    async def debate(self, swarm, pass_no: int, clock) -> list[str]:
        """Every proposal raised in this pass decided, all in the same
        rounds; the slides whose words changed (rebuilt)."""
        open_ = [p for p in self.proposals if p["pass"] == pass_no and not p.get("end")]
        if not open_:
            return []
        if not self.state.get("said", {}).get(str(pass_no)):
            swarm.say(PROGRAM, raise_note(open_, self._layout))
            self.state.setdefault("said", {})[str(pass_no)] = True
            ps._keep(self.run, swarm, self.kept)
        changed: list[str] = []
        steps = self.state.setdefault("steps", {})
        while True:
            open_ = [p for p in self.proposals if p["pass"] == pass_no and not p.get("end")]
            if not open_:
                break
            step = int(steps.get(str(pass_no)) or 0) + 1
            voting = [p for p in open_ if p.get("voting")]
            in_round = [p for p in open_ if not p.get("voting")]
            round_no = min((len(p["rounds"]) + 1 for p in in_round), default=0)
            turns = {}
            for name in ps.NAMES:
                mine = [p for p in in_round if round_no > 1 or name not in p["proposers"]]
                if not mine and not voting:
                    continue
                props = {"message": {"type": "string",
                                     "description": "What you say in the conversation."}}
                parts = []
                if mine:
                    props["positions"] = round_form(round_no, mine)
                    parts += [ROUND_NOTES[round_no]] + [_table(p) for p in mine]
                if voting:
                    props["votes"] = vote_form(voting)
                    parts += [VOTE_NOTE] + [
                        _table(p) + f"\nThe challenger: {p['voting']['challenger']} "
                        f"{_wording(p, p['voting']['challenger'])['words']!r}" for p in voting]
                parts.append(AGREEMENT_RULE)
                turns[name] = ("\n\n".join(parts), sessions._object(props))
            with clock(f"deck-words-{pass_no}-step-{step}"):
                answers = await self._step(swarm, pass_no, step, turns, open_)
            for p in voting:
                self._tally(p, answers)
            for p in in_round:
                self._round(p, round_no, answers)
            for p in open_:
                if p.get("end") and self._close(p):
                    changed.append(p["slide"])
            steps[str(pass_no)] = step
            swarm.say(PROGRAM, self._summary(open_))
            ps._keep(self.run, swarm, self.kept)
        return list(dict.fromkeys(changed))

    async def _step(self, swarm, pass_no: int, step: int, turns: dict, open_: list[dict]
                    ) -> dict:
        """One parallel turn of the debate, reused from the step cache when
        the debate stood exactly so before."""
        unit = step_cache.Unit(ROUND_KIND, f"pass-{pass_no}-step-{step}", {
            "debate": step_cache.digest([{k: v for k, v in p.items() if k != "run"}
                                         for p in open_]),
            "turns": step_cache.digest(turns), "tool": self._tool()})
        entry = step_cache.reuse(unit, self.run.doc)
        if entry is not None and isinstance(entry.value, dict):
            for name, answer in entry.value.items():
                swarm.say(name, str((answer or {}).get("message") or ""))
            return entry.value
        began = time.time()
        answers = await swarm.together(turns, ps.TIMEOUT) if turns else {}
        step_cache.computed(unit, self.run.doc, began, value=answers)
        return answers

    def _round(self, p: dict, round_no: int, answers: dict) -> None:
        """Each participant's position on a proposal this round; then the
        program's checks: withdrawn, agreed, the vote called or due."""
        positions: dict[str, dict] = {}
        ids = {w["id"] for w in p["wordings"]}
        for name in ps.NAMES:
            if round_no == 1 and name in p["proposers"]:
                positions[name] = {"backs": p["proposed"][name], "reason": "raised it",
                                   "raised": True}
                continue
            got = _positions(answers.get(name) or {}, "positions").get(p["id"])
            if got is None:
                positions[name] = {"backs": None, "reason": ""}
                continue
            reason = str(got.get("reason") or "").strip()
            backs: Optional[str] = None
            counter = str(got.get("counter") or "").strip()
            if round_no == 1:
                stand = got.get("stand")
                proposed = [w["id"] for w in p["wordings"] if w["id"] != PASSED]
                if stand == ACCEPT:
                    backs = got.get("wording") if got.get("wording") in proposed else (
                        proposed[0] if len(proposed) == 1 else None)
                elif stand == KEEP:
                    backs = PASSED
                elif stand == COUNTER and counter:
                    backs = _new_wording(p, counter, name, round_no)
            elif round_no == 2:
                if got.get("withdraw") is True and name in p["proposers"]:
                    if name not in p["withdrawn_by"]:
                        p["withdrawn_by"].append(name)
                    backs = PASSED
                elif got.get("backs") == COUNTER and counter:
                    backs = _new_wording(p, counter, name, round_no)
                elif got.get("backs") in ids:
                    backs = got["backs"]
                if got.get("call_vote") is True and name not in p["vote_called_by"]:
                    p["vote_called_by"].append(name)
            else:
                backs = got.get("backs") if got.get("backs") in ids else None
            positions[name] = {"backs": backs, "reason": reason,
                               **({"counter": counter} if counter and backs not in
                                  (None, PASSED) and _wording(p, backs)["words"] == counter
                                  else {})}
        p["rounds"].append({"round": round_no, "positions": positions})
        backed = {pos["backs"] for pos in positions.values()}
        if round_no >= 2 and p["proposers"] and set(p["withdrawn_by"]) >= set(p["proposers"]):
            self._end(p, WITHDRAWN, PASSED, round_no)
        elif len(backed) == 1 and None not in backed:
            self._end(p, AGREED, backed.pop(), round_no)
        elif (round_no == 2 and p["vote_called_by"]) or round_no >= ROUNDS:
            p["voting"] = {"after": round_no, "challenger": self._challenger(p, positions)}

    @staticmethod
    def _challenger(p: dict, positions: dict) -> str:
        """The new wording most backed in the last round; a tie goes to the
        one raised first."""
        new = [w["id"] for w in p["wordings"] if w["id"] != PASSED]
        backing = {wid: sum(1 for pos in positions.values() if pos["backs"] == wid)
                   for wid in new}
        return max(new, key=lambda wid: (backing[wid], -new.index(wid)))

    def _tally(self, p: dict, answers: dict) -> None:
        votes, tally = {}, {PASSED: 0, CHALLENGER: 0, "none": 0}
        for name in ps.NAMES:
            got = _positions(answers.get(name) or {}, "votes").get(p["id"])
            vote = got.get("vote") if got and got.get("vote") in (PASSED, CHALLENGER) else None
            votes[name] = {"vote": vote, "reason": str((got or {}).get("reason") or "").strip()}
            tally[vote or "none"] += 1
        challenger = p["voting"]["challenger"]
        p["vote"] = {"after_round": p["voting"]["after"], "challenger": challenger,
                     "called_by": list(p["vote_called_by"]), "votes": votes, "tally": tally}
        p.pop("voting", None)
        won = tally[CHALLENGER] >= MAJORITY
        self._end(p, VOTED, challenger if won else PASSED, p["vote"]["after_round"])

    def _end(self, p: dict, how: str, wid: str, round_no: int) -> None:
        p["end"] = {"how": how, "round": round_no, "wording": wid,
                    "words": _wording(p, wid)["words"]}

    # ── close ────────────────────────────────────────────────────────────
    def _close(self, p: dict) -> bool:
        """A decided proposal: its words written into the script and the
        slide rebuilt when they changed (the passed words stay when they do
        not check, build or fit once written, said so; no second debate);
        the words closed for the rest of the run and kept for the package's
        later runs. True when the words changed."""
        end = p["end"]
        words = end["words"]
        changed = False
        if words == p["passed"]:
            end["applied"] = True
        else:
            script = package_script.read(self.run.script) or {}
            text = field_text(script, p["slide"], p["field"]) or ""
            spans = ([tuple(p["at"])] if text[p["at"][0]:p["at"][1]] == p["passed"]
                     else _spans(text, p["passed"]))
            problem = ("the passed words are not there once in the script." if len(spans) != 1
                       else self.write_words(p["slide"], p["field"], spans[0][0], spans[0][1],
                                             p["passed"], words, keep=True))
            if problem is None:
                changed = True
                end["applied"] = True
            else:
                end.update(applied=False, decided=words, words=p["passed"],
                           note=f"The decided words were not written ({problem}), so the "
                                f"passed words stay; no second debate.")
        self._decided(p)
        return changed

    def _decided(self, p: dict) -> None:
        """The words closed for the rest of the run, and kept for the
        package's later runs (step cache, by slide)."""
        end = p["end"]
        script = package_script.read(self.run.script) or {}
        text = field_text(script, p["slide"], p["field"]) or ""
        spans = _spans(text, end["words"])
        self.state["decided"].append({
            "slide": p["slide"], "field": p["field"], "words": end["words"],
            "start": spans[0][0] if spans else p["at"][0], "proposal": p["id"],
            "how": _how(p)})
        p["revisions_at"] = len(ps.revisions_of(self.run.doc))
        unit = step_cache.Unit(KIND, p["slide"], {"slide": p["slide"]})
        have = step_cache.lookup(unit, self.run.doc)
        value = [r for r in (have.value if have is not None and isinstance(have.value, list)
                             else []) if (r.get("field"), r.get("passed")) !=
                 (p["field"], p["passed"])] + [copy.deepcopy(p)]
        step_cache.computed(unit, self.run.doc, time.time(), value=value,
                            replace=have is not None)

    def _summary(self, open_: list[dict]) -> str:
        """JARVIS's own turn after a step: where each proposal stands."""
        lines = []
        for p in open_:
            end = p.get("end")
            if end:
                done = (f"the words are now {end['words']!r}" if end.get("applied")
                        and end["words"] != p["passed"] else
                        f"the passed words {p['passed']!r} stay")
                if p.get("vote"):
                    t = p["vote"]["tally"]
                    lines.append(f"Proposal {p['id']} (slide {p['slide']}): vote, "
                                 f"{t[CHALLENGER]} for the challenger, {t[PASSED]} for the "
                                 f"passed words, {t['none']} no vote: {done}. "
                                 + (end.get("note") or "") + " Recorded with each vote's reason; "
                                 "these words are decided for the rest of the run.")
                else:
                    lines.append(f"Proposal {p['id']} (slide {p['slide']}): {end['how']} in round "
                                 f"{end['round']}: {done}. " + (end.get("note") or "")
                                 + " Recorded with each position; these words are decided for "
                                   "the rest of the run.")
            else:
                r = p["rounds"][-1]
                by: dict[str, list[str]] = {}
                for name, pos in r["positions"].items():
                    by.setdefault(pos["backs"] or "no position", []).append(name)
                table = "; ".join(f"{k} ({', '.join(v)})" for k, v in by.items())
                nxt = (f"the swarm votes: the passed words or the challenger "
                       f"{p['voting']['challenger']}" if p.get("voting") else
                       f"round {r['round'] + 1}")
                lines.append(f"Proposal {p['id']} (slide {p['slide']}): no agreement in round "
                             f"{r['round']}. On the table: {table}. Next: {nxt}.")
        return "\n".join(lines)

    # ── a later run ──────────────────────────────────────────────────────
    def restore(self, passed: dict) -> list[str]:
        """Each slide's decided words from an earlier run of the package (or
        this run before it went on) put back in the script and closed,
        unless the sender's or Tim's own words given since name that slide;
        the slides they were put back on."""
        revisions = ps.revisions_of(self.run.doc)
        back = []
        for number, slide in enumerate(passed.get("slides") or [], 1):
            if not isinstance(slide, dict):
                continue
            entry = step_cache.reuse(step_cache.Unit(KIND, slide["id"], {"slide": slide["id"]}),
                                     self.run.doc)
            if entry is None or not isinstance(entry.value, list):
                continue
            for rec in entry.value:
                since = revisions[int(rec.get("revisions_at") or 0):]
                if any(names_slide(r.get("words") or "", slide, number) for r in since
                       if r.get("by") in (ps.SENDER, ps.TIM)):
                    continue
                if self._put_back(rec):
                    back.append(slide["id"])
        return list(dict.fromkeys(back))

    def _put_back(self, rec: dict) -> bool:
        end = rec.get("end") or {}
        words = end.get("words")
        if not isinstance(words, str):
            return False
        script = package_script.read(self.run.script) or {}
        text = field_text(script, rec["slide"], rec["field"])
        if text is None:
            return False
        if not _spans(text, words):
            spans = _spans(text, rec["passed"])
            if len(spans) != 1:
                return False
            work = self.run.script_file()
            _, done, _ = work.edit([{"slide": rec["slide"], "field": rec["field"],
                                     "start": spans[0][0], "end": spans[0][1],
                                     "old": rec["passed"], "new": words}])
            if not done:
                return False
        kept = copy.deepcopy(rec)
        if rec.get("run") != self.run.doc.get("run"):
            kept["kept_from"] = rec.get("run")   # an earlier run's, kept
        self.proposals.append(kept)
        text = field_text(package_script.read(self.run.script) or {}, rec["slide"],
                          rec["field"]) or ""
        spans = _spans(text, words)
        self.state["decided"].append({
            "slide": rec["slide"], "field": rec["field"], "words": words,
            "start": spans[0][0] if spans else (rec.get("at") or [None])[0],
            "proposal": rec["id"],
            "how": _how(kept)})
        return True


def _source(run: ps.Run):
    from jarvis import package_deck
    return package_deck.source_of(run)
