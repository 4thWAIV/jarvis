"""The ignore files reaching the engine's stores (knowledge_content.py over
ignore_rules.py): the index (a file not read at all), the vectors (read and
found by words, no rows), the graph (no links); a change to an ignore file
taking effect on the next scan; what no ignore file can bring back; JARVIS's
own folders' files."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from tests.settings_fixtures import hold_setting

from jarvis import data_paths, fs_watch, ignore_rules, run_report
from jarvis import knowledge_content as kc
from jarvis.knowledge import embedder as emb
from jarvis.knowledge.uds import Query, Stream, in_process

TIM = kc.WRITER
ALL = {Stream.ENTRY, Stream.DATA, Stream.CONTENT, Stream.SECTIONS}


@pytest.fixture(autouse=True)
def indexing_enabled():
    hold_setting("knowledge_enabled", "1")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(emb, "RUNNER", lambda: emb.FakeEmbedder(32))
    with in_process(tmp_path / "engine") as found:
        yield found


def _until(check, timeout: float = 30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    return check()


def _root(folder: Path, scope: str = "docs") -> kc.Root:
    return kc.Root("/folders/f-1", os.path.realpath(folder), scope, "own", "f-1")


def _index_all(indexer: kc.Indexer, root: kc.Root) -> list[str]:
    todo = indexer.scan(root)
    for rel in todo:
        indexer.extract(root, rel)
    return todo


def _folder(tmp_path: Path, files: dict) -> Path:
    root = tmp_path / "f"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def _embedded(uds, under="/folders/f-1") -> int:
    return uds.count(TIM, under=under).embedded


def test_an_index_switch_means_the_file_is_not_read_at_all(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\nkept\n", "b.md": "# B\nnot read\n", "c.md": "# C\nalso kept\n",
                                ".deniceignore": "b.md -index\n"})
    indexer = kc.Indexer(uds)
    assert sorted(_index_all(indexer, _root(folder))) == ["a.md", "c.md"]
    assert uds.get(TIM, "/folders/f-1/b.md") is None
    assert not uds.search(TIM, Query(phrase="not read"))


def test_a_gitignore_works_in_a_folder_that_is_not_a_repository(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\n", "notes/b.md": "# B\n", "notes/skip.md": "# S\n",
                                "notes/.gitignore": "skip.md\n"})
    assert sorted(_index_all(kc.Indexer(uds), _root(folder))) == ["a.md", "notes/b.md"]


def test_a_deniceignore_brings_a_file_back_from_a_gitignore(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\n", "keep.md": "# Keep\nback again\n", "drop.md": "# Drop\n",
                                ".gitignore": "keep.md\ndrop.md\n", ".deniceignore": "keep.md +all\n"})
    assert sorted(_index_all(kc.Indexer(uds), _root(folder))) == ["a.md", "keep.md"]
    assert uds.search(TIM, Query(phrase="back again"))


def test_vectors_off_is_read_found_by_words_and_never_embedded(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\nfound by meaning\n", "log.md": "# Log\nthe zanzibar words\n",
                                ".deniceignore": "log.md -vectors\n"})
    root = _root(folder)
    _index_all(kc.Indexer(uds), root)
    item = uds.get(TIM, "/folders/f-1/log.md", ALL)
    assert item.data["state"] == "indexed" and item.data["no_vectors"] is True
    assert [h.path for h in uds.search(TIM, Query(words="zanzibar"))] == ["/folders/f-1/log.md"]
    assert _until(lambda: _embedded(uds) == 1)             # a.md only
    time.sleep(0.5)
    assert _embedded(uds) == 1 and uds.count(TIM, under="/folders/f-1").waiting == 0
    assert item.vectors is None or item.vectors["state"] != "embedded"


def test_a_change_to_an_ignore_file_takes_effect_on_the_next_scan(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\nfirst\n", "b.md": "# B\nsecond\n"})
    indexer = kc.Indexer(uds)
    root = _root(folder)
    _index_all(indexer, root)
    assert _until(lambda: _embedded(uds) == 2)
    # b.md leaves the vectors: its rows are removed, it is still found by words.
    (folder / ".deniceignore").write_text("b.md -vectors\n")
    assert indexer.scan(root) == []                        # nothing is read again
    assert uds.get(TIM, "/folders/f-1/b.md", ALL).data["no_vectors"] is True
    assert _until(lambda: _embedded(uds) == 1)
    assert [h.path for h in uds.search(TIM, Query(words="second"))] == ["/folders/f-1/b.md"]
    # then out of the index too: the item goes.
    (folder / ".deniceignore").write_text("b.md -all\n")
    indexer.scan(root)
    assert uds.get(TIM, "/folders/f-1/b.md") is None and uds.get(TIM, "/folders/f-1/a.md") is not None
    # and brought back whole: read again, embedded again.
    (folder / ".deniceignore").write_text("")
    assert _index_all(indexer, root) == ["b.md"]
    assert _until(lambda: _embedded(uds) == 2)
    assert uds.get(TIM, "/folders/f-1/b.md", ALL).data["no_vectors"] is False


def test_vectors_come_back_when_the_switch_is_lifted(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\nx\n", ".deniceignore": "a.md -vectors\n"})
    indexer = kc.Indexer(uds)
    root = _root(folder)
    _index_all(indexer, root)
    time.sleep(0.3)
    assert _embedded(uds) == 0
    (folder / ".deniceignore").write_text("a.md -vectors +vectors\n")
    indexer.scan(root)
    assert _until(lambda: _embedded(uds) == 1)


def test_an_ignore_file_event_scans_its_folder(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"sub/a.md": "# A\n", "sub/b.md": "# B\n", "c.md": "# C\n"})

    class Marks:
        def read(self): return {}
        def write(self, mark): pass

    class Never:
        def due(self, *_a): return None

    service = kc.ContentService(uds, roots=lambda: [_root(folder)], watch=False, marks=Marks(), clock=Never())
    service.refresh_roots(start=True)
    service.backup_scan("start")
    while service.todo:
        key = next(iter(service.todo))
        service.indexer.extract(service.todo.pop(key), key[1])
    assert uds.get(TIM, "/folders/f-1/sub/b.md") is not None
    (folder / "sub" / ".gitignore").write_text("b.md\n")
    service.handle([fs_watch.Event(os.path.join(os.path.realpath(folder), "sub", ".gitignore"),
                                   fs_watch.ITEM_CREATED | fs_watch.ITEM_IS_FILE, 7)])
    assert uds.get(TIM, "/folders/f-1/sub/b.md") is None
    assert uds.get(TIM, "/folders/f-1/sub/a.md") is not None and uds.get(TIM, "/folders/f-1/c.md") is not None


def test_no_ignore_file_brings_back_what_is_sensitive(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"ok.md": "# Ok\n", ".env": "SECRET=1\n", "secrets.md": "# keys\n",
                                "id_rsa.md": "# key\n", ".ssh/notes.md": "# ssh\n",
                                ".deniceignore": ".env +all\nsecrets.md +all\nid_rsa.md +all\n.ssh/ +all\n"
                                                 ".ssh/notes.md +all\n"})
    root = _root(folder, "text")
    assert sorted(_index_all(kc.Indexer(uds), root)) == ["ok.md"]
    for rel in (".env", "secrets.md", "id_rsa.md", ".ssh/notes.md"):
        assert not kc.wanted(root, rel), rel


def test_the_default_file_keeps_its_folders_out_and_a_folders_own_file_can_change_that(engine, tmp_path):
    _, uds = engine
    folder = _folder(tmp_path, {"a.md": "# A\n", "node_modules/x/readme.md": "# N\n", "build/b.md": "# B\n",
                                ".gitignore": "build/\n", ".deniceignore": "node_modules/x/readme.md +all\n"})
    assert sorted(_index_all(kc.Indexer(uds), _root(folder))) == ["a.md", "node_modules/x/readme.md"]


def test_the_default_file_names_exactly_the_run_bookkeeping():
    ign = ignore_rules.Ignores(lambda rel: None)
    run = "work-1/packages/p-1/runs/run-1/"
    for name in run_report.BOOKKEEPING:
        assert ign.stores(run + name).nothing, name
    # every line of the default file's bookkeeping block is a name run_report knows
    block = [l for l in ignore_rules.DEFAULT_FILE.read_text().splitlines() if l.startswith("**/runs/*/")]
    assert {l.rsplit("/", 1)[1] for l in block} == set(run_report.BOOKKEEPING)


def _run_folder(tmp_path):
    from jarvis import package_jobs
    return package_jobs.folder_of({"work": "w-1", "package": "p-1", "run": "run-1"})


def _fill(run):
    (run / "research.md").write_text("# Research\nthe words\n")
    (run / "prep.md").write_text("# Prep\nmore\n")
    (run / "script.yaml").write_text("slides:\n- id: s1\n")
    (run / "outline.yaml").write_text("slides:\n- id: s1\n")
    (run / "swarm-result.json").write_text('{"turns": []}')
    (run / "deck-review.json").write_text('{"findings": []}')
    built = run / "deck-built" / "1" / "compiled" / "p"
    built.mkdir(parents=True)
    for name in ("deck.js", "deck.css", "presentation.js", "presentation.css", "deck-data.js",
                 "presentation-data.js", "package.json", "story.json"):
        (built / name).write_text("// generated\n")
    (built / "SKILL.md").write_text("# Skill\nthe deck's own skill\n")


KEPT = ("research.md", "prep.md", "script.yaml", "outline.yaml", "deck-built/1/compiled/p/SKILL.md")


def _roots_made(prefix):
    return {r.prefix: r for r in kc.jarvis_roots()}[prefix]


def test_a_new_run_folder_has_no_file_of_its_own_and_its_json_and_deck_copies_are_not_indexed(engine):
    _, uds = engine
    run = _run_folder(None)
    _fill(run)
    root = _roots_made("/work")
    assert not (run / ".deniceignore").exists()
    assert (Path(root.path) / ".deniceignore").read_text() == ignore_rules.WORK_ROOT
    found = sorted(_index_all(kc.Indexer(uds), root))
    base = "w-1/packages/p-1/runs/run-1/"
    assert found == sorted(base + n for n in KEPT)


def test_a_run_folder_made_before_the_root_file_is_ignored_the_same(engine):
    _, uds = engine
    run = data_paths.work_dir() / "w-1" / "packages" / "p-1" / "runs" / "run-0"
    run.mkdir(parents=True)
    _fill(run)
    assert not (data_paths.work_dir() / ".deniceignore").exists()
    root = _roots_made("/work")
    found = sorted(_index_all(kc.Indexer(uds), root))
    assert found == sorted("w-1/packages/p-1/runs/run-0/" + n for n in KEPT)


def test_a_package_with_no_work_item_is_ignored_the_same(engine):
    from jarvis import package_jobs
    _, uds = engine
    run = package_jobs.folder_of({"package": "p-2", "run": "run-1"})
    _fill(run)
    root = _roots_made("/packages")
    assert (Path(root.path) / ".deniceignore").read_text() == ignore_rules.PACKAGE_ROOT
    found = sorted(_index_all(kc.Indexer(uds), root))
    assert found == sorted("p-2/runs/run-1/" + n for n in KEPT)


def test_the_root_rule_does_not_reach_files_outside_run_folders(engine):
    work = data_paths.work_dir()
    (work / "w-1" / "packages" / "p-1").mkdir(parents=True)
    ign = kc.skipper(_roots_made("/work"))
    assert ign.stores("w-1/w-1.json").nothing is False
    assert ign.stores("w-1/packages/p-1/evidence/files/x.json").nothing is False
    assert ign.stores("w-1/packages/p-1/runs/run-1/x.json").nothing


def test_the_files_written_in_run_folders_before_are_removed_only_when_JARVIS_s(engine):
    work = data_paths.work_dir()
    ours = work / "w-1" / "packages" / "p-1" / "runs" / "run-1"
    mine = work / "w-1" / "packages" / "p-1" / "runs" / "run-2"
    for d in (ours, mine):
        d.mkdir(parents=True)
    (ours / ".deniceignore").write_text(ignore_rules.RUN_FOLDER)
    (mine / ".deniceignore").write_text(ignore_rules.RUN_FOLDER + "# mine\n")
    kc.jarvis_roots()
    assert not (ours / ".deniceignore").exists()
    assert (mine / ".deniceignore").read_text().endswith("# mine\n")


def test_a_person_s_edit_of_a_root_file_is_kept_and_an_older_own_one_is_brought_current(tmp_path):
    (tmp_path / ".deniceignore").write_text("mine\n")
    assert ignore_rules.keep_current(tmp_path, "new\n", past=("old\n",)) is False
    assert (tmp_path / ".deniceignore").read_text() == "mine\n"
    (tmp_path / ".deniceignore").write_text("old\n")
    assert ignore_rules.keep_current(tmp_path, "new\n", past=("old\n",)) is True
    assert (tmp_path / ".deniceignore").read_text() == "new\n"


def test_a_person_s_edit_of_a_folders_file_is_never_overwritten(tmp_path):
    (tmp_path / ".deniceignore").write_text("mine\n")
    assert ignore_rules.write_own(tmp_path, ignore_rules.RUN_FOLDER) is False
    assert (tmp_path / ".deniceignore").read_text() == "mine\n"


def test_the_voice_record_and_the_run_streams_are_kept_by_words(engine):
    roots = {r.prefix: r for r in kc.jarvis_roots()}
    data_paths.voice_dir().mkdir(parents=True, exist_ok=True)
    data_paths.runs_dir().mkdir(parents=True, exist_ok=True)
    roots = {r.prefix: r for r in kc.jarvis_roots()}
    for prefix in ("/jarvis/voice", "/jarvis/runs"):
        assert (Path(roots[prefix].path) / ".deniceignore").read_text() == ignore_rules.BY_WORDS
        assert not kc.skipper(roots[prefix]).stores("anything.jsonl").vectors


def test_the_linker_leaves_a_graph_off_file_out(tmp_path):
    from jarvis import knowledge_links as kl
    from jarvis.knowledge.engine import Engine
    from tests.test_knowledge_links import ingest, mentions, note
    Engine.compact_in_child = False
    engine = Engine.open(tmp_path / "engine")
    try:
        kl.create_topic("Denice")
        note("a.md", "# A\nDenice is here.\n")
        note("b.md", "# B\nDenice is here too.\n")
        ingest(engine)
        assert mentions(engine, "denice") == ["/jarvis/brain/memory/a.md", "/jarvis/brain/memory/b.md"]
        (data_paths.brain_home() / "memory" / ".deniceignore").write_text("b.md -graph\n")
        ingest(engine)
        assert mentions(engine, "denice") == ["/jarvis/brain/memory/a.md"]
        (data_paths.brain_home() / "memory" / ".deniceignore").write_text("")
        ingest(engine)
        assert mentions(engine, "denice") == ["/jarvis/brain/memory/a.md", "/jarvis/brain/memory/b.md"]
    finally:
        engine.close()
