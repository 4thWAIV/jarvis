"""Sizing by the language (Tim 2026-11-22, construction-drafts.md "Visuals,
the salvage, and sizing"): each layout slot's capacity is worked out by
program from the layout spec at the smallest frame (662 x 489) with every
word at its floor, for every object type (deck_capacity); content over a
slot's capacity, and a slide of only prose over one paragraph, are refused
as the source is read, naming the slot and how much over. No browser."""
from __future__ import annotations

import copy
import json

import pytest
import yaml

from jarvis import deck_capacity, layout_spec, make_package as mp, presentation_proof
from jarvis.presentation import compile_deck
from jarvis.presentation_source import DeckCompileError, read_source

SENTENCE = ("Each repair is checked on the live system before the next one starts, and what "
            "it changed is written to the item it belongs to. ")


def _write(folder, deck) -> object:
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "presentation.yaml"
    source.write_text(yaml.safe_dump(json.loads(json.dumps(deck)), sort_keys=False,
                                     allow_unicode=True), encoding="utf-8")
    return source


def _paragraphs(prefix, texts, role="paragraph"):
    return [{"id": f"{prefix}-{n}", "role": role,
             "runs": [{"id": f"{prefix}-{n}-w", "text": t, "emphasis": "normal"}]}
            for n, t in enumerate(texts, 1)]


def _example_with(objects, title="What changed"):
    deck = copy.deepcopy(mp.EXAMPLE)
    deck["slides"][1].update(title=title, objects=objects,
                             readingOrder=[o["id"] for o in objects])
    deck["slides"][1]["narration"][0]["focus"] = [objects[0]["id"]]
    return deck


def _text(paragraphs, slot="body"):
    return {"id": "changes", "type": "text", "slot": slot, "source": {"reference": "lunch-plan"},
            "paragraphs": paragraphs}


def test_each_slot_s_capacity_is_worked_out_from_the_spec_at_the_smallest_frame():
    spec = layout_spec.spec()
    frame = tuple(spec["frame"]["min"])
    floor = spec["styles"]["body"]["min_px"]
    line = floor * spec["styles"]["body"]["line"]
    slots = deck_capacity.slots()
    assert set(slots) == set(spec["layouts"])
    for layout, named in slots.items():
        boxes = layout_spec.boxes(layout, set(layout_spec.slots_of(layout)))
        for slot, room in named.items():
            w, h = layout_spec.frame_box(boxes[slot], frame)
            assert room["lines"] == int(h / line)
            assert room["chars_per_line"] == int(w // (floor * spec["capacity"]["char_em"]))
    assert slots["title-and-body"]["body"]["lines"] == 22
    assert slots["title-and-body"]["body"]["chars_per_line"] == 78


def test_words_wrap_by_whole_words_and_a_long_word_breaks():
    px = 13
    per = int(100 // (px * layout_spec.spec()["capacity"]["char_em"]))     # 12 characters a line
    assert per == 12
    assert deck_capacity.lines_of("one two three", 100, px) == 2
    assert deck_capacity.lines_of("a" * 30, 100, px) == 3
    assert deck_capacity.lines_of("", 100, px) == 1


def test_text_over_its_slot_is_refused_naming_the_slot_and_how_much_over(tmp_path):
    deck = _example_with([_text(_paragraphs("long", [SENTENCE * 8] * 6))])
    with pytest.raises(DeckCompileError) as caught:
        read_source(_write(tmp_path, deck))
    found = {d.member: d for d in caught.value.diagnostics}
    over = found["changes"]
    assert over.code == "capacity"
    assert over.message.startswith("The body slot of slide what-changed (title-and-body) is over "
                                   "its capacity at 662 x 489, every word at its floor: changes "
                                   "needs ")
    assert "lines of body text where it holds 22: " in over.message and "%) over" in over.message
    assert "Split the slide in two, or show what can be shown" in over.message
    # It is only prose, too: said once for the slide.
    assert "Slide what-changed is only prose" in found["what-changed"].message


def test_at_the_deck_a_refusal_offers_only_what_can_be_done_there(tmp_path):
    # A deck slide is built from its script slide: there the author can say
    # less or show it in another form (the script slide, in `slides` and
    # `forms`) or give it a larger slot; a split goes back to the script
    # stage, which adds the slide with its outline slide. Never "split it
    # across slides" as if the deck could.
    deck = _example_with([_text(_paragraphs("long", [SENTENCE * 8] * 6))])
    with deck_capacity.at_the_deck():
        with pytest.raises(DeckCompileError) as caught:
            read_source(_write(tmp_path, deck))
    found = {d.member: d.message for d in caught.value.diagnostics}
    for message in found.values():
        assert "At the deck: " + deck_capacity.AT_DECK_WAYS in message
        assert "Split the slide in two" not in message and "or split it." not in message
    assert "`slides`" in deck_capacity.AT_DECK_WAYS and "`forms`" in deck_capacity.AT_DECK_WAYS \
        and "larger slot" in deck_capacity.AT_DECK_WAYS \
        and "goes back to the script stage" in deck_capacity.AT_DECK_WAYS \
        and "`outline`" in deck_capacity.AT_DECK_WAYS
    assert deck_capacity.split_words() == deck_capacity.SPLIT
    with deck_capacity.at_the_deck():
        assert deck_capacity.split_words() == deck_capacity.AT_DECK_WAYS
    assert not deck_capacity.at_deck()


def test_a_slide_of_only_prose_over_one_paragraph_goes_back_even_within_its_slot(tmp_path):
    # Four paragraphs of three sentences: within the body slot, past one paragraph.
    deck = _example_with([_text(_paragraphs("dense", [SENTENCE * 3] * 4))])
    slide = read_source(_write(tmp_path / "a", deck), built=True).document.slides[1]
    boxes = layout_spec.boxes(slide.layout, {"body"})
    assert deck_capacity.object_capacity(slide.objects[0], boxes["body"])["fits"]
    with pytest.raises(DeckCompileError) as caught:
        read_source(_write(tmp_path / "b", deck))
    [problem] = caught.value.diagnostics
    assert problem.member == "what-changed" and problem.code == "capacity"
    one = 6 * 78
    assert problem.message.startswith("Slide what-changed is only prose, ")
    assert f"one paragraph here holds about {one}" in problem.message
    assert "Do not put long paragraphs on a slide" in problem.message
    # The same words shown as steps pass; one paragraph of prose passes.
    steps = {"id": "changes", "type": "steps", "slot": "body", "source": {"reference": "lunch-plan"},
             "items": [{"id": f"step-{n}", "title": f"Repair {n}", "says": SENTENCE.strip()}
                       for n in range(1, 5)]}
    read_source(_write(tmp_path / "c", _example_with([steps])))
    read_source(_write(tmp_path / "d", _example_with([_text(_paragraphs("one", [SENTENCE * 2]))])))


def test_a_title_over_its_place_is_refused(tmp_path):
    deck = _example_with([_text(_paragraphs("x", ["Short."]))], title="A title " * 30)
    with pytest.raises(DeckCompileError, match="The title of slide what-changed takes"):
        read_source(_write(tmp_path, deck))


def test_a_table_over_its_slot_is_refused_with_what_to_do(tmp_path):
    deck = copy.deepcopy(mp.EXAMPLE)
    deck["slides"][1] = {
        "id": "what-changed", "type": "content", "title": "Who approves what", "layout": "table",
        "objects": [{"id": "who", "type": "table", "slot": "table", "alt": "Who approves",
                     "source": {"reference": "lunch-plan"}, "head": ["Area", "Needs"],
                     "rows": [{"id": f"who-{n}", "cells": [f"Area {n}", "Your yes, in writing."]}
                              for n in range(1, 30)]}],
        "readingOrder": ["who"],
        "narration": [{"id": "who-cue", "focus": ["who"], "say": "Who approves what."}], "notes": ""}
    with pytest.raises(DeckCompileError, match="The table slot of slide what-changed .* Show fewer "
                                               "rows"):
        read_source(_write(tmp_path, deck))


def test_capacity_is_a_rule_for_writing_a_built_deck_arriving_is_not_held_to_it_again(tmp_path):
    deck = _example_with([_text(_paragraphs("dense", [SENTENCE * 3] * 4))])
    source = _write(tmp_path, deck)
    read_source(source, built=True)
    with pytest.raises(DeckCompileError):
        read_source(source)


def test_the_layout_data_carries_each_object_s_capacity(tmp_path):
    made = compile_deck(_write(tmp_path / "s", mp.VISUALS_EXAMPLE), tmp_path / "out")
    proof = json.loads((made.package_source / presentation_proof.PROOF_FILE).read_text())
    rooms = {o["id"]: o["capacity"] for s in proof["slides"] for o in s.get("objects") or []}
    assert rooms["how-steps"] == {"holds_lines": 22, "needs_lines": rooms["how-steps"]["needs_lines"],
                                  "fits": True}
    assert set(rooms) == {"opening-callout", "how-steps", "cost-figures", "cost-chart", "vote-table",
                          "order-flow", "who-words", "who-tree", "week-cycle", "week-days"}
    assert rooms["order-flow"]["fits"] and rooms["order-flow"]["holds"]["ranks"] >= 4


# ── a decision's slide and the answers slide ─────────────────────────────

def _with_decisions(decisions):
    deck = copy.deepcopy(mp.EXAMPLE)
    deck["decisions"] = decisions
    deck["slides"] = deck["slides"][:2] + [{"id": f"ask-{d['id']}", "type": "decision",
                                            "decision": d["id"]} for d in decisions]
    return deck


def _decision(ident="where-to-eat", **fields):
    return {**copy.deepcopy(mp.EXAMPLE["decisions"][0]), "id": ident, **fields}


def test_a_decision_s_slide_is_held_to_what_the_shared_deck_draws_at_the_floor(tmp_path):
    # Worked out from the shared deck's own layout (deck.css) at 662 x 489:
    # its question, context, options and recommendation, every word at its
    # floor, in the spacing the deck falls back to there.
    assert deck_capacity.css_units(".slide.tight", "padding") == [8, 20, 6]
    read_source(_write(tmp_path / "a", _with_decisions([_decision(context=SENTENCE * 3)])))
    with pytest.raises(DeckCompileError) as refused:
        read_source(_write(tmp_path / "b", _with_decisions([_decision(context=SENTENCE * 14)])))
    said = str(refused.value)
    assert said.startswith("capacity: ") and "[decisions.0]" in said
    assert "The decision where-to-eat (slide ask-where-to-eat) is over what its slide holds at " \
           "662 x 489, every word at its floor" in said
    assert "lines of body text where it holds 27: " in said and "%) over" in said
    assert "the context (`context`) " in said and "characters less" in said


def test_each_field_of_a_decision_is_named_where_it_takes_the_room(tmp_path):
    options = [{"id": f"o{n}", "name": f"Choice {n}", "says": SENTENCE * 3} for n in range(1, 5)]
    with pytest.raises(DeckCompileError) as refused:
        read_source(_write(tmp_path, _with_decisions([_decision(
            question="Which of these four do we take? " * 4, options=options,
            recommended="o1", reason=SENTENCE * 2)])))
    said = str(refused.value)
    assert "option o1's text (`options[0].says`)" in said
    assert "Say less in option o" in said


def test_the_answers_slide_is_held_to_what_it_holds(tmp_path):
    many = [_decision(f"choice-{n}", short=f"The choice about part {n} of the plan",
                      options=[{"id": f"yes-{n}", "name": "Yes", "says": "Go ahead."},
                               {"id": f"no-{n}", "name": "No", "says": "Wait."}],
                      recommended=f"yes-{n}") for n in range(1, 31)]
    with pytest.raises(DeckCompileError, match="The answers slide is over what it holds at 662 x "
                                               "489.* its 30 decisions, a row each"):
        read_source(_write(tmp_path / "many", _with_decisions(many)))
    long = [_decision(options=[{"id": "a", "name": "A very long option name " * 4, "says": "x"},
                               {"id": "b", "name": "B", "says": "y"}], recommended="a")]
    with pytest.raises(DeckCompileError, match="the answer .* of where-to-eat takes .* px where "
                                               "the list holds"):
        read_source(_write(tmp_path / "long", _with_decisions(long)))


def test_a_decision_s_own_picture_beside_pictured_options_yields_to_them():
    # The shared deck draws a decision's own picture beside pictured
    # options, or moves it above them with its words beside it, whichever
    # leaves every option and its Choose bar whole (deck.js arrange); the
    # slide holds what either holds, and refuses what neither does.
    from jarvis.presentation_schema import Decision

    def asked(context, says, own=True):
        return Decision(**{**_decision(), "text_only": None, "context": context,
                           **({"picture": "plate"} if own else {}),
                           "options": [{"id": f"o{n}", "name": f"Choice {n}", "says": says,
                                        "picture": "plate"} for n in range(1, 4)],
                           "recommended": "o1"})

    def needs(d):
        return deck_capacity._decision_parts(deck_capacity._Deck(), d, 0, [d], {})[0]

    beside_held = asked(SENTENCE * 2, SENTENCE)
    assert deck_capacity.decision_problems(beside_held, 0, [beside_held], "ask") == []
    # Its words take the room above the options or beside them, never less
    # than without the picture's column.
    assert needs(beside_held) >= needs(asked(None, SENTENCE, own=False))
    for over in (asked(SENTENCE * 12, SENTENCE), asked(SENTENCE, SENTENCE * 5)):
        [(member, said)] = deck_capacity.decision_problems(over, 0, [over], "ask")
        assert member == "where-to-eat" and "is over what its slide holds" in said
    # A context only the column above the options holds is held to that.
    long = asked(SENTENCE * 3, SENTENCE)
    deck = deck_capacity._Deck()
    side = deck.at(deck_capacity.css_units(".decide.with-context",
                                           "grid-template-columns")[0], True)
    assert deck.lines(long.context, side) * deck.body_line > deck.height
    assert deck_capacity.decision_problems(long, 0, [long], "ask") == []


def test_a_decision_s_objects_are_held_with_its_slide_in_the_band_above_its_options(tmp_path):
    # What a decision slide shows beside its words is drawn on it, in its
    # context area: in the band above the options, sized with the slide; a
    # diagram or chart laid out in what the rest leaves. One object that
    # fits stacked is the band's full width, as tall as it needs.
    def steps(n):
        return {"id": "where-steps", "type": "steps", "slot": "shown",
                "source": {"reference": "lunch-plan"},
                "items": [{"id": f"step-{k}", "title": f"Step {k}", "says": SENTENCE}
                          for k in range(1, n + 1)]}
    source = read_source(_write(tmp_path / "a", _with_decisions([_decision(objects=[steps(2)])])))
    decision = source.document.decisions[0]
    [box] = deck_capacity.shown_boxes(decision, 0, source.document.decisions)
    assert box[2] > 800
    assert deck_capacity.shown(decision, 0, source.document.decisions).arranged == "stacked"
    assert deck_capacity.holds(box)[1] == pytest.approx(
        deck_capacity.needs(decision.objects[0], box).px, abs=0.01)
    with pytest.raises(DeckCompileError) as refused:
        read_source(_write(tmp_path / "b", _with_decisions([_decision(objects=[steps(8)])])))
    assert "the steps where-steps (`objects[0]`)" in str(refused.value)
    # A decision that shows objects has no picture of its own beside them.
    with pytest.raises(DeckCompileError, match="has no picture of its own"):
        read_source(_write(tmp_path / "c", _with_decisions([_decision(
            objects=[steps(1)], picture="nope")])))
    # A slot other than its context area is refused.
    with pytest.raises(DeckCompileError, match="each one's slot is 'shown'"):
        read_source(_write(tmp_path / "d", _with_decisions([_decision(
            objects=[{**steps(1), "slot": "body"}])])))


def _comparison_and_hold_notice():
    """package-d30a2ddeb9cb run-4's decision slide: a comparison table of
    its two options and a callout saying the work waits on him, shown above
    the options."""
    return [{"id": "send-v1", "type": "table", "slot": "shown",
             "source": {"reference": "lunch-plan"}, "head": ["Ready", "Change it"],
             "rows": [{"id": "send-v1-r1", "cells": [
                 "Share now. Your friend can call the published number and check the "
                 "conflicting listings later.",
                 "Hold for a revision. Name what to change or check."]}],
             "alt": "Ready or change it"},
            {"id": "send-v2", "type": "callout", "slot": "shown",
             "source": {"reference": "lunch-plan"},
             "says": "Without your approval, the presentation stays on hold."}]


def test_a_decision_s_objects_each_have_their_own_place_on_its_slide(tmp_path):
    # package-d30a2ddeb9cb run-4: the layout proof gave the comparison and
    # the hold notice the same box (each its column's size at the canvas's
    # origin), so every reviewer read them as drawn over each other. Each
    # object has its own place in the band above the options, at the
    # smallest and the largest frame, and the proof says so. The two fit
    # stacked (Tim 2026-12-04, "band-order"): the table above the notice in
    # the author's order, each the band's full width, both above the
    # options.
    source = read_source(_write(tmp_path / "a", _with_decisions(
        [_decision(objects=_comparison_and_hold_notice())])))
    decisions = source.document.decisions
    assert deck_capacity.shown(decisions[0], 0, decisions).arranged == deck_capacity.STACKED
    table, notice = deck_capacity.shown_boxes(decisions[0], 0, decisions)
    assert table[0] == notice[0] and table[2] == notice[2] > 800
    assert table[1] + table[3] < notice[1] and table[1] > 0
    _, cards = deck_capacity.option_boxes(decisions[0], 0, decisions)
    for frame in presentation_proof.sizes().values():
        a = presentation_proof._inner_px(table, frame)
        b = presentation_proof._inner_px(notice, frame)
        assert a[3] < b[1] and b[2] <= frame[0], frame
        assert a[1] > 0
        assert all(b[3] < presentation_proof._inner_px(c, frame)[1] for c in cards.values())
    assert presentation_proof.prove_decision_bands(source) == []
    [ask] = [s for s in presentation_proof.layout_data(source) if s["type"] == "decision"]
    boxes = [tuple(o["box"]) for o in ask["objects"]]
    assert boxes == [table, notice] and len(set(boxes)) == 2
    assert ask["shown_arranged"] == "stacked"


def _steps(ident, n):
    return {"id": ident, "type": "steps", "slot": "shown", "source": {"reference": "lunch-plan"},
            "items": [{"id": f"{ident}-{k}", "title": f"Step {k}", "says": "Short."}
                      for k in range(1, n + 1)]}


def test_a_decision_s_objects_go_side_by_side_only_when_the_stack_does_not_fit(tmp_path):
    # Two short lists of steps fit the band one under the other; two of
    # four steps each do not, so they are drawn side by side, each in its
    # column as tall as the band, and the built deck draws exactly that.
    fits = read_source(_write(tmp_path / "a", _with_decisions(
        [_decision(objects=[_steps("first", 2), _steps("then", 2)])])))
    over = read_source(_write(tmp_path / "b", _with_decisions(
        [_decision(objects=[_steps("first", 4), _steps("then", 4)])])))
    assert deck_capacity.shown(fits.document.decisions[0], 0,
                               fits.document.decisions).arranged == "stacked"
    d = over.document.decisions
    arrangement = deck_capacity.shown(d[0], 0, d)
    assert arrangement.arranged == "columns"
    a, b = arrangement.places
    assert a[1] == b[1] and a[0] + a[2] < b[0] and a[3] == b[3]
    band = deck_capacity._band_of(d[0], 0, d)
    assert a[3] == band.height and a[2] == band.column
    assert presentation_proof.prove_decision_bands(over) == []
    [ask] = [s for s in presentation_proof.layout_data(over) if s["type"] == "decision"]
    assert ask["shown_arranged"] == "columns"


def test_the_proof_refuses_stacked_objects_out_of_the_author_s_order(tmp_path, monkeypatch):
    source = read_source(_write(tmp_path / "a", _with_decisions(
        [_decision(objects=_comparison_and_hold_notice())])))
    d = source.document.decisions
    table, notice = deck_capacity.shown_boxes(d[0], 0, d)
    monkeypatch.setattr(deck_capacity, "shown_boxes", lambda *_: [notice, table])
    said = [f.message for f in presentation_proof.prove_decision_bands(source)]
    assert "The callout send-v2 on decision where-to-eat's slide is not below the table " \
           "send-v1 before it at 662 x 489: stacked, its objects are drawn top to bottom in " \
           "the author's order." in said


def test_the_proof_refuses_a_decision_s_objects_drawn_over_each_other(tmp_path, monkeypatch):
    source = read_source(_write(tmp_path / "a", _with_decisions(
        [_decision(objects=_comparison_and_hold_notice())])))
    [same, _] = deck_capacity.shown_boxes(source.document.decisions[0], 0,
                                          source.document.decisions)
    monkeypatch.setattr(deck_capacity, "shown_boxes", lambda d, i, ds: [same] * len(d.objects))
    failures = presentation_proof.prove_decision_bands(source)
    assert {f.frame for f in failures} == set(presentation_proof.sizes().values())
    assert "The table send-v1 and the callout send-v2 on decision where-to-eat's slide " \
           "overlap at 662 x 489." in [f.message for f in failures]


def test_each_decision_name_over_its_share_of_the_answers_slide_is_named(tmp_path):
    # Five decisions whose names (their slides' titles) take six lines each
    # in the answers list's narrow first column: each is named, with its
    # share, so the author can shorten every one in one pass.
    five = [_decision(f"choice-{n}", short=f"Keep the private-constructor check while classes {n}",
                      options=[{"id": f"yes-{n}", "name": "Yes", "says": "Go ahead."},
                               {"id": f"no-{n}", "name": "No", "says": "Wait."}],
                      recommended=f"yes-{n}") for n in range(1, 6)]
    with pytest.raises(DeckCompileError) as refused:
        read_source(_write(tmp_path / "five", _with_decisions(five)))
    said = str(refused.value)
    for n in range(1, 6):
        assert f"choice-{n}'s name there" in said
    assert "where each of the 5 has about" in said


def test_three_decisions_whose_names_wrap_inside_their_buttons_are_each_named(tmp_path):
    # package-27ac543268ef: three titles of about 55 characters wrap to 8
    # lines inside the row's button (its padding taken off the column), 6
    # at the bare column; counted at the bare column no name looked over
    # its share, so only "the tallest row" was said and the author could
    # not tell which titles to shorten. Each is named with its share.
    titles = ["The conversation replaces the page inside the same panel",
              "Move the live transcript into the window while it is open",
              "Where the four-line strip goes when both views are shown"]
    three = [_decision(f"pick-{n}", short=t,
                       options=[{"id": f"a-{n}", "name": "Move the strip", "says": "Move it."},
                                {"id": f"b-{n}", "name": "Keep both views", "says": "Keep."}],
                       recommended=f"a-{n}") for n, t in enumerate(titles, 1)]
    with pytest.raises(DeckCompileError) as refused:
        read_source(_write(tmp_path / "three", _with_decisions(three)))
    said = str(refused.value)
    for n in range(1, 4):
        assert f"pick-{n}'s name there" in said
    assert "The tallest row" not in said


def test_each_option_of_a_decision_has_its_box_on_its_slide(tmp_path):
    # A real run's reviewers read a decision slide's options with no box to
    # read them by. Each option's card is laid out by the same program that
    # sizes the slide: in the grid below the band of what the slide shows,
    # side by side in a row, none over another or past the slide, at the
    # smallest and the largest frame.
    source = read_source(_write(tmp_path / "a", _with_decisions(
        [_decision(objects=_comparison_and_hold_notice())])))
    decisions = source.document.decisions
    d = decisions[0]
    arranged, cards = deck_capacity.option_boxes(d, 0, decisions)
    assert list(cards) == [o.id for o in d.options] and "below the band" in arranged
    band = max(b[1] + b[3] for b in deck_capacity.shown_boxes(d, 0, decisions))
    boxes = list(cards.values())
    assert all(b[1] >= band for b in boxes)
    for frame in presentation_proof.sizes().values():
        drawn = [presentation_proof._inner_px(b, frame) for b in boxes]
        for i, a in enumerate(drawn):
            assert a[0] > 0 and a[2] <= frame[0] and a[3] <= frame[1], frame
            for b in drawn[i + 1:]:
                assert not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])
    # Laid out as the slide is sized: its card's least height at the floor.
    at: dict = {}
    deck_capacity._decision_parts(deck_capacity._Deck(), d, 0, decisions,
                                  deck_capacity._parents(decisions), options_at=at)
    small = presentation_proof.sizes()["smallest"]
    assert layout_spec.frame_box(boxes[0], small)[1] == pytest.approx(max(at["cards"]), abs=0.01)
    [ask] = [s for s in presentation_proof.layout_data(source) if s["type"] == "decision"]
    for option in ask["options"]:
        assert tuple(option["box"]) == cards[option["id"]]
        assert set(option["size_px"]) == set(presentation_proof.sizes())
    assert ask["options_arranged"] == arranged


def test_a_decision_s_layout_data_says_which_words_are_drawn_and_where(tmp_path):
    # The reason is drawn: on the recommends line, after "Recommended:
    # <name>." (deck.js decisionSlide). Each listed field says whether the
    # deck draws it and where, so a reviewer never guesses.
    source = read_source(_write(tmp_path / "a", _with_decisions(
        [_decision(context="Lunch is at noon.")])))
    [ask] = [s for s in presentation_proof.layout_data(source) if s["type"] == "decision"]
    d = source.document.decisions[0]
    rec = next(o for o in d.options if o.id == d.recommended)
    drawn = ask["drawn"]
    assert drawn["reason"] == {"drawn": True, "where": (
        f"on the recommends line, below the question, after 'Recommended: {rec.name}.', "
        f"in body size")}
    assert drawn["context"]["drawn"] and "below the recommends line" in drawn["context"]["where"]
    assert drawn["say"]["drawn"] is False and drawn["objects"]["drawn"] is False
    assert drawn["question"]["drawn"] and drawn["options"]["drawn"]
    assert set(ask["text_px_range"]) - {"option_name", "says"} <= set(drawn)
    # No context is said to be not drawn; with a picture of its own, it is
    # drawn in the picture's column.
    plain = presentation_proof.decision_drawn(d.model_copy(update={"context": None}))
    assert plain["context"] == {"drawn": False, "why": "this decision has no context"}
    pictured = presentation_proof.decision_drawn(d.model_copy(update={"picture": "plate"}))
    assert "the decision's own picture" in pictured["context"]["where"]
