"""The script describes each slide's visual (construction-drafts.md, Tim
2026-11-22): the outline names each slide's visual form and why; the
script's pieces are typed visuals with their content, each number found by
the program at its source and position, every slide laid out within its
slots' capacity as the script is written; the deck puts the script's
objects on its slides by program; the owners see the visual plan."""
from __future__ import annotations

import copy
import json

import pytest
import yaml

from jarvis import make_package as mp, package_evidence as pe, package_script as script_
from jarvis import package_swarm as ps, role_prompts, script_visuals as sv
from jarvis.presentation_source import read_source

MEASURED = ("# Lunch survey\n"
            "Office: 9 euros a person, 7 votes\n"
            "Cafe: 14 euros a person, 4 votes\n"
            "Bistro: 22 euros a person, 2 votes\n")


def value(text, line, column="cost"):
    return {"column": column, "value": text, "source": "files/survey.md",
            "position": f"line {line}"}


def label(text):
    return {"column": "place", "value": text, "source": "", "position": ""}


def chart_piece():
    return {"kind": "chart", "chart": "bar", "text": "What a lunch costs at each place",
            "columns": [{"id": "place", "label": "Place", "type": "text", "units": ""},
                        {"id": "cost", "label": "Cost a person", "type": "number",
                         "units": "€"}],
            "x": "place", "y": ["cost"],
            "rows": [{"id": "office", "values": [label("Office"), value("9", 2)]},
                     {"id": "cafe", "values": [label("Café"), value("14", 3)]},
                     {"id": "bistro", "values": [label("Bistro"), value("22", 4)]}]}


def a_script() -> dict:
    return {"version": "script/1", "slides": [
        {"id": "costs", "title": "The office lunch costs least", "on_screen": [
            {"kind": "figures", "figures": [
                {"value": "9 €", "label": "a person, office", "source": "files/survey.md",
                 "position": "line 2"}]},
            chart_piece()],
         "narration": "The office is nine euros a person; the bistro twenty-two.",
         "facts": [{"fact": "The office costs 9 euros.", "source": "files/survey.md",
                    "position": "line 2"}],
         "answers": ["lunch"], "decision": None},
        {"id": "how", "title": "How Friday's lunch works", "on_screen": [
            {"kind": "steps", "steps": [{"title": "Order by Thursday noon", "says": ""},
                                        {"title": "Food arrives at 12:00",
                                         "says": "The team budget pays."}]},
            {"kind": "callout", "label": "Bottom line", "says": "Nobody pays at the table."}],
         "narration": "Order by Thursday noon; it arrives at twelve, paid for.",
         "facts": [], "answers": ["lunch"], "decision": None}]}


def sources(tmp_path) -> sv.Sources:
    (tmp_path / "files").mkdir(exist_ok=True)
    (tmp_path / "files" / "survey.md").write_text(MEASURED, encoding="utf-8")
    return sv.Sources(folders=(tmp_path,))


# ── the outline names each slide's visual ────────────────────────────────

def test_an_outline_without_visual_forms_is_refused():
    outline = {"version": "outline/1", "slides": [
        {"id": "costs", "title": "What lunch costs", "point": "The office costs least.",
         "answers": "lunch", "background": False, "evidence": ["files/survey.md"]}]}
    found = script_.outline_problems(outline, ["lunch"])
    assert "the outline.slides[0] has no visual." in found
    assert "the outline.slides[0] has no why." in found
    outline["slides"][0].update(visual="pie_chart", why="It compares the places.")
    assert any("visual is 'pie_chart', not one of" in p
               for p in script_.outline_problems(outline, ["lunch"]))
    outline["slides"][0]["visual"] = "bar_chart"
    assert script_.outline_problems(outline, ["lunch"]) == []
    form = script_.outline_schema(["lunch"])["properties"]["slides"]["items"]
    assert form["properties"]["visual"]["enum"] == list(sv.FORMS)
    assert {"visual", "why"} <= set(form["required"])
    # An owner may change the form by an edit; the outline must still check.
    assert [(u.field, u.text) for u in script_.outline_units(outline)][-2:] == [
        ("visual", "bar_chart"), ("why", "It compares the places.")]


def test_each_script_slide_shows_the_visual_its_outline_slide_names(tmp_path):
    outline = {"slides": [{"id": "costs", "visual": "line_chart"}, {"id": "how",
                                                                   "visual": "steps"}]}
    found = script_.problems(a_script(), ["lunch"], sources(tmp_path), outline)
    assert found == [
        "slide costs: the outline shows its point as line_chart; its on_screen has no "
        "line_chart. Give it that visual with its content, " + sv.FORM_CHANGE_WORDS]
    outline["slides"][0]["visual"] = "bar_chart"
    assert script_.problems(a_script(), ["lunch"], sources(tmp_path), outline) == []


# ── the script's visuals and their values ────────────────────────────────

def test_a_script_chart_s_values_must_be_found_at_their_sources(tmp_path):
    held = sources(tmp_path)
    assert script_.problems(a_script(), ["lunch"], held) == []
    wrong = a_script()
    chart = wrong["slides"][0]["on_screen"][1]
    chart["rows"][1]["values"][1]["value"] = "15"                 # line 3 says 14
    chart["rows"][2]["values"][1]["position"] = "the third row"   # not one the program reads
    chart["rows"][0]["values"][1]["source"] = "files/missing.md"
    wrong["slides"][0]["on_screen"][0]["figures"][0]["position"] = "line 3"   # 9 is on line 2
    found = script_.problems(wrong, ["lunch"], held)
    assert any("on_screen[0].figures[0] ('9 €'): the number is not in files/survey.md at "
               "line 3" in p for p in found)
    assert any("rows[0].values[1] ('9'): its source 'files/missing.md' cannot be read" in p
               for p in found)
    assert any("rows[1].values[1] ('15'): the number is not in files/survey.md at line 3"
               in p for p in found)
    assert any("rows[2].values[1] ('22'): its position 'the third row' is not one" in p
               for p in found)
    # A number column's value with no source at all is refused by its form.
    bare = a_script()
    bare["slides"][0]["on_screen"][1]["rows"][0]["values"][1].update(source="", position="")
    assert any("has no source path and position" in p
               for p in script_.problems(bare, ["lunch"], held))
    # A path outside the folders it reads is never read.
    assert sv.Sources(folders=(tmp_path / "files",)).text("/etc/hosts") is None


def test_numbers_are_read_as_written():
    assert [sv.number(t) for t in ("12,000", "12 000", "12.5", "12,5", "-3 %", "9 €")] == [
        12000, 12000, 12.5, 12.5, -3, 9]
    assert sv.number("between 3 and 4") is None
    assert 1234 in sv.numbers_in("cost 1.234 euros") and 9 in sv.numbers_in("9 votes")
    assert sv.span("a\nb\nc", "lines 2-3") == "b\nc" and sv.span("abcdef", "chars 1-3") == "bc"
    assert sv.span("a", "line 4") is None


def test_marking_covers_each_visual_s_words_and_data():
    fields = {(u.slide, u.field): u.text for u in script_.units(a_script())}
    assert fields[("costs", "on_screen[0].figures[0].value")] == "9 €"
    assert fields[("costs", "on_screen[1].columns[1].label")] == "Cost a person"
    assert fields[("costs", "on_screen[1].rows[2].values[1].value")] == "22"
    assert fields[("how", "on_screen[0].steps[1].says")] == "The team budget pays."
    assert fields[("how", "on_screen[1].says")] == "Nobody pays at the table."
    assert script_.slide_sources(a_script()["slides"][0]) == ["files/survey.md"] * 5
    assert "Order by Thursday noon" in script_.opening(
        {"slides": [a_script()["slides"][1]]})


def test_a_script_that_cannot_fit_is_refused_before_the_deck():
    script = a_script()
    script["slides"][1]["on_screen"] = [
        {"kind": "text", "text": "Each repair is checked on the live system first. " * 40,
         "source": "", "position": "", "path": "", "rows": []}]
    found = script_.problems(script, ["lunch"])
    assert found and all(p.startswith("slide 2 (how) does not fit a slide:") for p in found)
    assert any("only prose" in p or "over its capacity" in p for p in found)
    too_many = a_script()
    too_many["slides"][1]["on_screen"] *= 3
    assert any("more than any of JARVIS's layouts holds" in p or "does not fit" in p
               for p in script_.problems(too_many, ["lunch"]))


# ── the deck builds the script's visuals ─────────────────────────────────

def _deck_with(built: dict) -> dict:
    deck, built = copy.deepcopy(mp.VISUALS_EXAMPLE), copy.deepcopy(built)
    deck["slides"] = built["slides"]
    deck["datasets"] = built["datasets"]
    deck["assets"] = built["assets"]
    deck["references"] = [{"id": sv.SCRIPT_REFERENCE, "kind": "authored-example",
                           "locator": "The script", "revision": "1",
                           "description": "The passed script."}]
    return deck


def test_a_script_piece_maps_to_the_same_deck_object(tmp_path):
    script = a_script()
    built = sv.built_slides(script)
    costs, how = built["slides"]
    assert [o["type"] for o in costs["objects"]] == ["figures", "chart"]
    assert costs["layout"] == "picture-and-words"
    assert [o["type"] for o in how["objects"]] == ["steps", "callout"]
    chart = costs["objects"][1]
    assert chart["kind"] == "bar" and chart["data"] == {"dataset": "costs-d1"}
    rows = built["datasets"][0]["rows"]
    assert [r["values"]["costs-d1-c2"] for r in rows] == [9, 14, 22]
    # It is a deck JARVIS reads and lays out.
    folder = tmp_path / "deck"
    folder.mkdir()
    (folder / "presentation.yaml").write_text(
        yaml.safe_dump(json.loads(json.dumps(_deck_with(built))), sort_keys=False,
                       allow_unicode=True), encoding="utf-8")
    read_source(folder / "presentation.yaml")
    # The author arranges: its layout and slots are kept, its words are not.
    source = _deck_with(built)
    mine = source["slides"][1]
    mine["layout"] = "comparison"
    mine["objects"][0]["slot"], mine["objects"][1]["slot"] = "first", "second"
    mine["objects"][1]["says"] = "Pay at the table."
    mine["narration"] = [{"id": "how-cue", "say": "Here is how.", "focus": ["how-v1"]}]
    assert sv.unmatched(script, source) == [
        "Slide how's callout how-v2 is not the script's: JARVIS builds every visual from the "
        "script, and the deck only arranges its layout and slots."]
    applied = sv.apply(source, script)
    slide = applied["slides"][1]
    assert slide["layout"] == "comparison"
    assert [(o["id"], o["slot"]) for o in slide["objects"]] == [("how-v1", "first"),
                                                                ("how-v2", "second")]
    assert slide["objects"][1]["says"] == "Nobody pays at the table."
    assert slide["narration"][0]["say"] == "Here is how."
    assert sv.unmatched(script, applied) == []
    assert applied["references"][-1]["id"] == sv.SCRIPT_REFERENCE
    # The author's arrangement stands even where it does not hold (the
    # build says so); an object it gave no slot is JARVIS's arrangement.
    mine["objects"][0]["slot"] = "table"
    assert sv.apply(source, script)["slides"][1]["objects"][0]["slot"] == "table"
    del mine["objects"][1]
    assert sv.apply(source, script)["slides"][1]["layout"] == how["layout"]


def test_the_deck_step_checks_the_deck_against_the_script_s_visuals():
    from jarvis import package_deck
    script = a_script()
    built = sv.built_slides(script)
    deck = _deck_with(built)
    assert package_deck.script_problems(script, deck) == []
    deck["slides"][0]["objects"][0]["items"][0]["value"] = "8 €"
    assert any("costs-v1 is not the script's" in p
               for p in package_deck.script_problems(script, deck))
    assert package_deck.SHOW_NOTE in package_deck.BUILT_NOTE + " " + package_deck.SHOW_NOTE


# ── the owners see the visual plan ───────────────────────────────────────

def test_the_owners_see_the_visual_plan_and_the_structure_owner_owns_it(tmp_path):
    concerns = {c.id: c for c in ps.concerns()}
    assert concerns["shows_point"].owner == ps.STRUCTURE
    assert concerns["shows_point"].asks == "Does each slide show its point?"
    assert "shows_point" in ps.OUTLINE_CONCERNS and "shows_point" in ps.SCRIPT_CONCERNS
    for role in ps.OWNERS:
        assert "The outline names each slide's visual" in role_prompts.PROMPTS[role].system
    assert "also name its visual" in role_prompts.PROMPTS["author"].system
    outline = {"version": "outline/1", "slides": [
        {"id": "costs", "title": "What lunch costs", "point": "The office costs least.",
         "answers": "lunch", "background": False, "evidence": ["files/survey.md"],
         "visual": "bar_chart", "why": "Three costs side by side show the gap at once."}]}
    held = script_.OutlineFile(tmp_path / script_.OUTLINE_FILE, ["lunch"])
    assert held.take({"outline": outline}) == []
    run = ps.Run(doc={"folder": str(tmp_path)}, place=pe.Place(None, "p1"), rows=[], marked={})
    given = ps._work_text(ps.STRUCTURE, run, held, [], {})
    assert "visual: bar_chart" in given and "Three costs side by side" in given
    assert role_prompts.AUTHOR_VISUALS in ps.fill_note(run)


def test_a_script_diagram_is_a_presentation_diagram_laid_out_by_program():
    script = a_script()
    script["slides"][1]["on_screen"] = [{
        "kind": "diagram", "diagram": "flow", "text": "How Friday's lunch is ordered",
        "nodes": [{"id": n, "label": label, "shape": "rounded", "tone": "neutral", "when": ""}
                  for n, label in (("order", "Order by Thursday"), ("cook", "Kitchen cooks"),
                                   ("eat", "Lunch at noon"))],
        "links": [{"from": "order", "to": "cook", "label": "", "style": ""},
                  {"from": "cook", "to": "eat", "label": "", "style": ""}],
        "groups": []}]
    assert script_.problems(script, ["lunch"], outline={"slides": [
        {"id": "how", "visual": "flow"}]}) == []
    built = sv.built_slides(script)["slides"][1]
    [diagram] = built["objects"]
    assert diagram["type"] == "diagram" and diagram["kind"] == "flow"
    assert [n["id"] for n in diagram["nodes"]] == ["how-v1-order", "how-v1-cook", "how-v1-eat"]
    assert diagram["links"][0]["from"] == "how-v1-order"
    assert ("how", "on_screen[0].nodes[1].label") in {(u.slide, u.field)
                                                      for u in script_.units(script)}
    broken = copy.deepcopy(script)
    broken["slides"][1]["on_screen"][0]["links"][0]["to"] = "nowhere"
    assert any("does not fit a slide" in p and "nowhere" in p
               for p in script_.problems(broken, ["lunch"]))


# ── a decision slide's visuals are built and checked too ─────────────────

def a_decision_slide(*pieces) -> dict:
    return {"id": "choose", "title": "Where should Friday's lunch be?",
            "on_screen": list(pieces), "narration": "The office is cheapest; choose.",
            "facts": [], "answers": ["lunch"],
            "decision": {"id": "where", "question": "Where should Friday's lunch be?",
                         "options": [{"id": "office", "name": "Office", "says": "Cheapest."},
                                     {"id": "bistro", "name": "Bistro", "says": "Nicest."}]}}


def _with_decision(built: dict) -> dict:
    """A deck of the built content slides with the decision slide the author
    writes: its recommendation and reason, and JARVIS's words left to it."""
    deck = _deck_with(built)
    deck["slides"].append({"id": "choose", "type": "decision", "decision": "where"})
    deck["decisions"] = [{"id": "where", "question": "?", "recommended": "office",
                          "reason": "It costs least.", "text_only": "Two rooms everyone knows.",
                          "picture": "an-asset",
                          "options": [{"id": "office", "name": "-", "says": "-"},
                                      {"id": "bistro", "name": "-", "says": "-"}]}]
    return deck


def test_a_decision_slide_s_visual_is_drawn_on_the_decision_slide(tmp_path):
    from jarvis import package_deck
    script = a_script()
    script["slides"].append(a_decision_slide(
        {"kind": "text", "text": "Three places were asked.\n- Office\n- Bistro",
         "source": "", "position": "", "path": "", "rows": []}, chart_piece()))
    held = sources(tmp_path)
    # The outline's visual for it is checked like a content slide's.
    assert any(p.startswith("slide choose: the outline shows its point as line_chart")
               for p in script_.problems(script, ["lunch"], held,
                                         {"slides": [{"id": "choose", "visual": "line_chart"}]}))
    assert script_.problems(script, ["lunch"], held,
                            {"slides": [{"id": "choose", "visual": "bar_chart"}]}) == []
    # Its numbers are found at their sources like a content slide's.
    wrong = copy.deepcopy(script)
    wrong["slides"][2]["on_screen"][1]["rows"][1]["values"][1]["value"] = "15"
    assert any("slide 3 (choose) on_screen[1].rows[1].values[1] ('15')" in p
               for p in script_.problems(wrong, ["lunch"], held))
    # Too much for its decision slide is refused as the script is written.
    crowded = copy.deepcopy(script)
    crowded["slides"][2]["on_screen"].append(
        {"kind": "text", "text": "Each repair is checked on the live system first. " * 40,
         "source": "", "position": "", "path": "", "rows": []})
    assert any("(its decision slide) does not fit" in p
               for p in script_.problems(crowded, ["lunch"]))
    # One script slide is one deck slide: JARVIS builds the decision's words
    # and its visual from the script, for the decision slide itself.
    built = sv.built_slides(script)
    assert [s["id"] for s in built["slides"]] == ["costs", "how"]
    part = built["decisions"][0]
    assert part["slide"] == "choose" and part["question"] == "Where should Friday's lunch be?"
    assert part["context"] == "Three places were asked.\n- Office\n- Bistro"
    assert part["say"] == "The office is cheapest; choose."
    assert [(o["type"], o["slot"]) for o in part["objects"]] == [("chart", "shown")]
    assert [o["name"] for o in part["options"]] == ["Office", "Bistro"]
    deck = _with_decision(built)
    found = package_deck.script_problems(script, deck)
    assert any("Decision slide choose's question is not the script's" in p for p in found)
    applied = sv.apply(deck, script)
    assert [s["id"] for s in applied["slides"]] == ["costs", "how", "choose"]
    decision = applied["decisions"][0]
    assert decision["recommended"] == "office" and decision["reason"] == "It costs least."
    assert decision["text_only"] == "Two rooms everyone knows." and "picture" not in decision
    assert decision["objects"][0]["data"] == {"dataset": "choose-d1"}
    assert {d["id"] for d in applied["datasets"]} == {"costs-d1", "choose-d1"}
    assert package_deck.script_problems(script, applied) == []
    # An extra slide is not the script's: one script slide, one deck slide.
    extra = copy.deepcopy(applied)
    extra["slides"].insert(2, {**copy.deepcopy(applied["slides"][1]), "id": "choose-shown"})
    assert any("the script's are ['costs', 'how', 'choose']" in p
               for p in package_deck.script_problems(script, extra))
    # It is a deck JARVIS reads: the decision's chart laid out in its band.
    folder = tmp_path / "deck"
    folder.mkdir()
    script_.write(tmp_path / "script.yaml", script)
    (folder / "presentation.yaml").write_text(yaml.safe_dump(json.loads(json.dumps(applied)),
                                                             sort_keys=False, allow_unicode=True),
                                              encoding="utf-8")
    source = read_source(folder / "presentation.yaml")
    assert source.document.decisions[0].objects[0]._drawn["series"]
    # A decision slide of plain words is its context alone.
    plain = a_script()
    plain["slides"].append(a_decision_slide({"kind": "text", "text": "The office is cheapest.",
                                             "source": "", "path": "", "position": "",
                                             "rows": []}))
    assert "objects" not in sv.built_slides(plain)["decisions"][0]
    assert script_.problems(plain, ["lunch"], held,
                            {"slides": [{"id": "choose", "visual": "text"}]}) == []


def test_tim_s_words_on_a_decision_slide_are_drawn_on_it():
    from jarvis import package_deck
    script = a_script()
    script["slides"].append(a_decision_slide(
        {"kind": "his_words", "text": "Keep lunch cheap.", "source": "files/survey.md",
         "position": "line 1", "path": "", "rows": []}))
    script["slides"][2]["narration"] = "You said: keep lunch cheap."
    deck = sv.apply(_with_decision(sv.built_slides(script)), script)
    shown = deck["decisions"][0]["objects"][0]
    assert shown["paragraphs"][0]["runs"][0]["emphasis"] == "his-words"
    assert package_deck.script_problems(script, deck) == []
    deck["decisions"][0]["say"] = "Choose."
    assert any("Slide choose's narration does not say the current user's words" in p
               for p in package_deck.script_problems(script, deck))


def test_an_edit_of_a_decision_s_words_is_an_edit_of_its_script_slide():
    script = a_script()
    script["slides"].append(a_decision_slide(
        {"kind": "text", "text": "Three places were asked.", "source": "", "position": "",
         "path": "", "rows": []},
        {"kind": "text", "text": "The office won.", "source": "", "position": "", "path": "",
         "rows": []}))
    deck = sv.apply(_with_decision(sv.built_slides(script)), script)
    assert sv.script_edits(script, deck) == ([], [])
    asked = copy.deepcopy(deck)
    asked["decisions"][0]["question"] = "Where is Friday's lunch?"
    assert sv.script_edits(script, asked)[0][0]["field"] == "decision.question"
    said = copy.deepcopy(deck)
    said["decisions"][0]["context"] = "Three places were asked.\nThe office clearly won."
    assert sv.script_edits(script, said) == ([{
        "slide": "choose", "field": "on_screen[1].text", "start": 11, "end": 11,
        "old": "", "new": "clearly "}], [])
    named = copy.deepcopy(deck)
    named["decisions"][0]["options"][1]["says"] = "The nicest room."
    assert sv.script_edits(script, named)[0][0]["field"] == "decision.options[1].says"
    # The arrangement stays the deck's: its recommendation and reason.
    reasoned = copy.deepcopy(deck)
    reasoned["decisions"][0]["reason"] = "Nine euros a person."
    assert sv.script_edits(script, reasoned) == ([], [])
    # Another option is a change of the script slide itself: never a dead end.
    more = copy.deepcopy(deck)
    more["decisions"][0]["options"].append({"id": "cafe", "name": "Cafe", "says": "Near."})
    assert sv.SCRIPT_ITEM in sv.script_edits(script, more)[1][0]


def test_a_decision_s_short_name_is_its_script_slide_s_title():
    # Its name in the border's Chapters and on the answers slide comes from
    # the script by program, never the author.
    script = a_script()
    script["slides"].append(a_decision_slide(
        {"kind": "text", "text": "The office is cheapest.", "source": "", "position": "",
         "path": "", "rows": []}))
    part = sv.built_slides(script)["decisions"][0]
    assert part["short"] == "Where should Friday's lunch be?"
    theirs = _with_decision(sv.built_slides(script))
    theirs["decisions"][0]["short"] = "Lunch"
    deck = sv.apply(theirs, script)
    assert deck["decisions"][0]["short"] == "Where should Friday's lunch be?"
    from jarvis import package_deck
    assert package_deck.script_problems(script, deck) == []
    renamed = copy.deepcopy(deck)
    renamed["decisions"][0]["short"] = "Lunch"
    assert any("Decision slide choose's short is not the script's" in p
               for p in sv.unmatched(script, renamed))
    # An owner's edit of it is the same edit of the script slide's title.
    titled = copy.deepcopy(deck)
    titled["decisions"][0]["short"] = "Where should lunch be?"
    [edit], why = sv.script_edits(script, titled)
    assert not why and edit["field"] == "title" and edit["new"] == "Where should lunch be?"


def test_the_script_sizes_a_decision_slide_as_the_deck_will_draw_it(tmp_path):
    # Its lead-in is decision k of n among the script's decisions; before
    # the deck its options are sized pictured and not, the worse kept; at
    # the deck with the author's own recommendation, reason and pictures.
    script = a_script()
    first = a_decision_slide({"kind": "text", "text": "Two places were asked.", "source": "",
                              "position": "", "path": "", "rows": []})
    second = copy.deepcopy(first)
    second["id"] = "choose-day"
    second["decision"] = {"id": "day", "question": "Which day?", "options": [
        {"id": "friday", "name": "Friday", "says": "As now."},
        {"id": "thursday", "name": "Thursday", "says": "A day earlier."}]}
    script["slides"] += [first, second]
    sized: list = []
    real = sv.deck_capacity.decision_problems

    def seen(model, index, decisions, slide_id):
        sized.append((slide_id, index, len(decisions), model.reason,
                      any(o.picture for o in model.options)))
        return real(model, index, decisions, slide_id)
    import pytest
    with pytest.MonkeyPatch.context() as mp_:
        mp_.setattr(sv.deck_capacity, "decision_problems", seen)
        assert script_.problems(script, ["lunch"]) == []
        assert ("choose-day", 1, 2, sv.STAND_IN_REASON, True) in sized
        assert ("choose-day", 1, 2, sv.STAND_IN_REASON, False) in sized
        sized.clear()
        deck = {"decisions": [{"id": "where", "recommended": "office",
                               "reason": "It costs least of the two.", "text_only": "Rooms.",
                               "options": [{"id": "office"}, {"id": "bistro"}]}]}
        assert script_.problems(script, ["lunch"], deck=deck) == []
        assert ("choose", 0, 2, "It costs least of the two.", False) in sized
        assert not [x for x in sized if x[0] == "choose" and x[4]]
    # A reason too long for the slide is refused at the deck's script check.
    deck["decisions"][0]["reason"] = "Where we eat on Friday matters to the whole team. " * 40
    assert any("slide 3 (choose) (its decision slide) does not fit" in p and "`reason`" in p
               for p in script_.problems(script, ["lunch"], deck=deck))


# ── a deck owner's edit of a built word is an edit of the script ─────────

def test_an_edit_of_a_built_word_is_the_same_edit_of_the_script():
    script = a_script()
    deck = _deck_with(sv.built_slides(script))
    assert sv.script_edits(script, deck) == ([], [])
    said = copy.deepcopy(deck)
    said["slides"][1]["objects"][1]["says"] = "Nobody pays at the till."
    assert sv.script_edits(script, said) == ([{
        "slide": "how", "field": "on_screen[1].says", "start": 0, "end": 25,
        "old": "Nobody pays at the table.", "new": "Nobody pays at the till."}], [])
    counted = copy.deepcopy(deck)
    counted["datasets"][0]["rows"][1]["values"]["costs-d1-c2"] = 15.0
    assert sv.script_edits(script, counted)[0] == [{
        "slide": "costs", "field": "on_screen[1].rows[1].values[1].value", "start": 0,
        "end": 2, "old": "14", "new": "15"}]
    titled = copy.deepcopy(deck)
    titled["slides"][0]["title"] = "Lunch at the office costs least"
    assert sv.script_edits(script, titled)[0][0]["field"] == "title"
    # The arrangement stays the deck's.
    arranged = copy.deepcopy(deck)
    arranged["slides"][1]["layout"] = "comparison"
    for obj, slot in zip(arranged["slides"][1]["objects"], ("first", "second")):
        obj["slot"] = slot
    arranged["slides"][1]["narration"][0]["say"] = "Here is how it works."
    assert sv.script_edits(script, arranged) == ([], [])
    # A part added or removed, or what JARVIS sets, is not an edit of it.
    fewer = copy.deepcopy(deck)
    fewer["slides"][1]["objects"][0]["items"].pop()
    assert sv.SCRIPT_ITEM in sv.script_edits(script, fewer)[1][0]
    retyped = copy.deepcopy(deck)
    retyped["slides"][1]["objects"][1]["label"] = "Bottom line, again"
    retyped["slides"][1]["objects"][0]["items"][0]["id"] = "how-v1-first"
    assert any("JARVIS sets it from the script" in w for w in sv.script_edits(script, retyped)[1])


def test_the_deck_source_puts_a_built_word_s_edit_to_the_swarm_never_applying_it(tmp_path):
    from jarvis import deck_words, package_deck
    held = sources(tmp_path)
    assert held
    run = ps.Run(doc={"folder": str(tmp_path), "package": "package-words", "run": "run-1",
                      "request": {"questions": [{"id": "lunch"}]}},
                 place=pe.Place(None, "p1"), rows=[], marked={})
    script_.write(run.script, a_script())
    package_deck.source_of(run).parent.mkdir(parents=True)
    package_deck._write_source(run, json.loads(json.dumps(_deck_with(
        sv.built_slides(a_script())))))
    builds = []

    def build():
        package_deck.from_script(run)
        builds.append(1)
        return object()
    kept: dict = {}
    words = deck_words.DeckWords(run, kept, build=build, tool=lambda: {}, layout=lambda s: None)
    source = package_deck.DeckSource(run, build, words)
    text = source.text()
    old = "Nobody pays at the table."
    at = text.index(old)
    edit = {"start": at, "end": at + len(old), "old": old, "new": "Nobody pays at the till.",
            "reason": "r", "source": ""}
    # Outside a review pass's turn it is refused: never applied, never raised.
    _, applied, refused = source.edit([edit], by="editor")
    assert applied == [] and refused[0]["why"] == deck_words.NOT_IN_A_PASS
    assert words.proposals == []
    # In a pass's turn it is put to the whole swarm as a proposal; the
    # script keeps the passed words until the swarm decides.
    words.open(1)
    after, applied, refused = source.edit([edit], by="editor")
    words.shut()
    assert applied == [] and refused == [] and source.put == [edit]
    [proposal] = words.proposals
    assert (proposal["slide"], proposal["passed"], proposal["proposers"]) == (
        "how", old, ["editor"])
    assert [w["words"] for w in proposal["wordings"]] == [old, "Nobody pays at the till."]
    assert script_.read(run.script)["slides"][1]["on_screen"][1]["says"] == old
    assert old in after
    # Decided (here, all five agreed in round 1), the words are written into
    # the script and only that slide is written again.
    proposal["end"] = {"how": deck_words.AGREED, "round": 1, "wording": "w1",
                       "words": "Nobody pays at the till."}
    assert words._close(proposal) is True
    assert script_.read(run.script)["slides"][1]["on_screen"][1]["says"] == \
        "Nobody pays at the till."
    plan = package_deck.Plan(run, a_script())
    plan.parts = {"costs": {"slide": {}}, "how": {"slide": {}}}
    was = {sid: u.key for sid, u in plan.source_units.items()}
    assert plan.refresh() == ["how"] and list(plan.parts) == ["costs"]
    assert plan.source_units["costs"].key == was["costs"] != plan.source_units["how"].key
    assert "Nobody pays at the till." in source.text()
    # The decided words are closed for the rest of the run: any later edit
    # or proposal on them is refused, saying how they were decided.
    text = source.text()
    at = text.index("Nobody pays at the till.")
    words.open(2)
    _, applied, refused = source.edit([{"start": at, "end": at + 6, "old": "Nobody",
                                        "new": "No one", "reason": "r", "source": ""}],
                                      by="context_owner")
    words.shut()
    assert applied == [] and "decided by the swarm" in refused[0]["why"]
    assert "agreed by all five in round 1" in refused[0]["why"]
    assert "Decided by the swarm, not for review" in deck_words.marked_note(kept)
    # A number its source does not hold would not check, so it is refused at
    # once, never debated.
    text = source.text()
    at = text.index("14.0") if "14.0" in text else text.index(": 14")
    old = text[at:at + 4]
    words.open(2)
    _, applied, refused = source.edit([{"start": at, "end": at + 4, "old": old,
                                        "new": old.replace("14", "15"), "reason": "r",
                                        "source": ""}], by="editor")
    words.shut()
    assert applied == [] and "refused at once" in refused[0]["why"]
    assert words.proposals[-1]["end"]["how"] == deck_words.REFUSED
    assert script_.read(run.script)["slides"][0]["on_screen"][1]["rows"][1]["values"][1][
        "value"] == "14"
    # An edit of the arrangement stays the deck's.
    text = source.text()
    old = "Order by Thursday noon; it arrives at twelve, paid for."
    at = text.index(old)
    after, applied, refused = source.edit([{"start": at, "end": at + len(old), "old": old,
                                            "new": "Here is how it works.", "reason": "r",
                                            "source": ""}])
    assert refused == [] and "in" not in applied[0]
    assert "Here is how it works." in after
    assert script_.read(run.script)["slides"][1]["narration"] == old


# ── a slide's visual form revised after the outline is signed off ────────

def test_a_slide_s_form_can_change_after_the_outline_is_signed_off(tmp_path):
    held = sources(tmp_path)
    outline_path = tmp_path / script_.OUTLINE_FILE
    outline = {"version": "outline/1", "slides": [
        {"id": s, "title": "T", "point": "P", "answers": "lunch", "background": False,
         "evidence": ["files/survey.md"], "visual": v, "why": "W"}
        for s, v in (("costs", "line_chart"), ("how", "steps"))]}
    script_.write(outline_path, outline)
    work = script_.ScriptFile(tmp_path / script_.FILE, ["lunch"], held, outline_path)
    assert "forms" in work.form
    found = work.take({"script": a_script(), "forms": []})
    assert found and sv.FORM_CHANGE_WORDS in found[0]
    broken = a_script()
    broken["slides"][1]["on_screen"] = []
    assert work.take({"script": broken, "forms": [
        {"slide": "costs", "visual": "bar_chart", "why": "Three costs side by side."}]})
    assert script_.read(outline_path)["slides"][0]["visual"] == "line_chart"
    assert work.take({"script": a_script(), "forms": [
        {"slide": "costs", "visual": "bar_chart", "why": "Three costs side by side."}]}) == []
    assert script_.read(outline_path)["slides"][0]["visual"] == "bar_chart"
    assert work.form_changes == [{"slide": "costs", "was": "line_chart", "visual": "bar_chart",
                                  "why": "Three costs side by side."}]

    # The structure owner signs off the new form: its concern is open again.
    from jarvis import sessions

    class Swarm:
        concerns = {c.id: c for c in ps.concerns()}
        signoffs: list = []
        said: list = []

        def say(self, who, text):
            self.said.append((who, text))
    swarm = Swarm()
    ps.forms_changed(swarm, work.form_changes, "close-1")
    assert "line_chart is now bar_chart" in swarm.said[0][1]
    assert swarm.signoffs[-1].concern == "shows_point"
    assert swarm.signoffs[-1].state == sessions.NOT_YET
    assert swarm.signoffs[-1].owner == ps.STRUCTURE
    items = [{"id": 1, "what": "x", "raised_by": [ps.CONTEXT], "concerns": ["background"],
              "fixes": [], "evidence_missing": []}]
    ps.form_item(items, work.form_changes)
    assert items[-1]["raised_by"] == [ps.STRUCTURE] and items[-1]["id"] == 2
    assert "forms" in ps.close_note(ps.Run(doc={"folder": str(tmp_path)},
                                           place=pe.Place(None, "p1"), rows=[], marked={}), [])


# ── a picture is a file that is there; a chart's sourced words are found ─

def _png() -> bytes:
    import struct
    import zlib

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * 4 for _ in range(4))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_a_picture_piece_is_a_file_jarvis_reads_and_draws(tmp_path):
    held = sources(tmp_path)
    script = a_script()
    picture = {"kind": "picture", "text": "The office kitchen", "source": "", "position": "",
               "path": "files/kitchen.png", "rows": []}
    script["slides"][1]["on_screen"] = [script["slides"][1]["on_screen"][0], picture]
    assert any("a picture ('files/kitchen.png'): there is no such file" in p
               for p in script_.problems(script, ["lunch"], held))
    (tmp_path / "files" / "kitchen.png").write_bytes(b"not a picture")
    assert any("cannot be drawn: it is not a PNG" in p
               for p in script_.problems(script, ["lunch"], held))
    (tmp_path / "files" / "kitchen.png").write_bytes(_png())
    assert script_.problems(script, ["lunch"], held) == []


def test_a_chart_s_words_with_a_source_are_found_at_their_position(tmp_path):
    held = sources(tmp_path)
    script = a_script()
    rows = script["slides"][0]["on_screen"][1]["rows"]
    rows[0]["values"][0].update(source="files/survey.md", position="line 2")
    assert script_.problems(script, ["lunch"], held) == []
    rows[2]["values"][0].update(source="files/survey.md", position="line 2")
    assert any("rows[2].values[0] ('Bistro'): the words are not in files/survey.md at line 2"
               in p for p in script_.problems(script, ["lunch"], held))


# ── narration walks the slide (Tim 2026-12-03) ────────────────────────────

def _node(ident, label, shape, tone):
    return {"id": ident, "label": label, "shape": shape, "tone": tone, "when": ""}


def _slide_saying_more_than_it_shows() -> dict:
    """A delivered slide, made general, as its script held it:
    three boxes and a callout on
    screen, one paragraph of narration about much else."""
    return {
        "id": "personal-plan",
        "title": "The personal plan keeps the rules on one machine",
        "on_screen": [
            {"kind": "diagram", "diagram": "flow",
             "text": "In the personal design, the client uses one person’s policy to "
                     "select tools and decide when a call needs approval.",
             "nodes": [_node("policy", "Local client\nPerson’s policy", "document",
                             "accent"),
                       _node("tools", "Offer permitted tools", "box", "neutral"),
                       _node("grant", "Ask before a sensitive call", "box", "good")],
             "links": [{"from": "policy", "to": "tools", "label": "", "style": "arrow"},
                       {"from": "policy", "to": "grant", "label": "", "style": "arrow"}],
             "groups": []},
            {"kind": "callout", "label": "Internal build · 1 March",
             "says": "Signed loader and runtime for macOS, Windows and Linux, each on arm64 "
                     "and x64. Next: one complete user workflow."}],
        "narration": (
            "The personal offer is free or twenty dollars a month in the design. One person "
            "keeps the client and data on their machine, with no server to run. The signed "
            "build establishes that the engine loads and runs; the diagram shows how the "
            "client is meant to handle a task. All six controls are partial. Even on a "
            "checked call, the agent must interpret the policy. Other routes remain, logging "
            "is best effort, and only major decisions are recorded. Some requests lack "
            "identity checks, and none identify the app. Git, the version-history system, "
            "can restore selected changes. Harbor would keep the client, its policy language "
            "and the Acme system that plans and carries out the work."),
        "facts": [], "answers": ["ready-to-share"], "decision": None}


def test_a_string_narration_is_one_cue_lighting_the_first_object():
    slide = _slide_saying_more_than_it_shows()
    [cue] = sv.Built(slide).narration
    assert cue == {"id": "personal-plan-say", "say": slide["narration"],
                   "focus": ["personal-plan-v1"]}
    assert script_.problems({"version": "script/1", "slides": [slide]},
                            ["ready-to-share"]) == []


def test_script_cues_are_built_into_deck_cues_lighting_their_parts(tmp_path):
    slide = _slide_saying_more_than_it_shows()
    slide["narration"] = [
        {"say": "One person's policy decides.", "focus": ["personal-plan-v1-policy"]},
        {"say": "It offers the tools it permits,",
         "focus": ["personal-plan-v1-tools", "personal-plan-v1-l1"]},
        {"say": "and asks before a sensitive call.",
         "focus": ["personal-plan-v1-grant"]},
        {"say": "The signed build runs on three systems.",
         "focus": ["personal-plan-v2"]}]
    script = {"version": "script/1", "slides": [slide]}
    assert script_.problems(script, ["ready-to-share"]) == []
    built = sv.built_slides(script)
    [deck_slide] = built["slides"]
    assert [(c["id"], c["focus"]) for c in deck_slide["narration"]] == [
        ("personal-plan-say-1", ["personal-plan-v1-policy"]),
        ("personal-plan-say-2", ["personal-plan-v1-tools",
                                          "personal-plan-v1-l1"]),
        ("personal-plan-say-3", ["personal-plan-v1-grant"]),
        ("personal-plan-say-4", ["personal-plan-v2"])]
    # Each cue's words are marked and edited on their own.
    assert [u.field for u in script_.units(script) if u.field.startswith("narration")] == [
        f"narration[{n}].say" for n in range(4)]
    edited, applied, _ = script_.apply_edits(script, [
        {"slide": "personal-plan", "field": "narration[3].say", "start": 4,
         "end": 10, "old": "signed", "new": "internal"}])
    assert applied and edited["slides"][0]["narration"][3]["say"].startswith("The internal")
    # It is a deck JARVIS reads, its cues lighting what they name.
    folder = tmp_path / "deck"
    folder.mkdir()
    (folder / "presentation.yaml").write_text(
        yaml.safe_dump(json.loads(json.dumps(_deck_with(built))), sort_keys=False,
                       allow_unicode=True), encoding="utf-8")
    read_source(folder / "presentation.yaml")
    # The author's own cues in the deck source are kept.
    source = _deck_with(built)
    source["slides"][0]["narration"] = [{"id": "mine", "say": "Mine.",
                                         "focus": ["personal-plan-title"]}]
    assert sv.apply(source, script)["slides"][0]["narration"] == \
        [{"id": "mine", "say": "Mine.", "focus": ["personal-plan-title"]}]


def test_a_script_cue_lighting_a_part_the_slide_lacks_is_refused():
    slide = _slide_saying_more_than_it_shows()
    slide["narration"] = [{"say": "The policy.", "focus": ["personal-plan-v1-policy"]},
                          {"say": "The price.", "focus": ["personal-plan-v3"]}]
    [problem] = script_.problems({"version": "script/1", "slides": [slide]},
                                 ["ready-to-share"])
    assert problem.startswith("slide 1 (personal-plan) narration[1] lights "
                              "'personal-plan-v3', which the slide does not have.")
    assert "personal-plan-v1-grant" in problem
    # Nothing else about cues is refused: one long cue lighting one part.
    slide["narration"] = [{"say": " ".join(["word"] * 200),
                           "focus": ["personal-plan-v2"]}]
    assert script_.problems({"version": "script/1", "slides": [slide]},
                            ["ready-to-share"]) == []


def _decision_in_cues() -> dict:
    """package-d30a2ddeb9cb run-4's decision slide, made general: a
    comparison and a hold notice beside the options, its narration three
    cues, the first two lighting the comparison's row, the last the notice."""
    slide = _slide_saying_more_than_it_shows()
    slide["decision"] = {"id": "ready", "question": "Release it?", "options": [
        {"id": "yes", "name": "Yes", "says": "Release."},
        {"id": "no", "name": "No", "says": "Wait."}]}
    slide["narration"] = [{"say": "Here is the flow.", "focus": ["personal-plan-v1"]},
                          {"say": "Release it, or say what to change.",
                           "focus": ["personal-plan-v1-policy", "personal-plan-v1-tools"]},
                          {"say": "Until you answer, it waits.", "focus": ["personal-plan-v2"]}]
    return slide


def test_a_decision_slide_s_cues_light_what_it_shows_one_by_one():
    # Owner-approved narration as cues (2026-12-03) extended to decision
    # slides: each cue is said as its own beat, lighting the objects or the
    # parts it names, never joined into one say lighting nothing.
    part = sv.Built(_decision_in_cues()).decision_part()
    assert "say" not in part
    assert part["narration"] == [
        {"id": "personal-plan-say-1", "say": "Here is the flow.", "focus": ["personal-plan-v1"]},
        {"id": "personal-plan-say-2", "say": "Release it, or say what to change.",
         "focus": ["personal-plan-v1-policy", "personal-plan-v1-tools"]},
        {"id": "personal-plan-say-3", "say": "Until you answer, it waits.",
         "focus": ["personal-plan-v2"]}]
    # One stretch of words is still the decision's one say.
    one = _decision_in_cues()
    one["narration"] = "Here is the flow. Release it?"
    assert sv.Built(one).decision_part()["say"] == "Here is the flow. Release it?"
    assert "narration" not in sv.Built(one).decision_part()


def test_a_decision_s_cues_are_built_lit_and_told_in_turn(tmp_path):
    from jarvis import decision_package as dp, package_deck, presentation_proof as pp
    from jarvis.presentation import compile_deck
    script = {"version": "script/1", "slides": [_decision_in_cues()]}
    built = sv.built_slides(script)
    deck = _deck_with(built)
    deck["slides"] = [{"id": "personal-plan", "type": "decision", "decision": "ready"}]
    deck["decisions"] = [{"id": "ready", "question": "?", "recommended": "yes",
                          "reason": "It is ready.", "text_only": "Two ways of working.",
                          "options": [{"id": "yes", "name": "-", "says": "-"},
                                      {"id": "no", "name": "-", "says": "-"}]}]
    applied = sv.apply(deck, script)
    decision = applied["decisions"][0]
    assert "say" not in decision and [c["id"] for c in decision["narration"]] == [
        "personal-plan-say-1", "personal-plan-say-2", "personal-plan-say-3"]
    assert package_deck.script_problems(script, applied) == []
    # An edit of a cue's words is an edit of that cue in the script; one
    # lighting another part is the script slide's own change.
    edited = copy.deepcopy(applied)
    edited["decisions"][0]["narration"][2]["say"] = "Until you answer, nothing goes out."
    edits, why = sv.script_edits(script, edited)
    assert why == [] and [(e["field"], e["new"]) for e in edits] == [
        ("narration[2].say", "Until you answer, nothing goes out.")]
    relit = copy.deepcopy(applied)
    relit["decisions"][0]["narration"][2]["focus"] = ["personal-plan-v1"]
    assert any("the decision's narration" in w for w in sv.script_edits(script, relit)[1])
    # Built: each cue is a beat after the question, lighting its parts, and
    # no request to choose is added after them.
    folder = tmp_path / "deck"
    folder.mkdir()
    script_.write(tmp_path / "script.yaml", script)
    (folder / "presentation.yaml").write_text(yaml.safe_dump(
        json.loads(json.dumps(applied)), sort_keys=False, allow_unicode=True), encoding="utf-8")
    made = compile_deck(folder / "presentation.yaml", tmp_path / "out")
    story = json.loads((made.package_source / "story.json").read_text())
    [asked] = [s for s in story["slides"] if s.get("waits") == "ready"]
    assert [b["say"] for b in asked["beats"]] == [
        "Here is the flow.",
        "Release it, or say what to change.", "Until you answer, it waits."]
    assert [b["targets"] for b in asked["beats"]] == [
        ["#presentation-main-personal-plan-v1"],
        ["#presentation-main-personal-plan-v1-policy", "#presentation-main-personal-plan-v1-tools"],
        ["#presentation-main-personal-plan-v2"]]
    assert dp.builder().ASK["en"] not in [b["say"] for b in asked["beats"]]
    # The reviewers see what each cue lights and that nothing is left unlit.
    proof = json.loads((made.package_source / pp.PROOF_FILE).read_text())
    [ask] = [s for s in proof["slides"] if s["type"] == "decision"]
    facts = ask["narration_facts"]
    assert [[t["id"] for t in c["lights"]] for c in facts["cues"]] == [
        ["personal-plan-v1"], ["personal-plan-v1-policy", "personal-plan-v1-tools"],
        ["personal-plan-v2"]]
    assert facts["not_lit"] == []
    assert [c.get("focus") for c in ask["narration"]] == \
        [c["focus"] for c in decision["narration"]]


def test_a_decision_s_cue_lights_only_what_it_shows(tmp_path):
    from jarvis.presentation_source import DeckCompileError
    script = {"version": "script/1", "slides": [_decision_in_cues()]}
    deck = _deck_with(sv.built_slides(script))
    deck["slides"] = [{"id": "personal-plan", "type": "decision", "decision": "ready"}]
    deck["decisions"] = [{"id": "ready", "question": "?", "recommended": "yes",
                          "reason": "It is ready.", "text_only": "Two ways of working.",
                          "options": [{"id": "yes", "name": "-", "says": "-"},
                                      {"id": "no", "name": "-", "says": "-"}]}]
    applied = sv.apply(deck, script)
    script_.write(tmp_path / "script.yaml", script)

    def read(change):
        source = copy.deepcopy(applied)
        change(source["decisions"][0])
        folder = tmp_path / f"try-{len(list(tmp_path.iterdir()))}"
        folder.mkdir()
        (folder / "presentation.yaml").write_text(yaml.safe_dump(
            json.loads(json.dumps(source)), sort_keys=False, allow_unicode=True),
            encoding="utf-8")
        return read_source(folder / "presentation.yaml")

    read(lambda d: None)
    with pytest.raises(DeckCompileError, match="not one of the objects this decision shows"):
        read(lambda d: d["narration"][0].update(focus=["yes"]))
    with pytest.raises(DeckCompileError, match="never both"):
        read(lambda d: d.update(say="Choose."))


def test_the_reviewers_get_the_facts_of_a_slide_saying_more_than_it_shows():
    from jarvis import presentation_proof as pp
    [slide] = sv.built_slides({"version": "script/1",
                               "slides": [_slide_saying_more_than_it_shows()]})["slides"]
    facts = pp.narration_facts(slide["title"], slide["objects"], slide["narration"])
    words = len(_slide_saying_more_than_it_shows()["narration"].split())
    assert facts["words"] == words == 116
    assert facts["spoken_seconds"] == round(words * 60 / pp.SPOKEN_WORDS_PER_MINUTE, 1) == 46.4
    [cue] = facts["cues"]
    assert [t["id"] for t in cue["lights"]] == ["personal-plan-v1"]
    # The callout is never lit: the one cue lights the diagram only.
    assert [(p["id"], p["kind"]) for p in facts["not_lit"]] == [
        ("personal-plan-v2", "callout")]
    # Said, not shown: the price, the controls, Harbor and Acme.
    said = facts["said_not_shown"]
    for word in ("twenty", "dollars", "controls", "partial", "harbor", "acme"):
        assert word in said
    # Shown words are not listed, and a short word starting a sentence is
    # no term (so "Git," opening one is not looked for: a plain measure).
    for word in ("policy", "machine", "signed", "the", "all", "even", "git"):
        assert word not in said
    # Cues lighting each part leave nothing unlit.
    cues = [{"id": "c1", "say": "Policy.", "focus": ["personal-plan-v1"]},
            {"id": "c2", "say": "Build.", "focus": ["personal-plan-v2"]}]
    assert pp.narration_facts(slide["title"], slide["objects"], cues)["not_lit"] == []
    # Lighting one node leaves the diagram's other nodes unlit.
    cues = [{"id": "c1", "say": "Policy.", "focus": ["personal-plan-v1-policy"]}]
    assert [p["id"] for p in pp.narration_facts(slide["title"], slide["objects"],
                                                cues)["not_lit"]] == [
        "personal-plan-v1-tools", "personal-plan-v1-grant",
        "personal-plan-v2"]


def test_the_author_is_told_to_talk_through_the_slide():
    from jarvis import package_deck
    sentence = ("Talk through the slide part by part, and put on the slide whatever you want "
                "them to remember.")
    assert role_prompts.TALK_THROUGH == sentence
    assert sentence in role_prompts.PROMPTS["author"].system
    assert role_prompts.AUTHOR_VISUALS.endswith(sentence)
    assert package_deck.TALK_THROUGH == sentence


# ── an SVG picture's parts (2026-12-04, picture-parts option A) ───────────

KITCHEN_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">'
    '<defs><linearGradient id="shade"><stop offset="0" stop-color="#ddd"/></linearGradient></defs>'
    '<rect id="counter" x="20" y="200" width="300" height="120" fill="url(#shade)"/>'
    '<g id="Layer_1"><circle id="kettle" cx="400" cy="120" r="40" fill="#333"/></g></svg>')


def _script_with_kitchen(tmp_path, focus):
    held = sources(tmp_path)
    (tmp_path / "files" / "kitchen.svg").write_text(KITCHEN_SVG, encoding="utf-8")
    script = a_script()
    picture = {"kind": "picture", "text": "The office kitchen", "source": "", "position": "",
               "path": "files/kitchen.svg", "rows": []}
    how = script["slides"][1]
    how["on_screen"] = [how["on_screen"][0], picture]
    how["narration"] = [{"say": "Order by Thursday noon.", "focus": ["how-v1"]},
                        {"say": "The kettle is by the window.", "focus": focus}]
    return script, held


def test_a_cue_lights_an_element_of_an_svg_picture_by_its_id(tmp_path):
    from jarvis import picture_proof
    from jarvis.presentation import compile_deck
    script, held = _script_with_kitchen(tmp_path, ["how-v2-kettle"])
    # Its parts are its drawn elements with an id of lowercase letters,
    # digits and hyphens: never a definition, never another spelling.
    assert picture_proof.prove(tmp_path / "files" / "kitchen.svg").parts == ("counter", "kettle")
    assert script_.problems(script, ["lunch"], held) == []
    # Built into the deck, the cue is kept and lights that element.
    folder = tmp_path / "deck"
    folder.mkdir()
    (tmp_path / "script.yaml").write_text(script_.dump(script), encoding="utf-8")
    source = sv.apply(_deck_with(sv.built_slides(script)), script, folder, held)
    how = next(s for s in source["slides"] if s["id"] == "how")
    assert how["narration"][1]["focus"] == ["how-v2-kettle"]
    (folder / "presentation.yaml").write_text(
        yaml.safe_dump(json.loads(json.dumps(source)), sort_keys=False, allow_unicode=True),
        encoding="utf-8")
    mp.fill_assets(folder / "presentation.yaml")
    made = compile_deck(folder / "presentation.yaml", tmp_path / "compiled")
    targets = json.loads(made.target_index.read_text())
    kettle = next(t for t in targets if t["member"] == "how-v2-kettle")
    assert kettle["kind"] == "part" and kettle["dom_id"] == "presentation-main-how-v2-kettle"
    data = (made.package_source / "presentation-data.js").read_text()
    model = json.loads(data[len("window.PRESENTATION = "):].rstrip().rstrip(";"))
    # Drawn inline, its ids made the object's, its references with them.
    markup = model["pictures"]["how-v2"]
    assert 'id="presentation-main-how-v2-kettle"' in markup
    assert 'fill="url(#presentation-main-how-v2-shade)"' in markup
    assert "<script" not in markup and "href" not in markup
    story = json.loads((made.package_source / "story.json").read_text())
    assert any("#presentation-main-how-v2-kettle" in beat["targets"]
               for slide in story["slides"] for beat in slide["beats"])


def test_a_cue_naming_an_id_the_svg_does_not_have_is_refused(tmp_path):
    script, held = _script_with_kitchen(tmp_path, ["how-v2-toaster"])
    [problem] = script_.problems(script, ["lunch"], held)
    assert "narration[1] lights 'how-v2-toaster', element 'toaster' of the picture " \
           "'files/kitchen.svg', which has no drawn element with that id" in problem
    assert "how-v2-counter, how-v2-kettle" in problem
    # A raster picture has no parts.
    (tmp_path / "files" / "kitchen.png").write_bytes(_png())
    script["slides"][1]["on_screen"][1]["path"] = "files/kitchen.png"
    script["slides"][1]["narration"][1]["focus"] = ["how-v2-kettle"]
    [problem] = script_.problems(script, ["lunch"], held)
    assert "element 'kettle' of the picture 'files/kitchen.png'" in problem
    assert problem.endswith("parts: it has none.")


def test_a_later_run_keeps_the_swarm_s_decided_words_unless_its_slide_is_named(tmp_path):
    from jarvis import deck_words, package_deck, step_cache
    sources(tmp_path)
    old, new = "Nobody pays at the table.", "Nobody pays at the till."
    field = next(u.field for u in script_.units(a_script())
                 if u.slide == "how" and u.text == old)

    def run_of(n: int, revisions: list[dict]) -> ps.Run:
        (tmp_path / f"run-{n}").mkdir()
        run = ps.Run(doc={"folder": str(tmp_path), "package": "package-words",
                          "run": f"run-{n}", "inputs": {"revisions": revisions},
                          "request": {"questions": [{"id": "lunch"}]}},
                     place=pe.Place(None, "p1"), rows=[], marked={})
        script_.write(run.script, a_script())
        return run
    # The first run's swarm decided the words of slide `how`.
    first = run_of(1, [])
    decided = {"id": "p1", "pass": 1, "slide": "how", "field": field, "at": [0, len(old)],
               "passed": old, "proposers": ["editor"], "rounds": [], "run": "run-1",
               "wordings": [{"id": "passed", "words": old, "by": None},
                            {"id": "w1", "words": new, "by": "editor", "round": 0}],
               "revisions_at": 0,
               "end": {"how": "agreed", "round": 1, "wording": "w1", "words": new,
                       "applied": True}}
    step_cache.computed(step_cache.Unit(deck_words.KIND, "how", {"slide": "how"}), first.doc,
                        0.0, value=[decided])

    def restored(revisions: list[dict]) -> tuple[list[str], dict, ps.Run]:
        run = run_of(len(list(tmp_path.glob("run-*"))) + 1, revisions)
        kept: dict = {}
        words = deck_words.DeckWords(run, kept, build=lambda: object(), tool=lambda: {},
                                     layout=lambda s: None)
        return words.restore(a_script()), kept, run
    # A later run keeps them: put back in its script and closed.
    back, kept, run = restored([{"by": "sender", "words": "The costs slide needs a total.",
                                 "run": "run-1"}])
    assert back == ["how"]
    assert script_.read(run.script)["slides"][1]["on_screen"][1]["says"] == new
    assert kept["deck_words"]["proposals"][0]["kept_from"] == "run-1"
    assert "decided by the swarm" in deck_words.closed_why(
        kept, script_.read(run.script), "how", field, 0, 6)
    assert deck_words.decisions_text(kept["deck_words"]["proposals"]) == ""
    # Unless the sender's or the user's own words since name that slide: by
    # its id, its number or its title.
    title = a_script()["slides"][1]["title"]
    for said in ("Change the how slide.", "Slide 2 is wrong.", f"{title} misses the point."):
        for by in ("sender", "tim"):
            back, kept, run = restored([{"by": by, "words": said, "run": "run-1"}])
            assert back == [] and kept["deck_words"]["decided"] == []
            assert script_.read(run.script)["slides"][1]["on_screen"][1]["says"] == old
    # Words given before the decision do not count against it.
    decided["revisions_at"] = 1
    step_cache.computed(step_cache.Unit(deck_words.KIND, "how", {"slide": "how"}), first.doc,
                        0.0, value=[decided], replace=True)
    back, _, _ = restored([{"by": "sender", "words": "Slide 2 is wrong.", "run": "run-1"}])
    assert back == ["how"]
