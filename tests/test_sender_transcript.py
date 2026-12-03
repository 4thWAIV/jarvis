"""The sending session's transcript, by turn (sender_transcript.py, the
owner's design of 2026-12-03): the gather step writes it turn by turn from a
Claude Code or a Codex transcript, reads its turns back, searches it at
gather (the presearch) and keeps what it finds in one evidence file of
its own, under the room one model call takes; the mark step never marks
the whole transcript; the author and the swarm read it with two tools on
their own tool server."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from jarvis import (evidence_structured as es, evidence_tiers, package_evidence as pe,
                    package_gather, package_mark, role_mcp, roles, sender_transcript as st,
                    session_transcript)

# The extraction call that failed refused "Input exceeds the maximum length
# of 1048576 characters".
CALL_LIMIT = 1_048_576


def _claude_lines() -> list[dict]:
    return [
        {"type": "user", "message": {"role": "user", "content": "Count the pieces."},
         "timestamp": "2026-11-30T10:00:00Z"},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls pieces"}}]},
         "timestamp": "2026-11-30T10:00:01Z"},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "a\nb\nc"}]},
         "timestamp": "2026-11-30T10:00:02Z"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Looking."}]}},
        {"type": "assistant", "message": {"content": [{"type": "text",
                                                       "text": "There are three pieces."}]}},
        {"type": "user", "message": {"role": "user", "content": "Now the kiln temperature."},
         "timestamp": "2026-11-30T11:30:00Z"},
        {"type": "assistant", "message": {"content": [{"type": "text",
                                                       "text": "The kiln runs at 1240 C."}]},
         "timestamp": "2026-11-30T11:30:05Z"},
    ]


def _codex_lines() -> list[dict]:
    def item(payload, at):
        return {"type": "response_item", "payload": payload, "timestamp": at}
    return [
        item({"type": "message", "role": "user",
              "content": [{"type": "input_text", "text": "Count the pieces."}]},
             "2026-11-30T10:00:00Z"),
        item({"type": "function_call", "name": "shell", "call_id": "c1",
              "arguments": json.dumps({"command": ["ls", "pieces"]})}, "2026-11-30T10:00:01Z"),
        item({"type": "function_call_output", "call_id": "c1", "output": "a\nb\nc"},
             "2026-11-30T10:00:02Z"),
        item({"type": "message", "role": "assistant",
              "content": [{"type": "output_text", "text": "There are three pieces."}]},
             "2026-11-30T10:00:03Z"),
        item({"type": "message", "role": "user",
              "content": [{"type": "input_text", "text": "Now the kiln temperature."}]},
             "2026-11-30T11:30:00Z"),
        item({"type": "message", "role": "assistant",
              "content": [{"type": "output_text", "text": "The kiln runs at 1240 C."}]},
             "2026-11-30T11:30:05Z"),
    ]


def _written(tmp_path, monkeypatch, engine: str, lines: list[dict]) -> str:
    path = tmp_path / f"{engine}.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    monkeypatch.setattr(session_transcript, "find", lambda e, s: path if e == engine else None)
    text, source = package_gather.sender_session_text(engine, "s1")
    assert source == str(path)
    return text


@pytest.mark.parametrize("engine,lines", [("claude", _claude_lines()), ("codex", _codex_lines())])
def test_the_transcript_is_written_turn_by_turn_from_either_brain(tmp_path, monkeypatch,
                                                                    engine, lines):
    text = _written(tmp_path, monkeypatch, engine, lines)
    assert "## Turn 1, 2026-11-30 10:00:00 UTC" in text
    assert "## Turn 2, 2026-11-30 11:30:00 UTC" in text
    first, second = text.split("## Turn 2")
    command = "ls pieces" if engine == "claude" else '["ls", "pieces"]'
    assert f"### 1. {command}" in first and "a\nb\nc" in first
    assert "### Final message of turn 1\n\nThere are three pieces." in first
    assert "Looking." not in text                       # only a turn's last words
    assert "### Final message of turn 2\n\nThe kiln runs at 1240 C." in second
    # Read back by turn, each with where it is in the whole transcript.
    found = st.turns(text)
    assert [(t.number, t.when) for t in found] == [(1, "2026-11-30 10:00:00 UTC"),
                                                  (2, "2026-11-30 11:30:00 UTC")]
    lines_of = text.split("\n")
    for t in found:
        assert text[t.start:].startswith(f"## Turn {t.number}, ")
        assert lines_of[t.first_line - 1].startswith(f"## Turn {t.number}, ")
    assert found[-1].end == len(text)
    # The structured reader still reads its commands and their outcomes.
    facts = {(f.field, f.value) for f in es.read_structured(es.SENDER_SESSION, es.TRANSCRIPT,
                                                            text)}
    assert ("command", command) in facts and ("outcome", "a\nb\nc") in facts


def _transcript(turns: list[tuple[str, str, str]], start: float = 1_764_496_800.0) -> str:
    """A transcript in the gather step's layout: each turn (command, its
    result, final message)."""
    out = ["# The sending session s1", "", "Source: /x", "", st.LAYOUT, ""]
    for n, (command, result, final) in enumerate(turns, 1):
        out += [st.turn_heading(n, start + 60 * n), ""]
        if command:
            fence = package_gather._fence_for(result)
            out += [f"### {n}. {command}", "", fence, result, fence, ""]
        out += [st.final_heading(n), "", final, ""]
    return "\n".join(out)


def test_a_turn_heading_quoted_in_a_result_or_after_an_open_fence_is_no_turn():
    quoted = st.turn_heading(2, 1_764_496_860.0)
    text = _transcript([("cat old.md", f"{quoted}\nold words", "Read it."),
                        ("", "", "Here is a fence I never close:\n```\nstill open"),
                        ("echo three", "three", "Done.")])
    found = st.turns(text)
    assert [t.number for t in found] == [1, 2, 3]
    assert "old words" in text[found[0].start:found[0].end]
    assert "echo three" in text[found[2].start:found[2].end]
    assert "## Turn 7, x" not in text and st.turns("## Turn 7, x\n") == []


def test_find_by_words_turn_and_time_and_read_turns_a_page_at_a_time(tmp_path):
    folder = tmp_path / "evidence"
    (folder / "jarvis").mkdir(parents=True)
    text = _transcript([("ls", "a b", "Nothing yet."),
                        ("make kiln", "kiln heats to 1240", "The kiln is hot."),
                        ("ls glaze", "glaze.txt", "Glaze and kiln both ready."),
                        ("cat big", "x " * 40_000, "Big.")])
    (folder / st.TRANSCRIPT).write_text(text)
    tools = st.Transcript(folder)
    found = tools.find("kiln glaze")
    assert [t["turn"] for t in found["turns"]] == [3, 2]       # both words first
    assert found["turns"][0]["words_held"] == ["kiln", "glaze"]
    assert all(line.split(":")[0].isdigit() for line in found["turns"][0]["lines_holding_them"])
    assert found["turns_in_all"] == 4 and found["characters_in_all"] == len(text)
    assert tools.find(turn=2)["turns"][0]["turn"] == 2
    began = st.turns(text)[2].at
    when = st.time.strftime("%Y-%m-%d %H:%M:%S", st.time.gmtime(began + 30))
    assert tools.find(at=when)["turns"][0]["turn"] == 3
    assert tools.find(at="2000-01-01 00:00")["turns"] == []
    with pytest.raises(ValueError):
        tools.find(turn=9)
    # Turns 2 to 3 whole in one page; turn 4, longer than a page, page by page.
    read = tools.read(2, 3)
    assert read["next_offset"] is None and "make kiln" in read["text"] \
        and "glaze.txt" in read["text"]
    pages, offset = [], 0
    while offset is not None:
        page = tools.read(4, 4, offset)
        assert len(page["text"]) <= st.PAGE_CHARS
        pages.append(page["text"])
        offset = page["next_offset"]
    t4 = st.turns(text)[3]
    assert len(pages) > 1 and "".join(pages) == text[t4.start:t4.end]
    # Through the role's tool server, as JSON.
    ok, said = st.call(tools, st.READ, {"first": 1})
    assert ok and json.loads(said)["turns"] == "1-1"
    assert st.call(tools, st.FIND, {})[0] is False


def test_a_role_out_of_its_share_or_with_no_transcript_is_told_why(tmp_path):
    folder = tmp_path / "evidence"
    (folder / "jarvis").mkdir(parents=True)
    (folder / st.TRANSCRIPT).write_text(_transcript([("ls", "a", "Done.")]))
    (folder / pe.MANIFEST).write_text(json.dumps([{"stored": st.TRANSCRIPT,
                                                   "knowledge_state": pe.PROBABLY_NOT}]))
    ok, said = st.call(st.Transcript(folder, (pe.KNOWS, pe.HAD_ACCESS)), st.FIND,
                       {"words": "ls"})
    assert not ok and "share" in said
    ok, said = st.call(st.Transcript(tmp_path / "none"), st.FIND, {"words": "ls"})
    assert not ok and "no transcript" in said


def test_the_author_and_the_swarm_have_the_tools_on_their_own_server_on_both_brains():
    has = {name for name, r in roles.ROLES.items() if set(st.NAMES) <= set(r.tools)}
    assert has == {"author", "editor", "context_owner", "structure_owner"}
    # Tim's reader reads only what he knows and had access to: never the
    # transcript, which he probably does not know.
    assert not set(st.NAMES) & set(roles.role("tims_reader").tools)
    for name in has:
        listed = {s["name"] for s in role_mcp.tool_specs(name)}
        assert set(st.NAMES) <= listed
    # Both brains launch a role with its release's tools, named on its own
    # tool server.
    assert all(roles.tool_name(t).startswith("mcp__jarvis_role__") for t in st.NAMES)


def test_the_tool_server_answers_the_transcript_tools(tmp_path, monkeypatch):
    folder = tmp_path / "evidence"
    (folder / "jarvis").mkdir(parents=True)
    (folder / st.TRANSCRIPT).write_text(_transcript([("ls", "a", "Done.")]))
    monkeypatch.setattr(role_mcp, "ROLE", "author")
    monkeypatch.setattr(role_mcp, "TRANSCRIPT", st.Transcript(folder))
    ok, said, _ = role_mcp._answer(st.FIND, {"turn": 1})
    assert ok and json.loads(said)["turns"][0]["lines"]
    monkeypatch.setattr(role_mcp, "ROLE", "tims_reader")
    ok, said, _ = role_mcp._answer(st.FIND, {"turn": 1})
    assert not ok


# ── the presearch ─────────────────────────────────────────────────────────

def _sections(text: str) -> list[str]:
    """The sections the engine keeps for the transcript: the content
    child's own reader."""
    from jarvis import content_sections
    return [s.text for s in content_sections.extract(text.encode(), "sender-session.md").sections]


def test_a_section_found_is_placed_in_its_turn_and_kept_with_the_turns_around_it():
    text = _transcript([("ls", "a", "Nothing yet."), ("ls", "b", "Still nothing."),
                        ("make kiln", "the kiln reached 1240", "The kiln is hot."),
                        ("ls", "c", "After."), ("ls", "d", "Much later.")])
    all_turns = st.turns(text)
    sections = _sections(text)
    kiln = next(i for i, s in enumerate(sections) if "1240" in s)
    later = next(i for i, s in enumerate(sections) if "Much later" in s)
    found = st.hit_turns(text, all_turns, sections, [
        ("How hot is the kiln?", {"meaning": [kiln], "words": [kiln, later]})])
    assert set(found) == {3, 5}
    assert found[3].by == {"How hot is the kiln?": ["meaning", "words"]}
    body, excerpts = st.found_text(text, all_turns, found, ["How hot is the kiln?"], [])
    assert excerpts == 1                        # turns 2 to 5: 2-4 and 4-5 joined
    assert "## Excerpt 1: turns 2 to 5" in body and "Nothing yet." not in body
    t3 = all_turns[2]
    assert (f"Turn 3, {t3.when}, lines {t3.first_line}-{t3.last_line}, characters "
            f"{t3.start}-{t3.end}: found for \"How hot is the kiln?\" (meaning, words).") in body
    assert text[all_turns[1].start:all_turns[4].end].rstrip("\n") in body
    # The found file is read as a transcript: its commands and outcomes.
    facts = {(f.field, f.value) for f in es.read_structured(es.SENDER_SESSION_FOUND,
                                                            es.TRANSCRIPT, body)}
    assert ("command", "make kiln") in facts
    assert es.type_of(es.SENDER_SESSION_FOUND, pe.JARVIS_TYPE, body.encode()) == es.TRANSCRIPT


def test_found_turns_past_the_room_are_named_and_a_long_turn_is_cut_closed(monkeypatch):
    monkeypatch.setattr(st, "FOUND_MAX", 3_000)
    monkeypatch.setattr(st, "TURN_MAX", 1_000)
    text = _transcript([("cat one", "one " * 500, "First.")]
                       + [("ls", f"r{n} " * 80, f"Turn {n}.") for n in range(2, 30)])
    all_turns = st.turns(text)
    found = {n: st.Found(all_turns[n - 1], {"q": ["words"]}) for n in (1, 10, 20, 28)}
    body, excerpts = st.found_text(text, all_turns, found, ["q"], [])
    assert "Turn 1 is cut here for room" in body
    # The cut result's fence is closed, so the next turn is not swallowed.
    blocks = es.fences(body)
    assert all(b.outer_end < len(body) for b in blocks)
    assert "Not given here for room" in body
    assert "## Turn 20," not in body and "## Turn 10," in body
    assert len(body) < 3_000 + 2_000           # the room, and the list naming every turn


def test_presearch_fills_the_found_file_from_the_engine_s_sections(tmp_path, monkeypatch):
    """The gather step's presearch: each search's section indexes placed in
    turns, written as one evidence file with its own row."""
    text = _transcript([("ls", "a", "Nothing."), ("make kiln", "1240 reached", "Hot."),
                        ("ls", "b", "After.")])
    sections = _sections(text)
    kiln = next(i for i, s in enumerate(sections) if "1240" in s)
    asked = []

    def search(term, item, way):
        asked.append((term, item, way))
        return [kiln] if way == "meaning" else []
    monkeypatch.setattr(package_gather, "TRANSCRIPT_SEARCH", lambda: search)
    monkeypatch.setattr(package_gather, "TRANSCRIPT_SECTIONS", lambda item: sections)

    class Place:
        folder = tmp_path
        path = "/packages/p/evidence"

        def item(self, stored):
            return f"{self.path}/{stored}"

        def write(self, stored, data):
            return pe.write_file(tmp_path / stored, data)
    g = package_gather.Gathering.__new__(package_gather.Gathering)
    g.doc = {"request": {"questions": [{"id": "q", "text": "How hot is the kiln?"}],
                         "evidence": []}}
    g.place, g.rows, g._stored, g._names = Place(), [], {}, set()
    assert package_gather.presearch(g) is None          # no transcript gathered
    g.jarvis(pe.SENDER_SESSION, text, "/x")
    row = package_gather.presearch(g)
    assert row.stored == pe.SENDER_SESSION_FOUND and row.knowledge_state == pe.PROBABLY_NOT
    assert {(t, w) for t, _, w in asked} == {("How hot is the kiln?", "meaning"),
                                            ("How hot is the kiln?", "words")}
    assert all(i == "/packages/p/evidence/jarvis/sender-session.md" for _, i, _ in asked)
    found = (tmp_path / pe.SENDER_SESSION_FOUND).read_text()
    assert "## Excerpt 1: turns 1 to 3" in found and "1240 reached" in found


# ── a transcript past one model call ──────────────────────────────────────

def _long_transcript() -> str:
    """Over a model call's 1,048,576 characters, its prose over it too: 400
    turns, each a long result and a long final message, one about a kiln."""
    turns = []
    for n in range(1, 401):
        about = "The kiln firing schedule changed to 1240 C." if n == 217 else \
            f"Routine step {n} finished as planned."
        turns.append((f"run step {n}", f"step {n} output line\n" * 120,
                      (about + " ") * 1 + ("Nothing else of note happened in this turn. " * 60)))
    return _transcript(turns)


def test_mark_never_sends_a_transcript_past_one_call_and_the_found_file_fits(tmp_path):
    text = _long_transcript()
    prose = es.prose_of(es.SENDER_SESSION, es.TRANSCRIPT, text).text
    assert len(text) > CALL_LIMIT and len(prose) > CALL_LIMIT
    # The presearch's file: what the engine's sections found, with its turns.
    all_turns = st.turns(text)
    sections = _sections(text)
    hits = [i for i, s in enumerate(sections) if "kiln" in s]
    found = st.hit_turns(text, all_turns, sections, [
        ("When did the kiln schedule change?", {"meaning": hits, "words": hits})])
    assert set(found) == {217}
    body, excerpts = st.found_text(text, all_turns, found,
                                   ["When did the kiln schedule change?"], [])
    assert excerpts == 1 and "turns 216 to 218" in body and len(body) < st.FOUND_MAX
    # The mark step's file selection: the whole transcript left out, the
    # found file in, every file it sends one call under the limit.
    place = pe.Place(None, "package-p")
    rows = []
    for stored, words in ((pe.SENDER_SESSION, text), (pe.SENDER_SESSION_FOUND, body)):
        sha, size = place.write(stored, words.encode())
        rows.append(pe.Row(stored.rsplit("/", 1)[-1], pe.JARVIS_TYPE, "/x", stored, sha, size))
    files = package_mark.to_mark(place, rows)
    assert [f.stored for f in files] == [pe.SENDER_SESSION_FOUND]
    assert all(len(f.view.text) < CALL_LIMIT and len(f.text) < CALL_LIMIT for f in files)
    # Extraction is asked for the found file only.
    asked = package_mark._extraction_asks(files)
    assert [f.stored for f, _ in asked] == [pe.SENDER_SESSION_FOUND]


def test_the_map_names_the_whole_transcript_and_how_to_read_it(tmp_path):
    rows = [pe.Row("s", pe.JARVIS_TYPE, "/x", pe.SENDER_SESSION, "0", 10,
                   knowledge_state=pe.PROBABLY_NOT)]
    shown = evidence_tiers.Evidence(rows, {pe.SENDER_SESSION: "# x"}, {}, []).map()
    entry = shown["files"][0]
    assert entry["tiers"] is None and "find_in_sender_transcript" in entry["not_marked"]
