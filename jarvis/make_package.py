"""The one way an agent makes a package and sends it to Tim.

    python -m jarvis.make_package --handoff HANDOFF.json --engine claude|codex
                                  --session ID [--project P] [--workflow ID] [--work ID]
                                  [--check-only] [--fill-assets] [--example [decisions|presentation|visuals]]
                                  [--document ID --revision REV]... [--start]
    python -m jarvis.make_package --start --handoff HANDOFF.json --session ID
                                  [--work ID | --general] [--workflow ID] [--project P]
                                  [--document ID --revision REV]...
    python -m jarvis.make_package --status JOB --session ID
    python -m jarvis.make_package --answer JOB --reply ID=TEXT [--reply ID=TEXT ...] --session ID
    python -m jarvis.make_package --amend JOB --text "CORRECTION" --session ID
    python -m jarvis.make_package --cancel JOB --session ID
    python -m jarvis.make_package --rerun JOB --session ID
    python -m jarvis.make_package --withdraw INBOX_ID --session ID

`--start` asks JARVIS for the package (package_request.py): the handoff is
sent signed with the session's own key, JARVIS checks it at once (a bad one
is refused, saying each problem), records who asked from the signature and
the job with its run (package_jobs.py), and runs it itself; the job, the
package and the run come back at once. `--status` follows it, and when the
run has asked its sender questions (waiting_on_sender) `--answer` gives the
answers and the run goes on. A run that cannot go on is in Error: `--status`
says the step, why, what was tried and what would fix it. `--amend` adds a
correction to a job that is still going (queued or running): the swarm's
participants act on it in their next turn, or, past the swarm, a fix pass of
what it affects follows; the run goes on and keeps what it made. `--rerun` asks for
the package again after a run that ended in Error or failed, with no new
answers: the next run reuses every step whose inputs are unchanged (the step
cache, step_cache.py), so it goes on from the step that stopped.

docs/making-a-package.md is the whole of how to use it. In short:

- PRESENTATION.yaml (presentation/1) is a deck: the author writes words,
  structure, pictures by path, narration and decisions, and names one of
  JARVIS's layouts for each slide (layout_spec); JARVIS lays it out in its
  own theme and proves, without a browser, that every picture is real and
  readable at every frame, the story points only at what the deck draws
  and the renderer is its own (presentation_proof). With
  `decisions` it is a decision package, else a presentation; both carry
  the standard vote (package_inbox.vote: Approve / Reject with his words),
  asked at the package view's Done, never as a slide. Got it is retired: a
  source that declares it (`understood`), or the vote itself, is refused.
  content.json decks are no longer made (JSON_DECK_RETIRED).
- FOLDER is a hand-made package (a page of its own for a working tool, an
  agent's brief or a conversation's skill). Its package.json needs only
  `purpose`; the rest is worked out from the files there. Every page
  carries the same vote, named in its package.json (`vote`) and asked at
  Done. An agent or conversation package cannot carry a vote, so it may
  not name a Work item.
- A deck is a briefing: only JARVIS's package workflow makes one, from a
  request (`--start`); the fresh author here writes none, and one it
  writes is refused (package_author.BRIEFING_BY_REQUEST; workflow.yaml
  deliver only_way_in).
- `--document ID --revision REV` is a canonical architecture document an
  agent checked with `python -m jarvis.language_document validate`: the
  package is JARVIS's projection of that exact checked revision
  (language_projection.project, the brain's publish shares it) around the
  fresh author's plain explanation, `package/UNDERSTANDING.md`. It goes on
  the document's own Work item.
  Given more than once (each --document with its --revision, in order) it
  is a view set: one package of several checked views of the same system
  on the same Work item, the first its own revision, its story walking one
  scenario through every view in turn.

The command launches a fresh author first, on the engine his package-author setting gives
(the caller's own by default, engine_choice.py). Existing source
can accompany the handoff as evidence; --check-only validates source without a model.
The command builds the author's unchanged result, then signs it and sends it to the live JARVIS as a message carrying it (POST /api/messages,
messages_api.py): on the Work item `--work` names (else his Inbox), with
words the command writes, unpacked in his package inbox (package_inbox.py), never shown and
never spoken until he asks for it. `--session` is whose key signs it and
who his answers go back to; `--workflow` names the workflow it is for.
Anything it cannot decide it refuses, saying what to change. Nothing is
delivered after any failure.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from jarvis import (data_paths, decision_package as dp, decision_stamp, env_names,
                    package_signature)

# The file each way of running needs, by its usual name: a folder holding
# exactly one of them runs that way.
USUAL_FILES = {"page": "index.html", "agent": "BRIEF.md", "conversation": "SKILL.md"}
STORY_FILE = "story.json"
DEFAULT_RETURNS = ["results/**"]
MANIFEST_FIELDS = ("name", "version", "purpose", "runs", "skill", "brief", "entry", "story",
                   "returns", "understanding", "communication")
STORY_HELPER = "/api/packages/story.js"
FIRST_VERSION = "1.0.0"

def _words(ident: str, *paragraphs: str, slot: str = "words") -> dict:
    """A text object of plain paragraphs, for the examples."""
    return {"id": ident, "type": "text", "slot": slot, "source": {"reference": "lunch-plan"},
            "paragraphs": [{"id": f"{ident}-{n}", "role": "paragraph",
                            "runs": [{"id": f"{ident}-{n}-words", "text": text, "emphasis": "normal"}]}
                           for n, text in enumerate(paragraphs, 1)]}


# The examples --example prints: presentation/1, named layouts, no pictures
# (add them as `assets`, then run --fill-assets).
PRESENTATION_EXAMPLE = {
    "version": "presentation/1", "id": "team-lunch", "title": "Team lunch moved",
    "purpose": "Tell the team where Friday's lunch is now.",
    "conclusion": "Friday's lunch is now in the office, at noon.",
    "language": "en", "requires": ["presentation-core/1"], "assets": [],
    "references": [{"id": "lunch-plan", "kind": "authored-example", "locator": "The lunch plan",
                    "revision": "1", "description": "Where and when Friday's lunch is."}],
    "slides": [
        {"id": "opening", "type": "content", "title": "Friday's lunch has moved", "layout": "opening",
         "objects": [_words("opening-words", "Friday's lunch is now in the office, at noon.",
                            "This tells the team where Friday's lunch is now: nobody has to book a table.")],
         "readingOrder": ["opening-words"],
         "narration": [{"id": "opening-cue", "focus": ["opening-words"],
                        "say": "This tells you where Friday's lunch is now. It is in the office, at noon."}],
         "notes": ""},
        {"id": "what-changed", "type": "content", "title": "What changed", "layout": "title-and-body",
         "objects": [_words("changes", "Food is brought in.", "Nobody has to book a table.", slot="body")],
         "readingOrder": ["changes"],
         "narration": [{"id": "changes-cue", "focus": ["changes"], "say": "Food is brought in."}],
         "notes": ""},
    ],
    "decisions": [],
}
EXAMPLE = {**PRESENTATION_EXAMPLE, "id": "team-lunch-choice", "title": "Team lunch",
           "slides": [*PRESENTATION_EXAMPLE["slides"], {"id": "where", "type": "decision", "decision": "where-to-eat"}],
           "decisions": [{"id": "where-to-eat", "question": "Where do we eat on Friday?",
                          "options": [{"id": "office", "name": "In the office", "says": "Food is brought in."},
                                      {"id": "restaurant", "name": "A restaurant", "says": "A short walk away."}],
                          "recommended": "office", "reason": "Nobody has to book a table.",
                          "text_only": "Both places are familiar to everyone, so a picture adds nothing."}]}

# A deck that shows what can be shown (make_package --example visuals): the
# bottom line as a callout, a sequence as numbered steps, the key numbers as
# figures, numbers as a chart and a table drawn from one dataset, each with
# its source, and diagrams (a flow, a hierarchy, a cycle and a timeline)
# JARVIS lays out; the author turns dry text into these, never long
# paragraphs.
_LUNCH = {"reference": "lunch-survey"}
VISUALS_EXAMPLE = {
    "version": "presentation/1", "id": "team-lunch-numbers", "title": "Where the team eats",
    "purpose": "Show where the team eats on Fridays and what each place costs.",
    "conclusion": "The office lunch costs least and every team member can come.",
    "language": "en", "requires": ["presentation-core/1"], "assets": [],
    "references": [{"id": "lunch-survey", "kind": "authored-example", "locator": "The lunch survey",
                    "revision": "1", "description": "Each place's cost per person, the walk and the "
                                                     "team's votes, from the team's survey."}],
    "datasets": [{"id": "places", "source": _LUNCH,
                  "columns": [{"id": "place", "label": "Place", "type": "text"},
                              {"id": "cost", "label": "Cost a person", "type": "number", "units": "€"},
                              {"id": "walk", "label": "Walk", "type": "number", "units": "min"},
                              {"id": "votes", "label": "Votes", "type": "number"}],
                  "rows": [{"id": ident, "values": {"place": place, "cost": cost, "walk": walk,
                                                    "votes": votes}}
                           for ident, place, cost, walk, votes in (
                               ("office", "Office", 9, 0, 7), ("cafe", "Café", 14, 5, 4),
                               ("bistro", "Bistro", 22, 12, 2))]}],
    "slides": [
        {"id": "opening", "type": "content", "title": "The office lunch costs least",
         "layout": "opening",
         "objects": [{"id": "opening-callout", "type": "callout", "slot": "words", "source": _LUNCH,
                      "label": "Bottom line",
                      "says": "Lunch in the office costs 9 € a person, and all seven votes it got "
                              "were from people who cannot walk far."}],
         "readingOrder": ["opening-callout"],
         "narration": [{"id": "opening-cue", "focus": ["opening-callout"],
                        "say": "The office lunch costs least, and everyone can come."}],
         "notes": ""},
        {"id": "how", "type": "content", "title": "How Friday's lunch works", "layout": "title-and-body",
         "objects": [{"id": "how-steps", "type": "steps", "slot": "body", "source": _LUNCH,
                      "items": [{"id": "how-order", "title": "Order by Thursday noon",
                                 "says": "Each person picks a dish on the team list."},
                                {"id": "how-deliver", "title": "Food arrives at 12:00"},
                                {"id": "how-pay", "title": "The team budget pays",
                                 "says": "Nobody pays at the table."}]}],
         "readingOrder": ["how-steps"],
         "narration": [{"id": "how-cue", "focus": ["how-order"],
                        "say": "Order by Thursday noon; the food arrives at twelve, paid for."}],
         "notes": ""},
        {"id": "costs", "type": "content", "title": "What each place costs", "layout": "two-pictures",
         "objects": [{"id": "cost-figures", "type": "figures", "slot": "first", "source": _LUNCH,
                      "items": [{"id": "office-cost", "value": "9 €", "label": "a person, office"},
                                {"id": "bistro-cost", "value": "22 €", "label": "a person, bistro"}]},
                     {"id": "cost-chart", "type": "chart", "slot": "second", "source": _LUNCH,
                      "kind": "bar", "data": {"dataset": "places"}, "x": "place", "y": ["cost"],
                      "alt": "Cost a person at each place"}],
         "readingOrder": ["cost-figures", "cost-chart"],
         "narration": [{"id": "costs-cue", "focus": ["office-cost", "cost-chart-office-cost"],
                        "say": "The office is nine euros a person; the bistro twenty-two."}],
         "notes": ""},
        {"id": "voting", "type": "content", "title": "How the team voted", "layout": "table",
         "objects": [{"id": "vote-table", "type": "table", "slot": "table", "source": _LUNCH,
                      "alt": "Each place's votes, walk and cost", "rowHeads": True,
                      "data": {"dataset": "places", "sort": {"column": "votes", "order": "descending"}},
                      "columns": ["place", "votes", "walk", "cost"]}],
         "readingOrder": ["vote-table"],
         "narration": [{"id": "voting-cue", "focus": ["vote-table-office-votes"],
                        "say": "The office got seven of the thirteen votes."}],
         "notes": ""},
        # Diagrams: the author names the kind and fills nodes, links and
        # groups with words; JARVIS lays them out, sizes and colours them.
        {"id": "ordering", "type": "content", "title": "How an order goes through", "layout": "title-and-body",
         "objects": [{"id": "order-flow", "type": "diagram", "slot": "body", "source": _LUNCH, "kind": "flow",
                      "alt": "An order from the team list to the table",
                      "nodes": [{"id": "pick", "label": "Pick a dish", "shape": "pill"},
                                {"id": "in-time", "label": "In time?", "shape": "diamond",
                                 "tone": "warn"},
                                {"id": "cook", "label": "The kitchen cooks", "shape": "rounded"},
                                {"id": "late", "label": "Next week", "tone": "muted"},
                                {"id": "served", "label": "Served at 12:00", "tone": "good"}],
                      "links": [{"id": "pick-check", "from": "pick", "to": "in-time"},
                                {"id": "check-cook", "from": "in-time", "to": "cook", "label": "yes"},
                                {"id": "check-late", "from": "in-time", "to": "late", "label": "no",
                                 "style": "dashed"},
                                {"id": "cook-served", "from": "cook", "to": "served"}]}],
         "readingOrder": ["order-flow"],
         "narration": [{"id": "ordering-cue", "focus": ["in-time", "check-late"],
                        "say": "An order made after Thursday noon is not in time, and waits for the next week."}],
         "notes": ""},
        {"id": "who", "type": "content", "title": "Who looks after lunch", "layout": "picture-and-words",
         "objects": [{**_words("who-words", "One person answers for each part."), "source": _LUNCH},
                     {"id": "who-tree", "type": "diagram", "slot": "picture", "source": _LUNCH,
                      "kind": "hierarchy", "alt": "Who answers to whom for lunch",
                      "nodes": [{"id": "manager", "label": "Office manager", "tone": "accent"},
                                {"id": "orders", "label": "Orders"}, {"id": "budget", "label": "Budget"},
                                {"id": "kitchen", "label": "Kitchen", "shape": "rounded"}],
                      "links": [{"id": "to-orders", "from": "manager", "to": "orders"},
                                {"id": "to-budget", "from": "manager", "to": "budget"},
                                {"id": "to-kitchen", "from": "orders", "to": "kitchen"}]}],
         "readingOrder": ["who-words", "who-tree"],
         "narration": [{"id": "who-cue", "focus": ["manager"],
                        "say": "The office manager answers for orders and the budget."}],
         "notes": ""},
        {"id": "week", "type": "content", "title": "Every week", "layout": "two-pictures",
         "objects": [{"id": "week-cycle", "type": "diagram", "slot": "first", "source": _LUNCH,
                      "kind": "cycle", "alt": "The weekly round of lunch",
                      "nodes": [{"id": "vote", "label": "Vote"}, {"id": "order", "label": "Order"},
                                {"id": "eat", "label": "Eat", "tone": "good"},
                                {"id": "review", "label": "Review"}],
                      "links": [{"id": "vote-order", "from": "vote", "to": "order"},
                                {"id": "order-eat", "from": "order", "to": "eat"},
                                {"id": "eat-review", "from": "eat", "to": "review"},
                                {"id": "review-vote", "from": "review", "to": "vote"}]},
                     {"id": "week-days", "type": "diagram", "slot": "second", "source": _LUNCH,
                      "kind": "timeline", "alt": "The days of the lunch week",
                      "nodes": [{"id": "menu", "label": "Menu out", "when": "Monday"},
                                {"id": "close", "label": "Orders close", "when": "Thursday"},
                                {"id": "lunch", "label": "Lunch", "when": "Friday", "tone": "good"}],
                      "groups": [{"id": "ordering-days", "label": "Ordering", "nodes": ["menu", "close"]}]}],
         "readingOrder": ["week-cycle", "week-days"],
         "narration": [{"id": "week-cue", "focus": ["review-vote", "close"],
                        "say": "Each week ends in a review, and orders close on Thursday."}],
         "notes": ""},
    ],
    "decisions": [],
}

# What a checked architecture document's package is called (make_package --document).
ARCHITECTURE_KIND = "architecture package"

# What the command prints once JARVIS has taken the package.
ARRIVED_AS = "Sent to Tim as message {message}, carrying it; in his package inbox as {inbox_id}"


@dataclass(frozen=True)
class Made:
    """A built package, ready to check: its zip, its title, and how it runs."""
    archive: Path
    title: str
    kind: str            # "decision package", "presentation" or "<runs> package"
    deck: dict | None    # a deck's full data; None for a folder


# -- versions ---------------------------------------------------------------------------

def next_version(name: str) -> str:
    """One past the highest version of `name` already in the live JARVIS, so
    a package sent again is a new package, opened by its name as the newest;
    1.0.0 for the first."""
    from jarvis import work_packages
    versions = [p.manifest.version for p in work_packages.every() if p.manifest.name == name]
    if not versions:
        return FIRST_VERSION
    top = max(versions, key=work_packages.version_key)
    head, _, last = top.rpartition(".")
    return f"{head}.{int(last) + 1}" if last.isdigit() and head else f"{top}.1"


# -- a deck -----------------------------------------------------------------------------

def deck_of(content: Path) -> dict:
    """The deck in full form, its version worked out when not given, or
    Refused with every problem."""
    from jarvis import package_inbox
    return prepare_deck(dp.read(content), content.parent)


def prepare_deck(raw: dict, source_dir: Path) -> dict:
    """Shared briefing, decision and understanding policy for every deck language."""
    refuse_vote_ids(raw.get("decisions") if isinstance(raw, dict) else None)
    # Every deck carries his vote on the package itself, asked at the
    # package view's Done (package_inbox.carries_vote), never as a slide.
    deck = dp.expand(raw)
    if "version" not in raw and dp._text(deck.get("name")).strip():
        deck["version"] = next_version(deck["name"])
    problems = dp.problems_of(deck, source_dir)
    if not problems:
        problems += dp.story_problems(deck)
    if not problems:
        from jarvis.package_understanding import validate_deck_inputs
        try:
            validate_deck_inputs(deck, dp.builder(), source_dir)
        except ValueError as error:
            problems.append(str(error))
    if problems:
        raise dp.Refused(problems)
    return deck


def refuse_vote_ids(asked, what: str = "decision") -> None:
    """Refused when a source declares the vote itself: Got it is retired
    (`understood`, which no package ever asks again), and the standard vote
    (`approve-package`) is the command's to add, in a deck. `asked` is a
    list of decisions or slides; their `id`, or a slide's `waits` (a story
    the factory composed ends with the standard vote, so a slide may wait
    on it)."""
    from jarvis import package_inbox
    for item in asked or []:
        if not isinstance(item, dict):
            continue
        ident = item.get("id") if what == "decision" else item.get("waits")
        if ident == package_inbox.LEGACY_VOTE_ID:
            raise dp.Refused([f"A {what} asks {package_inbox.LEGACY_VOTE_ID!r}, Got it, which is retired: no package "
                              f"asks it again. Leave it out; the command ends every package "
                              f"with the standard vote, Approve or Reject."])
        if ident == package_inbox.VOTE_ID and what == "decision":
            raise dp.Refused([f"A {what} asks {package_inbox.VOTE_ID!r}, the standard vote, which the command "
                              f"adds itself. Leave it out."])


def built_language() -> str:
    """The language in force as it is built: JARVIS's saved choice
    (language_setting.saved), for a deck or a new story that names none."""
    from jarvis import language_setting
    return language_setting.saved()


def deck_kind(deck: dict) -> str:
    """A presentation asks only the standard vote; a decision package more."""
    from jarvis import package_inbox
    asked = [d.get("id") for d in deck.get("decisions") or [] if isinstance(d, dict)]
    return "presentation" if asked in ([], [package_inbox.VOTE_ID]) else "decision package"


def make_deck(content: Path, out: Path) -> Made:
    deck = deck_of(content)
    return Made(dp.build(content, out, deck), deck["title"], deck_kind(deck), deck)


def is_presentation(source: Path) -> bool:
    return source.is_file() and source.suffix.lower() in {".yaml", ".yml"}


def make_presentation(source: Path, out: Path) -> Made:
    from jarvis.presentation import compile_deck
    from jarvis.presentation_source import DeckCompileError
    try:
        compiled = compile_deck(source, out / "compiled")
    except DeckCompileError as error:
        raise dp.Refused([str(error)]) from None
    deck = dp.read(compiled.package_source / "deck-data.js")
    archive = out / f"{deck['name']}-{deck['version']}.zip"
    dp.archive_deck(compiled.package_source, archive)
    return Made(archive, deck["title"], deck_kind(deck), deck)


# -- a folder ---------------------------------------------------------------------------

def _zipper():
    """examples/packages/zip_package.py, the zip step every package shares."""
    path = data_paths.SOURCE_ROOT / "examples" / "packages" / "zip_package.py"
    spec = importlib.util.spec_from_file_location("zip_package", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest_of(folder: Path) -> dict:
    """The folder's package.json in full, everything but `purpose` worked
    out from the files there, or Refused with every problem."""
    path = folder / "package.json"
    try:
        given = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError) as e:
        raise dp.Refused([f"{path} is not readable JSON: {e}"])
    if not isinstance(given, dict):
        raise dp.Refused([f"{path} must be one JSON object."])
    problems = dp.unknown_fields("package.json", given, "package.json", MANIFEST_FIELDS)
    manifest = dict(given)
    try:
        from jarvis.language_projection import folder_gate
        folder_gate(folder, manifest.get("communication"))
    except (ValueError, OSError) as error:
        problems.append(f"Architecture publication refused: {error}")
    if not dp._text(manifest.get("purpose")).strip():
        problems.append(f"{path} needs a purpose: one sentence saying what the package does "
                        f"and why. It is the one field that cannot be worked out.")
    present = [runs for runs, name in USUAL_FILES.items() if (folder / name).is_file()]
    runs = manifest.get("runs")
    if runs is None:
        named = [runs for runs, field in (("page", "entry"), ("agent", "brief"),
                                          ("conversation", "skill")) if field in manifest]
        choices = named or present
        if len(choices) == 1:
            runs = choices[0]
        elif not choices:
            problems.append(f"{folder} has none of {', '.join(USUAL_FILES.values())}, so how "
                            f"it runs cannot be told: add the page, the brief or the skill.")
        else:
            problems.append(f"{folder} could run as {' or '.join(choices)}; say which in "
                            f"package.json's runs.")
    elif runs not in USUAL_FILES:
        problems.append(f"package.json's runs is {runs!r}; it is one of "
                        f"{', '.join(USUAL_FILES)}.")
        runs = None
    if runs:
        field = {"page": "entry", "agent": "brief", "conversation": "skill"}[runs]
        manifest["runs"] = runs
        manifest.setdefault(field, USUAL_FILES[runs])
        if runs == "page" and "story" not in manifest and (folder / STORY_FILE).is_file():
            manifest["story"] = STORY_FILE
    manifest.setdefault("name", dp.slug(folder.name, "package"))
    manifest.setdefault("returns", DEFAULT_RETURNS)
    for key in ("skill", "brief", "entry", "story"):
        named = manifest.get(key)
        if named and not (folder / str(named)).is_file():
            problems.append(f"package.json's {key} is {named!r}, which is not in {folder}.")
    entry = folder / str(manifest.get("entry") or "")
    if runs == "page" and entry.is_file():
        page = entry.read_text(encoding="utf-8", errors="replace")
        if re.search(r"""type\s*=\s*["']?module""", page):
            problems.append(f"{entry.name} loads a script as a module, which the package frame "
                            f"cannot run: use ordinary <script src> tags.")
        # An architecture package's page is the kit's own render, checked
        # byte for byte; its projection refuses a story that points at it
        # while that page cannot load the helper (language_projection.project).
        communication = manifest.get("communication")
        architecture = isinstance(communication, dict) and communication.get("kind") == "architecture"
        if manifest.get("story") and STORY_HELPER not in page and not architecture:
            problems.append(f"{entry.name} does not load the story helper, so the story points "
                            f"at nothing: add <script src=\"{STORY_HELPER}\"></script>.")
    if not problems:
        from jarvis import package_understanding
        try:
            coverage = package_understanding.declaration(manifest.get("understanding"))
            if runs == "page" and coverage and not manifest.get("brief"):
                manifest["brief"] = next(iter(coverage.values()))
            package_understanding.validate(folder, manifest, _zipper().files(folder))
        except ValueError as error:
            problems.append(str(error))
    if problems:
        raise dp.Refused(problems)
    if "version" not in manifest:
        manifest["version"] = next_version(manifest["name"])
    return manifest


def _with_vote(built: Path, manifest: dict) -> None:
    """Every page carries the standard vote, asked at the package view's
    Done and never as a slide: package.json names it (`vote`), and its
    answer is kept with the page's other answers (its story's answers
    file, else results/decisions.json), which it returns."""
    from jarvis import package_inbox, package_story
    named = manifest.get("story")
    path = built / (named or STORY_FILE)
    try:
        given = json.loads(path.read_text(encoding="utf-8")) if named else None
        parsed = package_story.parse(path.read_bytes()) if named else None
        refuse_vote_ids((given or {}).get("slides") if isinstance(given, dict) else None,
                        "slide")
    except (OSError, ValueError, package_story.StoryError) as e:
        raise dp.Refused([f"Its story cannot be read: {e}"])
    # A story the factory composed (an architecture package's,
    # package_story.compose) ends with his one vote: the standard one, or
    # his approval of the design in its place. That slide asks it, so the
    # package names no second vote at Done.
    if parsed is not None and parsed.slides and parsed.slides[-1].waits in (
            *package_inbox.VOTE_IDS, package_inbox.APPROVAL_ID):
        return
    manifest["vote"] = package_inbox.VOTE_ID
    answers = parsed.answers if parsed is not None and parsed.answers else \
        package_inbox.STORY_ANSWERS
    if DEFAULT_RETURNS[0] not in manifest.get("returns", []) and \
            answers not in manifest.get("returns", []):
        manifest["returns"] = [*manifest.get("returns", []), answers]


def make_folder(folder: Path, out: Path) -> Made:
    """Copy the folder with its package.json in full, zip it, and read the
    zip back the way the receiver does: the zip's path."""
    from jarvis import bundle_archive, work_packages
    if all((folder / mark).is_file() for mark in decision_stamp.MARKS):
        raise dp.Refused([f"{folder} is a decision deck ({', '.join(decision_stamp.MARKS)}). "
                          f"A deck is made from its content file, never from a folder: give "
                          f"the command the deck's JSON."])
    manifest = manifest_of(folder)
    zipper = _zipper()
    built = out / manifest["name"]
    shutil.rmtree(built, ignore_errors=True)
    shutil.copytree(folder, built, symlinks=True,
                    ignore=shutil.ignore_patterns(*zipper.LEFT_OUT))
    if manifest["runs"] == "page":
        _with_vote(built, manifest)
    (built / "package.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False)
                                        + "\n", encoding="utf-8")
    from jarvis import package_understanding
    try:
        package_understanding.validate(built, manifest, zipper.files(built))
    except ValueError as error:
        raise dp.Refused([str(error)]) from None
    archive = out / f"{manifest['name']}-{manifest['version']}.zip"
    if zipper.main([str(built), str(archive)]) != 0:
        raise dp.Refused([f"It could not be zipped from {built}."])
    try:
        with bundle_archive.open_archive(archive) as z:
            recognised = work_packages.recognise(z, bundle_archive.list_members(z))
    except bundle_archive.ArchiveError as e:
        raise dp.Refused([f"JARVIS would refuse the zip: {e}"])
    if recognised.manifest is None:
        raise dp.Refused([f"JARVIS would not open it as a package: {recognised.reason}"])
    title = manifest["name"].replace("-", " ")
    return Made(archive, title, f"{manifest['runs']} package", None)


# -- an architecture document ------------------------------------------------------------

@dataclass(frozen=True)
class Explanation:
    """A fresh author's explanation of an architecture document: its
    UNDERSTANDING.md and, when it wrote one, its story's bytes."""
    markdown: bytes
    story: bytes | None


def _plain_files(source: Path) -> dict[str, Path]:
    """Every plain file of the folder `source`, by `<folder name>/<path>`,
    macOS metadata left out; a link, or anything that is not a plain file,
    is refused (ValueError)."""
    import os
    from jarvis import bundle_archive
    if source.is_symlink():
        raise ValueError(f"{source} is a link.")
    if not source.is_dir():
        return {source.name: source} if source.is_file() else {}
    left_out = {bundle_archive.METADATA_FILE, bundle_archive.METADATA_FOLDER}
    found: dict[str, Path] = {}
    for root, dirs, names in os.walk(source, followlinks=False):
        here = Path(root)
        for d in list(dirs):
            if (here / d).is_symlink():
                raise ValueError(f"{here / d} is a link.")
        dirs[:] = sorted(d for d in dirs if d not in left_out)
        for name in sorted(names):
            path = here / name
            if name in left_out:
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"{path} is not a plain file.")
            found[f"{source.name}/{path.relative_to(source).as_posix()}"] = path
    return found


def understanding_in(source: Path, views: tuple[str, ...] = ()) -> Explanation:
    """The fresh author's explanation of an architecture document: a folder
    holding UNDERSTANDING.md, readable author Markdown within 1 MiB, and
    optionally story.json, a story read strictly (package_story.authored)
    that composes with the standard vote (package_story.compose), and
    nothing else (JARVIS projects the checked revision around them); or
    Refused. `views` are the documents it explains, in order: for a view
    set the story is required and walks one scenario through every view
    (package_story.walk_problem)."""
    from jarvis import language_kit, language_projection, package_story, package_understanding
    member = language_projection.MEMBER
    try:
        files = _plain_files(source)
    except ValueError as e:
        raise dp.Refused([str(e)]) from None
    allowed = {f"{source.name}/{member}", f"{source.name}/{STORY_FILE}"}
    if not source.is_dir() or f"{source.name}/{member}" not in files or set(files) - allowed:
        raise dp.Refused([f"An architecture document's explanation is a folder holding only "
                          f"{member} and, optionally, {STORY_FILE}; {source} holds "
                          f"{', '.join(sorted(files)) or 'nothing'}."])
    try:
        package_understanding.markdown_text(source, member)
    except ValueError as e:
        raise dp.Refused([str(e)]) from None
    body = (source / member).read_bytes()
    if len(body) > language_kit.MAX_SOURCE_BYTES:
        raise dp.Refused([f"{member} must fit within 1 MiB."])
    story = None
    if f"{source.name}/{STORY_FILE}" in files:
        story = (source / STORY_FILE).read_bytes()
        try:
            authored = package_story.authored(story)
            package_story.compose(authored, authored.get("language") or built_language())
        except package_story.StoryError as e:
            raise dp.Refused([f"{STORY_FILE}: {e}"]) from None
    walked = package_story.walk_problem(authored if story is not None else None, views)
    if walked:
        raise dp.Refused([f"{STORY_FILE}: {walked}"])
    return Explanation(body, story)


def document_of(document_id: str, revision: str, base: str,
                signer: tuple[Path, str]) -> dict:
    """The exact checked revision named, as the JARVIS at `base` holds it,
    or Refused saying why it cannot be packaged. Read over its signed route
    (retrieve, then render with its source revision), as the agent's own
    language_document command reads it: the records live in JARVIS's
    engine, which this process need not reach."""
    from jarvis import language_document

    def post(body: dict) -> dict:
        return dp.post(base.rstrip("/") + language_document.ROUTE, "", body,
                       timeout=language_document.TIMEOUT_SEC, signer=signer)

    def whole(operation: str, arguments: dict) -> dict:
        envelope = language_document.call(post, operation, arguments)
        if not envelope.get("ok"):
            raise ValueError((envelope.get("error") or {}).get("cause") or envelope)
        return envelope["result"]
    try:
        found = whole("retrieve", {"document_id": document_id, "revision": revision})
        return whole("render", {"document_id": document_id, "revision": revision,
                                "source_revision": found["source_revision"]})
    except (ValueError, OSError, KeyError, SystemExit) as e:
        raise dp.Refused([f"Document {document_id} revision {revision} cannot be packaged: "
                          f"{e}"]) from None


def document_evidence(envelope: dict, out: Path, name: str = "document") -> Path:
    """The checked revision as its fresh author reads it, in `out`/`name`:
    the YAML, its rendered page, its check and document.json (identity,
    provenance and coverage)."""
    folder = out / name
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name, copied in (("source", "source.yaml"), ("view", "view.html"), ("check", "check.json")):
        shutil.copyfile(envelope["references"][name], folder / copied)
    keys = ("document_id", "revision", "source_revision", "parent_revision", "work_id",
            "language", "kit_digest")
    (folder / "document.json").write_text(json.dumps(
        {**{k: envelope[k] for k in keys},
         **{k: envelope["metadata"].get(k) for k in ("title", "author", "scope_revision",
                                                      "coverage", "declarations", "evidence")}},
        indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return folder


def make_architecture(envelope: dict, source: Path, out: Path, purpose: str,
                      approval: bool = False, more: tuple[dict, ...] = ()) -> Made:
    """JARVIS's projection of the checked revision (language_projection.project,
    as the brain's publish) around the fresh author's explanation and story,
    stating the handoff's `purpose` and, when the handoff asks for it
    (`approval`), asking his approval of this exact revision, built and
    read back as any folder package (make_folder). With `more`, further
    checked revisions, it is a view set and his approval is of the set."""
    from jarvis import language_projection
    explained = understanding_in(source, tuple(e["document_id"] for e in (envelope, *more)))
    folder = Path(tempfile.mkdtemp(prefix="projection-", dir=out)) / "architecture"
    try:
        language_projection.project(envelope, folder, explained.markdown, explained.story,
                                    purpose, built_language(), approval, more)
    except (ValueError, OSError) as e:
        raise dp.Refused([f"The checked revision cannot be projected: {e}"]) from None
    made = make_folder(folder, out)
    return Made(made.archive, envelope["metadata"]["title"], ARCHITECTURE_KIND, None)


# -- signing --------------------------------------------------------------------------

def sign(archive: Path, signer: tuple[Path, str], session: str,
         statements: tuple[str, ...] = (), work_key: dict | None = None) -> None:
    """Sign the zip in place with the session's own key (package_signature)."""
    package_signature.sign(archive, archive, signer[0], signer[1], session, statements,
                           work_key)


def add_work_key(archive: Path, work_id: str) -> dict:
    """Make a key pair for one Work item and put its private half in the
    package at .jarvis/work-key, for whoever works in it: the grant the
    signature carries. Only an agent package gets one: a package Tim
    answers needs none."""
    from jarvis import agent_keys
    with tempfile.TemporaryDirectory(prefix="jarvis-work-key-") as folder:
        private, public = agent_keys.make_pair(Path(folder) / "key", f"jarvis-work {work_id}",
                                               name=agent_keys.WORK_KEY[1])
        package_signature.add_files(archive, {
            "/".join(agent_keys.WORK_KEY): private.read_bytes(),
            "/".join(agent_keys.WORK_KEY) + ".pub": (public + "\n").encode()})
    return {"public_key": public, "work": work_id}


# -- a presentation's pictures --------------------------------------------------------

def fill_assets(source: Path) -> list[str]:
    """Write each asset's SHA-256, kind and size into presentation.yaml from
    its file, proven (picture_proof); the lines it changed. The file is
    written back as YAML, so comments in it are not kept."""
    import hashlib
    import yaml
    from jarvis import picture_proof
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    changed, problems = [], []
    for asset in (data or {}).get("assets") or []:
        path = source.parent / str(asset.get("path", ""))
        try:
            picture = picture_proof.prove(path)
        except picture_proof.PictureProblem as error:
            problems.append(f"Asset {asset.get('id')} ({asset.get('path')}): {error}.")
            continue
        found = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "mime": picture.mime,
                 "width": picture.width, "height": picture.height}
        if any(asset.get(k) != v for k, v in found.items()):
            asset.update(found)
            changed.append(f"{asset.get('id')}: {picture.width:g} x {picture.height:g} {picture.mime}")
    if problems:
        raise dp.Refused(problems)
    if changed:
        source.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100),
                          encoding="utf-8")
    return changed


# -- what is refused -----------------------------------------------------------------

JSON_DECK_RETIRED = ("A deck is written as presentation.yaml (presentation/1): JARVIS lays it out "
                     "and proves it. content.json decks are no longer made; "
                     "python -m jarvis.make_package --example presentation prints one to start from.")


def refuse_json_deck(source: Path) -> None:
    """content.json is no deck source any more (presentation.yaml is the one)."""
    if source.is_file() and not is_presentation(source):
        raise dp.Refused([JSON_DECK_RETIRED])


# -- the command -----------------------------------------------------------------------

WITHDRAW_ROUTE = "/api/packages/inbox/{inbox_id}/withdraw"


def withdraw(inbox_id: str, session: str, base: str = dp.LIVE) -> int:
    """Take back a package this session sent, while it is open (Tim's rule,
    sender-withdraws): signed with the session's own key, which JARVIS
    checks is the key of the session that sent it."""
    from jarvis import agent_keys
    signer = agent_keys.signer_for(session) if session else None
    if signer is None:
        print("Not withdrawn: give --session <your session id>, the session that sent it, "
              "once Tim has switched your agent on.")
        return 1
    url = base.rstrip("/") + WITHDRAW_ROUTE.format(inbox_id=urllib.parse.quote(inbox_id, safe=""))
    try:
        answer = dp.post(url, "", {}, signer=signer)
    except OSError as e:
        print(f"Not withdrawn: {e}")
        return 1
    print(f"Withdrawn: {answer['inbox']['id']} has left his Inbox; anything waiting on it "
          f"has ended and nothing went back to you.")
    return 0


def _job_command(parser, args) -> int:
    """--start, --status, --answer, --amend, --rerun and --cancel: the sender's calls to JARVIS
    (package_request.py), signed with the session's own key, as the agent
    MCP server's tools make them, printed as JSON."""
    from jarvis import package_request
    session = args.session or env_names.read("JARVIS_AGENT_SESSION").strip()
    if not session:
        parser.error("give --session <your session id>: the request is signed with its key")
    try:
        if args.status:
            result = package_request.status(args.status, session=session)
        elif args.rerun:
            result = package_request.rerun(args.rerun, session=session)
        elif args.cancel:
            result = package_request.cancel(args.cancel, session=session)
        elif args.amend:
            if not args.text.strip():
                parser.error("--amend takes --text \"<the correction>\"")
            result = package_request.amend(args.amend, args.text, session=session)
        elif args.answer:
            answers = {}
            for reply in args.reply:
                key, eq, text = reply.partition("=")
                if not eq:
                    parser.error("--reply takes ID=TEXT")
                answers[key.strip()] = text
            result = package_request.answer(args.answer, answers, session=session)
        else:
            if args.handoff is None:
                parser.error("--start needs --handoff")
            if len(args.document) != len(args.revision):
                parser.error("--document and --revision go together")
            result = package_request.start(
                args.handoff, session=session, work=args.work, general=args.general,
                engine=args.engine or "", project=args.project, workflow=args.workflow,
                source=str(args.source.resolve()) if args.source else "",
                documents=tuple(zip(args.document, args.revision)))
    except package_request.Refused as refused:
        print("Refused:")
        for line in refused.problems:
            print(f"  - {line}")
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None, prog: str = "python -m jarvis.make_package") -> int:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Make a package, check it, and deliver it to Tim's JARVIS. "
                    "docs/making-a-package.md has everything.")
    parser.add_argument("source", type=Path, nargs="?",
                        help="existing source to validate with --check-only or give the fresh author as evidence")
    parser.add_argument("--handoff", type=Path,
                        help="JSON: the handoff in its one form (package_request.py: "
                             "sender_answers, questions, typed evidence)")
    parser.add_argument("--engine", choices=("claude", "codex"), help="the originating session’s own engine")
    parser.add_argument("--example", nargs="?", const="decisions",
                        choices=("decisions", "presentation", "visuals"),
                        help="print a minimal deck to start from, and stop")
    parser.add_argument("--check-only", action="store_true",
                        help="check the content and stop: nothing is built or delivered")
    parser.add_argument("--fill-assets", action="store_true",
                        help="write each asset's SHA-256, kind and size into presentation.yaml, and stop")
    parser.add_argument("--project", default=Path.cwd().name,
                        help="the project asking (default: this folder's name)")
    parser.add_argument("--session", default="",
                        help="the session asking: his answers come back to it as a message")
    parser.add_argument("--workflow", default="",
                        help="the workflow it is for: it waits on his answers, which come "
                             "back as its decisions")
    parser.add_argument("--work", default="",
                        help="the work item it is for: it is a message in that item's "
                             "Messages tab (required while you have a piece on an open item)")
    parser.add_argument("--general", action="store_true",
                        help="it is for no work item: it goes to his Inbox even while you "
                             "have a piece on an open item")
    parser.add_argument("--out", type=Path, default=None,
                        help="where the package, its zip and the author's source and briefing go "
                             "(default: a new temporary folder)")
    parser.add_argument("--document", action="append", default=[],
                        help="a canonical architecture document (python -m "
                             "jarvis.language_document validate): the package is JARVIS's "
                             "projection of its checked --revision, explained by the fresh "
                             "author; give it again (each with its --revision) for a view "
                             "set, several checked views of one system")
    parser.add_argument("--revision", action="append", default=[],
                        help="the exact checked revision of the --document before it")
    parser.add_argument("--withdraw", default="", metavar="INBOX_ID",
                        help="take back a package this session sent that is still open (its "
                             "inbox id, as delivery printed it): it leaves his Inbox, what "
                             "waited on it ends, and nothing else is made or sent")
    parser.add_argument("--start", action="store_true",
                        help="ask JARVIS for the package: it checks the handoff at once, runs "
                             "the job itself and prints its id; follow it with --status")
    parser.add_argument("--status", metavar="JOB", default="",
                        help="print a package job's record (its state, its questions, its Error)")
    parser.add_argument("--answer", metavar="JOB", default="",
                        help="answer a package job's questions with --reply ID=TEXT; the run "
                             "goes on")
    parser.add_argument("--rerun", metavar="JOB", default="",
                        help="ask for the package again after this run ended in Error or "
                             "failed: the next run goes on from the step that failed, "
                             "reusing what this run kept")
    parser.add_argument("--amend", metavar="JOB", default="",
                        help="add a correction (--text) to a package job that is still going: "
                             "the swarm acts on it in its next turn, or a fix pass follows; "
                             "the run keeps everything it made")
    parser.add_argument("--text", default="", help="the correction --amend adds")
    parser.add_argument("--cancel", metavar="JOB", default="",
                        help="call off a package job that is queued, running or waiting on "
                             "you, when the package is no longer wanted: it ends cancelled, "
                             "never in Error, and nothing reaches the user")
    parser.add_argument("--reply", action="append", default=[], metavar="ID=TEXT",
                        help="one answer to --answer's job, by the question's id")
    parser.add_argument("--deliver-to", default=dp.LIVE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.withdraw:
        return withdraw(args.withdraw, args.session, args.deliver_to)
    if args.status or args.answer or args.rerun or args.amend or args.cancel or args.start:
        return _job_command(parser, args)
    if len(args.document) != len(args.revision):
        parser.error("--document and --revision go together")
    if len(set(args.document)) != len(args.document):
        parser.error("a view set holds each --document once")
    views = tuple(zip(args.document, args.revision))
    if args.work and args.general:
        parser.error("a package is for one work item (--work) or for none (--general), not both")

    if args.example:
        import yaml
        shown = {"decisions": EXAMPLE, "presentation": PRESENTATION_EXAMPLE,
                 "visuals": VISUALS_EXAMPLE}[args.example]
        print(yaml.safe_dump(shown, sort_keys=False, allow_unicode=True, width=100), end="")
        return 0
    if args.source is None and (args.check_only or args.fill_assets or args.handoff is None):
        parser.error("give source for --check-only or --fill-assets, or --handoff for creation")
    source = args.source.resolve() if args.source else None
    if source is not None and not source.exists():
        print(f"There is nothing at {source}.")
        return 1
    built = False
    signer = None
    from jarvis import package_author
    try:
        if args.fill_assets:
            if not is_presentation(source):
                raise dp.Refused(["--fill-assets fills a presentation.yaml's assets."])
            changed = fill_assets(source)
            print("Filled: " + "; ".join(changed) if changed else "Every asset was already right.")
            return 0
        if args.check_only and args.document:
            # The author's own check of its explanation; the factory projects
            # and checks the revision around it once the author is done.
            explained = understanding_in(source, tuple(args.document))
            told = f" and {source.name}/{STORY_FILE}" if explained.story is not None else ""
            named = " and ".join(f"architecture document {d} revision {r}" for d, r in views)
            print(f"The explanation is right: {source.name}/UNDERSTANDING.md{told}, for "
                  f"{named}.")
            return 0
        if args.check_only:
            if is_presentation(source):
                from jarvis.presentation import compile_deck
                from jarvis.presentation_source import DeckCompileError
                try:
                    with tempfile.TemporaryDirectory(prefix="presentation-check-") as temporary:
                        compiled = compile_deck(source, Path(temporary))
                        deck = dp.read(compiled.package_source / "deck-data.js")
                    kind = deck_kind(deck)
                    asks = ("carrying the standard vote (Approve / Reject), asked at Done" if kind == "presentation"
                            else f"{len(deck.get('decisions') or [])} decision(s)")
                    print(f"The content is right: a {kind}, {asks}, package {deck['name']}-"
                          f"{deck['version']}; its references, pictures, story and layout proven.")
                except DeckCompileError as error:
                    raise dp.Refused([str(error)]) from None
            elif not source.is_dir():
                refuse_json_deck(source)
            else:
                manifest = manifest_of(source)
                print(f"The folder is right: a {manifest['runs']} package, "
                      f"{manifest['name']}-{manifest['version']}.")
            return 0
        out = (args.out or Path(tempfile.mkdtemp(prefix="package-"))).resolve()
        out.mkdir(parents=True, exist_ok=True)
        envelope = document = None
        more: tuple[dict, ...] = ()
        if views:
            from jarvis import agent_keys
            reader = agent_keys.signer_for(args.session)
            if reader is None:
                raise dp.Refused(["The document is read with your key: give --session <your "
                                  "session id>, once Tim has switched your agent on."])
            envelopes = [document_of(d, r, args.deliver_to, reader) for d, r in views]
            for (named, _), found in zip(views, envelopes):
                if (args.work or envelopes[0]["work_id"]) != found["work_id"]:
                    raise dp.Refused([f"Document {named} belongs to Work item "
                                      f"{found['work_id']}, not "
                                      f"{args.work or envelopes[0]['work_id']}: send it there "
                                      f"(every view of a set is on one Work item)."])
            envelope, more = envelopes[0], tuple(envelopes[1:])
            args.work = envelope["work_id"]
            # One view's evidence where it always was; a set's each in its own folder.
            document = tuple(package_author.Document(
                d, r, document_evidence(found, out, "document" if len(views) == 1 else f"views/{d}"))
                for (d, r), found in zip(views, envelopes))
        from jarvis import agent_keys
        signer = agent_keys.signer_for(args.session)
        made = None

        async def finish(authored_source, turn):
            """Build the author's source: a hand-made folder (a working
            tool's page, an agent's brief, a conversation's skill), or an
            architecture document's explanation. A deck is a briefing, made
            only by the package workflow, and is refused
            (package_author.BRIEFING_BY_REQUEST). Anything refused is
            said."""
            nonlocal made, built
            if envelope is None:
                refuse_json_deck(authored_source)
                if is_presentation(authored_source):
                    raise dp.Refused([package_author.BRIEFING_BY_REQUEST])
            built = True        # the author's source is taken: a refusal now is reported on --work
            if envelope is not None:
                # The package states the handoff's question as its purpose:
                # the originating session's, never the author's (it is bound
                # in canonical.json).
                from jarvis import package_request
                handed = package_author.read_handoff(args.handoff)
                made = make_architecture(envelope, authored_source, out,
                                         package_request.questions_text(handed),
                                         handed["approval"], more)
            else:
                made = make_folder(authored_source, out)
            print(f"Built a {made.kind}: {made.archive}")
            if signer is None:
                raise dp.Refused(["There is no key to sign it with. Give --session for your onboarded key."])
            import hashlib
            return {"status": "built",
                    "archive_sha256": hashlib.sha256(made.archive.read_bytes()).hexdigest()}

        source = package_author.prepare(args.handoff, args.engine, out, source=source,
                                        session=args.session, work=args.work, workflow=args.workflow,
                                        document=document, finish=finish)
        if made is None:
            raise dp.Refused(["The fresh author's source was not built."])
    except dp.Refused as e:
        print("Not delivered. These need changing:" if built else "Not built. These need changing:")
        for line in e.problems:
            print(f"  - {line}")
        if built and args.work and signer:
            from jarvis import message
            text = "Package not delivered: " + "; ".join(e.problems)
            try:
                dp.post(args.deliver_to.rstrip("/") + message.ROUTE + "?"
                        + urllib.parse.urlencode({"work": args.work}), "",
                        message.body(text, None), signer=signer)
            except OSError as report_error:
                print(f"The failure could not be reported on Work {args.work}: {report_error}")
        return 1
    try:
        # Signed with the session's own key (package_signature.py): who sent
        # it and that these are its files. An agent package for a Work item
        # carries a key for that item alone.
        grant = (add_work_key(made.archive, args.work) if args.work and
                 made.kind == "agent package" and args.session else None)
        sign(made.archive, signer, args.session, (), grant)
        delivered = dp.deliver(made.archive, args.deliver_to,
                               dp.says_of(made.title, made.kind),
                               project=args.project, workflow=args.workflow, work=args.work,
                               source=str(args.handoff or args.source), signer=signer,
                               general=args.general)
    except (OSError, agent_keys.AgentKeyError, package_signature.SignatureError) as e:
        print(f"Not delivered: {e}")
        return 1
    package_id, inbox_id = delivered.package["id"], delivered.inbox["id"]
    record = {"package": package_id, "inbox": inbox_id, "message": delivered.message.get("id"),
              "title": made.title, "kind": made.kind,
              "project": args.project, "session": args.session, "workflow": args.workflow,
              "work": args.work, "zip": str(made.archive),
              "document": args.document[0] if views else None,
              "revision": args.revision[0] if views else None,
              "views": [{"document": d, "revision": r} for d, r in views] if len(views) > 1 else None}
    (out / "delivery.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(ARRIVED_AS.format(message=delivered.message.get("id"), inbox_id=inbox_id)
          + f" (package {package_id})"
          + ("" if delivered.unpacked else ", already there from the same bytes") + ".")
    if delivered.inbox.get("unproven_claim"):
        print(f"JARVIS did not take it as session {args.session}'s, so his answers will not "
              "come back to it: sign it with that session's own onboarded key.")
    print("Nothing is shown until he asks for it. "
          + ("His answers come back to your session as a message"
             + (" and to the workflow as its decisions" if args.workflow else "") + "."
             if args.session or args.workflow else
             "Give --session next time so his answers come back to you."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
