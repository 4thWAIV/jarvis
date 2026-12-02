"""A list or count whose caller has gone stops reading (as a search does)."""

from __future__ import annotations

import pytest

from jarvis.knowledge import items as items_mod
from jarvis.knowledge.uds import Caller, Transaction, in_process

TIM = Caller("tim")


@pytest.fixture
def engine(tmp_path):
    with in_process(tmp_path / "engine") as (eng, uds):
        tx = Transaction()
        for i in range(1000):
            tx.put(f"/notes/n{i:04d}.note", data={"n": i, "kind": "odd" if i % 2 else "even"})
        uds.transaction(TIM, tx, change="created", summary="seed")
        yield eng


def _counting(calls):
    def gone():
        calls.append(1)
        return len(calls) > 1
    return gone


@pytest.mark.parametrize("body", [{"under": "/notes", "limit": 1000},
                                  {"under": "/notes", "limit": 1000, "order": ["n", "desc"]}])
def test_a_list_stops_once_its_caller_has_gone(engine, body):
    calls: list = []
    with pytest.raises(items_mod.Cancelled):
        engine.items.list({**body, "caller": {"person": "tim"}}, _counting(calls))
    assert len(calls) == 2          # looked at the start and again after GONE_EVERY records


def test_a_list_whose_caller_stays_reads_to_its_end(engine):
    out = engine.items.list({"under": "/notes", "limit": 1000, "caller": {"person": "tim"}},
                            lambda: False)
    assert len(out["items"]) == 1000


def test_a_count_read_record_by_record_stops_once_its_caller_has_gone(engine):
    calls: list = []
    with pytest.raises(items_mod.Cancelled):
        engine.items.count({"under": "/notes", "caller": {"person": "someone"}}, _counting(calls))
