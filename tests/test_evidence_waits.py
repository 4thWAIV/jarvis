"""How a package's run waits for its evidence to be indexed: the Error says
why, the wait is judged by progress, a stalled build is looked at again,
packages are served first come first served, the mark step's output is
background work, urgent evidence is embedded on more threads, and a rerun
keeps the vectors of files that did not change."""
from __future__ import annotations

import time

import pytest

from jarvis import package_evidence as pe
from jarvis import records
from jarvis.knowledge import embedder as emb
from jarvis.knowledge import paths as item_paths
from jarvis.knowledge import vectors as vx
from jarvis.knowledge.uds import Caller, Stream
from tests.settings_fixtures import hold_setting

TIM = Caller("tim")


@pytest.fixture(autouse=True)
def indexing(monkeypatch):
    hold_setting("knowledge_enabled", "1")
    found = emb.FakeEmbedder(32)
    monkeypatch.setattr(emb, "RUNNER", lambda: found)
    monkeypatch.setattr(pe, "INDEX_LOOK_SEC", 0.02)
    return found


def _engine():
    uds = records.uds()
    return next(e for e, u in records._opened.values() if u is uds), uds


def _gather(place, files):
    for name, text in files.items():
        place.write(name, text.encode())
    return pe.index_now(place)


BIG = "\n\n".join(f"# Part {i}\n" + f"Words of section {i}. " * 40 for i in range(40))


def test_a_rerun_with_unchanged_bytes_keeps_every_vector():
    engine, uds = _engine()
    place = pe.Place(None, "package-rerun")
    items = _gather(place, {"files/a.md": BIG, "files/b.md": BIG + "x"})
    pe.wait_indexed(place, "gather", uds)
    rows = lambda p: engine.vectors.item_rows(engine.docs.get(p)["_ord"])      # noqa: E731
    before = {p: rows(p) for p in items}
    assert all(uds.get(TIM, p, {Stream.VECTORS}).vectors["complete"] and n > 10 for p, n in before.items())
    commits = engine.vectors._urgent_commits
    versions = {p: uds.get(TIM, p, {Stream.DATA}).version for p in items}
    time.sleep(0.05)
    _gather(place, {"files/a.md": BIG, "files/b.md": BIG + "x"})     # the same bytes again
    assert {p: uds.get(TIM, p, {Stream.DATA}).version for p in items} == versions, \
        "an unchanged file is not written again"
    now = {p: uds.get(TIM, p, {Stream.DATA, Stream.VECTORS}) for p in items}
    for path in items:
        assert now[path].vectors["complete"], "no vector was dropped"
        assert rows(path) == before[path]
    assert not pe.not_indexed(items, uds).paths, "the wait ends at once"
    t = time.monotonic()
    pe.wait_indexed(place, "gather", uds)
    assert time.monotonic() - t < 1.0
    assert engine.vectors._urgent_commits == commits, "nothing was embedded again"


def test_unchanged_bytes_whose_file_was_touched_still_keep_their_vectors():
    """Even a file whose modified time moved (a copy, another writer) with
    the same bytes is only marked read again: its content stays."""
    engine, uds = _engine()
    place = pe.Place(None, "package-touched")
    items = _gather(place, {"files/a.md": BIG})
    pe.wait_indexed(place, "gather", uds)
    rows = lambda: engine.vectors.item_rows(engine.docs.get(items[0])["_ord"])      # noqa: E731
    made = rows()
    path = place.folder / "files/a.md"
    path.write_bytes(path.read_bytes())          # touched: new mtime, same bytes
    _gather_ = pe.index_now(place)
    item = uds.get(TIM, items[0], {Stream.DATA, Stream.VECTORS})
    assert item.data["state"] == "indexed" and item.vectors["complete"]
    assert rows() == made


# ── 1 and 2: the wait says why it failed and is judged by progress ───────────

class _Item:
    def __init__(self, state="indexed", complete=False):
        self.data = {"state": state}
        self.vectors = {"state": "waiting", "complete": complete}


class _Fake:
    """A uds whose items and engine build the test moves by hand."""

    def __init__(self, items, build=None):
        self.items, self.build = items, build or {}
        self.transport = self

    def get(self, writer, path, streams):
        return self.items[path]

    def request(self, method, path, body, deadline):
        assert (method, path) == ("GET", "/v1/health")
        return 200, {"vectors": {"build": self.build}}


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(pe, "CLOCK", lambda: now[0])
    return now


def test_the_engines_build_says_what_it_waits_on():
    engine, uds = _engine()
    place = pe.Place(None, "package-health")
    _gather(place, {"files/a.md": BIG})
    pe.wait_indexed(place, "gather", uds)
    build = pe.engine_build(uds)
    assert build["last_commit_age_sec"] is not None and build["last_commit_at"] > 0
    assert build["urgent_commits"] >= 1 and build["urgent_waiting"] == 0
    assert build["waiting_on"] in ("nothing queued", "embedding") or build["waiting_on"]
    assert {"waiting_sec", "watchdog_fires", "stuck_waits", "state", "texts_waiting", "pass"} <= set(build)
    assert "last commit" in pe.build_state(build) and "waiting on" in pe.build_state(build)


def test_a_failed_wait_records_the_engines_state_in_the_error_and_timing(tmp_path, clock, monkeypatch):
    import json
    from jarvis import package_jobs as pj
    from jarvis import run_report
    build = {"state": "building", "texts_waiting": 141, "pass": 1, "urgent_waiting": 2,
             "last_commit_age_sec": 130.0, "waiting_on": "the embedding queue", "waiting_sec": 128.0}
    uds = _Fake({"/e/a.md": _Item()}, build)
    monkeypatch.setattr(pe, "index_now", lambda place, uds=None: ["/e/a.md"])
    monkeypatch.setattr(pe, "SLEEP", lambda sec: clock.__setitem__(0, clock[0] + 30))
    doc = {"folder": str(tmp_path), "id": "j", "package": "p", "run": "run-1"}
    with run_report.step(doc, "gather"), pytest.raises(pj.Blocked) as blocked:
        pe.wait_indexed(object(), "gather", uds)
    reason = blocked.value.reason
    assert "141 text(s) waiting" in reason and "last commit was 130 s ago" in reason
    assert "waiting on the embedding queue for 128 s" in reason and "2 minutes" in reason
    wait = json.loads((tmp_path / run_report.TIMING).read_text())["steps"][0]["waits"][0]
    assert wait["engine"] == build and wait["outcome"] == "ended: Blocked"
    assert "embedding queue" in wait["engine_state"]


def test_a_wait_goes_on_while_items_are_being_completed(clock, monkeypatch):
    items = {f"/e/{i}.md": _Item() for i in range(60)}
    uds = _Fake(items)
    monkeypatch.setattr(pe, "index_now", lambda place, uds=None: list(items))
    left = list(items.values())

    def sleep(sec):
        clock[0] += 30
        if left:
            left.pop().vectors["complete"] = True      # an item every 30 s, for 30 minutes
    monkeypatch.setattr(pe, "SLEEP", sleep)
    assert pe.wait_indexed(object(), "gather", uds) == list(items)
    assert clock[0] >= 30 * 60 > 10 * 60, "longer than the old fixed ten minutes"


def test_a_wait_goes_on_while_the_engine_commits_urgent_vectors_for_an_older_package(clock, monkeypatch):
    item = _Item()
    uds = _Fake({"/e/a.md": item}, {"urgent_commits": 0})
    monkeypatch.setattr(pe, "index_now", lambda place, uds=None: ["/e/a.md"])

    def sleep(sec):
        clock[0] += 30
        uds.build["urgent_commits"] += 1               # the engine is busy with another package
        if clock[0] >= 15 * 60:
            item.vectors["complete"] = True
    monkeypatch.setattr(pe, "SLEEP", sleep)
    assert pe.wait_indexed(object(), "gather", uds) == ["/e/a.md"]


def test_a_wait_with_no_progress_ends_in_about_two_minutes(clock, monkeypatch):
    from jarvis import package_jobs as pj
    uds = _Fake({"/e/a.md": _Item()}, {"urgent_commits": 3, "state": "building"})
    monkeypatch.setattr(pe, "index_now", lambda place, uds=None: ["/e/a.md"])
    monkeypatch.setattr(pe, "SLEEP", lambda sec: clock.__setitem__(0, clock[0] + 10))
    with pytest.raises(pj.Blocked) as blocked:
        pe.wait_indexed(object(), "gather", uds)
    assert pe.INDEX_STALL_SEC <= clock[0] <= pe.INDEX_STALL_SEC + 10
    assert "nothing was indexed for 2 minutes" in blocked.value.reason
    assert pe.INDEX_STALL_SEC == 120


def test_the_outer_bound_ends_a_wait_that_progresses_forever(clock, monkeypatch):
    from jarvis import package_jobs as pj
    uds = _Fake({"/e/a.md": _Item()}, {"urgent_commits": 0})
    monkeypatch.setattr(pe, "index_now", lambda place, uds=None: ["/e/a.md"])

    def sleep(sec):
        clock[0] += 60
        uds.build["urgent_commits"] += 1
    monkeypatch.setattr(pe, "SLEEP", sleep)
    with pytest.raises(pj.Blocked) as blocked:
        pe.wait_indexed(object(), "gather", uds)
    assert pe.INDEX_BOUND_SEC <= clock[0] <= pe.INDEX_BOUND_SEC + 60
    assert "longest a run waits" in blocked.value.reason


def test_with_no_embedding_model_the_wait_ends_saying_so(clock, monkeypatch):
    from jarvis import package_jobs as pj
    item = _Item()
    item.vectors = {"state": "off", "complete": False}
    uds = _Fake({"/e/a.md": item})
    monkeypatch.setattr(pe, "index_now", lambda place, uds=None: ["/e/a.md"])
    monkeypatch.setattr(pe, "SLEEP", lambda sec: clock.__setitem__(0, clock[0] + 30))
    with pytest.raises(pj.Blocked) as blocked:
        pe.wait_indexed(object(), "gather", uds)
    assert "No embedding model is installed" in blocked.value.reason


# ── 3: the watchdog and the embedding wait ──────────────────────────────────────

def test_the_watchdog_looks_again_for_evidence_missing_vectors_when_the_build_stalls(caplog):
    import logging
    import threading
    engine, uds = _engine()
    index = engine.vectors
    gate, started = threading.Event(), threading.Event()
    real = index.embedder.embed

    def blocked(texts, purpose):
        started.set()
        gate.wait(10)
        return real(texts, purpose)
    index.embedder.embed = blocked
    try:
        base = "/work/w9/packages/p9/evidence/files/"
        uds.put(TIM, base + "stuck.md", data={"title": "s"}, content={"text": "# A\nWords of a part."})
        assert started.wait(5), "the build is embedding the first item"
        uds.put(TIM, base + "lost.md", data={"title": "l"}, content={"text": "# B\nOther words here."})
        lost = uds.get(TIM, base + "lost.md", {Stream.DATA}).path
        o = next(j for j in [index._items_todo._held[k] for k in list(index._items_todo._held)]
                 if j.path == lost).o
        index._items_todo.discard(o)                          # never queued in this process
        assert uds.get(TIM, lost, {Stream.VECTORS}).vectors["state"] == "waiting"
        now = time.monotonic()
        assert not index.look_for_stall(now), "not stalled yet"
        health = index.stall_report()
        assert health["waiting_on"] == "the embedding queue" and health["urgent_waiting"] >= 1
        with caplog.at_level(logging.WARNING, logger="jarvis.knowledge.vectors"):
            assert index.look_for_stall(now + vx.WATCHDOG_SEC + 1)
        assert any("queued 2" in r.getMessage() and "embedding queue" in r.getMessage()
                   for r in caplog.records)
        assert index.stall_report()["watchdog_fires"] == 1
        assert not index.look_for_stall(now + vx.WATCHDOG_SEC + 2), "once a minute at most"
    finally:
        gate.set()
        index.embedder.embed = real
    assert index.wait_idle(20)
    assert uds.get(TIM, lost, {Stream.VECTORS}).vectors["complete"], "the lost item was found and built"


def test_a_dead_embedding_thread_is_started_again_and_the_batch_given_to_it_again(monkeypatch, caplog):
    import logging
    engine, uds = _engine()
    index = engine.vectors
    monkeypatch.setattr(vx, "EMBED_STUCK_SEC", 0.2)
    index.queue._q.put((-1, -1, None, "", None, 1))           # the embedding thread ends
    index.queue._thread.join(5)
    assert not index.queue.alive()
    with caplog.at_level(logging.WARNING, logger="jarvis.knowledge.vectors"):
        uds.put(TIM, "/packages/pdead/evidence/given/1.md", data={"title": "d"},
                content={"text": "# A\nWords of a part."})
        assert index.wait_idle(20)
    assert index.queue.alive()
    assert index.stall_report()["stuck_waits"] >= 1
    assert any("starting it again" in r.getMessage() for r in caplog.records)
    assert uds.get(TIM, "/packages/pdead/evidence/given/1.md", {Stream.VECTORS}).vectors["complete"]


def test_a_slow_embedding_thread_is_waited_for_never_abandoned(monkeypatch):
    engine, uds = _engine()
    index = engine.vectors
    monkeypatch.setattr(vx, "EMBED_STUCK_SEC", 0.1)
    real = index.embedder.embed

    def slow(texts, purpose):
        time.sleep(0.5)
        return real(texts, purpose)
    index.embedder.embed = slow
    try:
        uds.put(TIM, "/packages/pslow/evidence/given/1.md", data={"title": "d"},
                content={"text": "# A\nWords of a part."})
        assert index.wait_idle(20)
    finally:
        index.embedder.embed = real
    assert index.stall_report()["stuck_waits"] >= 1
    assert uds.get(TIM, "/packages/pslow/evidence/given/1.md", {Stream.VECTORS}).vectors["complete"]


# ── 4: first come, first served by package ───────────────────────────────────────

def _job(o, path, at, stage, first):
    return vx.Job(o, path, f"s{o}", vx.build_rank({"_key": path, "_at": at}, lambda p, a: first),
                  stage, 40)


def test_an_older_package_is_served_before_a_newer_one_at_every_stage():
    a, b = "/work/w/packages/pa/evidence/files/", "/work/w/packages/pb/evidence/files/"
    queue = vx.BuildQueue()
    # B was written later, and A's file was written again later still.
    queue.put(_job(1, a + "x.md", at=500.0, stage=1, first=100.0))
    queue.put(_job(2, b + "y.md", at=200.0, stage=0, first=200.0))
    queue.put(_job(3, a + "z.md", at=100.0, stage=2, first=100.0))
    queue.put(_job(4, b + "w.md", at=201.0, stage=0, first=200.0))
    assert [queue.pop().o for _ in range(4)] == [1, 3, 2, 4], "A's whole set, then B's"


def test_a_package_first_write_is_kept_by_the_index_whatever_is_written_after():
    engine, uds = _engine()
    index = engine.vectors
    folder = "/work/w/packages/pf/evidence"
    assert index._first_write(folder + "/files/a.md", 50.0) == 50.0
    assert index._first_write(folder + "/files/b.md", 90.0) == 50.0
    assert index._first_write(folder + "/files/a.md", 120.0) == 50.0
    assert index._first_write("/work/w/packages/pg/evidence/files/a.md", 60.0) == 60.0
    assert index._first_write("/jarvis/answers/a.md", 70.0) == 70.0


def test_the_queue_in_the_engine_ranks_a_package_by_its_first_write():
    engine, uds = _engine()
    index = engine.vectors
    index.set_paused(True)
    try:
        for pkg in ("older", "newer"):
            uds.put(TIM, f"/packages/{pkg}/evidence/given/1.md", data={"title": pkg},
                    content={"text": "# A\nWords of a part."})
            time.sleep(0.02)
        uds.put(TIM, "/packages/older/evidence/given/2.md", data={"title": "later write"},
                content={"text": "# A\nWords of another part."})
        order = []
        while (job := index._items_todo.pop()) is not None:
            order.append(job.path)
    finally:
        index.set_paused(False)
    assert order[:2] == ["/packages/older/evidence/given/1.md", "/packages/older/evidence/given/2.md"]
    assert order[2] == "/packages/newer/evidence/given/1.md"


# ── 5: the mark step's output is background work ───────────────────────────────────

def test_the_mark_output_is_not_urgent_but_the_rest_of_the_evidence_is():
    mark = "/work/w/packages/p/evidence/mark/files/a.md.json"
    assert item_paths.is_package_evidence(mark) and not item_paths.is_urgent_evidence(mark)
    assert not item_paths.is_urgent_evidence("/packages/p/evidence/mark/marked.json")
    assert item_paths.is_urgent_evidence("/work/w/packages/p/evidence/files/a.md")
    assert item_paths.is_urgent_evidence("/packages/p/evidence/jarvis/tim.md")
    assert item_paths.is_urgent_evidence("/packages/p/evidence/files/mark/x.md"), "only the folder's own mark/"
    assert not vx.urgent(_job(1, mark, 1.0, 0, 1.0))
    assert vx.urgent(_job(2, "/packages/p/evidence/files/a.md", 1.0, 0, 1.0))


def test_the_mark_output_is_embedded_by_the_background_share_while_the_pace_holds():
    engine, uds = _engine()
    index = engine.vectors
    index.set_held(True)
    try:
        mark, files = "/packages/pm/evidence/mark/marked.json", "/packages/pm/evidence/files/a.md"
        for path in (mark, files):
            uds.put(TIM, path, data={"title": "t"}, content={"text": "# Part\nThe move is done."})
        deadline = time.monotonic() + 20
        while not (uds.get(TIM, files, {Stream.VECTORS}).vectors or {}).get("complete"):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert uds.get(TIM, mark, {Stream.VECTORS}).vectors["state"] == "waiting"
    finally:
        index.set_held(False)
    assert index.wait_idle(20)
    assert uds.get(TIM, mark, {Stream.VECTORS}).vectors["complete"], "built once the pace is free"


# ── 6: urgent evidence is embedded on more threads, then the share again ───────────

def test_an_embedding_batch_given_workers_is_split_and_embedded_side_by_side_in_order():
    import threading
    seen, together, lock = [], [0, 0], threading.Lock()

    class Slow(emb.FakeEmbedder):
        def embed(self, texts, purpose):
            with lock:
                together[0] += 1
                together[1] = max(together[1], together[0])
                seen.append((threading.current_thread().name, list(texts)))
            time.sleep(0.2)
            with lock:
                together[0] -= 1
            return super().embed(texts, purpose)

    q = emb.EmbeddingQueue(Slow(32))
    done = threading.Event()
    box = {}
    texts = [f"text {i}" for i in range(16)]
    q.submit(texts, emb.INGEST, "passage", lambda v, e: (box.update(v=v, e=e), done.set()), workers=4)
    assert done.wait(10) and box["e"] is None
    assert together[1] == 4 and len(seen) == 4 and {len(t) for _, t in seen} == {4}
    assert [list(v) for v in box["v"]] == [list(v) for v in emb.FakeEmbedder(32).embed(texts, "passage")]
    with pytest.raises(ValueError):
        q.submit(texts + ["x"], emb.INGEST, "passage", lambda v, e: None, workers=4)
    with pytest.raises(ValueError):
        q.submit(texts, emb.INGEST, "passage", lambda v, e: None)        # one worker: 4 at most
    q.close()


def test_urgent_texts_use_the_workers_without_a_rest_and_background_texts_keep_their_share(monkeypatch):
    from jarvis.knowledge import lanes
    engine, uds = _engine()
    index = engine.vectors
    rests = []
    monkeypatch.setattr(lanes, "rest_for", lambda cpu, share=lanes.BUILD_SHARE: rests.append(cpu) or 0.0)
    sizes = []
    real = index.queue.submit

    def submit(texts, priority, purpose, done, workers=1):
        sizes.append((len(texts), workers))
        return real(texts, priority, purpose, done, workers=workers)
    index.queue.submit = submit
    try:
        uds.put(TIM, "/packages/pw/evidence/files/a.md", data={"title": "u"},
                content={"text": "x", "sections": [{"heading": f"h{i}", "text": f"words {i} " * 20}
                                                   for i in range(30)]})
        assert index.wait_idle(20)
        assert sizes and max(n for n, _ in sizes) == emb.INGEST_BATCH * vx.URGENT_THREADS
        assert all(w == vx.URGENT_THREADS for _, w in sizes) and not rests, "no rest for urgent texts"
        sizes.clear()
        uds.put(TIM, "/jarvis/answers/bg.md", data={"title": "b"},
                content={"text": "x", "sections": [{"heading": f"h{i}", "text": f"words {i} " * 20}
                                                   for i in range(30)]})
        assert index.wait_idle(20)
        assert sizes and all(w == 1 and n <= emb.INGEST_BATCH for n, w in sizes)
        assert rests, "background texts rest to keep their share"
    finally:
        index.queue.submit = real
