"""Package requests and their runs (package_request.py, package_jobs.py,
package_jobs_api.py): the sender's typed handoff, checked at once; JARVIS
taking a signed request, recording who asked and the job with its run, and
running it itself; and the Error state, with everyone told."""
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis import package_jobs as pj, package_request as pr, records
from tests.agent_key_fixtures import Agent
from tests.test_agent_key_packages import _start_work
from tests.test_agent_keys import DIAG, PLAN, keygen, wired  # noqa: F401
from tests.test_work_packages import marks  # noqa: F401

ANSWERS = {"plainly": "PR 171 moves Work items into folders. CI passed on it. I do not know "
                      "whether the move is fast on 5,000 items.",
           "why_now": "The package system waits on it; without his yes nothing ships."}


def handoff(tmp_path, **changes) -> dict:
    situation = tmp_path / "situation.md"
    situation.write_text("What happened, and where things stand.\n")
    value = {"sender_answers": dict(ANSWERS),
             "questions": [{"id": "merge-171", "text": "Merge PR 171?",
                            "options": [{"id": "merge", "name": "Merge", "says": "Merge it."},
                                        {"id": "wait", "name": "Wait", "says": "Wait a day."}]},
                           {"id": "move-live", "text": "Move the live data tonight?"}],
             "evidence": [{"type": "file", "path": str(situation)},
                          {"type": "pr", "repo": "4thWAIV/jarvis", "number": 171},
                          {"type": "ci_run", "repo": "4thWAIV/jarvis", "id": 99881},
                          {"type": "commit", "repo": "4thWAIV/jarvis", "sha": "ff74f106"},
                          {"type": "content", "text": "  Kept exactly as given.  "},
                          {"type": "label", "text": "the CI run that failed yesterday"}],
             "purpose": "I need his yes to merge, then I move the live data.",
             "recommendation": "Merge it."}
    value.update(changes)
    return value


def handoff_file(path, question: str, **changes):
    """A handoff in the one form, at `path`, asking `question`: the sender's
    answers, the question and one content entry. The file's path."""
    value = {"sender_answers": dict(ANSWERS), "questions": [{"id": "q1", "text": question}],
             "evidence": [{"type": "content", "text": "What the sender knows."}]}
    value.update(changes)
    path.write_text(json.dumps(value))
    return path


@pytest.fixture
def spawned(monkeypatch):
    """The runs that would have started a process of JARVIS's own."""
    started = []

    def spawn(doc):
        started.append(doc["id"])
        return 4242
    monkeypatch.setattr(pj, "SPAWN", spawn)
    return started


def ask(client, agent, body, work=""):
    return agent.post(client, pr.ROUTE + (f"?work={work}" if work else "?general=1"), body)


# -- the handoff ------------------------------------------------------------------------

def test_a_handoff_is_kept_typed_and_with_the_senders_words_labelled(tmp_path):
    kept = pr.check(handoff(tmp_path))
    assert [q["id"] for q in kept["questions"]] == ["merge-171", "move-live"], "several questions"
    assert kept["questions"][0]["options_from_the_sender"][0]["id"] == "merge"
    assert kept["questions"][1]["options_from_the_sender"] == []
    sender = kept["from_the_sender"]
    assert sender["label"] == pr.FROM_THE_SENDER == "the sender's"
    assert sender["purpose"].startswith("I need his yes")
    assert sender["recommendation"] == "Merge it."
    assert sender["answers"]["plainly"] == {"question": pr.QUESTIONS["plainly"],
                                            "answer": ANSWERS["plainly"]}
    assert sender["answers"]["why_now"]["question"] == pr.QUESTIONS["why_now"]
    by_type = {e["type"]: e for e in kept["evidence"]}
    assert by_type["file"]["sha256"] and by_type["file"]["size"] > 0, "hashed as it is taken"
    assert by_type["pr"]["number"] == "171" and by_type["ci_run"]["id"] == "99881"
    assert by_type["content"]["text"] == "  Kept exactly as given.  "
    assert by_type["label"]["text"] == "the CI run that failed yesterday"


def test_the_two_questions_are_tims_words_exactly():
    assert pr.QUESTIONS["plainly"] == (
        "State plainly and exactly what you are telling us. Name each thing you mention as what "
        "it specifically is, and keep separate things separate: do not merge two problems, "
        "results or decisions into one. Say what you know, what you only believe, and what you "
        "do not know. Leave out wording meant to sound technical, confident or complete.")
    assert pr.QUESTIONS["why_now"] == (
        "Why does Tim need this now? What happened, what happens if he does nothing, and what "
        "changes for him with each answer.")


def test_every_one_of_the_fourteen_types_is_taken(tmp_path):
    from jarvis import evidence_types
    assert len(evidence_types.FIELDS) == 14
    f = tmp_path / "f.txt"
    f.write_text("x")
    sample = {"file": {"path": str(f)}, "url": {"url": "https://example.com/a"},
              "content": {"text": "t"}, "work_item": {"id": "work-1"}, "package": {"id": "p"},
              "message": {"id": 12}, "workflow": {"id": "wf-1"}, "run": {"id": "r-1"},
              "pr": {"repo": "o/r", "number": "3"}, "ci_run": {"repo": "o/r", "id": "7"},
              "commit": {"repo": "o/r", "sha": "abcdef1"}, "issue": {"repo": "o/r", "number": 4},
              "branch": {"repo": "o/r", "name": "main"}, "label": {"text": "that thing"}}
    assert set(sample) == set(evidence_types.FIELDS)
    kept = pr.check(handoff(tmp_path, evidence=[{"type": t, **v} for t, v in sample.items()]))
    assert [e["type"] for e in kept["evidence"]] == list(sample)


@pytest.mark.parametrize("change, said", [
    ({"sender_answers": None}, "needs sender_answers"),
    ({"sender_answers": {"plainly": "x"}}, "sender_answers needs why_now"),
    ({"questions": []}, "needs questions"),
    ({"question": "Merge?"}, "no longer takes question"),
    ({"decisions": []}, "questions and decisions are one list"),
    ({"situation": "x"}, "give the situation as an evidence entry"),
    ({"conclusion": "x"}, "may not give conclusion"),
    ({"audience": "Tim"}, "may not give audience"),
    ({"slides": []}, "may not give slides"),
    ({"says": "hello"}, "may not give says"),
    ({"evidence": []}, "needs evidence"),
    ({"evidence": ["a/file.md"]}, "evidence entry 1 is an object"),
    ({"evidence": [{"type": "path", "path": "/x"}]}, "type is one of"),
    ({"evidence": [{"type": "file", "path": "/no/such/file.md"}]}, "there is no file at"),
    ({"evidence": [{"type": "commit", "repo": "o/r", "sha": ""}]}, "(commit) needs sha"),
    ({"questions": [{"text": "Merge?"}]}, "question 1 needs id"),
    ({"questions": [{"id": "m", "text": "Merge?", "options": [{"id": "a", "name": "A"}]}]},
     "option 1 needs id, name and says"),
    ({"purpose": ""}, "purpose, when given"),
])
def test_a_bad_handoff_is_refused_saying_why(tmp_path, change, said):
    with pytest.raises(pr.Refused) as refused:
        pr.check(handoff(tmp_path, **change))
    assert any(said in p for p in refused.value.problems), refused.value.problems


def test_the_handoff_holds_entries_only_to_their_types_fields(tmp_path):
    """No rule beyond the design's: a repo, a sha, a URL and ids are taken
    as the sender gives them."""
    kept = pr.check(handoff(
        tmp_path,
        questions=[{"id": "Merge 171", "text": "Merge?",
                    "options": [{"id": "A", "name": "A", "says": "a"},
                                {"id": "A", "name": "B", "says": "b"}]},
                   {"id": "Merge 171", "text": "Again?"}],
        evidence=[{"type": "pr", "repo": "jarvis", "number": 1},
                  {"type": "commit", "repo": "jarvis", "sha": "HEAD~1"},
                  {"type": "url", "url": "docs.example.org/page"}]))
    assert [e.get("repo") or e.get("url") for e in kept["evidence"]] == [
        "jarvis", "jarvis", "docs.example.org/page"]
    assert [q["id"] for q in kept["questions"]] == ["Merge 171", "Merge 171"]


def test_an_entry_is_resolved_by_gather_not_refused_as_it_is_taken(tmp_path):
    """No number rule, no refusal of a field beyond the type's, no refusal
    of a file that is there but cannot be read: resolving an entry is the
    gather step's."""
    locked = tmp_path / "locked.md"
    locked.write_text("x")
    locked.chmod(0)
    try:
        kept = pr.check(handoff(tmp_path, evidence=[
            {"type": "pr", "repo": "o/r", "number": "one"},
            {"type": "work_item", "id": "w", "title": "x"},
            {"type": "file", "path": str(locked)}]))
    finally:
        locked.chmod(0o600)
    pr_entry, item, f = kept["evidence"]
    assert pr_entry == {"type": "pr", "repo": "o/r", "number": "one"}
    assert item == {"type": "work_item", "id": "w"}
    assert f["path"] == str(locked)


def test_the_work_items_a_handoff_is_about_are_kept_as_a_list(tmp_path):
    """The handoff's work, one id or several, is what the package is about:
    kept as a list of ids for gather, whichever form it came in."""
    assert pr.check(handoff(tmp_path, work="work-1"))["work"] == ["work-1"]
    assert pr.check(handoff(tmp_path, work=["work-1", " work-2 "]))["work"] == ["work-1",
                                                                                "work-2"]
    assert pr.check(handoff(tmp_path))["work"] == []
    with pytest.raises(pr.Refused):
        pr.check(handoff(tmp_path, work=["work-1", ""]))
    assert not hasattr(pr, "work_of"), "nothing in the handoff says where the package goes"


def test_a_relative_file_is_read_from_the_handoff_s_own_folder(tmp_path, monkeypatch):
    folder = tmp_path / "sender"
    folder.mkdir()
    (folder / "situation.md").write_text("Where things stand.\n")
    path = folder / "handoff.json"
    path.write_text(json.dumps(handoff(tmp_path, evidence=[
        {"type": "file", "path": "situation.md"}])))
    monkeypatch.chdir(tmp_path)          # not the sender's folder
    kept = pr.check(pr.read(path))
    assert kept["evidence"][0]["path"] == str(folder.resolve() / "situation.md")
    assert kept["evidence"][0]["sha256"]


# -- accepting a request ----------------------------------------------------------------

def test_a_real_request_is_accepted_recorded_with_its_run_and_started(wired, tmp_path,
                                                                     spawned):
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    r = ask(client, agent, {"handoff": handoff(tmp_path), "project": "jarvis"}, work=work)
    assert r.status_code == 200, r.text
    taken = r.json()
    assert taken["state"] == pj.QUEUED and taken["run"] == "run-1"
    assert taken["package"].startswith("package-")
    assert spawned == [taken["job"]], "JARVIS starts the run itself"
    doc = pj.get(taken["job"])
    path = f"/work/{work}/packages/{taken['package']}/runs/run-1/run.job"
    assert pj.path_of(doc) == path and records.get(path).data["id"] == taken["job"]
    assert doc["requested_by"] == f"agent:{PLAN}", "who asked, from the signature"
    assert doc["pid"] == 4242 and doc["work"] == work and doc["project"] == "jarvis"
    assert doc["request"]["questions"][0]["id"] == "merge-171"
    assert doc["submitted"]["sender_answers"] == ANSWERS, "the handoff as submitted"
    from jarvis import data_paths
    assert doc["folder"] == str(data_paths.work_dir() / work / "packages" / taken["package"]
                                / "runs" / "run-1")
    first = records.history(path)[0]
    assert "jarvis" in (first.by, first.agent), "JARVIS's own record"


def test_a_request_for_no_work_item_lives_under_packages(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    r = ask(client, agent, {"handoff": handoff(tmp_path)})
    assert r.status_code == 200, r.text
    taken = r.json()
    doc = pj.get(taken["job"])
    assert pj.path_of(doc) == f"/packages/{taken['package']}/runs/run-1/run.job"
    from jarvis import data_paths
    assert doc["folder"] == str(data_paths.package_dir() / taken["package"] / "runs" / "run-1")


def test_a_bad_request_is_refused_at_once_and_nothing_is_recorded(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    bad = handoff(tmp_path, question="Merge?", conclusion="Merge it.")
    bad.pop("sender_answers")
    r = ask(client, agent, {"handoff": bad})
    assert r.status_code == 400
    problems = r.json()["problems"]
    assert any("sender_answers" in p for p in problems)
    assert any("conclusion" in p for p in problems) and any("question" in p for p in problems)
    assert spawned == [] and pj._jobs([["state", "in", list(pj.STATES)]]) == []
    r = agent.post(client, pr.ROUTE + "?work=work-1&general=1", {"handoff": handoff(tmp_path)})
    assert r.status_code == 400 and "not both" in r.text and spawned == []
    r = ask(client, agent, {"handoff": handoff(tmp_path), "engine": "gpt"})
    assert r.status_code == 400 and "engine" in r.text and spawned == []


def test_a_request_is_checked_only_as_record_and_start_says(wired, tmp_path, spawned):
    """A closed Work item, and no Work item while the agent has a piece on
    an open one, are not reasons to refuse a request."""
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    r = agent.post(client, pr.ROUTE, {"handoff": handoff(tmp_path)})
    assert r.status_code == 200, r.text
    assert pj.get(r.json()["job"])["work"] is None
    from jarvis import work_store
    work_store.record(work_store.WorkEvent(work, work_store.CLOSED, "Done with it.", {}))
    r = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work)
    assert r.status_code == 200, r.text
    assert pj.get(r.json()["job"])["work"] == work


def test_the_package_s_work_item_is_work_alone_never_the_handoff_s(wired, tmp_path,
                                                                    spawned):
    """--work is where the package goes; the handoff's work is only what it
    is about, kept on the request for gather."""
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    about = _start_work(client, agent, folder)
    r = agent.post(client, pr.ROUTE, {"handoff": handoff(tmp_path, work=about)})
    assert r.status_code == 200, r.text
    taken = r.json()
    doc = pj.get(taken["job"])
    assert doc["work"] is None, "no --work: no Work item, whatever the handoff is about"
    assert doc["request"]["work"] == [about]
    assert pj.path_of(doc) == f"/packages/{taken['package']}/runs/run-1/run.job"
    other = _start_work(client, agent, folder)
    r = ask(client, agent, {"handoff": handoff(tmp_path, work=[about, other])})
    assert r.status_code == 200, "--general with the handoff about Work items is not both"
    doc = pj.get(r.json()["job"])
    assert doc["work"] is None and doc["request"]["work"] == [about, other]
    given = _start_work(client, agent, folder)
    r = agent.post(client, pr.ROUTE + f"?work={given}",
                   {"handoff": handoff(tmp_path, work=about)})
    assert r.status_code == 200 and pj.get(r.json()["job"])["work"] == given, \
        "--work is the package's Work item"


def test_a_request_naming_what_does_not_exist_is_refused_at_once(wired, tmp_path, spawned):
    """A Work item or workflow JARVIS has no record of is refused as the
    request comes in, never left to fail at delivery."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    r = ask(client, agent, {"handoff": handoff(tmp_path)}, work="work-nowhere")
    assert r.status_code == 400 and "no Work item work-nowhere" in r.text
    r = ask(client, agent, {"handoff": handoff(tmp_path), "workflow": "wf-nowhere"})
    assert r.status_code == 400 and "no workflow wf-nowhere" in r.text
    r = agent.post(client, pr.ROUTE, {"handoff": handoff(tmp_path, work="work-gone")})
    assert r.status_code == 400 and "no Work item work-gone" in r.text, \
        "the Work items the handoff is about must exist too"
    assert spawned == [] and pj._jobs([["state", "in", list(pj.STATES)]]) == []


def test_every_missing_work_item_is_named_once_and_a_closed_one_is_taken(wired, tmp_path,
                                                                         spawned):
    """Every Work item and workflow that does not exist is named in the one
    refusal, each once; a closed Work item exists, so the handoff may be
    about one and nothing is refused for it."""
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    real = _start_work(client, agent, folder)
    r = agent.post(client, pr.ROUTE + "?work=work-gone",
                   {"handoff": handoff(tmp_path, work=["work-gone", real, "work-lost"]),
                    "workflow": "wf-nowhere"})
    assert r.status_code == 400
    problems = r.json()["problems"]
    assert problems == ["There is no workflow wf-nowhere; nothing was taken.",
                        "There is no Work item work-gone; nothing was taken.",
                        "There is no Work item work-lost; nothing was taken."]
    assert spawned == [] and pj._jobs([["state", "in", list(pj.STATES)]]) == []
    from jarvis import work_store
    work_store.record(work_store.WorkEvent(real, work_store.CLOSED, "Done with it.", {}))
    r = agent.post(client, pr.ROUTE, {"handoff": handoff(tmp_path, work=real)})
    assert r.status_code == 200, r.text
    assert pj.get(r.json()["job"])["request"]["work"] == [real]


def test_only_an_onboarded_agent_s_own_key_asks(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    stranger = Agent(home, DIAG)               # its key never onboarded
    r = ask(client, stranger, {"handoff": handoff(tmp_path)})
    assert r.status_code in (401, 403) and spawned == []
    r = client.post(pr.ROUTE + "?general=1", json={"handoff": handoff(tmp_path)},
                    headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 403 and spawned == []


def test_a_sender_follows_and_answers_only_its_own_job(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent, other = Agent(home, PLAN).onboarded(), Agent(home, DIAG).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    assert agent.get(client, f"{pr.ROUTE}/{job}").json()["state"] == pj.QUEUED
    assert other.get(client, f"{pr.ROUTE}/{job}").status_code == 403
    assert pj.ask(job, [{"id": "which-ci", "question": "Which CI run failed?"}])
    assert agent.get(client, f"{pr.ROUTE}/{job}").json()["state"] == pj.WAITING
    assert other.post(client, f"{pr.ROUTE}/{job}/answer",
                      {"answers": {"which-ci": "99881"}}).status_code == 409
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer", {"answers": {"which-ci": "99881"}})
    assert r.status_code == 200 and r.json()["state"] == pj.QUEUED
    assert spawned == [job, job], "the run goes on in JARVIS's own process"
    assert pj.get(job)["rounds"][-1]["answers"] == {"which-ci": "99881"}


def test_at_most_five_rounds_of_questions_are_asked(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    for n in range(pj.MAX_ROUNDS):
        assert pj.ask(job, [{"id": f"q{n}", "question": "?"}])
        pj.answer(job, {f"q{n}": "a"}, session=PLAN)
    assert pj.MAX_ROUNDS == 5
    assert pj.ask(job, [{"id": "q6", "question": "?"}]) is False


# -- the Error state --------------------------------------------------------------------

def gather_blocked(doc):
    """A gather step that cannot go on (named in PRODUCERS by a test)."""
    raise pj.Blocked("gather", "The evidence was not indexed within 10 minutes.",
                     "JARVIS indexed it urgently and waited 10 minutes.",
                     "Free the knowledge engine, then a new run.")


def test_a_blocked_run_is_in_error_with_everyone_told(wired, tmp_path, spawned, monkeypatch):
    server, _hints, store, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    job = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work).json()["job"]

    monkeypatch.setitem(pj.PRODUCERS, "gather", f"{__name__}:gather_blocked")
    assert pj.run(job) == 1
    doc = pj.get(job)
    assert doc["state"] == pj.ERROR and doc["told"] is False
    assert doc["error"]["step"] == "gather"
    server._look_after_package_jobs()
    # Tim's notice: the Work item is in Error, saying the step and why.
    from jarvis import work_store
    item = work_store.get(work)
    assert item.state == work_store.ERROR
    assert "gather" in item.headline and "not indexed within 10 minutes" in item.headline
    # JARVIS is told: an update with the step, and the agent's words walled.
    told = store.get("package_job", job)
    assert told is not None and told.event == "error" and told.facts["step"] == "gather"
    assert told.untrusted["fix"].startswith("Free the knowledge engine")
    # The agent is told: JARVIS's own message to its session, queued on
    # record and sent once the session is between turns, saying the step,
    # why, what was tried, what would fix it and what it may do.
    from jarvis import run_store
    message_id = pj.get(job)["told_agent_message"]
    [message] = [m for m in run_store.queued_messages() if m.id == message_id]
    assert message.session_id == PLAN
    assert message.text.startswith(server.STEER_SIGNATURE)
    for words in ("is in Error", "Step: gather", "not indexed within 10 minutes",
                  "Tried: JARVIS indexed it urgently", "To fix: Free the knowledge engine",
                  server.PACKAGE_ERROR_NEXT):
        assert words in message.text
    # It reads the same on its job.
    seen = agent.get(client, f"{pr.ROUTE}/{job}").json()
    assert seen["state"] == pj.ERROR and set(seen["error"]) >= {"step", "reason", "tried", "fix"}
    assert pj.get(job)["told"] is True
    server._look_after_package_jobs()
    assert len([e for e in work_store.events(work) if e.kind == work_store.ERROR_RAISED]) == 1, \
        "told once"
    # A new run of the package clears it.
    after = server._new_package_run(job, "the agent fixed the index")
    assert (after["package"], after["run"]) == (doc["package"], "run-2")
    assert work_store.get(work).state != work_store.ERROR
    assert store.get("package_job", job).state != "pending"


def gather_failing(doc):
    """A gather step that logs as it goes and then fails deep down (named in
    PRODUCERS by a test)."""
    import logging
    logging.getLogger("jarvis.package_gather").info("gathering %s", doc["id"])
    logging.getLogger("jarvis.package_gather").debug("not at INFO, not kept")

    def deep():
        raise ValueError("the manifest had no rows")
    deep()


def test_the_run_s_process_writes_its_own_log_with_every_traceback(wired, tmp_path, spawned,
                                                                   monkeypatch):
    # An Error says "Read the run's log for the cause": the process writes
    # it, jarvis.* at INFO and each exception with its traceback.
    import logging
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    monkeypatch.setitem(pj.PRODUCERS, "gather", f"{__name__}:gather_failing")
    assert pj.main(["run", job]) == 1
    written = Path(pj.get(job)["log"]).read_text(encoding="utf-8")
    assert f"INFO jarvis.package_jobs: the run's process {os.getpid()} runs job {job}" in written
    assert f"INFO jarvis.package_gather: gathering {job}" in written
    assert "not at INFO" not in written
    assert "ERROR jarvis.package_jobs: the gather step failed" in written
    assert "Traceback (most recent call last):" in written and "in deep" in written
    assert "ValueError: the manifest had no rows" in written
    assert pj.get(job)["error"]["step"] == "gather"
    assert not [h for h in logging.getLogger("jarvis").handlers
                if isinstance(h, logging.FileHandler)], "the process's handler is removed"


def gather_done(doc):
    """A gather step that has gathered (named in PRODUCERS by a test)."""


def test_a_step_not_built_yet_is_an_error_not_a_silent_stop(wired, tmp_path, spawned,
                                                            monkeypatch):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    monkeypatch.setitem(pj.PRODUCERS, "gather", f"{__name__}:gather_done")
    for step in ("mark", "research", "swarm", "deck"):
        monkeypatch.setitem(pj.PRODUCERS, step, f"{__name__}:gather_done")
    monkeypatch.delitem(pj.PRODUCERS, "deliver")
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    assert pj.run(job) == 1
    error = pj.get(job)["error"]
    assert pj.get(job)["done"] == ["gather", "mark", "research", "swarm", "deck"]
    assert error["step"] == "deliver" and "not built" in error["reason"]


def test_with_no_work_item_the_error_is_a_message_to_tim(wired, tmp_path, spawned):
    server, _hints, store, _folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj.error(job, "swarm", "The sender did not answer the questions within 2 hours.",
             "JARVIS asked 2 questions and waited 2 hours.", "The sender answers.")
    server._look_after_package_jobs()
    from jarvis import messages_api
    general = messages_api.general_list(None)
    said = [m for m in general["messages"] if m["from"]["sender"] == "jarvis"]
    assert len(said) == 1 and "swarm" in said[0]["says"]
    assert said[0]["from"]["name"] == "JARVIS" and said[0]["from"]["proof"] == "jarvis"
    assert store.get("package_job", job).event == "error"
    from jarvis import run_store
    told = [m for m in run_store.queued_messages() if m.id == pj.get(job)["told_agent_message"]]
    assert told and told[0].session_id == PLAN and "Step: swarm" in told[0].text, \
        "the agent is told too"


def test_a_closed_work_item_s_error_is_a_message_to_tim(wired, tmp_path, spawned):
    """A run asked for on a Work item that has since closed: the item takes
    no Error, so Tim is told by JARVIS's message instead, never silently."""
    server, _hints, store, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    job = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work).json()["job"]
    from jarvis import messages_api, work_store
    work_store.record(work_store.WorkEvent(work, work_store.CLOSED, "Done with it.", {}))
    pj.error(job, "gather", "The evidence was not indexed within 10 minutes.",
             "JARVIS indexed it urgently and waited 10 minutes.", "A new run.")
    server._look_after_package_jobs()
    assert not [e for e in work_store.events(work) if e.kind == work_store.ERROR_RAISED]
    said = [m for m in messages_api.general_list(None)["messages"]
            if m["from"]["sender"] == "jarvis"]
    assert len(said) == 1 and "gather" in said[0]["says"]
    assert f"Work item {work} could not be put in Error" in said[0]["says"]
    assert store.get("package_job", job).event == "error"
    assert pj.get(job)["told"] is True


def test_a_run_queued_by_an_earlier_server_takes_its_turn_and_is_never_in_error(
        wired, tmp_path, spawned, monkeypatch):
    """Queued with no process, by a server that has since stopped (between
    taking the request, or behind another run, and starting the run): the
    owner's decision of 2026-12-03, it survives the restart and starts in
    its turn under the new server, never in Error, and nobody is told."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    monkeypatch.setattr(pj, "SPAWN", lambda doc: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        server._accept_package_request(PLAN, "", True, {"handoff": handoff(tmp_path)})
    [doc] = pj._jobs([["state", "=", pj.QUEUED]])
    assert doc["pid"] is None
    assert pj.overdue() == [], "this server queued it; it is about to start it"
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    assert pj.waiting_for_a_turn() == [], "not yet this server's"
    assert pj.overdue() == [], "never in Error for a restart"
    after = pj.get(doc["id"])
    assert (after["state"], after["queued_by"], after["error"]) == (pj.QUEUED, "a later server",
                                                                    None)
    monkeypatch.setattr(pj, "SPAWN", lambda d: (spawned.append(d["id"]), 4343)[1])
    server._look_after_package_jobs()
    assert spawned == [doc["id"]] and pj.get(doc["id"])["pid"] == 4343, "started in its turn"
    assert pj.get(doc["id"])["told"] is None, "nobody is told"


def test_runs_queued_by_an_earlier_server_start_oldest_first_one_at_a_time(
        tmp_path, spawned, monkeypatch):
    running = {}
    monkeypatch.setattr(pj, "_alive", lambda pid: pid in running.values())
    pids = iter(range(7000, 7100))
    monkeypatch.setattr(pj, "SPAWN", lambda doc: (spawned.append(doc["id"]), running.setdefault(
        doc["id"], next(pids)))[1])
    request = pr.check(handoff(tmp_path))
    docs = [pj.accept(request, session=PLAN, general=True) for _ in range(3)]
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    assert pj.overdue() == []
    assert [d["id"] for d in pj.start_next()] == [docs[0]["id"]], "the oldest first"
    assert pj.start_next() == [], "one at a time"
    del running[docs[0]["id"]]
    pj._change(docs[0]["id"], "delivered", lambda d: d.update(state=pj.DELIVERED, pid=None))
    assert [d["id"] for d in pj.start_next()] == [docs[1]["id"]]


def test_an_answered_job_its_server_never_started_takes_its_turn(wired, tmp_path, spawned,
                                                                 monkeypatch):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj.ask(job, [{"id": "which", "question": "Which one?"}])
    doc = pj.answer(job, {"which": "The first."}, session=PLAN)
    assert (doc["state"], doc["pid"]) == (pj.QUEUED, None)
    assert pj.overdue() == []
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    assert pj.overdue() == []
    assert [d["id"] for d in pj.waiting_for_a_turn()] == [job]


def test_a_job_waiting_on_its_sender_is_left_alone_across_a_restart(wired, tmp_path, spawned,
                                                                    monkeypatch):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj._change(job, "swarm", lambda d: d.update(step="swarm", state=pj.RUNNING))
    pj.ask(job, [{"id": "which", "question": "Which one?"}])
    before = pj.get(job)
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    monkeypatch.setattr(pj, "_alive", lambda pid: False)
    assert pj.overdue() == [] and pj.start_next() == []
    after = pj.get(job)
    assert after["state"] == pj.WAITING and after.get("resumed") == before.get("resumed")


def test_a_sender_that_does_not_answer_in_two_hours_puts_the_job_in_error(wired, tmp_path,
                                                                          spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj._change(job, "swarm", lambda d: d.update(step="swarm"))
    pj.ask(job, [{"id": "which", "question": "Which one?"}])
    assert pj.overdue(time.time() + pj.SENDER_WAIT_SEC - 60) == []
    [moved] = pj.overdue(time.time() + pj.SENDER_WAIT_SEC + 1)
    assert moved["state"] == pj.ERROR and moved["error"]["step"] == "swarm"
    assert "2 hours" in moved["error"]["reason"]
    with pytest.raises(pj.JobError):
        pj.answer(job, {"which": "late"}, session=PLAN)


def test_a_sender_s_answer_is_kept_whole(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj.ask(job, [{"id": "which", "question": "Which one?"}])
    long = "word " * 3000
    doc = pj.answer(job, {"which": long}, session=PLAN)
    assert doc["rounds"][-1]["answers"]["which"] == long.strip()


def test_a_queued_run_is_never_put_in_error_by_a_clock(wired, tmp_path, spawned, monkeypatch):
    """Only what the design names puts a run in Error: a queued run whose
    process is running is not timed out."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    monkeypatch.setattr(pj, "_alive", lambda pid: True)
    assert pj.overdue(time.time() + 24 * 3600) == []
    assert pj.get(job)["state"] == pj.QUEUED


def test_a_run_whose_process_cannot_start_is_in_error(wired, tmp_path, monkeypatch):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()

    def spawn(doc):
        raise OSError("no such interpreter")
    monkeypatch.setattr(pj, "SPAWN", spawn)
    answer = ask(client, agent, {"handoff": handoff(tmp_path)})
    assert answer.status_code == 200, answer.text
    doc = pj.get(answer.json()["job"])
    assert doc["state"] == pj.ERROR and "no such interpreter" in doc["error"]["reason"]


def test_a_run_whose_process_is_gone_is_resumed_from_its_step_not_put_in_error(
        wired, tmp_path, spawned, monkeypatch):
    """JARVIS restarted, or the run's process was killed with it: its step
    recorded no error, so the SAME job and run is queued again and goes on
    from the step it was in, its done steps carried forward, counted
    `resumed`, and timing.json says it resumed after a restart. Nobody is
    told."""
    server, _hints, store, _folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj._change(job, "killed in mark", lambda d: d.update(
        state=pj.RUNNING, step="mark", done=["gather"], pid=4242))
    monkeypatch.setattr(pj, "_alive", lambda pid: False)
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    assert pj.overdue() == []
    doc = pj.get(job)
    assert (doc["state"], doc["pid"], doc["queued_by"]) == (pj.QUEUED, None, "a later server")
    assert doc["done"] == ["gather"] and doc["resumed"] == 1 and doc["error"] is None
    assert doc["resume"]["why"] == pj.RESTART and doc["resume"]["step"] == "mark"
    assert doc["run"] == "run-1" and len(pj.runs_of(doc["package"])) == 1, "the same run"
    server._look_after_package_jobs()
    assert pj.get(job)["told"] is None and store.get("package_job", job) is None
    ran = []
    for step in pj.STEPS:
        monkeypatch.setitem(pj.PRODUCERS, step, f"{__name__}:gather_done")
    monkeypatch.setattr(pj, "_producer", lambda step: (lambda d, s=step: ran.append(s)))
    monkeypatch.setattr(pj, "_quality_report", lambda doc: None)
    pj.run(job)
    assert ran[0] == "mark" and "gather" not in ran, "done steps are carried forward"
    assert pj.get(job)["resume"] is None
    timing = json.loads((Path(doc["folder"]) / "timing.json").read_text())
    [resume] = timing["resumes"]
    assert resume["why"] == pj.RESTART and resume["step"] == "mark"
    assert resume["carried_forward"] == ["gather"]
    mark = next(s for s in timing["steps"] if s["step"] == "mark")
    assert mark["resumed"] is True and mark["why"] == pj.RESTART


def test_a_step_that_failed_is_still_in_error_and_never_resumed(wired, tmp_path, spawned,
                                                                monkeypatch):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    monkeypatch.setitem(pj.PRODUCERS, "gather", f"{__name__}:gather_failing")
    assert pj.run(job) == 1
    monkeypatch.setattr(pj, "_alive", lambda pid: False)
    assert pj.overdue() == []
    doc = pj.get(job)
    assert doc["state"] == pj.ERROR and "the manifest had no rows" in doc["error"]["reason"]
    assert not doc.get("resumed")


def test_a_run_that_keeps_dying_with_no_step_finished_ends_in_error(wired, tmp_path, spawned,
                                                                    monkeypatch):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    monkeypatch.setattr(pj, "_alive", lambda pid: False)

    def dies(done=("gather",)):
        pj._change(job, "started and died", lambda d: d.update(
            state=pj.RUNNING, step="mark", done=list(done), pid=4242))
        return pj.overdue()
    assert pj.RESTARTS_WITHOUT_PROGRESS == 3
    for n in range(1, pj.RESTARTS_WITHOUT_PROGRESS + 1):
        assert dies() == [] and pj.get(job)["restarts"]["count"] == n
    # A step finished since: progress, so it counts from one again.
    assert dies(("gather", "mark")) == [] and pj.get(job)["restarts"]["count"] == 1
    for n in range(2, pj.RESTARTS_WITHOUT_PROGRESS + 1):
        assert dies(("gather", "mark")) == []
    [moved] = dies(("gather", "mark"))
    assert moved["id"] == job and moved["state"] == pj.ERROR
    assert "without finishing a step" in moved["error"]["reason"]
    assert moved["resumed"] == 2 * pj.RESTARTS_WITHOUT_PROGRESS


def test_a_run_process_stopped_by_an_exit_records_no_error(wired, tmp_path, spawned,
                                                           monkeypatch):
    """The process told to exit is not the step failing: no Error is
    recorded, and the look resumes it."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    monkeypatch.setattr(pj, "_producer", lambda step: (lambda d: (_ for _ in ()).throw(
        SystemExit(0))))
    with pytest.raises(SystemExit):
        pj.run(job)
    assert pj.get(job)["state"] == pj.RUNNING and pj.get(job)["error"] is None
    monkeypatch.setattr(pj, "_alive", lambda pid: False)
    assert pj.overdue() == [] and pj.get(job)["state"] == pj.QUEUED


# -- the sender's side ------------------------------------------------------------------

def test_start_sends_the_handoff_signed_to_jarvis(tmp_path, monkeypatch):
    path = tmp_path / "handoff.json"
    path.write_text(json.dumps(handoff(tmp_path)))
    sent = {}

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def report(client, route, body):
        sent.update(route=route, body=body)
        return {"job": "job-1", "package": "package-1", "run": "run-1", "state": "queued"}
    monkeypatch.setattr(pr, "_client", lambda session: sent.update(session=session) or Client())
    monkeypatch.setattr("jarvis.workflow_report.report", report)
    out = pr.start(path, session=PLAN, work="work-1", workflow="wf-1",
                   documents=(("doc-1", "rev-1"),))
    assert out["job"] == "job-1" and sent["session"] == PLAN
    assert sent["route"] == pr.ROUTE + "?work=work-1"
    assert sent["body"]["handoff"]["sender_answers"] == ANSWERS
    assert sent["body"]["documents"] == [["doc-1", "rev-1"]]


def test_make_package_has_no_says_any_more(capsys):
    from jarvis import make_package as mp
    with pytest.raises(SystemExit):
        mp.main(["--start", "--handoff", "h.json", "--session", PLAN, "--says", "hello"])
    assert "--says" in capsys.readouterr().err


def test_the_agent_tools_ask_jarvis(monkeypatch, tmp_path):
    from jarvis import agent_mcp
    monkeypatch.delenv("JARVIS_AGENT_SESSION", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    calls = []
    monkeypatch.setattr(pr, "start", lambda handoff, **kw: calls.append(("start", kw)) or
                        {"job": "job-1"})
    monkeypatch.setattr(pr, "status", lambda job, **kw: calls.append(("status", job, kw)) or
                        {"state": "error"})
    ok, text, _ = agent_mcp.call("package_start", {"handoff": str(tmp_path / "h.json"),
                                                   "work": "work-1", "as_session": PLAN})
    assert ok and json.loads(text) == {"job": "job-1"}
    assert calls[0][1] == {"session": PLAN, "work": "work-1", "general": False}
    ok, text, _ = agent_mcp.call("package_status", {"job": "job-1", "as_session": PLAN})
    assert ok and calls[1] == ("status", "job-1", {"session": PLAN})


def test_jarvis_has_its_own_key_made_once_in_its_data_folder(keygen):
    from jarvis import agent_keys, data_paths
    assert agent_keys.jarvis_public_key() is None, "reading makes nothing"
    private, public = agent_keys.jarvis_key()
    assert private == data_paths.data_dir() / "jarvis" / "agent-keys" / "jarvis" / "id_ed25519"
    assert public.startswith("ssh-ed25519 ")
    assert agent_keys.jarvis_key() == (private, public), "made once"
    assert agent_keys.jarvis_public_key() == public
    signature = agent_keys.sign(private, agent_keys.PACKAGE, b"bytes")
    assert agent_keys.verify(public, agent_keys.PACKAGE, b"bytes", signature)


# -- JARVIS signs what it makes ---------------------------------------------------------

SKILL = {"name": "notes-skill", "version": "1.0.0", "purpose": "Say the notes.",
         "runs": "conversation", "skill": "SKILL.md", "returns": ["results/**"]}


def test_jarvis_signs_the_package_it_makes_and_its_jarvis_admits_it(wired, marks, tmp_path,
                                                                    spawned):
    """The deliver step's signature (workflow.yaml deliver, decided
    "signing"): JARVIS's own key, naming who asked; admitted with the asking
    agent as its sender, no author proof asked, a deck's checks taken."""
    from jarvis import agent_keys, package_inbox, package_signature
    from tests.test_work_packages import make_zip
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    doc = pj.get(ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"])
    raw = tmp_path / "made.zip"
    raw.write_bytes(make_zip({"SKILL.md": "Say the notes."}, SKILL))
    signed_path = tmp_path / "signed.zip"
    pj.sign(doc, raw, signed_path)
    signed = package_signature.read(signed_path)
    assert signed.by_jarvis() and signed.session == package_signature.JARVIS
    assert signed.requested_by == f"agent:{PLAN}"
    assert signed.fingerprint == agent_keys.fingerprint(agent_keys.jarvis_public_key())
    arrival, package, why = server._receive_package_zip(
        signed_path, package_inbox.Sender("plan"), "", "")
    assert why == "" and arrival is not None, why
    assert (arrival.entry.from_session, arrival.entry.sender_evidence) == (
        PLAN, server.PROVEN_BY_SIGNATURE), "from the agent that asked"
    # A deck JARVIS signed passes the deck check as an onboarded agent's does.
    deck = tmp_path / "deck.zip"
    deck.write_bytes(make_zip({"SKILL.md": "x", "deck-data.js": "window.DECK = {}",
                               "scripts/decide.py": "x"}, {**SKILL, "name": "a-deck"}))
    pj.sign(doc, deck, deck, (package_signature.DECISION_CHECKED,))
    assert server._local_package_problem(deck) is None


def test_a_signature_only_naming_jarvis_is_not_jarvis_s(wired, marks, tmp_path):
    """The session the file names proves nothing: only JARVIS's own key."""
    from jarvis import agent_keys, package_signature
    from tests.test_work_packages import make_zip
    server, *_, home = wired
    agent = Agent(home, PLAN).onboarded()
    agent_keys.jarvis_key()
    raw = tmp_path / "made.zip"
    raw.write_bytes(make_zip({"SKILL.md": "Say the notes."}, SKILL))
    package_signature.sign(raw, raw, agent.private, agent.public, package_signature.JARVIS,
                           requested_by=f"agent:{DIAG}")
    signed = package_signature.read(raw)
    assert not signed.by_jarvis()
    assert server._package_signer(signed)[2] != server._JARVIS_SIGNER


# -- a failed swarm ---------------------------------------------------------------------

def test_a_failed_swarm_s_findings_go_to_the_sender_and_its_answer_goes_on_in_the_same_run(
        wired, tmp_path, spawned):
    server, _hints, store, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    job = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work).json()["job"]
    pj.failed_swarm(job, [{"id": "order", "question": "Is the most relevant information "
                                                      "first? Not proven. order_judge: buried"}],
                    [{"question": "order"}])
    server._look_after_package_jobs()
    # The sender is told, with each finding to answer by its id.
    from jarvis import conversation_log, run_store, work_store
    doc = pj.get(job)
    message_id = doc["rounds"][-1]["told_agent_message"]
    [message] = [m for m in run_store.queued_messages() if m.id == message_id]
    assert message.session_id == PLAN and "did not pass the swarm" in message.text
    assert "- order: Is the most relevant information first? Not proven." in message.text
    # The findings are on the Work item, as JARVIS's message there; not Error.
    thread = conversation_log.work_thread(work)
    assert any("did not pass the swarm" in i.text and i.sender == "jarvis" for i in thread)
    assert work_store.get(work).state != work_store.ERROR
    assert store.get("package_job", job).event == "failed"
    server._look_after_package_jobs()
    assert pj.to_tell_sender() == [], "told once"
    # Its answer takes the same run on: no new run, the answers an input of
    # the stage that failed, the run's process started for it again.
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer", {"answers": {"order": "Decision first."}})
    assert r.status_code == 200 and r.json()["id"] == job and r.json()["run"] == "run-1"
    assert pj.later_run(job) is None
    again = pj.get(job)
    assert again["state"] == pj.QUEUED and spawned[-1] == job
    assert again["inputs"]["findings"] == [{
        "run": "run-1", "stage": None, "questions": doc["rounds"][-1]["questions"],
        "answers": {"order": "Decision first."}}]
    assert again["rounds"][-1]["answers"] == {"order": "Decision first."}


# -- a correction to a running job ------------------------------------------------------

def test_a_correction_is_added_to_a_going_job_by_its_own_sender_once(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    route = f"{pr.ROUTE}/{job}/amend"
    r = agent.post(client, route + "?report=amend-key-000000001", {"text": "  The switch is by weight.  "})
    assert r.status_code == 200, r.text
    [one] = pj.get(job)["amendments"]
    assert one["n"] == 1 and one["words"] == "The switch is by weight." and one["taken"] is None
    # At most once for a report key: the same key writes nothing more.
    again = agent.post(client, route + "?report=amend-key-000000001", {"text": "The switch is by weight."})
    assert again.status_code == 200 and again.headers.get("X-JARVIS-Report") == "repeated"
    assert len(pj.get(job)["amendments"]) == 1
    # Another correction, its own key, is the second.
    assert agent.post(client, route + "?report=amend-key-000000002", {"text": "And by age."}).status_code == 200
    assert [a["n"] for a in pj.get(job)["amendments"]] == [1, 2]
    assert pj.pending_amendments(pj.get(job)) == pj.get(job)["amendments"]
    assert agent.post(client, route + "?report=amend-key-000000003", {"text": "  "}).status_code == 409


def test_a_correction_is_refused_for_a_job_that_is_not_going_naming_its_state(
        wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj.ask(job, [{"id": "q1", "question": "Which?"}])
    r = agent.post(client, f"{pr.ROUTE}/{job}/amend?report=amend-key-00000000a", {"text": "Words."})
    assert r.status_code == 409 and "waiting_on_sender" in r.json()["error"]
    assert "amendments" not in pj.get(job) or pj.get(job)["amendments"] == []
    other = Agent(home, "other-session-0000").onboarded()
    r = other.post(client, f"{pr.ROUTE}/{job}/amend?report=amend-key-00000000b", {"text": "Words."})
    assert r.status_code == 403, "only the asking agent's own job"
    pj.error(job, "swarm", "It broke.", "tried", "fix")
    r = agent.post(client, f"{pr.ROUTE}/{job}/amend?report=amend-key-00000000c", {"text": "Words."})
    assert r.status_code == 409 and "error" in r.json()["error"]


def test_a_check_change_and_findings_answers_carry_the_run_on_from_the_step_they_affect(
        wired, marks, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    every = list(pj.STEPS[:-1])
    pj._change(job, "steps done", lambda d: d.update(done=every))
    _checked(tmp_path, job)
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer",
                   {"answers": {"check": "change", "what_is_wrong": "The cost is missing."}})
    assert r.status_code == 200 and r.json()["id"] == job
    done = pj.get(job)
    assert done["state"] == pj.QUEUED and done["done"] == ["gather", "mark", "research"]
    # A deck's findings redo the deck alone; the swarm's the swarm onward.
    pj._change(job, "steps done", lambda d: d.update(done=every))
    pj.failed_swarm(job, [{"id": "q", "question": "Q?"}], [{"question": "q"}],
                    stage="deck-review")
    pj.answer(job, {"q": "Done."}, session=PLAN)
    assert pj.get(job)["done"] == ["gather", "mark", "research", "swarm"]
    assert pj.get(job)["resumed"] == 2


def test_corrections_that_came_past_the_swarm_become_a_revision_of_the_same_run(
        wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj._change(job, "running", lambda d: d.update(state=pj.RUNNING, step="deck", pid=1,
                                                  done=["gather", "mark", "research", "swarm"]))
    pj.amend(job, "The switch is by weight.", session=PLAN)
    # Before the swarm its conversation takes them; none is left for a step.
    assert pj.absorbed(job, "research") is False
    assert pj.absorbed(job, "deck") is True
    done = pj.get(job)
    assert done["state"] == pj.RUNNING and done["pid"] == 1, "the process goes on"
    assert done["done"] == ["gather", "mark", "research"]
    assert done["inputs"]["revisions"] == [{"run": "run-1", "by": "sender", "amend": True,
                                            "words": "The switch is by weight."}]
    assert done["amendments"][0]["taken"] == "revision"
    assert pj.absorbed(job, "deck") is False, "taken once"


def test_a_job_being_sent_for_its_check_takes_no_correction(wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    pj._change(job, "delivering", lambda d: d.update(state=pj.RUNNING, step="deliver"))
    with pytest.raises(pj.JobError, match="check=change"):
        pj.amend(job, "Words.", session=PLAN)


# -- the sender's check and delivery ----------------------------------------------------

def _checked(tmp_path, job):
    """A real deck, made by JARVIS's own pipeline, signed with JARVIS's own
    key and sent back to its sender to check (package_deliver's last act)."""
    import yaml
    from jarvis import make_package
    source = tmp_path / "deck" / "presentation.yaml"
    source.parent.mkdir()
    source.write_text(yaml.safe_dump(make_package.EXAMPLE, sort_keys=False))
    made = make_package.make_presentation(source, tmp_path / "built")
    signed = tmp_path / made.archive.name
    pj.sign(pj.get(job), made.archive, signed)
    return pj.ask_check(job, {"archive": str(signed), "folder": str(tmp_path / "built"),
                              "message": "Friday's lunch has moved\n\nWhere do we eat?"})


def test_the_sender_checks_the_package_and_its_approval_delivers_it(wired, marks, tmp_path,
                                                                     spawned):
    server, _hints, _store, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    job = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work).json()["job"]
    _checked(tmp_path, job)
    server._look_after_package_jobs()
    # The sender is sent the package with the instructions word for word.
    from jarvis import conversation_log, run_store
    doc = pj.get(job)
    [message] = [m for m in run_store.queued_messages()
                 if m.id == doc["rounds"][-1]["told_agent_message"]]
    assert message.session_id == PLAN and pj.SENDER_CHECK in message.text
    assert doc["rounds"][-1]["package"]["archive"] in message.text
    assert "--reply check=approve" in message.text
    assert "--reply check=change --reply what_is_wrong=" in message.text
    server._look_after_package_jobs()
    assert pj.to_tell_sender() == [], "told once"
    # Its approval, signed with its own key, delivers it: on the Work
    # item's Messages tab, as a message from the agent that asked, in the
    # words JARVIS wrote, carrying the package JARVIS signed.
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer", {"answers": {"check": "approve"}})
    assert r.status_code == 200, r.text
    done = pj.get(job)
    assert done["state"] == pj.DELIVERED and "deliver" in done["done"]
    assert done["rounds"][-1]["approved_by"] == f"agent:{PLAN}"
    [item] = [i for i in conversation_log.work_thread(work)
              if i.carries == done["result"]["inbox"]]
    assert item.sender == f"agent:{PLAN}" and item.text == \
        "Friday's lunch has moved\n\nWhere do we eat?"
    from jarvis import package_inbox
    entry = package_inbox.get(done["result"]["inbox"])
    assert entry.from_session == PLAN and entry.work_id == work


def test_the_sender_s_words_of_what_is_wrong_go_on_in_the_same_run(wired, marks, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    _checked(tmp_path, job)
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer",
                   {"answers": {"check": "change", "what_is_wrong": "The cost is missing."}})
    assert r.status_code == 200 and r.json()["id"] == job and r.json()["run"] == "run-1"
    assert pj.later_run(job) is None
    assert pj.get(job)["state"] == pj.QUEUED
    assert pj.get(job)["rounds"][-1]["answers"] == {"check": "change",
                                                    "what_is_wrong": "The cost is missing."}
    # A revision with the sender's words, one more input of the same run, which
    # reuses every step whose inputs are unchanged (step_cache.py); gather,
    # mark and research stay done, the swarm onward is to do.
    assert r.json()["inputs"]["revisions"] == [
        {"run": "run-1", "by": "sender", "words": "The cost is missing."}]
    assert spawned[-1] == job


@pytest.mark.parametrize("answers", [
    {"check": "Approve, but the cost is missing."},     # free text is never read as an answer
    {"check": "change"},                                # change needs what_is_wrong
    {"check": "approve", "what_is_wrong": "The cost."},  # approve is as it is
    {"check": "approve", "note": "x"},                  # nothing else is taken
])
def test_the_sender_s_check_is_answered_only_in_its_structured_form(wired, marks, tmp_path,
                                                                   spawned, answers):
    """workflow.yaml deliver sender_check answer (approved by Tim 2026-11-20):
    check: approve | change, with what_is_wrong required for change; no free
    text is parsed."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    _checked(tmp_path, job)
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer", {"answers": answers})
    assert r.status_code == 409, r.text
    assert pj.get(job)["state"] == pj.WAITING, "nothing taken"


def test_the_swarm_s_questions_are_told_to_the_sender_once(wired, tmp_path, spawned):
    """workflow.yaml swarm ask_sender: the questions the vote agreed go to
    the sender, each by its id, in a message to its session, once."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    assert pj.ask(job, [{"id": "enough-q1-1", "question": "Which CI run failed?"}])
    server._look_after_package_jobs()
    from jarvis import run_store
    doc = pj.get(job)
    [message] = [m for m in run_store.queued_messages()
                 if m.id == doc["rounds"][-1]["told_agent_message"]]
    assert message.session_id == PLAN and "- enough-q1-1: Which CI run failed?" in message.text
    assert f"make_package --answer {job} --reply <id>=" in message.text
    server._look_after_package_jobs()
    assert pj.to_tell_sender() == [], "told once"


def test_tim_s_reject_of_a_delivered_package_starts_a_new_run(wired, marks, tmp_path, spawned,
                                                              monkeypatch):
    """workflow.yaml deliver arrive: his Reject starts a new run under the
    same package id; his words go into Tim's record in its evidence."""
    from jarvis import package_evidence as pe, package_gather, package_inbox
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    _checked(tmp_path, job)
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer", {"answers": {"check": "approve"}})
    assert r.status_code == 200 and pj.get(job)["state"] == pj.DELIVERED
    inbox = pj.get(job)["result"]["inbox"]
    entry = package_inbox.get(inbox)
    assert pj.delivered_as(inbox)["id"] == job

    class Rejected:
        id, applies = package_inbox.VOTE_ID, True
        answer = {"answer": package_inbox.VOTE_REJECT, "note": "Lead with the cost."}

        def answered_words(self):
            return "Reject"
    monkeypatch.setattr(package_inbox, "questions", lambda _p: [Rejected()])
    server._rejected_starts_new_run(entry, object())
    later = pj.later_run(job)
    assert later is not None and later["package"] == pj.get(job)["package"]
    assert later["run"] == "run-2" and spawned[-1] == later["id"]
    assert later["inputs"]["revisions"] == [
        {"run": "run-1", "by": "tim", "words": "Lead with the cost."}]
    assert pj.get(job)["rejected"]["words"] == "Lead with the cost."
    # His words in the evidence as a file of their own, written after it
    # was gathered: what was gathered (jarvis/tim.md) stays, so the steps
    # that read it are reused.
    place = pe.place_of(later)
    text = (place.folder / pe.TIM_REJECTED).read_text(encoding="utf-8")
    assert "run-1: Lead with the cost." in text
    [row] = [r for r in pe.read_manifest(place) if r.stored == pe.TIM_REJECTED]
    assert row.knowledge_state == pe.KNOWS
    assert row not in pe.gathered_rows(pe.read_manifest(place))
    assert pj.delivered_as(inbox) is None, "once: a later run has followed it"
    assert package_gather.rejections_text(later).count("Lead with the cost.") == 1


def test_an_approved_package_that_cannot_be_delivered_is_in_error(wired, marks, tmp_path,
                                                                   spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    job = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    sent = _checked(tmp_path, job)["rounds"][-1]["package"]
    Path(sent["archive"]).unlink()
    r = agent.post(client, f"{pr.ROUTE}/{job}/answer", {"answers": {"check": "approve"}})
    assert r.status_code == 200
    error = pj.get(job)["error"]
    assert pj.get(job)["state"] == pj.ERROR and error["step"] == "deliver"
    assert "could not be delivered" in error["reason"]


def _approved_then_restarted(server, client, agent, folder, tmp_path, monkeypatch):
    """A package its sender approved, its delivery begun by a server that
    then stopped: the job left at its deliver step with no process."""
    import asyncio
    work = _start_work(client, agent, folder)
    job = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work).json()["job"]
    _checked(tmp_path, job)
    doc = pj.answer(job, {"check": "approve"}, session=PLAN)
    assert pj.to_deliver(doc) and doc["pid"] is None
    return asyncio, work, job, doc


def test_a_delivery_that_landed_before_a_restart_is_recorded_and_never_sent_again(
        wired, marks, tmp_path, spawned, monkeypatch):
    """The earlier server put the package in Tim's Inbox and stopped before
    recording the job delivered: the new server finds it by its signed
    zip's bytes and the message carrying it, records it delivered, and
    sends nothing again."""
    from jarvis import conversation_log, messages_api, package_inbox
    server, _hints, _store, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    asyncio, work, job, doc = _approved_then_restarted(server, client, agent, folder, tmp_path,
                                                       monkeypatch)
    sent = doc["rounds"][-1]["package"]
    item, arrival, _ = asyncio.run(server._send_message(
        f"agent:{PLAN}", PLAN, work, sent["message"], Path(sent["archive"]).read_bytes(), None,
        messages_api.Links()))
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    assert pj.overdue() == [], "never an Error"
    sends = []
    real = server._send_message

    async def counted(*a, **k):
        sends.append(a)
        return await real(*a, **k)
    monkeypatch.setattr(server, "_send_message", counted)
    [finished] = asyncio.run(server._resume_deliveries())
    assert sends == [], "nothing sent again"
    done = pj.get(job)
    assert done["state"] == pj.DELIVERED and done["resumed"] == 1
    assert (done["result"]["inbox"], done["result"]["message"]) == (arrival.entry.id, item.id)
    assert conversation_log.messages_where(carries=arrival.entry.id) == [item.id]
    assert asyncio.run(server._resume_deliveries()) == [], "once"
    timing = json.loads((Path(done["folder"]) / "timing.json").read_text())
    assert timing["resumes"][-1]["why"] == pj.RESTART


def test_a_delivery_that_had_not_landed_before_a_restart_is_sent_once(
        wired, marks, tmp_path, spawned, monkeypatch):
    from jarvis import conversation_log, package_inbox
    server, _hints, _store, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    asyncio, work, job, doc = _approved_then_restarted(server, client, agent, folder, tmp_path,
                                                       monkeypatch)
    monkeypatch.setattr(pj, "_this_server", lambda: "a later server")
    assert pj.overdue() == []
    sends = []
    real = server._send_message

    async def counted(*a, **k):
        sends.append(a)
        return await real(*a, **k)
    monkeypatch.setattr(server, "_send_message", counted)
    asyncio.run(server._resume_deliveries())
    asyncio.run(server._resume_deliveries())
    assert len(sends) == 1, "sent once"
    done = pj.get(job)
    assert done["state"] == pj.DELIVERED and done["error"] is None
    [item] = [i for i in conversation_log.work_thread(work)
              if i.carries == done["result"]["inbox"]]
    assert item.id == done["result"]["message"]
    sha = server._file_sha256(Path(doc["rounds"][-1]["package"]["archive"]))
    assert len(package_inbox.with_bytes(sha)) == 1


# -- the same request twice is one package (#211) ------------------------------------------

def test_the_same_request_sent_twice_is_answered_with_the_package_already_asked_for(
        wired, tmp_path, spawned):
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    body = {"handoff": handoff(tmp_path), "project": "jarvis"}
    first = ask(client, agent, body, work=work).json()
    again = ask(client, agent, body, work=work)       # a new report key, the same handoff
    assert again.status_code == 200, again.text
    again = again.json()
    assert (again["job"], again["package"], again["run"]) == (
        first["job"], first["package"], first["run"]), "the existing package and its current run"
    assert again["again"] is True and "again" not in first
    assert spawned == [first["job"]], "no second run started"
    assert [d["package"] for d in pj._jobs([["session", "=", PLAN]])] == [first["package"]]


def test_a_different_handoff_or_place_is_another_package(wired, tmp_path, spawned):
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    work = _start_work(client, agent, folder)
    first = ask(client, agent, {"handoff": handoff(tmp_path)}, work=work).json()
    other_words = ask(client, agent, {"handoff": handoff(tmp_path, purpose="Something else.")},
                      work=work).json()
    general = ask(client, agent, {"handoff": handoff(tmp_path)}).json()
    assert len({first["package"], other_words["package"], general["package"]}) == 3


def test_a_delivered_package_is_finished_so_the_same_words_are_a_new_package(
        wired, tmp_path, spawned):
    server, *_, folder, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    first = ask(client, agent, {"handoff": handoff(tmp_path)}).json()
    pj._change(first["job"], "delivered", lambda d: d.update(state=pj.DELIVERED))
    second = ask(client, agent, {"handoff": handoff(tmp_path)}).json()
    assert second["package"] != first["package"] and "again" not in second


def test_two_of_the_same_request_arriving_at_once_are_one_package(wired, tmp_path, spawned):
    import threading
    server, *_, folder, home = wired
    Agent(home, PLAN).onboarded()
    body = {"handoff": handoff(tmp_path)}
    answers, gate = [], threading.Barrier(6)

    def send():
        gate.wait()
        answers.append(server._accept_package_request(PLAN, "", True, body))
    threads = [threading.Thread(target=send) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({a["package"] for a in answers}) == 1 and len(spawned) == 1


# -- runs take their turn (#211) ----------------------------------------------------------

def test_runs_past_the_limit_queue_and_take_their_turn_oldest_first(tmp_path, spawned,
                                                                    monkeypatch):
    running = {}
    monkeypatch.setattr(pj, "_alive", lambda pid: pid in running.values())
    pids = iter(range(5000, 5100))
    monkeypatch.setattr(pj, "SPAWN", lambda doc: (spawned.append(doc["id"]), running.setdefault(
        doc["id"], next(pids)))[1])
    request = pr.check(handoff(tmp_path))
    docs = [pj.start(pj.accept(request, session=PLAN, general=True)) for _ in range(4)]
    assert spawned == [docs[0]["id"]], "one at a time: the others wait, queued, no process"
    assert [d["id"] for d in pj.waiting_for_a_turn()] == [d["id"] for d in docs[1:]]
    assert pj.overdue() == [] and pj.start_next() == [], "waiting is not Error, and no place is free"
    del running[docs[0]["id"]]                              # the first run's process ends
    assert [d["id"] for d in pj.start_next()] == [docs[1]["id"]], "the oldest waiting goes next"
    assert spawned == [docs[0]["id"], docs[1]["id"]]
    assert pj.RUNS_AT_ONCE == 1


def test_a_process_that_cannot_start_is_in_error_and_the_next_run_goes(tmp_path, monkeypatch):
    calls = []

    def spawn(doc):
        calls.append(doc["id"])
        if len(calls) == 1:
            raise OSError("no such python")
        return 777
    monkeypatch.setattr(pj, "SPAWN", spawn)
    monkeypatch.setattr(pj, "_alive", lambda pid: pid == 777)
    request = pr.check(handoff(tmp_path))
    a = pj.accept(request, session=PLAN, general=True)
    b = pj.accept(request, session=PLAN, general=True)
    started = pj.start_next()
    assert [d["state"] for d in started] == [pj.ERROR, pj.QUEUED]
    assert pj.get(a["id"])["state"] == pj.ERROR and pj.get(b["id"])["pid"] == 777


# -- the sender calls a job off -----------------------------------------------------------

def test_a_sender_cancels_its_own_going_job_and_the_next_run_takes_its_place(
        wired, tmp_path, monkeypatch):
    """A package no longer wanted (Tim decided what it asks elsewhere): its
    sender cancels it. It ends `cancelled`, never in Error, its process
    group is stopped, nothing writes it after, and the next queued run
    starts in its place."""
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    running, stopped = {}, []
    pids = iter(range(6000, 6100))
    monkeypatch.setattr(pj, "_alive", lambda pid: pid in running.values())
    monkeypatch.setattr(pj, "SPAWN", lambda doc: running.setdefault(doc["id"], next(pids)))
    monkeypatch.setattr(pj.os, "killpg", lambda pid, sig: (stopped.append((pid, sig)),
                                                           running.pop(next(
                                                               k for k, v in running.items()
                                                               if v == pid))))
    first = ask(client, agent, {"handoff": handoff(tmp_path)}).json()["job"]
    second = ask(client, agent, {"handoff": handoff(tmp_path, purpose="Another.")}).json()["job"]
    assert pj.get(first)["pid"] == 6000 and not pj.get(second)["pid"], "the second waits its turn"
    other = Agent(home, "other-session-0000").onboarded()
    assert other.post(client, f"{pr.ROUTE}/{first}/cancel", {}).status_code == 403
    r = agent.post(client, f"{pr.ROUTE}/{first}/cancel", {})
    assert r.status_code == 200, r.text
    done = pj.get(first)
    assert done["state"] == pj.CANCELLED and done["pid"] is None
    assert done["cancelled"]["pid"] == 6000 and done["cancelled"]["by"] == f"agent:{PLAN}"
    import signal
    assert stopped == [(6000, signal.SIGTERM)], "its process group stopped"
    assert pj.get(second)["pid"] == 6001, "the next queued run started in its place"
    # Nothing writes it after: a step's last write, an Error or the clock leave it cancelled.
    pj.error(first, "swarm", "It broke.", "tried", "fix")
    pj.ask(first, [{"id": "q1", "question": "Which?"}])
    pj._change(first, "deck done", lambda d: d.update(done=d["done"] + ["deck"]))
    assert pj.get(first)["state"] == pj.CANCELLED and pj.overdue() == []
    assert first not in {d["id"] for d in pj._jobs([["state", "=", pj.ERROR]])}
    again = agent.post(client, f"{pr.ROUTE}/{first}/cancel", {})
    assert again.status_code == 409 and "cancelled" in again.json()["error"]


def test_a_job_waiting_on_its_sender_is_cancelled_and_its_request_may_be_asked_again(
        wired, tmp_path, spawned):
    server, *_, home = wired
    client = TestClient(server.app)
    agent = Agent(home, PLAN).onboarded()
    body = {"handoff": handoff(tmp_path)}
    first = ask(client, agent, body).json()
    pj.ask(first["job"], [{"id": "q1", "question": "Which?"}])
    assert agent.post(client, f"{pr.ROUTE}/{first['job']}/cancel", {}).status_code == 200
    assert pj.get(first["job"])["state"] == pj.CANCELLED
    second = ask(client, agent, body).json()
    assert second["package"] != first["package"] and "again" not in second, \
        "a cancelled package is no longer the one asked for"


def test_make_package_cancel_and_the_tool_ask_jarvis(monkeypatch, capsys):
    from jarvis import agent_mcp, make_package
    asked = []
    monkeypatch.setattr(pr, "cancel", lambda job, *, session: (
        asked.append((job, session)), {"id": job, "state": pj.CANCELLED})[1])
    assert make_package.main(["--cancel", "job-1", "--session", "sess-a"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == pj.CANCELLED
    ok, text, _ = agent_mcp.call("package_cancel", {"job": "job-2", "as_session": "sess-b"})
    assert ok and json.loads(text)["id"] == "job-2"
    assert asked == [("job-1", "sess-a"), ("job-2", "sess-b")]


def test_a_run_started_twice_at_once_has_one_process(tmp_path, spawned, monkeypatch):
    # job-a5923f03a428: the server's look and a rerun's route each started
    # the same run 41 ms apart; two processes raced and the run failed.
    live = set()
    monkeypatch.setattr(pj, "_alive", lambda pid: pid in live)
    pids = iter(range(7197, 7300))

    def spawn(doc):
        pid = next(pids)
        spawned.append(doc["id"])
        live.add(pid)
        return pid
    monkeypatch.setattr(pj, "SPAWN", spawn)
    doc = pj.accept(pr.check(handoff(tmp_path)), session=PLAN, general=True)
    first = pj.start(doc)
    again = pj.start(doc)                        # the stale copy, as a second caller holds it
    assert spawned == [doc["id"]] and again["pid"] == first["pid"], "one process"


def test_a_second_process_for_a_run_leaves_it_to_the_first(tmp_path, spawned, monkeypatch):
    doc = pj.accept(pr.check(handoff(tmp_path)), session=PLAN, general=True)
    pj._change(doc["id"], "taken", lambda d: d.update(state=pj.RUNNING, pid=1))
    assert pj.run(doc["id"]) == 1
    after = pj.get(doc["id"])
    assert (after["state"], after["pid"]) == (pj.RUNNING, 1), "the first process keeps it"
