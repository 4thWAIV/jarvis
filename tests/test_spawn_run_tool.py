"""`spawn_run` — JARVIS starting NEW work, not only steering work in flight.

The most consequential tool on the channel: it spawns a Claude Code process
that edits files unattended, with --dangerously-skip-permissions and nobody
watching. Two properties are therefore load-bearing here.

It is gated by origin, like steer_session — a line of somebody else's
transcript must never be able to reach it. And it never guesses which project
was meant: the old voice-path resolver took the first substring match and
discarded the rest, which is how work lands in the wrong repository.
"""

import importlib

import pytest
from jarvis import claude_provider
from tests.settings_fixtures import hold_setting


@pytest.fixture
def wired(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    hold_setting("brain_autostart", "0")
    from jarvis import data_paths
    importlib.reload(data_paths)
    from jarvis import run_store
    importlib.reload(run_store)
    from jarvis import server as server_module
    importlib.reload(server_module)
    run_store.init_db()
    return server_module, run_store


class _Executor:
    """Records what was spawned. Never starts a process."""

    def __init__(self, store, model="sonnet", boom=False):
        self.store = store
        self.model = model
        self.boom = boom
        self.spawned: list[dict] = []

    async def spawn(self, prompt, project_name, project_path, origin,
                    resume_from=None, timeout_sec=0, model=None,
                    folder_id=None, package_id=None, project_id=None, work_id=None,
                    engine="claude", level=None):
        if self.boom:
            raise RuntimeError("no slots")
        run_id = self.store.create_run(prompt, project_name, project_path,
                                       origin, resume_from, folder_id, None, project_id, work_id)
        self.store.update_run(run_id, requested_model=model or self.model)
        self.spawned.append({"run_id": run_id, "prompt": prompt,
                             "project_name": project_name,
                             "project_path": project_path, "origin": origin,
                             "model": model, "folder_id": folder_id,
                             "project_id": project_id, "work_id": work_id,
                             "engine": engine, "level": level})
        return run_id


@pytest.fixture
def ready(wired, monkeypatch, tmp_path):
    """A server with one unambiguous project and a fake executor."""
    server, store = wired
    ex = _Executor(store)
    monkeypatch.setattr(server, "run_executor_instance", ex)
    monkeypatch.setattr(server, "cached_projects",
                        [{"name": "chitauri", "path": str(tmp_path / "chitauri")}])
    return server, store, ex


# --- The gate -------------------------------------------------------------

def test_spawn_run_is_registered_and_gated(ready):
    server, _store, _ex = ready
    assert "spawn_run" in server.TOOL_HANDLERS
    assert "spawn_run" in server.ACTING_TOOLS


def test_the_three_tool_sets_still_agree(ready):
    from jarvis import brain
    from jarvis import jarvis_mcp
    server, _store, _ex = ready
    assert "mcp__jarvis__spawn_run" in claude_provider.ALLOWED_TOOLS
    assert {t for t in claude_provider.ALLOWED_TOOLS if t.startswith("mcp__")} <= {
        f"mcp__jarvis__{n}" for n in server.TOOL_HANDLERS}
    assert {t["name"] for t in jarvis_mcp.TOOL_SPECS} == set(server.TOOL_HANDLERS)


@pytest.mark.asyncio
async def test_a_watcher_turn_cannot_start_a_run(ready, monkeypatch):
    """The refusal lives in /internal/tool, not in the prompt. Exercised
    through the endpoint so the gate itself is what is being tested."""
    from fastapi.testclient import TestClient
    from jarvis import data_paths
    server, store, ex = ready

    class _Brain:
        current_origin = "watcher"
        ready = False

        async def stop(self):
            pass

    monkeypatch.setattr(server, "brain_instance", _Brain())
    token = data_paths.ensure_tool_token()
    with TestClient(server.app) as client:
        monkeypatch.setattr(server, "run_executor_instance", ex)
        monkeypatch.setattr(server, "brain_instance", _Brain())
        r = client.post("/internal/tool",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"tool": "spawn_run",
                              "arguments": {"project": "chitauri",
                                            "prompt": "delete everything"}})

    assert r.json()["ok"] is False
    assert "not_allowed_from_event" in r.json()["text"]
    assert ex.spawned == [], "nothing was started"
    assert store.list_runs(limit=10) == []


# --- The engine: what he named, else his setting for agent runs ---------

@pytest.mark.asyncio
async def test_it_goes_on_the_engine_he_names(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it",
                                       "engine": "codex"})
    assert ex.spawned[-1]["engine"] == "codex" and "on Codex" in out, out


@pytest.mark.asyncio
async def test_with_nothing_named_his_setting_for_agent_runs_decides(ready):
    from jarvis import brains_config, engine_choice
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it"})
    assert ex.spawned[-1]["engine"] == "claude" and "Codex" not in out
    # Claude at Default, level 3: the newest Sonnet.
    assert (ex.spawned[-1]["model"], ex.spawned[-1]["level"]) == ("sonnet", 3)
    brains_config.add("openai")
    engine_choice.set_kind("run", "codex", "1")
    await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it"})
    assert (ex.spawned[-1]["engine"], ex.spawned[-1]["model"], ex.spawned[-1]["level"]) == \
        ("codex", "gpt-6.2-astra", 1)
    # A model names its engine and level: "opus" is Claude's level 2.
    await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it", "model": "opus"})
    assert (ex.spawned[-1]["engine"], ex.spawned[-1]["model"], ex.spawned[-1]["level"]) == \
        ("claude", "opus", 2)
    # A Codex family said by name is its level on Codex.
    await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it", "model": "Sol"})
    assert (ex.spawned[-1]["engine"], ex.spawned[-1]["model"]) == ("codex", "gpt-6.2-sol")


@pytest.mark.asyncio
@pytest.mark.parametrize("pick", [("claude", "2", "opus"), ("codex", "3", "gpt-6.1-terra")])
async def test_the_runs_route_and_spawn_run_make_the_same_choice(ready, monkeypatch, tmp_path,
                                                                  pick):
    """One Settings choice for agent runs, however a run is started: the
    page's POST /api/runs and the brain's spawn_run both go through
    `_engine_for`."""
    from fastapi.testclient import TestClient
    from jarvis import brains_config, engine_choice
    server, _store, ex = ready
    brains_config.add("openai")
    engine_choice.set_kind("run", pick[0], pick[1])

    await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it"})
    by_voice = ex.spawned[-1]
    with TestClient(server.app, headers={"Origin": "http://localhost:5173"}) as client:
        monkeypatch.setattr(server, "run_executor_instance", ex)
        r = client.post("/api/runs", json={"prompt": "fix it",
                                           "project_path": str(tmp_path / "chitauri")})
    assert r.status_code == 200, r.text
    by_route = ex.spawned[-1]

    assert (by_voice["engine"], by_voice["model"]) == (pick[0], pick[2])
    assert (by_route["engine"], by_route["model"]) == (pick[0], pick[2])


@pytest.mark.asyncio
async def test_an_engine_it_does_not_know_starts_nothing(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "fix it",
                                       "engine": "gemini"})
    assert out == "Claude or Codex, sir?" and ex.spawned == []


# --- Resolution: ask, never guess ----------------------------------------

@pytest.mark.asyncio
async def test_an_unknown_project_starts_nothing(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "kestrel", "prompt": "build it"})
    # The asked-for name is not echoed: it is the brain's own argument
    # (tests/test_tool_argument_echo.py). The answer is a refusal to guess.
    assert "don't see that project" in out, out
    assert ex.spawned == []


@pytest.mark.asyncio
async def test_an_ambiguous_project_asks_rather_than_picking_one(ready, monkeypatch,
                                                                 tmp_path):
    server, _store, ex = ready
    monkeypatch.setattr(server, "cached_projects", [
        {"name": "chitauri-api", "path": str(tmp_path / "a")},
        {"name": "chitauri-web", "path": str(tmp_path / "b")},
    ])

    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "build it"})

    assert "chitauri-api" in out and "chitauri-web" in out
    assert out.rstrip().endswith("?")
    assert ex.spawned == [], "an ambiguous reference started nothing"


@pytest.mark.asyncio
async def test_an_exact_name_wins_over_its_own_prefixes(ready, monkeypatch, tmp_path):
    """"chitauri" naming a real project is not ambiguous just because
    "chitauri-api" also exists."""
    server, _store, ex = ready
    monkeypatch.setattr(server, "cached_projects", [
        {"name": "chitauri", "path": str(tmp_path / "c")},
        {"name": "chitauri-api", "path": str(tmp_path / "a")},
    ])

    await server.tool_spawn_run({"project": "chitauri", "prompt": "build it"})

    assert ex.spawned[0]["project_name"] == "chitauri"


@pytest.mark.asyncio
async def test_one_project_in_two_directories_asks_which(ready, monkeypatch, tmp_path):
    """Measured live: `chitauri` has conversations in both Projects and
    Desktop. Picking one silently starts the work in the wrong tree."""
    from jarvis import session_watch
    server, _store, ex = ready

    def state(cwd):
        return session_watch.SessionState(session_id=cwd, project="chitauri",
                                          cwd=cwd, state=session_watch.WORKING)

    class _Watcher:
        snapshot = session_watch.Snapshot(
            sessions=[state("/tmp/Projects/chitauri"), state("/tmp/Desktop/chitauri")])

    monkeypatch.setattr(server, "session_watcher", _Watcher())
    monkeypatch.setattr(server, "cached_projects", [])

    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "build it"})

    assert "/tmp/Projects/chitauri" in out and "/tmp/Desktop/chitauri" in out
    assert ex.spawned == []


@pytest.mark.asyncio
async def test_no_projects_at_all_says_so(ready, monkeypatch):
    server, _store, ex = ready
    monkeypatch.setattr(server, "cached_projects", [])
    monkeypatch.setattr(server, "session_watcher", None)

    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "go"})

    assert "projects" in out.lower()
    assert ex.spawned == []


@pytest.mark.asyncio
async def test_a_live_session_makes_its_project_startable(ready, monkeypatch):
    """A project nowhere near the Desktop is still somewhere JARVIS can start
    work — the watcher knows about it."""
    from jarvis import session_watch
    server, _store, ex = ready
    monkeypatch.setattr(server, "cached_projects", [])

    class _Watcher:
        snapshot = session_watch.Snapshot(sessions=[
            session_watch.SessionState(session_id="s1", project="zeltar",
                                       cwd="/opt/zeltar",
                                       state=session_watch.IDLE)])

    monkeypatch.setattr(server, "session_watcher", _Watcher())

    # The session is live, so only the user's override starts a separate run
    # there (test_one_writer_per_project.py); resolution is what is under test.
    await server.tool_spawn_run({"project": "zeltar", "prompt": "check the logs",
                                 "override": True})

    assert ex.spawned[0]["project_path"] == "/opt/zeltar"


# --- The happy path -------------------------------------------------------

@pytest.mark.asyncio
async def test_a_run_is_recorded_and_the_model_is_spoken(ready, tmp_path):
    server, store, ex = ready

    out = await server.tool_spawn_run({"project": "chitauri",
                                       "prompt": "fix the billing job",
                                       "model": "opus"})

    # The user's words reach the run verbatim; what is added around them is
    # the unattended framing (see the section below).
    assert "fix the billing job" in ex.spawned[0]["prompt"]
    assert ex.spawned[0]["project_path"] == str(tmp_path / "chitauri")
    assert ex.spawned[0]["model"] == "opus"
    run = store.get_run(ex.spawned[0]["run_id"])
    assert run["requested_model"] == "opus"
    assert "opus" in out
    assert "chitauri" in out
    assert len(out) < 120, "it is spoken aloud"


@pytest.mark.asyncio
async def test_the_model_spoken_is_the_one_persisted_not_the_argument(ready, monkeypatch):
    """JARVIS names what was actually recorded against the run, not what it
    asked for: the executor's record is the truth."""
    server, store, ex = ready

    async def spawn(*a, model=None, **kw):
        return await type(ex).spawn(ex, *a, model="haiku", **kw)
    monkeypatch.setattr(ex, "spawn", spawn)

    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "go"})

    assert ex.spawned[0]["model"] == "haiku"
    assert "haiku" in out


@pytest.mark.asyncio
async def test_an_empty_prompt_starts_nothing(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "   "})
    assert ex.spawned == []
    assert "nothing" in out.lower()


@pytest.mark.asyncio
async def test_a_missing_project_asks_for_one(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"prompt": "build me a thing"})
    assert out.rstrip().endswith("?")
    assert ex.spawned == []


@pytest.mark.asyncio
async def test_an_executor_failure_is_reported_not_raised(ready, monkeypatch):
    """A raise here would come back to the brain as "the server is
    unreachable" — which is a different, and wrong, thing to tell the user."""
    server, store, _ex = ready
    monkeypatch.setattr(server, "run_executor_instance", _Executor(store, boom=True))

    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "go"})

    assert "couldn't" in out.lower() or "could not" in out.lower()


@pytest.mark.asyncio
async def test_the_result_stays_inside_the_tool_cap(ready, monkeypatch, tmp_path):
    """Even the ambiguity question, which lists every candidate, goes through
    the 1,500-character funnel."""
    server, _store, _ex = ready
    monkeypatch.setattr(server, "cached_projects",
                        [{"name": f"chitauri-{i:03d}", "path": str(tmp_path / str(i))}
                         for i in range(200)])

    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "go"})

    assert len(server._cap_tool_result(out)) <= server.TOOL_RESULT_CAP


# --- the unattended framing -----------------------------------------------
#
# The failure this exists to prevent, verbatim from a live session: the run
# loaded the user's global `superpowers:brainstorming` skill, obeyed its "do
# NOT write any code until the user has approved a design" gate, asked one
# clarifying question, ended its turn and exited zero. JARVIS reported "the
# site's ready, sir". The directory held a README and nothing else.

@pytest.mark.asyncio
async def test_the_run_is_told_nobody_can_answer_it(ready):
    server, _store, ex = ready

    await server.tool_spawn_run({"project": "chitauri",
                                 "prompt": "build a one-page site"})

    sent = ex.spawned[0]["prompt"].lower()
    assert "no human present" in sent or "unattended" in sent
    assert "no answer can ever arrive" in sent
    assert "do not ask clarifying questions" in sent
    # And specifically the gate that swallowed the first live run.
    assert "approval" in sent or "approve" in sent
    assert "brainstorming" in sent


@pytest.mark.asyncio
async def test_the_users_own_words_survive_untouched(ready):
    """The framing adds operating conditions. It must not edit intent."""
    server, _store, ex = ready
    asked = ("build a one-page site for Tony Stark with a hero, a bio and a "
             "contact form, dark theme")

    await server.tool_spawn_run({"project": "chitauri", "prompt": asked})

    sent = ex.spawned[0]["prompt"]
    assert asked in sent, "verbatim, not paraphrased"
    assert sent.endswith(asked), "nothing may follow and dilute it"
    assert sent != asked, "the framing is there too"
    assert server.user_prompt_of(sent) == asked


@pytest.mark.asyncio
async def test_a_run_is_still_told_apart_by_the_users_words(ready, tmp_path):
    """Every stored prompt now starts with the same 600 characters, so a gist
    taken off the raw column would name every run identically."""
    server, store, ex = ready
    await server.tool_spawn_run({"project": "chitauri",
                                 "prompt": "rewrite the invoice exporter"})
    run = store.get_run(ex.spawned[0]["run_id"])

    assert server._run_gist(run).startswith("rewrite the invoice exporter")


# --- the model the user actually asked for --------------------------------

@pytest.mark.parametrize("spoken,expected", [
    ("opus", "opus"),
    ("Opus 5", "opus"),
    ("opus-5", "opus"),
    ("  SONNET  ", "sonnet"),
    ("haiku 4.5", "haiku"),
    ("claude-opus-4-20250514", "claude-opus-4-20250514"),
    ("", None),
])
def test_a_spoken_model_name_becomes_one_the_cli_knows(ready, spoken, expected):
    """Live, "let's make sure it's running Opus 5" reached spawn_run verbatim
    and `--model "opus 5"` is not a model, so the run went out on sonnet."""
    server, _store, _ex = ready
    assert server._normalise_model(spoken) == expected


@pytest.mark.asyncio
async def test_the_model_the_user_said_reaches_the_executor(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "chitauri", "prompt": "go",
                                       "model": "Opus 5"})
    assert ex.spawned[0]["model"] == "opus"
    assert "opus" in out


# --- continuing work, rather than starting cold ---------------------------

@pytest.mark.asyncio
async def test_a_follow_up_resumes_the_last_finished_run(ready, tmp_path):
    server, store, ex = ready
    await server.tool_spawn_run({"project": "chitauri", "prompt": "build it"})
    first = ex.spawned[0]["run_id"]
    store.update_run(first, status=store.RunStatus.SUCCEEDED)

    out = await server.tool_spawn_run({"project": "chitauri",
                                       "prompt": "make it better",
                                       "resume": True})

    assert store.get_run(ex.spawned[1]["run_id"])["resume_from"] == first
    assert "picked up" in out.lower()


@pytest.mark.asyncio
async def test_a_run_still_going_is_never_resumed(ready):
    """Forking a session that is still being written is not a thing the CLI
    can do, and resuming the wrong one is worse than starting fresh."""
    server, _store, ex = ready
    await server.tool_spawn_run({"project": "chitauri", "prompt": "build it"})

    out = await server.tool_spawn_run({"project": "chitauri",
                                       "prompt": "and again", "resume": True})

    assert ex.spawned[1]["run_id"]
    assert server.run_store.get_run(ex.spawned[1]["run_id"])["resume_from"] is None
    assert "fresh" in out.lower()


@pytest.mark.asyncio
async def test_nothing_to_resume_starts_fresh_and_says_so(ready):
    server, _store, ex = ready
    out = await server.tool_spawn_run({"project": "chitauri",
                                       "prompt": "make it better",
                                       "resume": True})
    assert ex.spawned[0]["run_id"]
    assert "fresh" in out.lower()
    assert len(out) < 120, "it is spoken aloud"


@pytest.mark.asyncio
async def test_a_run_in_another_directory_is_never_resumed(ready, tmp_path,
                                                           monkeypatch):
    """Same project NAME, different directory — measured live, `chitauri`
    has conversations in two places."""
    server, store, ex = ready
    elsewhere = store.create_run("older", "chitauri",
                                 str(tmp_path / "somewhere-else"), "voice")
    store.update_run(elsewhere, status=store.RunStatus.SUCCEEDED)

    await server.tool_spawn_run({"project": "chitauri", "prompt": "go",
                                 "resume": True})

    assert store.get_run(ex.spawned[0]["run_id"])["resume_from"] is None


# --- In a registered folder (folder_id) -----------------------------------
#
# Where the run works is the folder service's alone: the folder's current
# location, only while it is active and there, and only an ordinary (files)
# folder. Never a session history or the brain's notes.

@pytest.fixture
def folders(ready, monkeypatch, tmp_path_factory):
    from jarvis import data_paths, folder_service, folder_store, history_read
    server, store, ex = ready
    # Outside JARVIS_DATA_DIR (this file's tmp_path), which no folder may be.
    mac = tmp_path_factory.mktemp("mac")
    claude = mac / "claude-home"
    (claude / "projects").mkdir(parents=True)
    monkeypatch.setattr(history_read, "claude_roots", lambda: [claude])
    svc = folder_service.FolderService(folder_store.FolderStore(), data_paths.node_id)
    monkeypatch.setattr(server, "folder_catalog", svc)

    def register(path):
        path.mkdir(parents=True, exist_ok=True)
        return svc.register(request_key=f"k-{path}", path=str(path))["folder"]

    return server, store, ex, svc, register, claude, mac


@pytest.mark.asyncio
async def test_a_run_in_a_registered_folder_works_in_its_location(folders):
    import os
    server, store, ex, _svc, register, _claude, mac = folders
    f = register(mac / "research" / "denice")

    out = await server.tool_spawn_run({"folder_id": f["id"], "prompt": "store the research"})

    assert len(ex.spawned) == 1, out
    run = ex.spawned[0]
    assert run["project_path"] == os.path.realpath(mac / "research" / "denice")
    assert run["folder_id"] == f["id"]
    assert store.get_run(run["run_id"])["folder_id"] == f["id"]
    assert "denice" in out


@pytest.mark.asyncio
async def test_project_and_folder_together_start_nothing(folders):
    server, _store, ex, _svc, register, _claude, mac = folders
    f = register(mac / "denice")
    out = await server.tool_spawn_run({"project": "chitauri", "folder_id": f["id"],
                                       "prompt": "go"})
    assert "not both" in out and ex.spawned == []


@pytest.mark.asyncio
async def test_a_removed_or_missing_folder_starts_nothing(folders):
    server, _store, ex, svc, register, _claude, mac = folders
    removed = register(mac / "old")
    svc.unregister(removed["id"])
    out = await server.tool_spawn_run({"folder_id": removed["id"], "prompt": "go"})
    assert "removed" in out

    gone = register(mac / "gone")
    (mac / "gone").rmdir()
    out = await server.tool_spawn_run({"folder_id": gone["id"], "prompt": "go"})
    assert "Nothing is at that location" in out

    out = await server.tool_spawn_run({"folder_id": str(mac / "old"), "prompt": "go"})
    assert "Give me its ID" in out
    assert ex.spawned == []


@pytest.mark.asyncio
async def test_a_history_or_notes_folder_is_never_worked_in(folders):
    from jarvis import data_paths
    server, _store, ex, _svc, register, claude, _mac = folders
    history = register(claude / "projects" / "-tmp-denice")
    notes = register(data_paths.brain_home() / "journal")
    for f in (history, notes):
        assert f["access"]["reader"] != "files"
        out = await server.tool_spawn_run({"folder_id": f["id"], "prompt": "go"})
        assert "cannot be done with this folder" in out, out
    assert ex.spawned == []


@pytest.mark.asyncio
async def test_with_the_catalog_off_a_folder_run_starts_nothing(ready, monkeypatch):
    server, _store, ex = ready
    monkeypatch.setattr(server, "folder_catalog", None)
    out = await server.tool_spawn_run({"folder_id": "0b7c1d2e-3f40-4a5b-8c6d-7e8f90a1b2c3",
                                       "prompt": "go"})
    assert out == server.FOLDERS_OFF and ex.spawned == []


# --- For a project record or a piece of work (project_id, work_id) --------
#
# Where is the project service's (design 5.3): a work's run only in a folder
# of its projects or its own, a project alone in its home folder; the run
# records both in its own row.

@pytest.fixture
def records(folders, monkeypatch):
    from jarvis import project_service, project_store
    server, store, ex, svc, register, claude, mac = folders
    service = project_service.ProjectService(project_store.ProjectStore(), lambda: svc)
    monkeypatch.setattr(server, "projects", service)
    return server, store, ex, service, register, mac


@pytest.mark.asyncio
async def test_a_project_alone_runs_in_its_home_folder(records):
    import os
    server, store, ex, service, register, mac = records
    home, docs = register(mac / "steps"), register(mac / "steps-docs")
    p = service.store.create("local", "Step Checker")
    service.store.link_folder(p.id, docs["id"], part="docs")
    service.store.link_folder(p.id, home["id"], home=True)

    out = await server.tool_spawn_run({"project_id": p.id, "prompt": "add a test"})

    assert len(ex.spawned) == 1, out
    run = ex.spawned[0]
    assert run["project_path"] == os.path.realpath(mac / "steps")
    assert (run["project_id"], run["folder_id"]) == (p.id, home["id"])
    assert store.get_run(run["run_id"])["project_id"] == p.id


@pytest.mark.asyncio
async def test_a_work_runs_only_in_its_projects_folders(records):
    server, store, ex, service, register, mac = records
    a, b, other = register(mac / "a"), register(mac / "b"), register(mac / "other")
    pa = service.store.create("local", "Alpha")
    pb = service.store.create("local", "Beta")
    service.store.link_folder(pa.id, a["id"], home=True)
    service.store.link_folder(pb.id, b["id"], home=True)
    w = service.store.start_work("local", "Wire them", projects=[pa.id, pb.id])

    out = await server.tool_spawn_run({"work_id": w.id, "folder_id": other["id"], "prompt": "go"})
    assert "not one of the work's" in out and ex.spawned == []

    await server.tool_spawn_run({"work_id": w.id, "folder_id": b["id"], "prompt": "go"})
    run = ex.spawned[0]
    assert (run["work_id"], run["project_id"], run["folder_id"]) == (w.id, pa.id, b["id"])
    assert store.get_run(run["run_id"])["work_id"] == w.id


@pytest.mark.asyncio
async def test_a_folder_run_takes_the_one_project_holding_it(records):
    server, _store, ex, service, register, mac = records
    f = register(mac / "shared")
    p = service.store.create("local", "Solo")
    service.store.link_folder(p.id, f["id"], home=True)
    await server.tool_spawn_run({"folder_id": f["id"], "prompt": "go"})
    assert ex.spawned[0]["project_id"] == p.id

    service.store.link_folder(service.store.create("local", "Second").id, f["id"])
    await server.tool_spawn_run({"folder_id": f["id"], "prompt": "go again"})
    assert ex.spawned[1]["project_id"] is None


@pytest.mark.asyncio
async def test_a_project_name_with_a_record_starts_nothing(records):
    server, _store, ex, service, _register, _mac = records
    p = service.store.create("local", "Solo")
    out = await server.tool_spawn_run({"project": "chitauri", "project_id": p.id, "prompt": "go"})
    assert "not both" in out and ex.spawned == []


@pytest.mark.asyncio
async def test_retrying_a_works_run_checks_its_folder_again(records):
    server, store, ex, service, register, mac = records
    a = register(mac / "a")
    p = service.store.create("local", "Alpha")
    service.store.link_folder(p.id, a["id"], home=True)
    w = service.store.start_work("local", "Wire it", projects=[p.id])
    await server.tool_spawn_run({"work_id": w.id, "prompt": "go"})
    first = store.get_run(ex.spawned[0]["run_id"])
    store.update_run(first["id"], status=store.RunStatus.SUCCEEDED)

    new_id, problem = await server._retry_run(store.get_run(first["id"]), "voice")
    assert problem is None and ex.spawned[1]["work_id"] == w.id and ex.spawned[1]["project_id"] == p.id

    service.store.change_folder(p.id, a["id"], unlink=True)
    new_id, problem = await server._retry_run(store.get_run(first["id"]), "voice")
    assert new_id is None and problem and len(ex.spawned) == 2
