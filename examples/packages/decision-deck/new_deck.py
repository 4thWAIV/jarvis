#!/usr/bin/env python3
"""Build a decision package from one data file, and zip it.

    python3 examples/packages/decision-deck/new_deck.py DECK.json OUT_FOLDER [OUT.zip]

DECK.json is the deck: its package fields, slides and decisions (the format
is in docs/making-a-package.md, whose command, python -m jarvis.make_package,
is the one way a deck is made and sent; this folder's deck-data.js is an
example, and may be given in its place). A deck with no decisions is a
presentation. OUT_FOLDER gets the shared
deck's own files (index.html, deck.css, deck.js, SKILL.md,
scripts/decide.py) copied from this folder, then deck-data.js, story.json
and package.json made from the data, and every picture the data names,
copied from beside DECK.json. The zip defaults to <name>-<version>.zip
beside OUT_FOLDER. Runs on any python3, without JARVIS.
"""
from __future__ import annotations

import json
import re
import shutil
import unicodedata
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent
sys.path.insert(0, str(TEMPLATE.parent))
import zip_package  # noqa: E402  (examples/packages/zip_package.py)

FIXED = ["index.html", "deck.css", "deck.js", "SKILL.md", "scripts/decide.py"]
# A presentation (a deck with no decisions) has nothing to answer, so it
# carries neither the answering skill nor decide.py, and returns nothing.
VOTING = ("SKILL.md", "scripts/decide.py")
DATA_PREFIX = "window.DECK = "
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")
RETURNS = ["results/decisions.json", "results/decisions.md"]


class Bad(Exception):
    pass


def read_source(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".js":
        start = text.index(DATA_PREFIX) + len(DATA_PREFIX)
        return json.JSONDecoder().raw_decode(text, start)[0]
    return json.loads(text)


def pictures_of(deck: dict) -> list[str]:
    """Every picture path the data names."""
    found = []

    def take(pic):
        if pic:
            found.append(pic if isinstance(pic, str) else pic.get("src", ""))

    for s in deck.get("slides", []):
        for b in s.get("blocks", []):
            take(b.get("picture"))
            for p in b.get("pictures", []):
                take(p)
    for d in deck.get("decisions", []):
        take(d.get("picture"))
        take(d.get("compare"))
        for o in d.get("options", []):
            take(o.get("picture"))
    return found


def words(text) -> int:
    return len(re.sub(r"\*\*|`", "", str(text or "")).split())


def check(deck: dict, source_dir: Path) -> None:
    for field in ("name", "version", "purpose", "title"):
        if not str(deck.get(field) or "").strip():
            raise Bad(f"The deck has no {field}.")
    decisions = deck.get("decisions") or []
    if not decisions and not [s for s in deck.get("slides", []) if "decision" not in s]:
        raise Bad("The deck has neither decisions nor slides.")
    ids = [d.get("id", "") for d in decisions]
    for d in decisions:
        ident = d.get("id", "")
        if not SLUG.match(ident) or ids.count(ident) > 1:
            raise Bad(f"Decision id {ident!r} is not a unique slug (a-z, 0-9 and -).")
        for field in ("question", "reason", "recommended"):
            if not str(d.get(field) or "").strip():
                raise Bad(f"{ident} has no {field}.")
        options = d.get("options") or []
        if len(options) < 2:
            raise Bad(f"{ident} needs at least two options.")
        oids = [o.get("id", "") for o in options]
        for o in options:
            if not SLUG.match(o.get("id", "")) or oids.count(o["id"]) > 1 or o["id"] in ("later", "none", "recommended"):
                raise Bad(f"{ident}'s option id {o.get('id')!r} is not a unique slug, or is a reserved word.")
            if not o.get("name") or not o.get("says"):
                raise Bad(f"{ident}'s option {o['id']} needs a name and says.")
            for child in o.get("opens", []):
                if child not in ids or child == ident:
                    raise Bad(f"{ident}'s option {o['id']} opens {child!r}, which is not another decision.")
        if d["recommended"] not in oids:
            raise Bad(f"{ident} recommends {d['recommended']!r}, which is not one of its options.")
    parents: dict = {}
    for d in decisions:
        for o in d["options"]:
            for child in o.get("opens", []):
                if parents.setdefault(child, d["id"]) != d["id"]:
                    raise Bad(f"{child} is opened by two decisions; a child has one parent.")
    for start in parents:
        seen, at = set(), start
        while at in parents:
            if at in seen:
                raise Bad(f"The decision tree loops through {at}.")
            seen.add(at)
            at = parents[at]
    for s in deck.get("slides", []):
        if "decision" in s and s["decision"] not in ids:
            raise Bad(f"A slide places decision {s['decision']!r}, which is not one.")
        if "decision" not in s and not s.get("title"):
            raise Bad("Every content slide needs a title.")
    for pic in pictures_of(deck):
        p = Path(pic)
        if not pic or p.is_absolute() or ".." in p.parts:
            raise Bad(f"Picture {pic!r} must be a path inside the package.")
        if not (source_dir / p).is_file():
            raise Bad(f"Picture {pic} is not beside the data, at {source_dir / p}.")


def spoken(text: str) -> str:
    """A line of the deck's text as words to say: no ** or ` marks."""
    return re.sub(r"\*\*|`", "", str(text or "")).strip()


def _words(text: str) -> list[str]:
    """Its words, lower case with accents taken off, for comparing."""
    plain = unicodedata.normalize("NFKD", spoken(text).lower())
    return re.findall(r"\w+", "".join(c for c in plain if not unicodedata.combining(c)))


def says(beats: list[dict], question: str) -> bool:
    """Whether a decision's own narration says its question, word for word
    (case, accents and punctuation aside), so it is not read twice."""
    asked = _words(question)
    said = _words(" ".join(b["say"] for b in beats))
    return bool(asked) and any(said[i:i + len(asked)] == asked
                               for i in range(len(said) - len(asked) + 1))


def order(deck: dict) -> list[dict]:
    """The slides in the order deck.js draws them: content and placed
    decisions, then every decision not placed, then the answers slide."""
    placed = {s["decision"] for s in deck.get("slides", []) if "decision" in s}
    out = list(deck.get("slides", []))
    out += [{"decision": d["id"]} for d in deck.get("decisions", []) if d["id"] not in placed]
    return out + ([{"answers": True}] if deck.get("decisions") else [])


def pages(deck: dict) -> list[dict]:
    """Every slide the deck draws, in its order, as the page's border moves
    through them: its opener (#go-N, the deck's own numbering), its title as
    deck.js names it, and the decision it asks (None for a content slide or
    the answers slide). The story tells over these; the border navigates
    them, so each question is a slide of its own."""
    by_id = {d["id"]: d for d in deck.get("decisions", []) if isinstance(d, dict)}
    out = []
    for n, s in enumerate(order(deck), 1):
        if "decision" in s:
            d = by_id.get(s["decision"], {})
            out.append({"opener": f"#go-{n}", "title": d.get("short") or s["decision"],
                        "asks": s["decision"]})
        elif "answers" in s:
            out.append({"opener": f"#go-{n}", "title": "Your answers", "asks": None})
        else:
            title = s.get("short") or s.get("title")
            out.append({"opener": f"#go-{n}", "title": title or "", "asks": None})
    return out


# What JARVIS asks at the end of a decision slide with no narration of its
# own, before it waits. A decision whose `say` or `beats` is its narration
# (a package run's: its script slide's) asks in its own words after its question is
# read, so nothing is added to it (package-d30a2ddeb9cb run-4: every
# reviewer heard the request to choose made twice).
ASK = {"en": "Which do you choose? Press Choose on one, or tell me.",
       "es": "¿Cuál elige? Pulse el botón de una, o dígamelo."}


def parents(deck: dict) -> dict:
    """{child decision: {"question": parent, "answers": [options that open it]}}."""
    out: dict = {}
    for d in deck.get("decisions", []):
        for o in d["options"]:
            for child in o.get("opens", []):
                out.setdefault(child, {"question": d["id"], "answers": []})["answers"].append(o["id"])
    return out


def story(deck: dict) -> dict:
    """The story JARVIS tells over the deck: one decision at a time. Each
    decision slide is explained, then asks (in its own narration, else
    JARVIS's ASK), then waits (`waits`) until
    results/decisions.json has its answer; a child question is asked only
    once its parent has an answer that opens it (`asks_when`). A
    presentation (no decisions) is told straight through."""
    decisions = deck.get("decisions", [])
    by_id = {d["id"]: d for d in decisions}
    opened = parents(deck)
    ask = ASK.get(deck.get("language", "en"), ASK["en"])
    slides = []
    for n, s in enumerate(order(deck), 1):
        go = {"click": f"#go-{n}"}
        if "decision" in s:
            d = by_id[s["decision"]]
            k = decisions.index(d) + 1
            rec = next(o for o in d["options"] if o["id"] == d["recommended"])
            # The count is said only when there are several to count.
            count = f"Decision {k} of {len(decisions)}: " if len(decisions) > 1 else ""
            question = {"say": f"{count}{spoken(d['question'])}",
                        "targets": [f"#d-{d['id']} .question"]}
            if d.get("beats") or d.get("say"):
                # Its own narration, and the question said exactly once: read
                # first only when the narration does not say it itself.
                own = ([{"say": spoken(b["say"]), "targets": list(b.get("targets") or [])}
                        for b in d["beats"]] if d.get("beats") else
                       [{"say": spoken(d["say"]),
                         "targets": [f"#d-{d['id']} .shown" if d.get("objects")
                                     else f"#opt-{d['id']}-{rec['id']}"]}])
                beats = own if says(own, d["question"]) else [question] + own
            else:
                beats = [
                    question,
                    {"say": spoken(f"I recommend {rec['name']}. {d['reason']}"),
                     "targets": [f"#d-{d['id']} .shown" if d.get("objects")
                                 else f"#opt-{d['id']}-{rec['id']}"]},
                    {"say": ask, "targets": [f"#d-{d['id']} .options"]},
                ]
            beats[0]["actions"] = [go]
            slide = {"title": d.get("short") or d["id"], "target": f"#d-{d['id']}",
                     "waits": d["id"], "beats": beats}
            if d["id"] in opened:
                slide["asks_when"] = opened[d["id"]]
            slides.append(slide)
        elif "answers" in s:
            slides.append({"title": "Your answers", "target": "#answers", "beats": [
                {"say": "Your answers are recorded here. You can change any of them, "
                        "or approve every recommended option at once.",
                 "actions": [go], "targets": ["#answer-list"]}]})
        else:
            sid = s.get("id") or f"s{n}"
            if s.get("beats"):
                beats = [dict(b) for b in s["beats"]]
                beats[0]["actions"] = [go] + list(beats[0].get("actions", []))
            else:
                beats = [{"say": spoken(s.get("say") or s["title"]), "actions": [go],
                          "targets": [f"#{sid} h2"]}]
            slides.append({"title": s.get("short") or s["title"], "target": f"#{sid}", "beats": beats})
    return {"title": deck["title"], "language": deck.get("language", "en"),
            "answers": RETURNS[0], "slides": slides}


def manifest(deck: dict) -> dict:
    # A deck with no decisions returns only his vote's record.
    voting = {"skill": "SKILL.md", "returns": RETURNS} if deck.get("decisions") \
        else {"returns": RETURNS[:1]}
    # Every deck carries his vote on the package itself (approve-package),
    # asked at the package view's Done, never as a slide of its own.
    return {"name": deck["name"], "version": deck["version"], "purpose": deck["purpose"],
            "runs": "page", "entry": "index.html", "story": "story.json", **voting,
            "vote": "approve-package"}


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(source: Path, out: Path) -> Path:
    return build_deck(read_source(source), source.parent, out)


def build_deck(deck: dict, source_dir: Path, out: Path) -> Path:
    """Build `deck` (already read, pictures beside `source_dir`) into `out`."""
    source = source_dir / "deck.json"
    check(deck, source_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name in [f for f in FIXED if deck.get("decisions") or f not in VOTING]:
        if (TEMPLATE / name).resolve() != (out / name).resolve():
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(TEMPLATE / name, out / name)
    for pic in pictures_of(deck):
        if (source.parent / pic).resolve() != (out / pic).resolve():
            (out / pic).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source.parent / pic, out / pic)
    data = json.dumps(deck, indent=1, ensure_ascii=False)
    write(out / "deck-data.js", "// The deck's slides and decisions, read by deck.js and scripts/decide.py.\n"
                                "// Made by examples/packages/decision-deck/new_deck.py. To change the deck,\n"
                                "// edit this data and run new_deck.py on this file again.\n"
                                + DATA_PREFIX + data + ";\n")
    write(out / "story.json", json.dumps(story(deck), indent=1, ensure_ascii=False) + "\n")
    write(out / "package.json", json.dumps(manifest(deck), indent=2, ensure_ascii=False) + "\n")
    return out


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__.strip().splitlines()[2])
        return 2
    source, out = Path(argv[0]).resolve(), Path(argv[1]).resolve()
    try:
        build(source, out)
    except (Bad, KeyError, ValueError, OSError) as e:
        print(f"Not built: {e}")
        return 1
    deck = read_source(source)
    target = Path(argv[2]) if len(argv) == 3 else out.parent / f"{deck['name']}-{deck['version']}.zip"
    return zip_package.main([str(out), str(target)])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
