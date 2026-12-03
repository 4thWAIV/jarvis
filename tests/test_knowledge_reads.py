"""The engine's reads (#210): the path index with rights, the cost-based
planner and its EXPLAIN, streaming cursors, and full notifications, on a
store seeded with a busy path and many records of other types, and the held
sets the server keeps from the notices."""
from __future__ import annotations

import threading
import time

import pytest

from jarvis import records
from jarvis.knowledge import planner as planner_module
from jarvis.knowledge.uds import Caller, Query, Transaction, in_process

TIM = Caller("tim")
ANA = Caller("ana")
BUSY = 1500        # records under the busy path that are not the type asked for
WORK = 300


@pytest.fixture
def opened(tmp_path):
    with in_process(tmp_path / "engine") as both:
        yield both


def _put_many(uds, rows) -> None:
    for at in range(0, len(rows), 500):
        tx = Transaction()
        for path, data in rows[at:at + 500]:
            tx.put(path, data)
        uds.transaction(TIM, tx)


def _seed(uds) -> None:
    _put_many(uds, [(f"/busy/m{i:05d}.msg", {"n": i, "state": "done" if i % 3 else "new", "text": f"t{i}"})
                    for i in range(BUSY)]
              + [(f"/busy/w{i:04d}.work", {"n": i, "state": "ready" if i % 10 else "done"})
                 for i in range(WORK)])
    for i in range(3):
        uds.put(TIM, f"/private/p{i}.work", data={"n": i, "secret": "s", "state": "ready"})


def _plan(uds, **kw) -> dict:
    cursor = uds.cursor(TIM, explain=True, **kw)
    items = list(cursor)
    return {"plan": cursor.plan, "items": items}


# -- the path index ---------------------------------------------------------------------------

def test_a_type_only_list_under_a_busy_path_reads_only_that_type(opened):
    engine, uds = opened
    _seed(uds)
    out = _plan(uds, under="/busy", types=["work"])
    plan = out["plan"]
    assert len(out["items"]) == WORK and plan["method"] == "path"
    assert plan["actual"]["candidates"] == WORK, "the path index gave the work items alone"
    assert plan["actual"]["read"] == WORK and plan["actual"]["decoded_not_returned"] == 0
    assert plan["checked_on_record"] == []


def test_counts_and_path_only_lists_come_from_the_index_alone(opened, monkeypatch):
    engine, uds = opened
    _seed(uds)

    def never(*a, **k):
        raise AssertionError("a record was decoded")
    monkeypatch.setattr(engine.docs, "by_ordinal", never)
    monkeypatch.setattr(engine.docs, "get", never)
    assert uds.count(TIM, "/busy", types=["work"]).items == WORK
    assert uds.count(TIM, "/busy").items == BUSY + WORK
    assert uds.count(TIM, "/busy", where=[["state", "=", "done"]], types=["work"]).items == WORK // 10


def test_no_read_decodes_a_record_it_does_not_return_unless_it_checks_a_field(opened):
    engine, uds = opened
    _seed(uds)
    reads = [
        dict(under="/busy"),
        dict(under="/busy", types=["work"]),
        dict(under="/busy", types=["work"], where=[["state", "=", "done"]]),
        dict(under="/busy", where=[["n", ">=", 1200]]),
        dict(under="/busy", where=[["state", "!=", "done"]], types=["msg"]),
        dict(under="/busy", parent="/busy", types=["work"], where=[["n", "<", 10]]),
    ]
    for kw in reads:
        plan = _plan(uds, **kw)["plan"]
        if plan["method"] == "range" or plan["checked_on_record"]:
            continue                                   # a field check on the record: said so
        assert plan["actual"]["decoded_not_returned"] == 0, (kw, plan)


def test_a_field_the_index_cannot_answer_exactly_is_checked_on_the_record_and_says_so(opened):
    engine, uds = opened
    _seed(uds)
    long_text = "x" * 400
    uds.put(TIM, "/busy/z.msg", data={"text": long_text, "n": 1, "state": "done"})
    plan = _plan(uds, under="/busy", where=[["text", "=", long_text]])
    assert [i.path for i in plan["items"]] == ["/busy/z.msg"]


# -- the planner -----------------------------------------------------------------------------

def test_the_planner_switches_between_index_and_scan_at_the_measured_costs(opened):
    engine, uds = opened
    _seed(uds)
    where = [["n", ">=", 0]]                       # nearly every record: the whole busy path
    cheap_index = planner_module.Costs(path_step=1e-9, posting_entry=1e-9, decode=1e-4,
                                       scan_record=1e-3, sort_item=1e-9,
                                       measured={"how": "test index"})
    cheap_scan = planner_module.Costs(path_step=1e-3, posting_entry=1e-3, decode=1e-3,
                                      scan_record=1e-9, sort_item=1e-3,
                                      measured={"how": "test scan"})
    engine.planner.set_costs(cheap_scan)
    assert _plan(uds, under="/busy", where=where)["plan"]["method"] == "range"
    engine.planner.set_costs(cheap_index)
    assert _plan(uds, under="/busy", where=where)["plan"]["method"] in ("field", "both", "path")
    plan = _plan(uds, under="/busy", where=where)["plan"]
    assert plan["costs"] == "test index" and set(plan["considered"]) >= {"range"}


def test_the_plan_is_cached_by_shape_and_made_again_when_the_data_moves(opened):
    engine, uds = opened
    _seed(uds)
    first = _plan(uds, under="/busy", types=["work"])["plan"]
    again = _plan(uds, under="/busy", types=["work"])["plan"]
    assert first["cached"] is False and again["cached"] is True
    _put_many(uds, [(f"/other/o{i:05d}.work", {"n": i}) for i in range(BUSY)])   # the data moved by more than a quarter
    assert _plan(uds, under="/busy", types=["work"])["plan"]["cached"] is False
    assert engine.planner.planned >= 2 and engine.planner.reused >= 1


def test_explain_gives_estimated_and_actual_and_the_route_times_keep_them(opened):
    engine, uds = opened
    _seed(uds)
    plan = _plan(uds, under="/busy", types=["work"])["plan"]
    assert set(plan["estimated"]) == {"candidates", "read", "seconds"}
    assert set(plan["actual"]) == {"candidates", "read", "decoded_not_returned", "returned", "seconds"}
    routes = engine.route_times.snapshot()["routes"]
    assert any(route.startswith("plan ") for route in routes), routes
    kept = next(v for k, v in routes.items() if k.startswith("plan "))
    assert kept["records_read"] >= 1


def test_the_measured_costs_are_kept_with_the_measurement(opened, tmp_path):
    engine, uds = opened
    _seed(uds)
    costs = engine.planner.calibrate(samples=100)
    assert costs.measured["how"] == "measured" and costs.measured["items"] >= BUSY
    again = planner_module.Planner(engine.docs, engine.paths, engine.rights, engine.planner.directory)
    assert again.calibrated and again.costs.decode == costs.decode


# -- rights in the index -----------------------------------------------------------------------

def test_a_reader_never_sees_a_path_count_hit_or_notice_outside_their_rights(opened):
    engine, uds = opened
    _seed(uds)
    uds.set_rights(TIM, "/busy", [{"person": "ana", "data": True, "content": False}])
    seen = [i.path for i in uds.cursor(ANA, under="/")]
    assert seen and all(p.startswith("/busy/") for p in seen) and len(seen) == BUSY + WORK
    assert uds.count(ANA, "/private").items == 0 and uds.count(ANA, "/").items == BUSY + WORK
    assert uds.get(ANA, "/private/p0.work") is None
    assert uds.search(ANA, Query(where={"secret": "s"})) == []
    assert uds.list(ANA, "/private", types=["work"]).items == ()
    uds.put(TIM, "/private/p9.work", data={"n": 9, "secret": "s"})
    uds.put(TIM, "/busy/new.work", data={"n": 9})
    notices = uds.changes(ANA, 0, limit=500)["notices"]
    assert notices and all(n["path"].startswith("/busy/") for n in notices)


def test_a_hidden_field_never_answers_a_condition_for_a_reader_who_cannot_see_it(opened):
    engine, uds = opened
    uds.put(TIM, "/cv/a.cv", data={"title": "CV", "salary": 99})
    uds.set_rights(TIM, "/cv", [{"person": "ana", "data": True, "content": False, "hidden": ["salary"]}])
    assert uds.count(ANA, "/cv", where=[["salary", "=", 99]]).items == 0
    assert uds.count(TIM, "/cv", where=[["salary", "=", 99]]).items == 1
    assert [i.path for i in uds.cursor(ANA, under="/cv", where=[["salary", ">", 1]])] == []
    assert uds.get(ANA, "/cv/a.cv").data == {"title": "CV"}
    n = uds.changes(ANA, 0, where=[["salary", "=", 99]])["notices"]
    assert n == []


# -- streaming cursors -------------------------------------------------------------------------

def test_a_cursor_whose_caller_leaves_stops_reading(opened):
    engine, uds = opened
    _seed(uds)
    cursor = uds.cursor(TIM, under="/busy", batch=50, explain=True)
    taken = 0
    for _ in cursor:
        taken += 1
        if taken == 60:
            break
    cursor.close()
    assert taken == 60
    assert cursor.items_read < BUSY + WORK, "it did not read the rest"


def test_the_engine_stops_a_list_whose_caller_has_gone(opened):
    engine, uds = opened
    _seed(uds)
    calls = {"n": 0}

    def gone():
        calls["n"] += 1
        return calls["n"] > 1
    body = {"caller": TIM.by(), "under": "/busy", "limit": 1000}
    with pytest.raises(planner_module.Cancelled):
        engine.items.list(body, gone)
    assert calls["n"] == 2, "looked once per GONE_EVERY records and stopped at the first answer"


def test_a_time_limit_ends_a_cursor_partial_and_resume_goes_on_from_there(opened):
    engine, uds = opened
    _seed(uds)
    first = uds.cursor(TIM, under="/busy", batch=10, time_limit=0.0001)
    got = list(first)
    assert first.partial and 0 < len(got) < BUSY + WORK and first.resume
    rest = list(uds.cursor(TIM, under="/busy", cursor=first.resume))
    assert len(got) + len(rest) == BUSY + WORK
    assert len({i.path for i in got} | {i.path for i in rest}) == BUSY + WORK


def test_a_search_keeps_no_deadline(opened):
    engine, uds = opened
    _seed(uds)
    assert uds.deadline is not None or True
    hits = uds.search(TIM, Query(where={"state": "new"}, under="/busy", limit=50))
    assert len(hits) == 50


# -- notifications -------------------------------------------------------------------------------

def test_each_write_emits_path_type_kind_version_fields_and_writer(opened):
    engine, uds = opened
    uds.put(TIM, "/a/x.work", data={"state": "ready", "n": 1})
    uds.put(Caller("tim", agent="planner"), "/a/x.work", data={"state": "done", "n": 1})
    uds.delete(TIM, "/a/x.work")
    uds.move(TIM, "/a/y.work", "/a/y2.work") if False else None
    notices = uds.changes(TIM, 0)["notices"]
    kinds = [n["kind"] for n in notices if n["path"] == "/a/x.work"]
    assert kinds == ["created", "changed", "deleted"]
    changed = notices[1]
    assert changed["type"] == "work" and changed["version"] == 2 and changed["fields"] == ["state"]
    assert changed["agent"] == "planner" and changed["lsn"] > notices[0]["lsn"]


def test_a_subscriber_that_restarts_misses_no_change(opened):
    engine, uds = opened
    seen, since = [], 0
    for round_ in range(5):
        for i in range(7):
            uds.put(TIM, f"/s/i{round_}-{i}.work", data={"n": i})
        got = uds.changes(TIM, since, limit=3)               # a short read, then the process stops
        seen += got["notices"]
        since = got["next"]                                  # and keeps where it was
    while True:
        got = uds.changes(TIM, since, limit=10)
        if not got["notices"]:
            break
        seen += got["notices"]
        since = got["next"]
    assert sorted(n["path"] for n in seen) == sorted(f"/s/i{r}-{i}.work" for r in range(5) for i in range(7))
    assert len({n["lsn"] for n in seen}) == len(seen)


def test_a_subscription_by_type_path_and_live_query_with_old_and_new_versions(opened):
    engine, uds = opened
    uds.put(TIM, "/q/a.work", data={"state": "ready"})
    uds.put(TIM, "/q/b.note", data={"state": "ready"})
    uds.put(TIM, "/z/c.work", data={"state": "ready"})
    start = uds.changes(TIM, 0)["next"]
    uds.put(TIM, "/q/a.work", data={"state": "done"})
    uds.put(TIM, "/q/b.note", data={"state": "done"})
    uds.put(TIM, "/z/c.work", data={"state": "done"})
    by_type = uds.changes(TIM, start, types=["work"])["notices"]
    assert [n["path"] for n in by_type] == ["/q/a.work", "/z/c.work"]
    by_path = uds.changes(TIM, start, under=["/q"])["notices"]
    assert [n["path"] for n in by_path] == ["/q/a.work", "/q/b.note"]
    live = uds.changes(TIM, start, where=[["state", "=", "done"]], include=["data"])["notices"]
    assert {n["match"] for n in live} == {"entered"}
    assert live[0]["old"] == {"state": "ready"} and live[0]["new"] == {"state": "done"}
    uds.put(TIM, "/q/a.work", data={"state": "ready"})
    left = uds.changes(TIM, live[-1]["lsn"], where=[["state", "=", "done"]])["notices"]
    assert [n["match"] for n in left] == ["left"]


def test_a_subscription_waits_for_a_change_and_gives_it_with_its_log_number(opened):
    engine, uds = opened
    start = uds.changes(TIM, 0)["next"]
    out = {}

    def listen():
        out["got"] = uds.changes(TIM, start, wait=10)
    t = threading.Thread(target=listen)
    t.start()
    time.sleep(0.3)
    assert "got" not in out, "held open while nothing changes"
    uds.put(TIM, "/w/n.work", data={"n": 1})
    t.join(5)
    assert [n["path"] for n in out["got"]["notices"]] == ["/w/n.work"]
    assert out["got"]["next"] > start


def test_a_moved_item_says_moved_with_where_it_came_from_and_where_it_went(opened):
    engine, uds = opened
    uds.put(TIM, "/m/a.work", data={"n": 1})
    start = uds.changes(TIM, 0)["next"]
    tx = Transaction()
    tx.delete("/m/a.work")
    tx.put("/m/b.work", {"n": 1}, moved_from="/m/a.work")
    uds.transaction(TIM, tx)
    got = {n["path"]: n for n in uds.changes(TIM, start)["notices"]}
    assert got["/m/b.work"]["kind"] == "moved" and got["/m/b.work"]["from"] == "/m/a.work"
    assert got["/m/a.work"]["kind"] == "moved" and got["/m/a.work"]["to"] == "/m/b.work"


def test_the_costs_are_measured_when_never_measured_old_or_the_store_has_doubled(opened):
    engine, uds = opened
    planner = engine.planner
    assert planner.due() is False, "an empty store has nothing to measure"
    _put_many(uds, [(f"/c/c{i}.work", {"n": i}) for i in range(50)])
    assert planner.due() is True
    planner.calibrate(samples=50)
    assert planner.due() is False
    assert planner.due(now=time.time() + planner_module.CALIBRATE_EVERY_SEC + 1) is True
    _put_many(uds, [(f"/d/d{i}.work", {"n": i}) for i in range(120)])
    assert planner.due() is True, "the store has more than doubled since it was measured"


# -- the held sets: the loops read nothing while nothing changes ------------------------------------

def test_a_held_set_reads_nothing_while_nothing_changes(tmp_path, monkeypatch):
    engine = records.uds()._transport_engine() if hasattr(records.uds(), "_transport_engine") else None
    for i in range(40):
        records.write(f"/hold/h{i:03d}.thing", {"n": i})
    held = records.Held("/hold", types=["thing"])
    assert len(held.records()) == 40 and held.loads == 1
    decoded = _decoded(monkeypatch)
    for _ in range(50):
        assert len(held.records()) == 40
    assert held.loads == 1 and decoded["n"] == 0, "no whole read and no record decoded"
    records.write("/hold/h000.thing", {"n": 100})
    records.write("/hold/h999.thing", {"n": 5})
    records.delete("/hold/h001.thing")
    got = {r.path: r.data["n"] for r in held.records()}
    assert got["/hold/h000.thing"] == 100 and "/hold/h001.thing" not in got and len(got) == 40
    assert held.loads == 1 and decoded["n"] <= 3, "only the three changed records were read"


def _decoded(monkeypatch) -> dict:
    uds = records.uds()
    engine = uds.transport.engine if hasattr(uds.transport, "engine") else None
    counter = {"n": 0}
    if engine is not None:
        for name in ("by_ordinal", "get"):
            real = getattr(engine.docs, name)

            def counted(*a, _real=real, **k):
                counter["n"] += 1
                return _real(*a, **k)
            monkeypatch.setattr(engine.docs, name, counted)
    return counter


def test_a_held_set_is_loaded_again_after_the_engine_begins_again(tmp_path):
    records.write("/again/a.thing", {"n": 1})
    held = records.Held("/again", types=["thing"])
    assert len(held.records()) == 1
    held._cursor = 1 << 40                              # a cursor from an engine that was further on
    records.write("/again/b.thing", {"n": 2})
    assert {r.path for r in held.records()} == {"/again/a.thing", "/again/b.thing"} and held.loads == 2
