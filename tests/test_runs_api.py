import importlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    from jarvis import data_paths
    importlib.reload(data_paths)
    from jarvis import run_store
    importlib.reload(run_store)
    from jarvis import server
    importlib.reload(server)
    run_store.init_db()
    # The dashboard's own Origin: creating, cancelling and retrying a run
    # are refused from anywhere else. test_web_security.py is where that is
    # proved; here it is just how the page talks.
    with TestClient(server.app,
                    headers={"Origin": "http://localhost:5173"}) as c:
        yield c, run_store


def test_list_runs_empty(client):
    c, _ = client
    r = c.get("/api/runs")
    assert r.status_code == 200
    assert r.json()["runs"] == []


def test_list_runs_returns_created(client):
    c, store = client
    store.create_run("build", "proj", "/tmp/proj", "voice")
    runs = c.get("/api/runs").json()["runs"]
    assert len(runs) == 1
    assert runs[0]["prompt"] == "build"


def test_list_runs_status_filter(client):
    c, store = client
    a = store.create_run("a", "p", "/tmp/p", "voice")
    store.create_run("b", "p", "/tmp/p", "voice")
    store.update_run(a, status=store.RunStatus.SUCCEEDED)
    runs = c.get("/api/runs?status=succeeded").json()["runs"]
    assert [r["id"] for r in runs] == [a]


def test_get_run(client):
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    r = c.get(f"/api/runs/{run_id}")
    assert r.status_code == 200
    assert r.json()["run"]["id"] == run_id


def test_get_run_404(client):
    c, _ = client
    assert c.get("/api/runs/missing").status_code == 404


def test_get_events(client):
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    store.append_event(run_id, 1, "assistant", '{"a":1}')
    store.append_event(run_id, 2, "result", '{"b":2}')
    events = c.get(f"/api/runs/{run_id}/events").json()["events"]
    assert [e["seq"] for e in events] == [1, 2]


def test_get_events_after_seq(client):
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    store.append_event(run_id, 1, "assistant", "{}")
    store.append_event(run_id, 2, "result", "{}")
    events = c.get(f"/api/runs/{run_id}/events?after_seq=1").json()["events"]
    assert [e["seq"] for e in events] == [2]


def test_get_events_reports_total(client):
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    for i in range(1, 6):
        store.append_event(run_id, i, "assistant", "{}")
    body = c.get(f"/api/runs/{run_id}/events?after_seq=3&limit=10").json()
    assert body["total"] == 5
    assert [e["seq"] for e in body["events"]] == [4, 5]


def test_cancel_unknown_returns_404(client):
    c, _ = client
    assert c.delete("/api/runs/missing").status_code == 404


def test_retry_unknown_returns_404(client):
    c, _ = client
    assert c.post("/api/runs/missing/retry").status_code == 404


@pytest.mark.parametrize("status", ["queued", "running"])
def test_retry_active_run_is_409(client, status):
    """Retrying a run that has not finished would double-spawn it: two
    processes in the same directory, both forked from the same session."""
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    store.update_run(run_id, status=status)

    r = c.post(f"/api/runs/{run_id}/retry")
    assert r.status_code == 409
    assert len(store.list_runs(limit=10)) == 1, "no second run may be created"


@pytest.mark.parametrize("status", ["succeeded", "failed", "timed_out",
                                    "cancelled"])
def test_retry_terminal_run_spawns(client, status, monkeypatch):
    c, store = client
    from jarvis import server

    spawned = []

    async def fake_spawn(prompt, name, path, origin, resume_from=None,
                         timeout_sec=0, folder_id=None, package_id=None, **kw):
        spawned.append((prompt, name, path, origin, resume_from))
        return store.create_run(prompt, name, path, origin, resume_from)

    monkeypatch.setattr(server.run_executor_instance, "spawn", fake_spawn)
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    store.update_run(run_id, status=status)

    r = c.post(f"/api/runs/{run_id}/retry")
    assert r.status_code == 200
    assert spawned[0][4] == run_id, "the retry must fork from the original"


def test_stats_shape(client):
    c, store = client
    run_id = store.create_run("a", "p", "/tmp/p", "voice")
    store.update_run(run_id, status=store.RunStatus.SUCCEEDED, cost_usd=0.5)
    body = c.get("/api/runs/stats?period=day").json()
    assert body["total_runs"] == 1
    assert body["total_cost_usd"] == 0.5
    assert body["by_status"]["succeeded"] == 1


def test_tasks_alias_is_gone(client):
    """The deprecated unguarded /api/tasks alias was removed."""
    c, store = client
    store.create_run("legacy", "p", "/tmp/p", "api")
    assert c.get("/api/tasks").status_code == 404


# -- FINDING 1: limit / after_seq must be clamped on both ends -------------


def test_list_runs_negative_limit_is_clamped(client):
    c, store = client
    # Seed more rows than the clamp (200) would allow, so a test that
    # passes only because the table is small proves nothing.
    for i in range(210):
        store.create_run(f"p{i}", "proj", "/tmp/proj", "voice")
    runs = c.get("/api/runs?limit=-1").json()["runs"]
    assert 0 < len(runs) <= 200


def test_list_runs_zero_limit_is_clamped_to_at_least_one(client):
    c, store = client
    for i in range(5):
        store.create_run(f"p{i}", "proj", "/tmp/proj", "voice")
    runs = c.get("/api/runs?limit=0").json()["runs"]
    assert len(runs) == 1


def test_get_events_negative_limit_is_clamped(client):
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    for i in range(1, 510):
        store.append_event(run_id, i, "assistant", "{}")
    events = c.get(f"/api/runs/{run_id}/events?limit=-1").json()["events"]
    assert 0 < len(events) <= 500


def test_get_events_negative_after_seq_behaves_like_zero(client):
    c, store = client
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    # Seed a couple of non-positive seqs directly (next_seq() never hands
    # these out itself) so a clamp to 0 is actually observable: unclamped,
    # `seq > -5` would include them; clamped to `seq > 0`, it must not.
    store.append_event(run_id, -2, "assistant", "{}")
    store.append_event(run_id, 0, "assistant", "{}")
    store.append_event(run_id, 1, "assistant", "{}")
    store.append_event(run_id, 2, "result", "{}")
    r = c.get(f"/api/runs/{run_id}/events?after_seq=-5")
    assert r.status_code == 200
    assert [e["seq"] for e in r.json()["events"]] == [1, 2]


# -- FINDING 2: empty project_path must be rejected, not defaulted ---------


def test_create_run_missing_project_path_returns_400(client):
    c, store = client
    r = c.post("/api/runs", json={"prompt": "do something"})
    assert r.status_code == 400
    assert c.get("/api/runs").json()["runs"] == []


def test_create_run_blank_project_path_returns_400(client):
    c, store = client
    r = c.post("/api/runs", json={"prompt": "do something",
                                  "project_path": "   "})
    assert r.status_code == 400
    assert c.get("/api/runs").json()["runs"] == []


def test_create_run_with_valid_project_path_succeeds(client, monkeypatch):
    c, store = client
    from jarvis import server

    spawned = {}

    async def fake_spawn(prompt, project_name, project_path, origin,
                         resume_from=None, timeout_sec=0, **kw):
        spawned["args"] = (prompt, project_name, project_path, origin)
        return "fake-run-id"

    monkeypatch.setattr(server.run_executor_instance, "spawn", fake_spawn)

    r = c.post("/api/runs", json={"prompt": "do something",
                                  "project_path": "/tmp/some/project"})
    assert r.status_code == 200
    assert r.json()["run_id"] == "fake-run-id"
    assert spawned["args"][2] == "/tmp/some/project"


# -- The brain and level: Settings, Brains' choice for agent runs ---------


def _recording_spawn(server, store, monkeypatch) -> list[dict]:
    """The executor's spawn replaced by one that records its keywords and
    writes the model its engine resolves, as the executor does, starting
    no process."""
    spawned: list[dict] = []

    async def fake_spawn(prompt, project_name, project_path, origin, **kw):
        spawned.append(kw)
        run_id = store.create_run(prompt, project_name, project_path, origin)
        engine = server.run_executor_instance._engine_of({"engine": kw.get("engine") or "claude"})
        store.update_run(run_id, requested_model=engine.resolve_model(kw.get("model")))
        return run_id

    monkeypatch.setattr(server.run_executor_instance, "spawn", fake_spawn)
    return spawned


def test_with_no_model_named_the_settings_choice_for_runs_decides(client, monkeypatch):
    """The setting is a level: level 2 on Claude runs the newest Opus."""
    from jarvis import engine_choice, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    engine_choice.set_kind("run", "claude", "2")

    r = c.post("/api/runs", json={"prompt": "do something",
                                  "project_path": "/tmp/some/project"})

    assert r.status_code == 200, r.text
    assert spawned[-1].get("model") == "opus" and spawned[-1].get("level") == 2
    assert store.get_run(r.json()["run_id"])["requested_model"] == "opus"
    # And the command the Claude engine runs says so.
    engine = server.run_executor_instance._engine_of({"engine": "claude"})
    command = engine._command("run-x", None, spawned[-1].get("model"))
    assert command[command.index("--model") + 1] == "opus"


def test_a_model_named_in_the_request_wins_over_the_setting(client, monkeypatch):
    from jarvis import engine_choice, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    engine_choice.set_kind("run", "claude", "2")

    r = c.post("/api/runs", json={"prompt": "do something", "model": "haiku",
                                  "project_path": "/tmp/some/project"})

    assert r.status_code == 200, r.text
    assert spawned[-1].get("model") == "haiku"
    assert store.get_run(r.json()["run_id"])["requested_model"] == "haiku"


def test_an_engine_it_does_not_know_starts_no_run(client, monkeypatch):
    from jarvis import server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)

    r = c.post("/api/runs", json={"prompt": "do something", "engine": "gemini",
                                  "project_path": "/tmp/some/project"})

    assert r.status_code == 400 and spawned == []
    assert c.get("/api/runs").json()["runs"] == []


def test_a_retry_keeps_the_model_its_run_ran_on(client, monkeypatch):
    from jarvis import engine_choice, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    engine_choice.set_kind("run", "claude", "4")
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice")
    store.update_run(run_id, status="succeeded", requested_model="opus")

    r = c.post(f"/api/runs/{run_id}/retry")

    assert r.status_code == 200, r.text
    assert spawned[-1].get("model") == "opus", "never Settings' choice of now"


def _usage(service: str, used: float) -> None:
    """A seven-day reading half way through its week: `ahead` is 50 - used."""
    import time
    from jarvis import usage_store
    usage_store.record({"status": "allowed", "unifiedWindows": {"seven_day": {
        "utilization": used / 100.0, "resetsAt": time.time() + 3.5 * 24 * 3600}}},
        provider={"service": service, "subscription": "max"})


def _lists(monkeypatch, codex: list[str]) -> None:
    from jarvis import model_tiers
    monkeypatch.setattr(model_tiers, "listed_models", lambda engine: (
        list(codex) if engine == "codex" else model_tiers.families("claude")))


def test_the_stress_switch_moves_a_named_model_and_keeps_its_level(client, monkeypatch):
    from jarvis import brains_config, engine_choice, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    brains_config.add("openai")
    _lists(monkeypatch, ["gpt-6.2-sol", "gpt-6.1-terra"])
    engine_choice.set_override(True)
    _usage("anthropic", 90)
    _usage("openai", 30)

    r = c.post("/api/runs", json={"prompt": "do something", "model": "opus",
                                  "project_path": "/tmp/some/project"})

    assert r.status_code == 200, r.text
    assert spawned[-1]["engine"] == "codex"
    assert (spawned[-1]["model"], spawned[-1]["level"]) == ("gpt-6.2-sol", 2)


def test_a_retry_whose_model_is_gone_follows_the_order_from_its_own_level(client, monkeypatch):
    from jarvis import brains_config, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    brains_config.add("openai")
    _lists(monkeypatch, ["gpt-6.2-sol", "gpt-6-luna"])
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice", engine="codex", level=3)
    store.update_run(run_id, status="failed", requested_model="gpt-6.1-terra")

    r = c.post(f"/api/runs/{run_id}/retry")

    assert r.status_code == 200, r.text
    # Terra gone: the next stronger level on the same brain, resuming it.
    assert spawned[-1]["engine"] == "codex" and spawned[-1]["resume_from"] == run_id
    assert (spawned[-1]["model"], spawned[-1]["level"]) == ("gpt-6.2-sol", 2)


def test_a_retry_on_the_other_brain_starts_fresh(client, monkeypatch):
    from jarvis import brains_config, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    brains_config.add("openai")
    _lists(monkeypatch, [])
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice", engine="codex", level=3)
    store.update_run(run_id, status="failed", requested_model="gpt-6.1-terra")

    r = c.post(f"/api/runs/{run_id}/retry")

    assert r.status_code == 200, r.text
    assert spawned[-1].get("engine") in (None, "claude") and spawned[-1]["resume_from"] is None
    assert (spawned[-1]["model"], spawned[-1]["level"]) == ("sonnet", 3)


def test_the_stress_switch_moves_a_retry_keeping_its_level(client, monkeypatch):
    from jarvis import brains_config, engine_choice, server
    c, store = client
    spawned = _recording_spawn(server, store, monkeypatch)
    brains_config.add("openai")
    _lists(monkeypatch, ["gpt-6.1-terra", "gpt-6.2-sol"])
    monkeypatch.setattr(engine_choice, "moved_by_stress",
                        lambda engine, cfg=None: "claude" if engine == "codex" else None)
    run_id = store.create_run("build", "proj", "/tmp/proj", "voice", engine="codex", level=3)
    store.update_run(run_id, status="failed", requested_model="gpt-6.1-terra")

    r = c.post(f"/api/runs/{run_id}/retry")

    assert r.status_code == 200, r.text
    # Codex behind its pace: the retry goes to Claude at its own level, fresh.
    assert spawned[-1].get("engine") in (None, "claude") and spawned[-1]["resume_from"] is None
    assert (spawned[-1]["model"], spawned[-1]["level"]) == ("sonnet", 3)
