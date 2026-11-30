"""Content indexed in place (knowledge_content.py): files in a temporary
folder become items at their paths with their text and sections; the
watcher (real FSEvents on macOS) sees a create, a change, a rename and a
delete; dropped events scan their subtree; a backup scan finds what
changed while nothing watched; a replay from the last event ID handled
finds it too; the reading lane waits while the pace holds."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from tests.settings_fixtures import hold_setting

@pytest.fixture(autouse=True)
def indexing_enabled(monkeypatch):
    # These tests exercise indexing, with the legacy installation input.
    # Settings persistence and live enable/disable have their own tests.
    hold_setting("knowledge_enabled", "1")


from jarvis import fs_watch, knowledge_content as kc
from jarvis.knowledge import embedder as emb
from jarvis.knowledge.uds import Query, Stream, in_process

TIM = kc.WRITER
ALL = {Stream.ENTRY, Stream.DATA, Stream.CONTENT, Stream.SECTIONS}
DOC = "# Plan\nWe will build the watcher.\n## Risks\nFSEvents can drop events under load."
WAIT_SEC = 30.0

macos = pytest.mark.skipif(not fs_watch.available(), reason="FSEvents is macOS only")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(emb, "RUNNER", lambda: emb.FakeEmbedder(32))
    with in_process(tmp_path / "engine") as found:
        yield found


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "docs-folder"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "plan.md").write_text(DOC)
    (root / "readme.txt").write_text("Read me first.\n\nIt says hello.")
    (root / "tool.py").write_text("print('code is text, not a doc')\n")
    (root / "Makefile").write_text("all:\n\techo no suffix\n")
    (root / ".env").write_text("SECRET=1\n")
    (root / "node_modules" / "x").mkdir(parents=True)
    (root / "node_modules" / "x" / "readme.md").write_text("# Not indexed\n")
    return root


def _root(folder: Path, scope: str = "docs") -> kc.Root:
    return kc.Root("/folders/f-1", os.path.realpath(folder), scope, "own", "f-1")


def _until(check, timeout: float = WAIT_SEC):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    return check()


def _index_all(indexer: kc.Indexer, root: kc.Root) -> list[str]:
    todo = indexer.scan(root)
    for rel in todo:
        indexer.extract(root, rel)
    return todo


def test_scan_and_read_make_items_at_their_paths(engine, folder):
    _, uds = engine
    indexer = kc.Indexer(uds)
    root = _root(folder)
    assert sorted(_index_all(indexer, root)) == ["notes/plan.md", "readme.txt"]
    item = uds.get(TIM, "/folders/f-1/notes/plan.md", ALL)
    assert item.kind == "md"
    assert item.data["state"] == "indexed" and item.data["title"] == "Plan" and item.data["format"] == "markdown"
    assert item.data["file"] == "notes/plan.md" and item.data["size"] == len(DOC)
    assert len(item.data["sha256"]) == 64 and item.data["inode"] == os.stat(folder / "notes/plan.md").st_ino
    assert item.content["ref"].startswith("jref:1:") and item.content["ref"].endswith("f-1/notes/plan.md")
    assert [s.heading for s in item.sections] == ["Plan", "Risks"]
    assert uds.count(TIM, under="/folders/f-1").items == 2
    # The text scope takes code and suffixless-free text too; .env, node_modules and Makefile never.
    wide = kc.Root("/folders/f-2", os.path.realpath(folder), "text", "own", "f-2")
    assert sorted(_index_all(indexer, wide)) == ["notes/plan.md", "readme.txt", "tool.py"]
    hits = uds.search(TIM, Query(phrase="drop events under load"))
    assert {h.path for h in hits} == {"/folders/f-1/notes/plan.md", "/folders/f-2/notes/plan.md"}


def test_changes_are_read_again_only_when_the_bytes_change(engine, folder):
    _, uds = engine
    indexer = kc.Indexer(uds)
    root = _root(folder)
    _index_all(indexer, root)
    first = uds.get(TIM, "/folders/f-1/readme.txt").version
    os.utime(folder / "readme.txt", None)                  # touched: same bytes
    assert indexer.scan(root) == ["readme.txt"]
    assert indexer.extract(root, "readme.txt") == "unchanged"
    assert uds.get(TIM, "/folders/f-1/readme.txt", ALL).data["state"] == "indexed"
    (folder / "readme.txt").write_text("Read me second.\n\nIt says goodbye now.")
    assert indexer.scan(root) == ["readme.txt"]
    pending = uds.get(TIM, "/folders/f-1/readme.txt", ALL)
    assert pending.data["state"] == "pending" and pending.version > first
    assert indexer.extract(root, "readme.txt") == "indexed"
    assert "goodbye" in uds.get(TIM, "/folders/f-1/readme.txt", ALL).content["text"]
    (folder / "readme.txt").unlink()
    assert indexer.scan(root) == []
    assert uds.get(TIM, "/folders/f-1/readme.txt") is None
    assert indexer.forget_root("/folders/f-1") == 1
    assert uds.count(TIM, under="/folders/f-1").items == 0


def test_unreadable_files_are_counted_with_their_reason(engine, folder):
    _, uds = engine
    indexer = kc.Indexer(uds)
    (folder / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0legacy word")
    root = _root(folder)
    _index_all(indexer, root)
    item = uds.get(TIM, "/folders/f-1/old.doc", ALL)
    assert item.data["state"] == "unreadable" and item.data["reason"] and item.content is None


def test_dropped_events_scan_their_subtree(engine, folder):
    _, uds = engine
    service = kc.ContentService(uds, roots=lambda: [_root(folder)], watch=False,
                                marks=_Marks(), clock=_Never())
    service.refresh_roots(start=True)
    service.backup_scan("start")
    _drain(service)
    (folder / "notes" / "new.md").write_text("# New\nWritten while events were dropped.")
    root_path = os.path.realpath(folder)
    service.handle([fs_watch.Event(os.path.join(root_path, "notes"), fs_watch.MUST_SCAN_SUBDIRS, 41)])
    _drain(service)
    assert uds.get(TIM, "/folders/f-1/notes/new.md", ALL).data["state"] == "indexed"
    assert service.marks.mark["event_id"] == 41
    # A folder event inside a folder the rules pass over scans nothing there.
    service.handle([fs_watch.Event(os.path.join(root_path, "node_modules", "x"),
                                   fs_watch.ITEM_CREATED | fs_watch.ITEM_IS_DIR, 42)])
    _drain(service)
    assert uds.get(TIM, "/folders/f-1/node_modules/x/readme.md") is None


def test_a_backup_scan_finds_what_changed_while_nothing_watched(engine, folder):
    _, uds = engine
    first = kc.ContentService(uds, roots=lambda: [_root(folder)], watch=False, marks=_Marks(), clock=_Once())
    first.refresh_roots(start=True)
    first.step(wait=0)
    _drain(first)
    assert uds.count(TIM, under="/folders/f-1").items == 2
    # Stopped: a file changed, one added, one deleted.
    (folder / "notes" / "plan.md").write_text("# Plan\nThe plan changed while JARVIS was away.")
    (folder / "added.md").write_text("# Added\nA new file.")
    (folder / "readme.txt").unlink()
    second = kc.ContentService(uds, roots=lambda: [_root(folder)], watch=False, marks=_Marks(), clock=_Once())
    second.refresh_roots(start=True)
    second.step(wait=0)
    _drain(second)
    assert "while JARVIS was away" in uds.get(TIM, "/folders/f-1/notes/plan.md", ALL).content["text"]
    assert uds.get(TIM, "/folders/f-1/added.md", ALL).data["state"] == "indexed"
    assert uds.get(TIM, "/folders/f-1/readme.txt") is None
    assert second.counters.last_scan_reason == "start"


def test_reading_waits_while_the_pace_holds(engine, folder):
    _, uds = engine
    service = kc.ContentService(uds, roots=lambda: [_root(folder)], watch=False, marks=_Marks(), clock=_Once())
    service.set_paused(True)
    service.start()
    try:
        assert _until(lambda: uds.count(TIM, under="/folders/f-1").items == 2)
        time.sleep(0.3)
        states = {i.data["state"] for i in uds.scan(TIM, "/folders/f-1", streams={Stream.DATA})}
        assert states == {"pending"}                     # the path entries went in; reading waits
        service.set_paused(False)
        assert _until(lambda: {i.data["state"] for i in uds.scan(TIM, "/folders/f-1", streams={Stream.DATA})}
                      == {"indexed"})
    finally:
        service.stop()


@macos
def test_the_watcher_sees_create_change_rename_and_delete(engine, folder, capsys):
    _, uds = engine
    service = kc.ContentService(uds, roots=lambda: [_root(folder)], marks=_Marks(), clock=_Once(),
                                latency=0.05)
    service.start()
    seen = {}
    try:
        assert _until(lambda: uds.count(TIM, under="/folders/f-1").embedded == 2)

        def timed(what, change, check):
            started = time.monotonic()
            change()
            assert _until(check), what
            seen[what] = time.monotonic() - started

        new = "/folders/f-1/notes/fresh.md"
        timed("create", lambda: (folder / "notes" / "fresh.md").write_text("# Fresh\nJust made."),
              lambda: (uds.get(TIM, new, {Stream.DATA}) or _Nothing).data.get("state") == "indexed")
        timed("change", lambda: (folder / "notes" / "fresh.md").write_text("# Fresh\nChanged words now."),
              lambda: "Changed words" in ((uds.get(TIM, new, ALL) or _Nothing).content or {}).get("text", ""))
        moved = "/folders/f-1/notes/moved.md"
        timed("rename", lambda: os.rename(folder / "notes" / "fresh.md", folder / "notes" / "moved.md"),
              lambda: uds.get(TIM, new) is None and
              (uds.get(TIM, moved, {Stream.DATA}) or _Nothing).data.get("state") == "indexed")
        timed("delete", lambda: (folder / "notes" / "moved.md").unlink(), lambda: uds.get(TIM, moved) is None)
        assert service.marks.mark["event_id"] > 0
    finally:
        service.stop()
    with capsys.disabled():
        print("\nwatch latency to the item written (s):",
              {k: round(v, 3) for k, v in seen.items()},
              "index ms a file:", service.health()["index_ms_per_file"])


@macos
def test_a_restart_replays_what_changed_from_the_last_event_handled(engine, folder):
    _, uds = engine
    marks = _Marks()
    first = kc.ContentService(uds, roots=lambda: [_root(folder)], marks=marks, clock=_Once(), latency=0.05)
    first.start()
    try:
        assert _until(lambda: uds.count(TIM, under="/folders/f-1").items == 2)
        (folder / "seen.md").write_text("# Seen\nWhile watched.")
        assert _until(lambda: uds.get(TIM, "/folders/f-1/seen.md") is not None)
        assert _until(lambda: marks.mark.get("event_id"))
    finally:
        first.stop()
    (folder / "away.md").write_text("# Away\nWritten while stopped.")
    second = kc.ContentService(uds, roots=lambda: [_root(folder)], marks=marks, clock=_Never(), latency=0.05)
    second.start()
    try:
        assert _until(lambda: (uds.get(TIM, "/folders/f-1/away.md", {Stream.DATA}) or _Nothing).data.get("state")
                      == "indexed")
        assert second.counters.scans == 0                   # found by the replay, not a scan
    finally:
        second.stop()


def test_scope_and_roots(monkeypatch, tmp_path):
    assert kc.scope_of([]) == "docs"
    assert kc.scope_of(["off", "docs"]) == "docs"
    assert kc.scope_of(["docs", "text"]) == "text"
    assert kc.scope_of(["off", "off"]) == "off"
    root = kc.Root("/folders/f", str(tmp_path), "docs", "own", "f")
    assert kc.item_path(root, "a/b.md") == "/folders/f/a/b.md"
    assert kc.item_path(root, "Makefile") is None
    assert kc.item_path(root, "café.md") == "/folders/f/café.md"

    class Service:
        def list_folders(self, cursor=None):
            def f(fid, reader="files", local=True, availability="available"):
                return {"id": fid, "access": {"reader": reader},
                        "location": {"local": local, "availability": availability, "canonical_path": str(tmp_path)}}
            return {"folders": [f("a"), f("b", reader="notes"), f("c", local=False), f("d", availability="missing"),
                                f("e"), f("off")], "next_cursor": None}
    found = kc.folder_roots(Service(), {"e": ["text"], "off": ["off"]})
    assert [(r.prefix, r.scope) for r in found] == [("/folders/a", "docs"), ("/folders/e", "text")]


class _Nothing:
    data: dict = {}
    content: dict = {}


class _Marks:
    def __init__(self) -> None:
        self.mark: dict = {}

    def read(self) -> dict:
        return dict(self.mark)

    def write(self, mark: dict) -> None:
        self.mark = dict(mark)


class _Never:
    def due(self, *_a):
        return None


class _Once:
    def __init__(self) -> None:
        self.done = False

    def due(self, *_a):
        if self.done:
            return None
        self.done = True
        return "start"


def _drain(service: kc.ContentService) -> None:
    while service.todo:
        key = next(iter(service.todo))
        root = service.todo.pop(key)
        service.indexer.extract(root, key[1])


# -- logs that grow: indexed once closed ------------------------------------------

def _log_root(folder: Path, **more) -> kc.Root:
    return kc.Root("/jarvis/logs", os.path.realpath(folder), "text", "own", closed_only=True, **more)


def test_a_log_file_is_read_only_once_its_writer_has_closed_it(engine, tmp_path):
    from jarvis import closed_files
    _, uds = engine
    indexer = kc.Indexer(uds)
    logs = tmp_path / "logs"
    logs.mkdir()
    path = logs / "a.jsonl"
    path.write_text('{"at": 1, "said": "the first words"}\n')
    root = _log_root(logs)
    assert indexer.scan(root) == [] and indexer.changed(root, "a.jsonl") is None
    with open(path, "a") as f:
        f.write('{"at": 2, "said": "more words while open"}\n')
    assert indexer.scan(root) == [] and uds.get(TIM, "/jarvis/logs/a.jsonl") is None
    closed_files.close(path)
    assert indexer.scan(root) == ["a.jsonl"]
    assert indexer.extract(root, "a.jsonl") == "indexed"
    assert "while open" in uds.get(TIM, "/jarvis/logs/a.jsonl", ALL).content["text"]
    assert indexer.scan(root) == []                       # read once
    # Reopened by its writer for one more line: not read until closed again.
    with closed_files.reopened(path):
        with open(path, "a") as f:
            f.write('{"at": 3, "said": "a last line"}\n')
        assert indexer.changed(root, "a.jsonl") is None
        assert indexer.extract(root, "a.jsonl") == "open"
    assert indexer.changed(root, "a.jsonl") == "a.jsonl"
    assert indexer.extract(root, "a.jsonl") == "indexed"
    assert "a last line" in uds.get(TIM, "/jarvis/logs/a.jsonl", ALL).content["text"]
    assert indexer.counters.indexed == 2


def test_a_file_wanted_twice_for_one_change_is_read_once(engine, folder):
    """A scan and an event for the same change (FSEvents' timing on a busy
    machine decides their order): the second never puts the file read
    meanwhile back to pending, and wanting it again reads nothing."""
    _, uds = engine
    indexer = kc.Indexer(uds)
    root = _root(folder)
    assert "readme.txt" in indexer.scan(root)
    stale = indexer.known(root)["readme.txt"]               # pending, as the event saw it
    assert indexer.extract(root, "readme.txt") == "indexed"
    stat = fs_watch.stat_of(folder / "readme.txt")
    version = uds.get(TIM, "/folders/f-1/readme.txt").version
    assert indexer.note(root, "readme.txt", stat, stale) is True        # still wanted...
    assert uds.get(TIM, "/folders/f-1/readme.txt", ALL).data["state"] == "indexed"   # ...nothing written
    assert uds.get(TIM, "/folders/f-1/readme.txt").version == version
    assert indexer.extract(root, "readme.txt") == "current"             # and nothing read
    assert (indexer.counters.indexed, indexer.counters.unchanged) == (1, 0)


def test_voice_files_are_indexed_once_closed_samples_as_summary_fields_only(engine):
    """The voice record's root: an events file is text with vectors; a
    samples file only its summary fields, no text and so no vector."""
    from jarvis import data_paths, voice_diagnostics as vd
    _, uds = engine
    w = 1_800_000_000.0
    vd.record_sample(vd.Sample(at=w + 1, finals=2))
    vd.record_sample(vd.Sample(at=w + 2, state="decoder-slow", cause_code="machineBusy"))
    vd.record_event(vd.Event(at=w + 1, kind="message", source="status", text="Listening for the jabberwock"))
    root = {r.prefix: r for r in kc.jarvis_roots()}["/jarvis/voice"]
    assert root.closed_only and root.path == os.path.realpath(data_paths.voice_dir())
    indexer = kc.Indexer(uds)
    assert _index_all(indexer, root) == []                # both still open
    vd.close_ended(w + 1800)
    name = time.strftime("%Y-%m-%d/%H%M", time.localtime(w))
    assert sorted(_index_all(indexer, root)) == [f"{name}.events.jsonl", f"{name}.samples.jsonl"]
    samples = uds.get(TIM, f"/jarvis/voice/{name}.samples.jsonl", ALL)
    assert samples.content is None and samples.data["format"] == "summary"
    assert {k: samples.data[k] for k in ("from_at", "to_at", "samples", "finals", "failures", "causes")} == {
        "from_at": w + 1, "to_at": w + 2, "samples": 2, "finals": 2, "failures": 1, "causes": {"machineBusy": 1}}
    events = uds.get(TIM, f"/jarvis/voice/{name}.events.jsonl", ALL)
    assert "jabberwock" in events.content["text"]
    # The voice record's own .deniceignore keeps it by words, not by meaning.
    assert events.data["no_vectors"] is True
    time.sleep(0.3)
    assert uds.count(TIM, under="/jarvis/voice").embedded == 0 and uds.count(TIM, under="/jarvis/voice").waiting == 0
    assert {h.path for h in uds.search(TIM, Query(phrase="jabberwock"))} == {f"/jarvis/voice/{name}.events.jsonl"}
    assert _index_all(indexer, root) == []                # never read again


@macos
def test_the_watcher_indexes_a_voice_file_only_once_it_is_closed(engine):
    from jarvis import voice_diagnostics as vd
    _, uds = engine
    now = time.time()
    start = vd._window(now)
    vd.record_sample(vd.Sample(at=start - 600))           # the half hour before: closed once the next is made
    vd.record_sample(vd.Sample(at=now))
    name = time.strftime("%Y-%m-%d/%H%M", time.localtime(start))
    before = time.strftime("%Y-%m-%d/%H%M", time.localtime(start - 1800))
    root = {r.prefix: r for r in kc.jarvis_roots()}["/jarvis/voice"]
    service = kc.ContentService(uds, roots=lambda: [root], marks=_Marks(), clock=_Once(), latency=0.05)
    service.start()
    try:
        assert _until(lambda: (uds.get(TIM, f"/jarvis/voice/{before}.samples.jsonl", {Stream.DATA}) or _Nothing)
                      .data.get("state") == "indexed")
        for i in range(5):                                 # the open file grows; nothing reads it
            vd.record_sample(vd.Sample(at=now + 0.1 * (i + 1)))
        time.sleep(1.0)
        assert uds.get(TIM, f"/jarvis/voice/{name}.samples.jsonl") is None
        vd.close_ended(start + 1800)
        assert _until(lambda: (uds.get(TIM, f"/jarvis/voice/{name}.samples.jsonl", {Stream.DATA}) or _Nothing)
                      .data.get("samples") == 6)
        time.sleep(0.5)
        assert (service.counters.indexed, service.counters.unchanged) == (2, 0)   # each read once
    finally:
        service.stop()


def test_a_work_items_and_a_packages_files_are_under_their_folders_of_records(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    roots = {r.prefix: r for r in kc.jarvis_roots()}
    assert roots["/work"].path == os.path.realpath(tmp_path / "data" / "work")
    assert roots["/packages"].path == os.path.realpath(tmp_path / "data" / "package")
    assert roots["/work"].shares and roots["/packages"].shares and roots["/work"].scope == "text"


def test_a_shared_root_never_writes_over_or_removes_a_record(engine, tmp_path):
    _, uds = engine
    disk = tmp_path / "work"
    (disk / "work-1" / "packages" / "p-1").mkdir(parents=True)
    (disk / "work-1" / "work-1.work").write_text("a file named as the record is")
    (disk / "work-1" / "packages" / "p-1" / "handoff.json").write_text('{"question": "Which?"}')
    uds.put(TIM, "/work/work-1/work-1.work", data={"title": "The Work item", "state": "ready"})
    root = kc.Root("/work", os.path.realpath(disk), "text", "untrusted", shares=True)
    indexer = kc.Indexer(uds)
    assert _index_all(indexer, root) == ["work-1/packages/p-1/handoff.json"]
    assert uds.get(TIM, "/work/work-1/work-1.work").data == {"title": "The Work item", "state": "ready"}
    assert indexer.changed(root, "work-1/work-1.work") is None
    (disk / "work-1" / "work-1.work").unlink()
    assert indexer.changed(root, "work-1/work-1.work") is None
    assert indexer.scan(root) == []
    assert uds.get(TIM, "/work/work-1/work-1.work").data["title"] == "The Work item"
    assert indexer.forget_root("/work") == 1
    assert uds.get(TIM, "/work/work-1/packages/p-1/handoff.json") is None
    assert uds.get(TIM, "/work/work-1/work-1.work") is not None


def test_a_package_run_s_bookkeeping_is_never_indexed_and_leaves_on_the_next_scan(engine, tmp_path):
    from jarvis import run_report
    _, uds = engine
    disk = tmp_path / "work"
    run = disk / "work-1" / "packages" / "p-1" / "runs" / "run-1"
    (run / run_report.ROLE_CONFIG).mkdir(parents=True)
    (run / run_report.ROLE_CONFIG / "author-mcp.json").write_text('{"mcpServers": {}}')
    (run / "research.md").write_text("# Research\nThe move waits on PR 180.")
    for name in run_report.BOOKKEEPING:
        (run / name).write_text('{"steps": []}\n')
    # A file of the same name outside a run's folder is the package's own.
    (disk / "work-1" / "packages" / "p-1" / "timing.json").write_text('{"given": true}')
    root = kc.Root("/work", os.path.realpath(disk), "text", "untrusted", shares=True)
    indexer = kc.Indexer(uds)
    # Indexed before the rule: each bookkeeping file holds an item.
    before = []
    for name in run_report.BOOKKEEPING:
        rel = f"work-1/packages/p-1/runs/run-1/{name}"
        if kc.item_path(root, rel) is not None:
            indexer.note(root, rel, fs_watch.stat_of(str(run / name)))
            before.append(kc.item_path(root, rel))
    assert before and all(uds.get(TIM, p) is not None for p in before)
    todo = _index_all(indexer, root)
    assert sorted(todo) == ["work-1/packages/p-1/runs/run-1/research.md",
                            "work-1/packages/p-1/timing.json"]
    assert all(uds.get(TIM, p) is None for p in before), "the next scan removed them"
    for name in run_report.BOOKKEEPING:
        assert not kc.wanted(root, f"work-1/packages/p-1/runs/run-1/{name}")
    assert not kc.wanted(root, f"work-1/packages/p-1/runs/run-1/{run_report.ROLE_CONFIG}/a.json")
    assert kc.wanted(root, "work-1/packages/p-1/runs/run-1/research.md")
    # An event for one never indexes it either.
    assert indexer.changed(root, "work-1/packages/p-1/runs/run-1/timing.json") is None


def test_the_bookkeeping_names_are_the_run_s_own():
    from jarvis import package_jobs, package_swarm, research_log, run_report
    assert run_report.BOOKKEEPING == {run_report.TIMING, run_report.QUALITY, package_swarm.STATE,
                                      package_jobs.RECORD_NAME, package_jobs.LOG,
                                      research_log.NAME, research_log.USED,
                                      run_report.REJECTED}
    assert not run_report.BOOKKEEPING & set(package_swarm.WORKING)
