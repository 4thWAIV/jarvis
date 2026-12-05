"""The author's material in tiers, ordered by source (evidence_tiers.py;
construction-drafts.md "The author's material in tiers, ordered by
source", approved by Tim 2026-12-02): every sentence in one tier, none cut;
the items in source order; the map of what each tier holds; the sender's
request whole; one tagged interface on the role's tool server, a labelled
file read tagged; an earlier package as had access at most; and package
evidence read while the pace holds."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from jarvis import (evidence_tiers as et, package_evidence as pe, package_gather,
                    package_swarm as ps, role_files, role_mcp, roles, sessions, working_set)

ASKED = ["merge"]


def _part(pid, text, start, labels=None):
    return {"id": pid, "segment": text, "kind": "sentence",
            "position": {"start": start, "end": start + len(text)}, "scores": labels or {}}


def _evidence():
    """Three files: Tim's record (Part 1 then Part 2), a prose file he
    probably does not know, and a CI log he had access to; and the handoff."""
    tim = (f"{package_gather.OWN_PART}\nHe said merge only after the copy. "
           f"\n{package_gather.ELSEWHERE_PART}\nHe said use folders.\n")
    own_at = tim.index("He said merge")
    else_at = tim.index("He said use")
    plan = ("Keep this background. Fix this vague one. Bears on merge. Bears but filler. "
            "Pure filler. Plain words.")
    at = {w: plan.index(w) for w in ("Keep", "Fix", "Bears on", "Bears but", "Pure", "Plain")}
    log = "FAILED tests/test_move.py::test_one\n"
    handoff = json.dumps({"sender_answers": {"plainly": "PR 171 moves items."}})
    texts = {pe.TIM_RECORD: tim, "files/plan.md": plan, "retrieved/ci.md": log,
             pe.HANDOFF: handoff}
    rows = [pe.Row("r0", "jarvis", "handoff", pe.HANDOFF, knowledge_state=pe.PROBABLY_NOT,
                   size=len(handoff)),
            pe.Row("r1", "jarvis", "tim", pe.TIM_RECORD, knowledge_state=pe.KNOWS,
                   size=len(tim)),
            pe.Row("r2", "file", "plan", "files/plan.md", knowledge_state=pe.PROBABLY_NOT,
                   size=len(plan), origin="sender"),
            pe.Row("r3", "ci_run", "ci", "retrieved/ci.md", knowledge_state=pe.HAD_ACCESS,
                   size=len(log))]
    marked = {"questions": [{"id": "merge", "asks": "Merge PR 171?"},
                            {"id": "background", "asks": "background"}], "files": [
        {"file": pe.HANDOFF, "marks": {"parts": [
            _part("s1", "PR 171 moves items.", handoff.index("PR 171"), {"subject": 0.9})],
            "questions": [{"item": "s1", "scores": {"merge": 0.9}}], "facts": []}},
        {"file": pe.TIM_RECORD, "marks": {"parts": [
            _part("s1", "He said merge only after the copy.", own_at, {"filler": 0.9}),
            _part("s2", "He said use folders.", else_at, {"background": 0.9})],
            "questions": [{"item": "s2", "scores": {"merge": 0.8}}], "facts": []}},
        # Listed out of source order, with the later one bearing most: the
        # items still come in the file's own order.
        {"file": "files/plan.md", "marks": {"parts": [
            _part("s6", "Plain words.", at["Plain"]),
            _part("s3", "Bears on merge.", at["Bears on"], {"evidence": 0.6}),
            _part("s1", "Keep this background.", at["Keep"], {"background": 0.7}),
            _part("s2", "Fix this vague one.", at["Fix"], {"vague-referent": 0.8}),
            _part("s4", "Bears but filler.", at["Bears but"], {"filler": 0.7}),
            _part("s5", "Pure filler.", at["Pure"], {"filler": 0.9, "background": 0.4})],
            "questions": [{"item": "s3", "scores": {"merge": 0.9}},
                          {"item": "s4", "scores": {"merge": 0.6}},
                          {"item": "s5", "scores": {"merge": 0.3, "background": 0.9}}],
            "facts": []}},
        {"file": "retrieved/ci.md", "marks": {"parts": [], "questions": [], "facts": [
            {"id": "f1", "field": "failed_test", "value": "tests/test_move.py::test_one",
             "position": {"start": 7, "end": 35}}]}}]}
    return rows, texts, marked


def _tiers(ev):
    return {(i.file, i.id): i.tier for i in ev.items}


def test_every_sentence_is_in_one_tier_by_the_approved_rules():
    rows, texts, marked = _evidence()
    ev = et.Evidence(rows, texts, marked, ASKED)
    tiers = _tiers(ev)
    assert tiers[(pe.TIM_RECORD, "s1")] == et.HIGH, "his own record on the work, whatever its labels"
    assert tiers[(pe.TIM_RECORD, "s2")] == et.HIGH, \
        "what he said elsewhere, which he knows, bearing on a question: never tiered by what he knows"
    assert tiers[("files/plan.md", "s1")] == et.HIGH, "a keep label (background)"
    assert tiers[("files/plan.md", "s2")] == et.HIGH, "a fix label"
    assert tiers[("files/plan.md", "s3")] == et.HIGH, "bearing on a question"
    assert tiers[("files/plan.md", "s4")] == et.MEDIUM, "bearing on a question with a remove label"
    assert tiers[("files/plan.md", "s5")] == et.LOW, "a remove label on no question"
    assert tiers[("files/plan.md", "s6")] == et.MEDIUM, "unlabelled prose"
    assert tiers[("retrieved/ci.md", "f1")] == et.MEDIUM, "a fact the program read from CI"
    assert tiers[(pe.HANDOFF, "s1")] == et.SENDER, "the sender's request is never tiered"
    assert len(ev.items) == 10, "none is cut"


def test_background_is_kept_and_classification_s_background_is_no_question():
    rows, texts, marked = _evidence()
    ev = et.Evidence(rows, texts, marked, ASKED)
    s5 = next(i for i in ev.items if i.file == "files/plan.md" and i.id == "s5")
    assert s5.questions == {}, "background is no question; .3 bears on nothing"
    assert s5.labels == {"filler": 0.9}, "a label under 0.5 is not shown"
    s1 = next(i for i in ev.items if i.file == "files/plan.md" and i.id == "s1")
    assert s1.tier == et.HIGH and s1.labels == {"background": 0.7}


def test_items_are_in_source_order_each_file_together_files_in_the_evidence_s_order():
    rows, texts, marked = _evidence()
    ev = et.Evidence(rows, texts, marked, ASKED)
    assert [(i.file, i.id) for i in ev.items] == [
        (pe.HANDOFF, "s1"), (pe.TIM_RECORD, "s1"), (pe.TIM_RECORD, "s2"),
        ("files/plan.md", "s1"), ("files/plan.md", "s2"), ("files/plan.md", "s3"),
        ("files/plan.md", "s4"), ("files/plan.md", "s5"), ("files/plan.md", "s6"),
        ("retrieved/ci.md", "f1")]
    ws = working_set.build(rows, texts, marked, ASKED, [], 10_000, reads="its tools.")
    high = ws.text.split("<high>")[1]
    order = [high.index(w) for w in ("He said merge", "Keep this", "Fix this", "Bears on merge")]
    assert order == sorted(order)
    assert '<from file="files/plan.md" state="probably_does_not_know" whose="the sender\'s">' \
        in high, "the state in the file's heading; the sender's files marked from the sender"
    assert "state probably" not in high, "a sentence's state only where it differs"


def test_the_map_counts_each_tier_per_file_and_question():
    rows, texts, marked = _evidence()
    ev = et.Evidence(rows, texts, marked, ASKED)
    shown = ev.map()
    files = {f["file"]: f for f in shown["files"]}
    plan = files["files/plan.md"]["tiers"]
    assert {t: plan[t]["items"] for t in et.TIERS} == {"high": 3, "medium": 2, "low": 1}
    assert plan["medium"]["tokens"] > 0 and files["files/plan.md"]["from"] == "the sender"
    assert files[pe.HANDOFF]["given"] == "whole, as the sender's request"
    assert "tiers" not in files[pe.HANDOFF]
    merge = next(q for q in shown["questions"] if q["question"] == "merge")
    assert {t: merge["tiers"][t]["items"] for t in et.TIERS} == {"high": 2, "medium": 1, "low": 0}
    none = next(q for q in shown["questions"] if q["question"] is None)
    assert {t: none["tiers"][t]["items"] for t in et.TIERS} == {"high": 3, "medium": 2, "low": 1}
    assert {t: shown["tiers"][t]["items"] for t in et.TIERS} == {"high": 5, "medium": 3, "low": 1}
    ws = working_set.build(rows, texts, marked, ASKED, [], 10_000, reads="its tools.")
    assert ws.total == {"high": 5, "medium": 3, "low": 1, "hits": 0}
    assert '<question id="q1" high="2" medium="1" low="0"' in ws.text


def test_tim_s_reader_s_share_is_only_what_he_knows_and_had_access_to():
    rows, texts, marked = _evidence()
    ev = et.Evidence(rows, texts, marked, ASKED, sessions.SHARES["tims_reader"])
    assert {f.stored for f in ev.files} == {pe.TIM_RECORD, "retrieved/ci.md"}
    assert all(i.state in (pe.KNOWS, pe.HAD_ACCESS) for i in ev.items)


def test_an_earlier_package_counts_as_had_access_at_most(monkeypatch):
    """Tim 2026-12-02: prior packages are never assumed to have been read."""
    from jarvis import package_inbox

    class Row:
        def __init__(self, **kw):
            self.answered_at = self.signed_off_at = self.opened_at = None
            self.__dict__.update(kw)
    rows = {"answered": Row(answered_at=1.0), "signed": Row(signed_off_at=1.0),
            "opened": Row(opened_at=1.0), "unopened": Row()}
    monkeypatch.setattr(package_inbox, "get", lambda inbox_id: rows.get(inbox_id))
    assert pe._package_state("answered") == pe.HAD_ACCESS
    assert pe._package_state("signed") == pe.HAD_ACCESS
    assert pe._package_state("opened") == pe.HAD_ACCESS
    assert pe._package_state("unopened") == pe.PROBABLY_NOT
    assert pe._package_state("gone") == pe.PROBABLY_NOT


def test_the_sender_s_request_is_one_whole_block_labelled_as_the_sender_s():
    doc = {"request": {
        "from_the_sender": {"label": "the sender's", "purpose": "Get the merge answer.",
                            "recommendation": "Merge after the copy.", "answers": {
                                "plainly": {"question": "Plainly?", "answer": "PR 171 moves items."},
                                "why_now": {"question": "Why now?", "answer": "It blocks the move."}}},
        "questions": [{"id": "merge", "text": "Merge PR 171?", "options_from_the_sender": [
            {"id": "now", "name": "Now", "says": "Merge today"}]}]}}
    block = ps.sender_request(doc)
    assert block.startswith('<sender_request whose="the sender\'s">')
    for words in ("PR 171 moves items.", "It blocks the move.", "Get the merge answer.",
                  "Merge after the copy.", "Merge PR 171?", '"says": "Merge today"'):
        assert words in block, words
    assert block.index("Get the merge answer.") < block.index("Merge PR 171?") \
        < block.index("Merge after the copy."), "plainly, why now, purpose, questions, recommendation"


# ── the tagged tools ──────────────────────────────────────────────────────

def _folder(tmp_path) -> Path:
    rows, texts, marked = _evidence()
    folder = tmp_path / "evidence"
    for stored, text in texts.items():
        (folder / stored).parent.mkdir(parents=True, exist_ok=True)
        (folder / stored).write_text(text)
    (folder / pe.MANIFEST).write_text(json.dumps([asdict(r) for r in rows]))
    (folder / "mark").mkdir()
    index = {"questions": marked["questions"], "files": []}
    for n, entry in enumerate(marked["files"]):
        (folder / "mark" / f"{n}.json").write_text(json.dumps(entry["marks"]))
        index["files"].append({"file": entry["file"], "marks": f"mark/{n}.json"})
    (folder / "mark" / "marked.json").write_text(json.dumps(index))
    (folder / pe.HANDOFF).write_text(json.dumps({"questions": [{"id": "merge"}],
                                                 "sender_answers": {"plainly": "x"}}))
    return folder


ITEM_KEYS = {"file", "id", "tier", "labels", "questions", "state", "kind", "text", "position"}


def test_each_tagged_tool_gives_items_with_their_tier_labels_scores_and_state(tmp_path):
    tools = et.Tools(_folder(tmp_path))
    ok, text = et.call(tools, "evidence_overview", {})
    over = json.loads(text)
    assert ok and over["asked"] == [{"id": "merge", "short": "q1", "asks": "Merge PR 171?"}]
    assert [q["question"] for q in over["questions"]] == ["merge", None]
    assert {t: over["tiers"][t]["items"] for t in et.TIERS} == {"high": 5, "medium": 3, "low": 1}
    ok, text = et.call(tools, "evidence_items", {"tier": "medium"})
    found = json.loads(text)
    assert ok and found["total"] == 3 and found["next"] is None
    assert all(set(i) >= ITEM_KEYS and i["tier"] == "medium" for i in found["items"])
    assert [i["id"] for i in found["items"]] == ["s4", "s6", "f1"], "in source order"
    s4 = found["items"][0]
    assert s4["labels"] == {"filler": 0.7} and s4["questions"] == {"merge": 0.6}
    assert s4["state"] == pe.PROBABLY_NOT and s4["from"] == "the sender"
    ok, text = et.call(tools, "evidence_items", {"question": "q1"})
    assert [(i["file"], i["id"], i["tier"]) for i in json.loads(text)["items"]] == [
        (pe.HANDOFF, "s1", et.SENDER), (pe.TIM_RECORD, "s2", "high"),
        ("files/plan.md", "s3", "high"), ("files/plan.md", "s4", "medium")]
    ok, text = et.call(tools, "evidence_items", {"label": "background"})
    assert [(i["file"], i["id"]) for i in json.loads(text)["items"]] == [
        (pe.TIM_RECORD, "s2"), ("files/plan.md", "s1")]
    ok, text = et.call(tools, "evidence_items", {"file": "retrieved/ci.md"})
    assert json.loads(text)["items"][0]["kind"] == "fact"
    ok, text = et.call(tools, "evidence_search", {"text": "FILLER"})
    assert [i["id"] for i in json.loads(text)["items"]] == ["s4", "s5"]
    ok, text = et.call(tools, "evidence_around", {"file": "files/plan.md", "id": "s3",
                                                  "before": 1, "after": 1})
    assert [i["id"] for i in json.loads(text)["items"]] == ["s2", "s3", "s4"]
    assert not et.call(tools, "evidence_items", {"question": "q9"})[0]


def test_a_share_holds_for_the_tagged_tools(tmp_path):
    tools = et.Tools(_folder(tmp_path), sessions.SHARES["tims_reader"])
    ok, text = et.call(tools, "evidence_items", {})
    assert ok and {i["state"] for i in json.loads(text)["items"]} == {pe.KNOWS, pe.HAD_ACCESS}
    ok, text = et.call(tools, "evidence_search", {"text": "Keep this"})
    assert json.loads(text)["total"] == 0


def test_a_labelled_file_is_read_tagged_never_plain(tmp_path):
    folder = _folder(tmp_path)
    files = role_files.Files([tmp_path / "run", folder], evidence=et.Tools(folder))
    ok, text = role_files.call(files, "read_package_file", {"path": str(folder / "files/plan.md")})
    read = json.loads(text)
    assert ok and read["tagged"] is True and read["state"] == pe.PROBABLY_NOT
    assert ('<s id="s1" tier="high" labels="background 0.7" state="probably_does_not_know">'
            'Keep this background.</s>') in read["text"]
    assert '<s id="s6" tier="medium" state="probably_does_not_know">Plain words.</s>' \
        in read["text"]
    ok, text = role_files.call(files, "search_package_files",
                               {"text": "filler", "path": str(folder / "files")})
    [hit] = json.loads(text)["lines"]
    assert hit["line"] == 1 and "unmarked" not in hit, "the items on its line, never the plain line"
    assert [i["id"] for i in hit["items"]] == ["s1", "s2", "s3", "s4", "s5", "s6"]
    assert {i["tier"] for i in hit["items"]} == {"high", "medium", "low"}
    (folder / "files" / "unmarked.md").write_text("Nothing marked here.\n")
    ok, text = role_files.call(files, "read_package_file",
                               {"path": str(folder / "files/unmarked.md")})
    assert ok and "tagged" not in json.loads(text), "a file with no marks reads as it is"


def test_the_role_server_serves_the_tagged_tools_to_its_roles(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    for name in ("author", "editor", "context_owner", "structure_owner", "tims_reader"):
        assert set(roles.EVIDENCE_TOOLS) <= {s["name"] for s in role_mcp.tool_specs(name)}, name
    entry = role_mcp.entry("tims_reader", evidence=folder, share=sessions.SHARES["tims_reader"])
    monkeypatch.setattr(role_mcp, "ROLE", "tims_reader")
    args = entry["args"]
    tagged = et.Tools(Path(args[args.index("--evidence") + 1]),
                      tuple(args[i + 1] for i, a in enumerate(args) if a == "--share"))
    assert tagged.states == sessions.SHARES["tims_reader"]
    monkeypatch.setattr(role_mcp.EVIDENCE, "folder", tagged.folder)
    monkeypatch.setattr(role_mcp.EVIDENCE, "states", tagged.states)
    monkeypatch.setattr(role_mcp.EVIDENCE, "_evidence", None)
    ok, text, _ = role_mcp.call("evidence_items", {"tier": "high"})
    assert ok and [i["id"] for i in json.loads(text)["items"]] == ["s1", "s2"], \
        "Tim's reader: his own record, never a file he probably does not know"
    monkeypatch.setattr(role_mcp, "ROLE", "marking")
    assert not role_mcp.call("evidence_items", {})[0], "only a role released to them"


# ── evidence read while the pace holds ────────────────────────────────────

def test_package_evidence_is_read_while_the_pace_holds(tmp_path, monkeypatch):
    from tests.settings_fixtures import hold_setting
    from tests.test_knowledge_content import _Marks, _Once
    from jarvis import knowledge_content as kc
    from jarvis.knowledge import embedder as emb
    from jarvis.knowledge.uds import Stream, in_process
    hold_setting("knowledge_enabled", "1")
    monkeypatch.setattr(emb, "RUNNER", lambda: emb.FakeEmbedder(32))
    disk = tmp_path / "package"
    (disk / "package-1" / "evidence" / "mark").mkdir(parents=True)
    (disk / "package-1" / "evidence" / "situation.md").write_text("# Situation\nIt moved.\n")
    (disk / "package-1" / "evidence" / "mark" / "marked.json").write_text('{"files": []}')
    (disk / "package-1" / "runs").mkdir()
    (disk / "package-1" / "runs" / "notes.md").write_text("# Notes\nNot evidence.\n")
    root = kc.Root("/packages", os.path.realpath(disk), "text", "untrusted", shares=True)
    with in_process(tmp_path / "engine") as (_, uds):
        service = kc.ContentService(uds, roots=lambda: [root], watch=False,
                                    marks=_Marks(), clock=_Once())
        service.set_paused(True)
        service.start()
        try:
            def state(path):
                found = uds.get(kc.WRITER, path, {Stream.DATA})
                return found.data.get("state") if found is not None else None
            evidence = "/packages/package-1/evidence/situation.md"
            mark = "/packages/package-1/evidence/mark/marked.json"
            other = "/packages/package-1/runs/notes.md"
            end = time.monotonic() + 30
            while time.monotonic() < end and not (state(evidence) == state(mark) == "indexed"):
                time.sleep(0.05)
            assert state(evidence) == "indexed", "the evidence's words, while held"
            assert state(mark) == "indexed", "the mark step's output too: its words are waited for"
            assert state(other) == "pending", "anything else still waits for the pace"
            assert any(t.name.startswith("content-evidence") for t in service._threads)
            assert len([t for t in service._threads if t.name != "content-main"]) \
                == kc.EVIDENCE_READERS
        finally:
            service.stop()


def test_a_read_that_raced_another_writer_is_read_again():
    """job-c4cd11547bd7's mark step: the run's own read lost its write to
    the watcher's note of the new mark/ folder and was left to the held
    reader for 530 s."""
    outcomes = iter(["raced", "raced", "indexed"])
    read = []

    class Indexer:
        def extract(self, root, rel):
            read.append(rel)
            return next(outcomes)
    assert pe.read_now(Indexer(), None, "mark/a.json") == "indexed" and len(read) == 3
