"""The static proof of a presentation/1 deck: no browser, pure Python.

JARVIS draws every slide in one of its named layouts (layout_spec), so
what can be computed is proven here:

- Pictures. Each drawn at its slot's size in every frame layout_spec.frames
  gives across the range (its corners and the unit's switch from width to
  height among them), by picture_proof.drawn (contained, never past twice
  its size), at least the picture floor either way, its labels at least
  the text floor.
- Story targets. Every target the story points at (its beats' targets and
  actions, each waiting slide's question) is in the target index or one of
  the shared deck's own selectors.
- Diagrams. Every diagram as diagram_layout laid it out, at every frame
  layout_spec.frames gives: each node's words within its box, each
  connector's, group's and when's words within their places, at that
  frame's sizes (`prove_diagrams`).
- A decision's objects. Each in its own place in the band above the
  options as deck_capacity.shown arranges them (stacked top to bottom in
  the author's order, else side by side), no two overlapping, stacked ones
  in the author's order, and none past the slide's edge at the smallest
  and the largest frame (`prove_decision_bands`); the layout data gives
  each its own box there and names the arrangement.
- Words' size. Every text style a deck draws in (layout_spec styles) is
  at least the text floor at the smallest and the largest frame, at the
  least the slide's fit may scale it to.
- Templates. The renderer files in the built folder are byte for byte
  JARVIS's own (`template_hashes`), so no package carries a changed
  renderer.

Words are drawn in a system font stack. How much room they take is held
by the language, not measured: every slot's content is within its
capacity, worked out from the layout spec at the smallest frame with every
word at its floor (deck_capacity, refused by presentation_source as the
deck is written), and each slide's words are then drawn at the largest size
at which the slide fits its frame (deck.js fitSlide, within
layout-spec.json's "fit"). The proof records the range each style may be
drawn in (`text_px_range`) and each object's capacity (`capacity`: the
lines its slot holds and the lines it needs, at the floor).

`record` is the proof, written as .jarvis/layout-proof.json in the
built package; each `Failure` is said in the author's terms. It carries
the layout data (`layout_data`): each slide as JARVIS lays it out, its
title, its objects in reading order with their slot, box and size at the
smallest and largest frame, each word with its style and the range of sizes
its slide's fit may draw it at there, each
picture's drawn size there, its narration, and what its narration does
(`narration_facts`: its spoken seconds, its cues and what each lights, the
parts no cue lights and the words said that the slide does not show,
measured as facts for the reviewers, never a refusal). The deck review of a
package run reads it beside the passed script, with no browser
(workflow.yaml deck deck_review).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from jarvis import data_paths, deck_capacity, diagram_layout, layout_spec, picture_proof
from jarvis.presentation_schema import (BarObject, CalloutObject, ChartObject, ContentSlide,
                                        DiagramObject, FiguresObject, ImageObject, StepsObject,
                                        TableObject, TextObject, VectorObject)

PROOF_FILE = ".jarvis/layout-proof.json"
VERSION = "presentation-proof/2"


@dataclass(frozen=True)
class Failure:
    member: str
    frame: tuple[float, float] | None
    message: str


# -- the proof ------------------------------------------------------------------------

def ordered_objects(slide: ContentSlide):
    """The authored reading order governs every generated human traversal."""
    objects = {obj.id: obj for obj in slide.objects}
    return (objects[ident] for ident in slide.readingOrder)


def placed_objects(source):
    """Every object the deck draws with the box it is laid out in: each
    content slide's in its slot, and each decision's in its place in the
    band above its options, its place as deck_capacity.shown arranges them
    (deck_capacity.shown_boxes)."""
    for slide in source.document.slides:
        if isinstance(slide, ContentSlide):
            boxes = layout_spec.boxes(slide.layout, {obj.slot for obj in slide.objects})
            for obj in slide.objects:
                yield obj, boxes[obj.slot]
    decisions = source.document.decisions
    for n, decision in enumerate(decisions):
        if decision.objects:
            yield from zip(decision.objects, deck_capacity.shown_boxes(decision, n, decisions))


def _inner_px(box, frame: tuple[float, float]) -> tuple[float, float, float, float]:
    """A box on the canvas as drawn at `frame`, its padding off, in px:
    (left, top, right, bottom)."""
    rule = layout_spec.spec()["unit"]
    pad = layout_spec.spec()["slot_padding"] * layout_spec.unit(frame)
    x, y = box[0] / rule["width"] * frame[0], box[1] / rule["height"] * frame[1]
    w, h = layout_spec.frame_box(box, frame)
    return x + pad, y + pad, x + pad + w, y + pad + h


def prove_decision_bands(source) -> list[Failure]:
    """No two of a decision's objects share a place on its slide: each in
    its own place in the band above its options, at both sizes the deck is
    drawn at (the smallest frame, every word at its floor, and the largest),
    and within the slide's width; stacked (deck_capacity.shown), each below
    the one before it, in the author's order."""
    failures: list[Failure] = []
    decisions = source.document.decisions
    for n, decision in enumerate(decisions):
        if not decision.objects:
            continue
        boxes = list(zip(decision.objects, deck_capacity.shown_boxes(decision, n, decisions)))
        stacked = deck_capacity.shown(decision, n, decisions).arranged == deck_capacity.STACKED
        for frame in sizes().values():
            drawn = [(obj, _inner_px(box, frame)) for obj, box in boxes]
            for i, (a, ra) in enumerate(drawn):
                if stacked and i and ra[1] < drawn[i - 1][1][3]:
                    before = drawn[i - 1][0]
                    failures.append(Failure(a.id, frame, f"The {a.type} {a.id} on decision "
                                            f"{decision.id}'s slide is not below the "
                                            f"{before.type} {before.id} before it at "
                                            f"{frame[0]:g} x {frame[1]:g}: stacked, its objects "
                                            f"are drawn top to bottom in the author's order."))
                if ra[0] < 0 or ra[2] > frame[0] + 0.5:
                    failures.append(Failure(a.id, frame, f"The {a.type} {a.id} on decision "
                                            f"{decision.id}'s slide runs past its edge at "
                                            f"{frame[0]:g} x {frame[1]:g}."))
                for b, rb in drawn[i + 1:]:
                    if ra[0] < rb[2] and rb[0] < ra[2] and ra[1] < rb[3] and rb[1] < ra[3]:
                        failures.append(Failure(a.id, frame, f"The {a.type} {a.id} and the "
                                                f"{b.type} {b.id} on decision {decision.id}'s "
                                                f"slide overlap at {frame[0]:g} x "
                                                f"{frame[1]:g}."))
    return failures


def sizes() -> dict[str, tuple[float, float]]:
    """The two sizes a deck is drawn at, at the ends of the frame range."""
    frame = layout_spec.spec()["frame"]
    return {"smallest": tuple(frame["min"]), "largest": tuple(frame["max"])}


def _style_px(style: str) -> dict[str, list[float]]:
    """The least and the most a style may be drawn at at both sizes: the
    slide's fit (deck.js fitSlide) chooses within it."""
    return {name: [round(px, 1) for px in layout_spec.style_range(style, layout_spec.unit(frame))]
            for name, frame in sizes().items()}


def prove_text() -> list[Failure]:
    """Every text style at least the text floor at both sizes, at the least
    the slide's fit may scale it to."""
    floor = layout_spec.spec()["text"]["min_px"]
    return [Failure(style, frame, f"Words in the {style} style are drawn at {px:g} px at "
                                  f"{frame[0]:g} x {frame[1]:g}, under {floor} px.")
            for style in layout_spec.spec()["styles"]
            for name, frame in sizes().items()
            if (px := layout_spec.style_range(style, layout_spec.unit(frame))[0]) < floor]


def prove_pictures(source, pictures: dict[str, picture_proof.Picture]) -> list[Failure]:
    """Every picture a slide or a decision shows, drawn in its place at
    every frame; one failure a picture is enough to act on."""
    failures: list[Failure] = []
    placed = [(obj, box) for obj, box in placed_objects(source) if isinstance(obj, ImageObject)]
    seen: set[str] = set()
    for frame in layout_spec.frames():
        for obj, box in placed:
            if obj.id in seen:
                continue
            problem = picture_proof.drawn_problem(pictures[obj.asset],
                                                  layout_spec.frame_box(box, frame))
            if problem:
                seen.add(obj.id)
                failures.append(Failure(obj.id, frame, f"Picture {obj.id}: {problem}."))
    return failures


def prove_diagrams(source) -> list[Failure]:
    """Every diagram's words in their places at every frame, as its layout
    (diagram_layout, read with the source) placed them; one failure a
    diagram is enough to act on."""
    failures: list[Failure] = []
    for obj, box in placed_objects(source):
        if not isinstance(obj, DiagramObject):
            continue
        drawn = deck_capacity.drawn_diagram(obj, box)
        if drawn["problems"]:
            failures.append(Failure(obj.id, None, f"Diagram {obj.id}: {drawn['problems'][0]}."))
            continue
        for frame in layout_spec.frames():
            problems = diagram_layout.frame_problems(drawn, box, frame)
            if problems:
                failures.append(Failure(obj.id, frame, f"Diagram {obj.id}: {problems[0]}."))
                break
    return failures


def prove_targets(story: dict, targets: list[dict], deck: dict) -> list[Failure]:
    """Every selector the story names is an element the deck draws: a
    target's, or one of the shared deck's own (each slide's #go-N opener and
    section, a decision's #d-<id> and its options' #opt-<id>-<option>, the
    answers)."""
    known = {"#" + t["dom_id"] for t in targets} | {"#answers", "#answer-list"}
    for n, slide in enumerate(deck.get("slides") or [], 1):
        known.add(f"#{slide.get('id') or f's{n}'}")
    for n in range(1, len(deck.get("slides") or []) + len(deck.get("decisions") or []) + 2):
        known.add(f"#go-{n}")
    for d in deck.get("decisions") or []:
        known.add(f"#d-{d['id']}")
        known.update(f"#opt-{d['id']}-{o['id']}" for o in d.get("options") or [])
    failures = []
    for slide in story.get("slides", []):
        beats = slide.get("beats", [])
        selectors = [slide.get("target")] + [t for b in beats for t in b.get("targets", [])] \
            + [a.get("click") or a.get("show") for b in beats for a in b.get("actions", [])]
        for selector in filter(None, selectors):
            if selector.split(" ")[0] not in known:
                failures.append(Failure(slide.get("title", ""), None,
                                        f"The story points at {selector}, which the deck does not draw."))
    return failures


# -- templates ------------------------------------------------------------------------

def template_hashes() -> dict[str, str]:
    """The SHA-256 of every renderer file a built deck carries, as JARVIS
    ships it."""
    from jarvis import decision_package
    deck = decision_package.BUILDER.parent
    files = {name: (deck / name).read_bytes() for name in ("deck.css", "deck.js", "scripts/decide.py")}
    for name in ("presentation.css", "presentation.js"):
        files[name] = (layout_spec.ASSETS / name).read_bytes()
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def prove_templates(folder: Path) -> list[Failure]:
    failures = []
    for name, digest in template_hashes().items():
        path = folder / name
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            failures.append(Failure(name, None, f"{name} is not JARVIS's own: a package never "
                                                f"carries a changed renderer."))
        elif not path.is_file() and name != "scripts/decide.py":
            failures.append(Failure(name, None, f"{name} is missing."))
    return failures


# -- the layout data -------------------------------------------------------------------

def _box_px(box) -> dict[str, list[float]]:
    return {name: [round(v, 1) for v in layout_spec.frame_box(box, frame)]
            for name, frame in sizes().items()}


def _paragraph_style(role: str) -> str:
    return "heading" if role == "heading" else "body"


def _object_layout(obj, box, pictures: dict) -> dict:
    out = {"id": obj.id, "type": obj.type, "slot": obj.slot, "box": list(box),
           "size_px": _box_px(box)}
    if isinstance(obj, TextObject):
        out["paragraphs"] = [{"id": p.id, "role": p.role, "style": _paragraph_style(p.role),
                              "text_px_range": _style_px(_paragraph_style(p.role)),
                              "runs": [{"id": r.id, "text": r.text, "emphasis": r.emphasis}
                                       for r in p.runs]} for p in obj.paragraphs]
    elif isinstance(obj, ImageObject):
        picture = pictures[obj.asset]
        out.update(asset=obj.asset, alt=obj.alt, natural_px=[picture.width, picture.height],
                   drawn_px={name: [round(v, 1) for v in picture_proof.drawn(
                       picture, layout_spec.frame_box(box, frame))]
                       for name, frame in sizes().items()})
    elif isinstance(obj, TableObject):
        out.update(alt=obj.alt, style="cell", text_px_range=_style_px("cell"), head=obj.head,
                   rows=[{"id": r.id, "cells": r.cells} for r in obj.rows])
    elif isinstance(obj, BarObject):
        out.update(alt=obj.alt, units=obj.units, domain=obj.domain,
                   bars=[{"id": b.id, "label": b.label, "value": b.value} for b in obj.bars])
    elif isinstance(obj, VectorObject):
        out.update(alt=obj.alt, members=[{"id": m.id, "type": m.type, "alt": m.alt}
                                         for m in obj.members])
    elif isinstance(obj, CalloutObject):
        out.update(style="body", text_px_range=_style_px("body"), label=obj.label, says=obj.says)
    elif isinstance(obj, FiguresObject):
        out.update(style="figure", text_px_range=_style_px("figure"),
                   items=[{"id": i.id, "value": i.value, "label": i.label} for i in obj.items])
    elif isinstance(obj, StepsObject):
        out.update(style="body", text_px_range=_style_px("body"),
                   items=[{"id": i.id, "title": i.title, "says": i.says} for i in obj.items])
    elif isinstance(obj, ChartObject):
        drawn = obj._drawn or {}
        out.update(alt=obj.alt, kind=obj.kind, dataset=obj.data.dataset, x=obj.x, y=list(obj.y),
                   categories=drawn.get("categories"),
                   series=[{"label": s["label"], "points": [p["name"] for p in s["points"]]}
                           for s in drawn.get("series") or []])
    elif isinstance(obj, DiagramObject):
        out.update(alt=obj.alt, **_diagram_layout(obj, box))
    room = deck_capacity.object_capacity(obj, box)
    if room is not None:
        out["capacity"] = room
    return out


def _diagram_layout(obj, box) -> dict:
    """A diagram as JARVIS laid it out: its kind and orientation, its words'
    sizes at both sizes (drawn at the deck size, never grown by the fit),
    every node (with the lines its words take), connector (with its words'
    lines) and group with its place as a share of the slot (`at`, [x, y,
    width, height]; a connector's `points`) and in px at both sizes (each
    word's place too: a node's when, a connector's and a group's words), a
    timeline's axis in shares and px, and what its slot holds."""
    drawn = deck_capacity.drawn_diagram(obj, box)
    d = diagram_layout.spec()
    frames = sizes()
    slot = {name: layout_spec.frame_box(box, frame) for name, frame in frames.items()}

    def px(share):
        return {name: [round(share[0] * w, 1), round(share[1] * h, 1), round(share[2] * w, 1),
                       round(share[3] * h, 1)] for name, (w, h) in slot.items()}

    out = {"kind": obj.kind, "orientation": drawn.get("orientation"), "room": drawn["room"],
           "holds": drawn["holds"],
           "text_px": {style: {name: round(layout_spec.style_px(d[style], layout_spec.unit(frame)), 1)
                               for name, frame in frames.items()} for style in ("node", "link")}}
    def point_px(share):
        return {name: [round(share[0] * w, 1), round(share[1] * h, 1)] for name, (w, h) in slot.items()}

    out["nodes"] = [{**{k: n[k] for k in ("id", "label", "shape", "tone", "when", "lines")},
                     "at": n["box"], "box_px": px(n["box"]),
                     **({"when_at": n["when_box"], "when_px": px(n["when_box"])}
                        if n.get("when_box") else {})}
                    for n in drawn.get("nodes") or []]
    out["connectors"] = [{**{k: link[k] for k in ("id", "from", "to", "style", "label", "points")},
                          "points_px": [point_px(p) for p in link["points"]],
                          **({"label_at": link["label_box"], "label_px": px(link["label_box"]),
                              "label_lines": link["label_lines"]}
                             if link.get("label_box") else {})}
                         for link in drawn.get("links") or []]
    out["groups"] = [{"id": g["id"], "label": g["label"], "nodes": g["nodes"], "at": g["box"],
                      "box_px": px(g["box"]), "label_at": g["label_box"],
                      "label_px": px(g["label_box"]), "label_lines": g["label_lines"]}
                     for g in drawn.get("groups") or []]
    if drawn.get("axis"):
        axis = drawn["axis"]
        out["axis"] = {**axis, "from_px": point_px(axis["from"]), "to_px": point_px(axis["to"]),
                       "markers_px": [point_px(p) for p in axis["markers"]]}
    return out


# Where the shared deck draws a decision slide's words, and the rule in its
# deck.css that sizes each: the question its heading, the option names
# their own, every other word the deck's body size.
DECK_CSS = data_paths.SOURCE_ROOT / "examples" / "packages" / "decision-deck" / "deck.css"
DECISION_WORDS = {"question": "h2", "option_name": ".option h3", "context": "--body",
                  "reason": "--body", "says": "--body"}
_CLAMP = (r"\s*clamp\(([\d.]+)px,\s*calc\(([\d.]+) \* var\(--u\) \* var\(--fit, 1\)\),"
          r"\s*([\d.]+)px\)")


def deck_words_px(rule: str) -> dict[str, list[float]]:
    """The least and the most px size at the smallest and the largest frame
    of the words a deck.css rule sizes (a selector's font-size, or a custom
    property), as the shared deck may draw them: clamp(min, units x the deck
    unit x the slide's fit, max), the fit within layout-spec.json's."""
    css = DECK_CSS.read_text(encoding="utf-8")
    found = (re.search(re.escape(rule) + r":" + _CLAMP, css) if rule.startswith("--") else
             re.search(r"(?m)^" + re.escape(rule) + r"\s*\{[^}]*?font-size:" + _CLAMP, css))
    if found is None:
        raise ValueError(f"deck.css sizes no words by {rule!r}")
    low, units, high = (float(g) for g in found.groups())
    fit = layout_spec.spec()["fit"]
    return {name: [round(min(max(units * layout_spec.unit(frame) * k, low), high), 1)
                   for k in (fit["scale_min"], fit["scale_max"])]
            for name, frame in sizes().items()}


def decision_drawn(d) -> dict[str, dict]:
    """Which of a decision's words the shared deck draws on its slide and
    where (deck.js decisionSlide), each field of its layout data by name:
    `drawn` and, where it is, `where`; where not, `why`."""
    rec = next((o for o in d.options if o.id == d.recommended), None)
    return {
        "question": {"drawn": True, "where": "the slide's heading, below its first line "
                     "(the decision's id, after its count when the deck asks several)"},
        "recommended": ({"drawn": True, "where": f"on the recommends line, below the question: "
                         f"'Recommended: {rec.name}.', the name in bold; and a 'Recommended' "
                         f"badge after option {rec.id}'s name on its card"} if rec else
                        {"drawn": False, "why": "it names no option of this decision"}),
        "reason": {"drawn": True, "where": (
            f"on the recommends line, below the question, after 'Recommended: {rec.name}.', "
            f"in body size" if rec else
            "on the recommends line, below the question, alone, in body size")},
        "context": ({"drawn": False, "why": "this decision has no context"} if not d.context else
                    {"drawn": True, "where": "in the column with the decision's own picture, "
                     "below the picture (beside or above the options)"} if d.picture else
                    {"drawn": True, "where": "below the recommends line, above the options "
                     "(and above the band of what it shows), muted, its line breaks kept"}),
        "objects": ({"drawn": True, "where": "in the band above the options, each in its own "
                     "column, at its box"} if d.objects else
                    {"drawn": False, "why": "this decision shows no objects"}),
        "options": {"drawn": True, "where": "each option a card in the grid of options, at "
                    "its box: '<letter>. <name>' as its heading, its says below it, any "
                    "'Then asks: ...' it opens, and its Choose button; its picture, if any, "
                    "in the card with its words"},
        "say": {"drawn": False, "why": "spoken by JARVIS on this slide, never shown"},
    }


def _story_of(story: dict | None, decision: str) -> list[dict]:
    """What JARVIS says on a decision's slide: the story's beats on the
    slide that waits for it."""
    for slide in (story or {}).get("slides") or []:
        if slide.get("waits") == decision:
            return [{"say": b.get("say", "")} for b in slide.get("beats") or []]
    return []


def _decision_said(story: dict | None, decision) -> list[dict]:
    """What JARVIS says on a decision's slide, each beat as a cue: its
    question read first unless its narration says it, then its narration,
    its own cues with the parts each lights where it has them
    (`Decision.narration`), else the recommendation and the request to
    choose the story adds."""
    beats = _story_of(story, decision.id) or [{"say": decision.say or ""}]
    cues = [{"id": c.id, "say": c.say, "focus": list(c.focus)} for c in decision.narration]
    if cues and len(beats) == len(cues) + 1:
        return beats[:1] + cues
    if cues and len(beats) == len(cues):
        return cues
    return beats


# -- what the narration does, measured for the deck's reviewers ----------------------
#
# Facts, never refusals (Tim 2026-12-03, narration-findings.md "Approved"):
# the reviewers judge whether the narration goes with what is on screen;
# the program only measures it for them.

# The rate a narration's spoken seconds are estimated at: words a minute,
# a plain speaking pace. A fact for the reviewers, never a limit.
SPOKEN_WORDS_PER_MINUTE = 150
# A word the narration says is looked for on the slide when it is
# capitalised (and not the first word of a sentence) or has at least this
# many letters; shorter, lower-case words are the language's, not the
# slide's.
TERM_LETTERS = 6
NARRATION_FACTS_HOW = (
    f"Each slide's narration_facts are measured by program, as facts for you, never a "
    f"refusal: spoken_seconds is its narration's words at {SPOKEN_WORDS_PER_MINUTE} words a "
    f"minute; cues lists each cue with what it lights; not_lit lists the slide's parts no cue "
    f"lights (a cue lighting an object lights all its parts, and one lighting a part lights "
    f"its object); said_not_shown lists the words the narration says that appear nowhere on "
    f"the slide, among the words that are capitalised (not starting a sentence) or have "
    f"{TERM_LETTERS} letters or more, compared with accents taken off and case ignored.")


def spoken_seconds(text: str) -> float:
    """`text`'s spoken length in seconds at SPOKEN_WORDS_PER_MINUTE."""
    return round(len(str(text or "").split()) * 60 / SPOKEN_WORDS_PER_MINUTE, 1)


def _node_said(node: dict) -> str:
    return " ".join(str(w) for w in (node.get("label"), node.get("when")) if w)


def _parts(obj: dict) -> list[tuple[dict, str, str]]:
    """An object's parts a cue may light, each (the part, its kind, its
    words): a text's paragraphs (when it has more than one), a table's
    rows, the items of steps and figures, a diagram's nodes, groups and the
    links that carry words, and a bar's bars. Objects are presentation/1
    objects as mappings."""
    kind = obj.get("type")
    if kind == "text" and len(obj.get("paragraphs") or []) > 1:
        return [(p, "paragraph", "".join(str(r.get("text") or "") for r in p.get("runs") or []))
                for p in obj["paragraphs"]]
    if kind == "table":
        return [(r, "row", " | ".join(str(c) for c in r.get("cells") or []))
                for r in obj.get("rows") or [] if r.get("id")]
    if kind == "steps":
        return [(i, "step", " ".join(str(w) for w in (i.get("title"), i.get("says")) if w))
                for i in obj.get("items") or []]
    if kind == "figures":
        return [(i, "figure", f"{i.get('value', '')} {i.get('label', '')}")
                for i in obj.get("items") or []]
    if kind == "diagram":
        return [*((n, "node", _node_said(n)) for n in obj.get("nodes") or []),
                *((g, "group", str(g.get("label") or "")) for g in obj.get("groups") or []),
                *((l, "connector", str(l["label"])) for l in obj.get("links") or []
                  if l.get("label"))]
    if kind == "bar":
        return [(b, "bar", f"{b.get('label', '')} {b.get('value', '')}")
                for b in obj.get("bars") or []]
    return []


def _shown_words(obj: dict) -> list[str]:
    """The words an object shows on the slide (never its alt, which is not
    drawn)."""
    kind = obj.get("type")
    if kind == "text":
        return ["".join(str(r.get("text") or "") for r in p.get("runs") or [])
                for p in obj.get("paragraphs") or []]
    if kind == "table":
        return [*(str(h) for h in obj.get("head") or []),
                *(str(c) for row in obj.get("rows") or [] for c in row.get("cells") or [])]
    if kind == "callout":
        return [str(w) for w in (obj.get("label"), obj.get("says")) if w]
    return [said for _, _, said in _parts(obj)]


def _ids_in(value) -> set[str]:
    out: set[str] = set()
    if isinstance(value, dict):
        if isinstance(value.get("id"), str):
            out.add(value["id"])
        for v in value.values():
            out |= _ids_in(v)
    elif isinstance(value, list):
        for v in value:
            out |= _ids_in(v)
    return out


def _touched(node: dict, lit: set[str]) -> bool:
    """A cue lights `node` or something within it (an id inside it, or one
    made from its id, as a chart's point or a table's cell is)."""
    ident = node.get("id")
    return bool(_ids_in(node) & lit) or any(
        isinstance(ident, str) and f.startswith(ident + "-") for f in lit)


def _named(objects: list[dict], ident: str, title: str) -> dict:
    """A cue's target as the reviewers read it: its id, kind and words."""
    for obj in objects:
        if obj.get("id") == ident:
            return {"id": ident, "kind": obj.get("type"),
                    "words": " ".join(_shown_words(obj)) or str(obj.get("alt") or "")}
        for part, kind, said in _parts(obj):
            if part.get("id") == ident:
                return {"id": ident, "kind": kind, "words": said}
        if obj.get("type") == "image" and ident.startswith(f"{obj.get('id')}-"):
            # An element of an SVG picture, by its id (picture_proof parts).
            return {"id": ident, "kind": "picture part", "words": str(obj.get("alt") or "")}
    if ident.endswith("-title"):
        return {"id": ident, "kind": "title", "words": title}
    return {"id": ident, "kind": "part", "words": ""}


def said_not_shown(narration: str, shown: list[str]) -> list[str]:
    """The words the narration says that appear nowhere on the slide, once
    each in the order said: of its words that are capitalised (not the
    first of a sentence) or have TERM_LETTERS letters or more, those not
    among the slide's words, both with accents taken off and case ignored
    (spoken_words.fold and folded_words). A plain measure: "controls" said
    and "control" shown counts as not shown."""
    from jarvis import spoken_words
    on_slide = {w for words in shown for w in spoken_words.folded_words(str(words or ""))}
    text = spoken_words.fold(str(narration or ""))
    out: list[str] = []
    for found in re.finditer(r"[^\W\d_]+", text):
        word, before = found.group(0), text[:found.start()].rstrip()
        starts = not before or before[-1] in ".!?:;"
        term = (word[0].isupper() and not starts) or len(word) >= TERM_LETTERS
        if term and word.lower() not in on_slide and word.lower() not in out:
            out.append(word.lower())
    return out


def narration_facts(title: str, objects: list[dict], cues: list[dict],
                    shown: list[str] | None = None) -> dict:
    """What a slide's narration does, measured by program for its
    reviewers (NARRATION_FACTS_HOW), never refused: its spoken seconds, its
    cues and what each lights, the slide's parts no cue lights, and the
    words it says that the slide does not show. `objects` and `cues` are
    presentation/1 objects and cues as mappings; `shown`, words the slide
    shows beside its title and objects (a decision's question, context and
    options)."""
    said = " ".join(str(c.get("say") or "") for c in cues)
    lit = {f for c in cues for f in c.get("focus") or [] if isinstance(f, str)}
    not_lit: list[dict] = []
    for obj in objects:
        if obj.get("id") in lit:
            continue
        parts = _parts(obj)
        if not any(_touched(part, lit) for part, _, _ in parts):
            if not _touched(obj, lit):
                not_lit.append(_named(objects, obj["id"], title))
            continue
        not_lit += [{"id": part["id"], "kind": kind, "words": words}
                    for part, kind, words in parts if not _touched(part, lit)]
    return {
        "spoken_seconds": spoken_seconds(said),
        "words": len(said.split()),
        "cues": [{"id": c.get("id"), "spoken_seconds": spoken_seconds(c.get("say")),
                  "lights": [_named(objects, f, title) for f in c.get("focus") or []]}
                 for c in cues],
        "not_lit": not_lit,
        "said_not_shown": said_not_shown(
            said, [title, *(shown or []), *(w for o in objects for w in _shown_words(o))]),
    }


def layout_data(source, story: dict | None = None) -> list[dict]:
    """Each slide as JARVIS lays it out (layout_spec), worked out from the
    source, its pictures and the spec alone: a content slide's title with
    the range of its size, its layout, its objects in reading order (each with its slot,
    its box in deck units and its size in px at both sizes; a text's words
    with their style and the range of their size; a picture's own and drawn size; a table's
    cells; a bar's values), its narration and what the narration does
    (`narration_facts`); a decision's question,
    options (each card's box in deck units and its size in px at both
    sizes, `deck_capacity.option_boxes`) and recommendation, which of its
    words the deck draws and where (`decision_drawn`), the range of sizes
    the shared deck may draw each of its words at (`deck_words_px`) and,
    given the deck's `story`, what JARVIS says on its slide."""
    decisions = {d.id: d for d in source.document.decisions}
    out = []
    for n, slide in enumerate(source.document.slides, 1):
        if not isinstance(slide, ContentSlide):
            d = decisions[slide.decision]
            arranged, cards = deck_capacity.option_boxes(
                d, source.document.decisions.index(d), source.document.decisions)
            out.append({"slide": n, "id": slide.id, "type": "decision", "decision": d.id,
                        "question": d.question, "context": d.context,
                        # Each option's card, laid out as the program
                        # sizes the slide (deck_capacity.option_boxes).
                        "options_arranged": arranged,
                        "options": [{"id": o.id, "name": o.name, "says": o.says,
                                     "picture": o.picture, "box": list(cards[o.id]),
                                     "size_px": _box_px(cards[o.id])} for o in d.options],
                        "recommended": d.recommended, "reason": d.reason, "say": d.say,
                        # What it shows beside its words, in the band
                        # above the options: stacked top to bottom in the
                        # author's order, each the band's full width, or
                        # side by side in columns (deck_capacity.shown).
                        "shown_arranged": (deck_capacity.shown(
                            d, source.document.decisions.index(d),
                            source.document.decisions).arranged if d.objects else None),
                        "objects": [_object_layout(obj, box, source.pictures)
                                    for obj, box in zip(d.objects, deck_capacity.shown_boxes(
                                        d, source.document.decisions.index(d),
                                        source.document.decisions))],
                        "text_px_range": {k: deck_words_px(rule)
                                    for k, rule in DECISION_WORDS.items()},
                        # Which of its words the deck draws, and where.
                        "drawn": decision_drawn(d),
                        "narration": _decision_said(story, d) if _story_of(story, d.id) else [],
                        "narration_facts": narration_facts(
                            d.short or d.question, [_dumped(o) for o in d.objects],
                            _decision_said(story, d),
                            [d.question, d.context or "", d.reason,
                             *(f"{o.name} {o.says}" for o in d.options)])})
            continue
        boxes = layout_spec.boxes(slide.layout, {obj.slot for obj in slide.objects})
        out.append({"slide": n, "id": slide.id, "type": "content", "title": slide.title,
                    "title_box": list(layout_spec.spec()["title"]),
                    "title_px_range": _style_px("heading"),
                    "title_size_px": _box_px(layout_spec.spec()["title"]),
                    "layout": slide.layout,
                    "objects": [_object_layout(obj, boxes[obj.slot], source.pictures)
                                for obj in ordered_objects(slide)],
                    "narration": [{"id": c.id, "say": c.say, "focus": list(c.focus)}
                                  for c in slide.narration],
                    "narration_facts": narration_facts(
                        slide.title, [_dumped(o) for o in ordered_objects(slide)],
                        [{"id": c.id, "say": c.say, "focus": list(c.focus)}
                         for c in slide.narration])})
    return out


def _dumped(obj) -> dict:
    """A presentation/1 object as a mapping, as the source writes it."""
    return obj.model_dump(exclude_none=True)


def record(source, failures: list[Failure], story: dict | None = None) -> dict:
    return {"version": VERSION, "source_sha256": source.digest,
            "spec_sha256": hashlib.sha256(layout_spec.PATH.read_bytes()).hexdigest(),
            "frames": [list(f) for f in layout_spec.frames()], "templates": template_hashes(),
            "language": source.language, "proven": not failures,
            "sizes": {name: list(frame) for name, frame in sizes().items()},
            "slides": layout_data(source, story)}


def write(folder: Path, proof: dict) -> None:
    path = folder / PROOF_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")


def reprove(folder: Path) -> list[str]:
    """The proof made again on a built deck as it arrives (Tim's JARVIS,
    server._deck_problem): from its own source.yaml, pictures and story,
    against JARVIS's own templates. [] when it proves; else why not."""
    from jarvis import decision_package
    from jarvis.presentation_source import DeckCompileError, read_source
    try:
        recorded = json.loads((folder / PROOF_FILE).read_text(encoding="utf-8"))
        source = read_source(folder / "source.yaml", built=True,
                             language=recorded.get("language"))
        story = json.loads((folder / "story.json").read_text(encoding="utf-8"))
        targets = json.loads((folder / "target-index.json").read_text(encoding="utf-8"))
        deck = decision_package.read(folder / "deck-data.js")
    except (DeckCompileError, OSError, ValueError, decision_package.Refused) as error:
        return [f"Its layout proof cannot be made again: {error}"]
    if recorded.get("source_sha256") != source.digest:
        return ["Its layout proof is for another source than the one it carries."]
    failures = prove_pictures(source, source.pictures) + prove_text() + prove_diagrams(source)
    failures += prove_decision_bands(source)
    failures += prove_targets(story, targets, deck) + prove_templates(folder)
    return [failure.message for failure in failures]
