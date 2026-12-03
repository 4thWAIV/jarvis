"""A participant's first message of the evidence and the author's batch
search (working_set.py, role_search.py; construction-drafts.md "The
author's material in tiers, ordered by source", Tim 2026-12-02): High in
source order and the map of what Medium and Low hold, packed to the model's
window, never over it, saying what was left out; and several searches run
at once."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

from jarvis import evidence_tiers, model_tiers, pages, role_mcp, role_search, roles, working_set


@dataclass
class Row:
    stored: str
    knowledge_state: str = "probably_does_not_know"
    file_type: str = "prose"
    type: str = "file"
    size: int = 0


def _large(files: int = 40, sentences: int = 400):
    """Evidence far past any window: `files` files of `sentences` marked
    sentences each, every one bearing on a question."""
    rows, texts, entries = [], {}, []
    for f in range(files):
        name = f"files/f{f}.md"
        parts, said, at = [], [], 0
        for n in range(sentences):
            words = f"Sentence {n} of file {f} says something worth reading about the plan. "
            parts.append({"id": f"s{n}", "segment": words.strip(), "kind": "sentence",
                          "position": {"start": at, "end": at + len(words) - 1},
                          "scores": {"background": 0.6}})
            said.append({"item": f"s{n}", "scores": {"q1": 0.5 + (n % 50) / 100}})
            at += len(words)
        text = f"# File {f}\n" + "".join(p["segment"] + " " for p in parts)
        texts[name] = text
        rows.append(Row(name, size=len(text)))
        entries.append({"file": name, "marks": {"parts": parts, "questions": said,
                                                 "facts": []}})
    return rows, texts, {"files": entries}


def test_the_first_message_never_exceeds_its_budget_on_a_large_evidence():
    rows, texts, marked = _large()
    whole = sum(pages.tokens(t) for t in texts.values())
    for engine, model in (("claude", "opus"), ("codex", "gpt-6.2-astra")):
        budget = pages.budget(model_tiers.Pick(engine, model, 1, "test", [model]), "author")
        room = working_set.room(budget)
        assert room <= budget.window // 2, "never over half the window"
        assert budget.fits(room, budget.answer_most)
        assert whole > room, "the evidence is past the window whole"
        looked = [{"tool": "knowledge_search", "query": "q", "hits": [
            {"path": f"/x/{n}.md", "score": 0.5, "text": "hit " * 400} for n in range(50)]}]
        ws = working_set.build(rows, texts, marked, ["q1"], looked, room, reads="its tools.")
        assert ws.tokens <= room
        assert ws.cut and ws.given["high"] < ws.total["high"]
        assert ws.text.count("<file ") == len(rows), "the map names every file"
        assert "high_not_given=" in ws.text and "The room did not hold" in ws.text
        assert "its tools." in ws.text


def _small():
    rows = [Row("files/a.md"), Row("files/b.md", "knows")]
    texts = {"files/a.md": "# A plan\nLow one. High one. Not asked.\n" + "Unmarked words. " * 200,
             "files/b.md": "Known thing here. More."}
    marked = {"questions": [{"id": "q1", "asks": "Build it?"},
                            {"id": "background", "asks": "background"}], "files": [
        {"file": "files/a.md", "marks": {"parts": [
            {"id": "s1", "segment": "Low one.", "position": {"start": 9, "end": 17},
             "scores": {"evidence": 0.9}},
            {"id": "s2", "segment": "High one.", "position": {"start": 18, "end": 27},
             "scores": {"background": 0.7}},
            {"id": "s3", "segment": "Not asked.", "position": {"start": 28, "end": 38},
             "scores": {"filler": 0.9}}],
            "questions": [{"item": "s1", "scores": {"q1": 0.6}},
                          {"item": "s2", "scores": {"q1": 0.9, "background": 0.8}},
                          {"item": "s3", "scores": {"q1": 0.4, "background": 0.9}}],
            "facts": []}},
        {"file": "files/b.md", "marks": {"parts": [
            {"id": "s1", "segment": "Known thing here.", "position": {"start": 0, "end": 17},
             "scores": {"known-to-him": 0.8}}],
            "questions": [{"item": "s1", "scores": {"q1": 0.6}}], "facts": []}}]}
    return rows, texts, marked


def test_the_first_message_is_high_in_source_order_and_the_map():
    """Tim 2026-12-02: High in source order plus a map of what Medium and
    Low hold per file and question; never the evidence whole."""
    rows, texts, marked = _small()
    ws = working_set.build(rows, texts, marked, ["q1"], [], 10_000, reads="its tools.")
    assert "<document" not in ws.text, "no file whole"
    assert "Unmarked words." not in ws.text, "unmarked text is never given"
    high = ws.text.split("<high>")[1]
    assert high.index("Low one.") < high.index("High one."), "the file's own order"
    assert "[s1 q1 .6 evidence .9] Low one." in high
    assert "[s2 q1 .9 background .7] High one." in high
    assert "Not asked." not in high, "a remove label on no question is Low"
    assert "Known thing here." not in high, \
        "bearing on a question with a remove label is Medium, whatever he knows"
    assert '<from file="files/a.md" state="probably_does_not_know">' in high
    assert ws.text.index("<map>") < ws.text.index("<high>")
    assert '<file path="files/b.md" type="prose" size="0" state="knows" high="0" ' \
           'medium="1" low="0"' in ws.text, "never tiered by what he knows"
    assert '<question id="q1" high="2" medium="1" low="0"' in ws.text
    assert '<question id="none" high="0" medium="0" low="1"' in ws.text
    assert "q1: Build it?" in ws.text, "the legend names the questions"
    assert "High (given here, in source order)" in ws.text, "the legend says the tiers"
    assert ws.given == {"high": 2, "hits": 0}
    assert ws.total == {"high": 2, "medium": 1, "low": 1, "hits": 0}
    assert ws.tokens < 10_000 and "its tools." in ws.text


def test_past_its_room_high_left_out_is_counted_in_the_map():
    rows, texts, marked = _small()
    whole = working_set.build(rows, texts, marked, ["q1"], [], 10_000, reads="x")
    small = whole.tokens - 5 + working_set.NOTE_TOKENS - pages.tokens(
        whole.text.split("<left_out>")[1])
    cut = working_set.build(rows, texts, marked, ["q1"], [], small, reads="x")
    assert "Low one." in cut.text and "High one." not in cut.text.split("<high>")[1]
    assert cut.given["high"] == 1 and 'high_not_given="1"' in cut.text
    assert "The room did not hold 1 High items" in cut.text


def test_a_file_s_one_line_is_its_first_heading_else_its_first_sentence():
    assert evidence_tiers.summary_line("intro\n## The plan ##\nmore") == "The plan"
    assert evidence_tiers.summary_line('{\n  "x": 1,\n  "plainly": "It moves. Then"}') \
        .startswith('"x": 1')
    assert evidence_tiers.summary_line("First one here. Second.") == "First one here."


def test_the_batch_search_runs_its_searches_at_once():
    began, lock, running = [], threading.Lock(), {"now": 0, "most": 0}

    def search(text, under, kinds):
        with lock:
            running["now"] += 1
            running["most"] = max(running["most"], running["now"])
        time.sleep(0.2)
        with lock:
            running["now"] -= 1
        began.append((text, under))
        return {"hits": [{"key": f"{under or ''}/{text}.md", "source": "s", "score": 0.7,
                          "why": ["words"], "text": "word " * 200}]}
    t = time.monotonic()
    found = role_search.run([{"words": f"w{n}", "under": "/e" if n % 2 else ""}
                             for n in range(6)], search)
    assert time.monotonic() - t < 0.2 * 3, "at once, not one after another"
    assert running["most"] == 6
    assert [f["words"] for f in found] == [f"w{n}" for n in range(6)], "in the order given"
    assert found[1]["under"] == "/e" and "under" not in found[0]
    hit = found[0]["hits"][0]
    assert hit["path"] == "/w0.md" and len(hit["text"]) <= role_search.HIT_CHARS


def test_the_author_s_tool_server_offers_the_batch_search_and_logs_it(tmp_path, monkeypatch):
    assert "search_at_once" in roles.role("author").tools
    assert {s["name"] for s in role_mcp.tool_specs("author")} >= {
        "search_at_once", "knowledge_search", "read_package_file", "search_package_files"}
    assert "search_at_once" not in roles.role("editor").tools
    monkeypatch.setattr(role_search, "SEARCH", lambda: lambda text, under, kinds: {
        "hits": [{"key": "/ev/files/a.md", "score": 1.0, "text": "a"}]})
    monkeypatch.setattr(role_mcp, "ROLE", "author")
    monkeypatch.setattr(role_mcp, "LOG", tmp_path / "research-log.jsonl")
    ok, text, _ = role_mcp.call("search_at_once", {"searches": [{"words": "a"},
                                                                {"words": "b"}]})
    assert ok and len(json.loads(text)["searches"]) == 2
    logged = json.loads((tmp_path / "research-log.jsonl").read_text().splitlines()[0])
    assert logged["tool"] == "search_at_once" and logged["hits"] == ["/ev/files/a.md"]
    assert not role_mcp.call("search_at_once", {"searches": []})[0]
    monkeypatch.setattr(role_mcp, "ROLE", "editor")
    assert not role_mcp.call("search_at_once", {"searches": [{"words": "a"}]})[0]


def test_the_author_s_tools_read_an_unlabelled_file_whole(tmp_path):
    from jarvis import role_files
    folder = tmp_path / "evidence" / "files"
    folder.mkdir(parents=True)
    (folder / "a.md").write_text("Unmarked words. " * 20)
    ok, text = role_files.call(role_files.Files([tmp_path, folder.parent]),
                               "read_package_file", {"path": str(folder / "a.md")})
    assert ok and "Unmarked words." in text and '"tagged"' not in text
