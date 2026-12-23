"""What the team server reads of finished jobs and runs (github_details,
issue #221): each finished job's log once, what it says (caches, errors, the
failed step's last lines), a failed job's annotations, a finished run's
artifacts and run time, a waiting run's approvals, the repository's caches,
earlier attempts, the log route, and the kept logs evicted least recently
used. GitHub is faked; the clock is moved by the test."""
from __future__ import annotations

import httpx2
import pytest

from github_hooks import REPO_ID, event, job, run
from github_hooks import at
from teamserver import github_details as details
from test_github_reconcile import BASE, bare, counts, hub, repo_doc, repo_routes, tick  # noqa: F401
from test_github_app_flow import api, open_app  # noqa: F401
from test_github_repos import add, covered, installation, ready  # noqa: F401

def log_text() -> str:
    """The log, stamped from the clock now (as the jobs are)."""
    return "\n".join([
        f"{at(2)} ##[group]Run actions/cache@v4",
        f"{at(2)} Cache restored from key: deps-linux-abc",
        f"{at(3)} Cache not found for input keys: media-linux-def",
        f"{at(4)} building with token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        f"{at(5)} error: No CEF ELF found under payload/",
        f"{at(5)} ##[error]Process completed with exit code 2.",
        f"{at(8)} Cache saved with key: deps-linux-abc2",
    ])


def _failed_job(job_id=10, run_id=1):
    steps = [{"name": "Set up job", "number": 1, "status": "completed", "conclusion": "success",
              "started_at": at(1), "completed_at": at(2)},
             {"name": "Build", "number": 2, "status": "completed", "conclusion": "failure",
              "started_at": at(3), "completed_at": at(5)}]
    return {**job(job_id, run_id=run_id, conclusion="failure", steps=steps), "runner_id": 5}


def _log_routes(api, job_id=10, text=None):
    text = text or log_text()
    api.on("GET", f"{BASE}/actions/jobs/{job_id}/logs",
           (302, None, {"Location": f"https://blob.example/logs/{job_id}"}))
    api.on("GET", f"/logs/{job_id}", httpx2.Response(200, content=text.encode()))


def _finished(hub, jobs):
    event(hub.c, "workflow_run", {"workflow_run": run(
        1, status="completed", conclusion="failure", updated=10)})
    hub.api.on("GET", f"{BASE}/actions/runs/1/jobs", (200, {"jobs": jobs}, {}))
    for j in jobs:
        event(hub.c, "workflow_job", {"workflow_job": j})


# -- what a log says -----------------------------------------------------------------------

def test_a_log_says_its_cache_uses_errors_and_the_failed_steps_last_lines():
    from teamserver import github_reduce as reduce
    job_doc = reduce.read_job(_failed_job())
    found = details.facts(details.redact(log_text()), job_doc)
    assert [(c["outcome"], c["untrusted"]["key"]) for c in found["caches"]] == [
        ("hit", "deps-linux-abc"), ("miss", "media-linux-def"), ("saved", "deps-linux-abc2")]
    assert found["untrusted"]["errors"] == "Process completed with exit code 2."
    tail = found["untrusted"]["failed_tail"]
    assert tail.startswith("step 2:") and "No CEF ELF" in tail and "Cache saved" not in tail
    assert "ghp_" not in tail and "***" in tail


def test_secrets_github_did_not_mask_are_masked():
    text = ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz123 and AKIAABCDEFGHIJKLMNOP "
            "and sk-ant-abcdefghijklmnopqrstuvwx")
    assert details.redact(text).count("***") == 3


# -- read once by the pass ---------------------------------------------------------------

def test_a_finished_jobs_log_is_read_once_and_what_it_says_is_on_the_job(hub, frozen):
    _finished(hub, [_failed_job()])
    _log_routes(hub.api)
    hub.api.on("GET", f"{BASE}/check-runs/10/annotations", (200, [
        {"path": "build.sh", "start_line": 7, "end_line": 7, "annotation_level": "failure",
         "message": "No CEF ELF found under payload/"}], {}))
    assert tick(hub).details >= 1
    [r] = hub.feed.of("run")
    log = r["jobs"][0]["log"]
    assert log["state"] == "read" and log["lines"] == 7
    assert [c["outcome"] for c in log["caches"]] == ["hit", "miss", "saved"]
    assert log["annotations"][0]["start_line"] == 7
    assert log["annotations"][0]["untrusted"]["path"] == "build.sh"
    tick(hub)
    assert len(hub.api.calls("GET", f"{BASE}/actions/jobs/10/logs")) == 1


def test_a_job_github_has_no_log_for_is_marked_and_not_asked_again(hub, frozen):
    _finished(hub, [{**job(11, run_id=1), "runner_id": None}])
    tick(hub)
    [r] = hub.feed.of("run")
    assert r["jobs"][0]["log"]["state"] == "unavailable"
    tick(hub)
    assert len(hub.api.calls("GET", f"{BASE}/actions/jobs/11/logs")) == 1


def test_a_skipped_job_is_not_read(hub, frozen):
    _finished(hub, [{**job(12, run_id=1, conclusion="skipped"), "steps": []}])
    tick(hub)
    assert hub.api.calls("GET", f"{BASE}/actions/jobs/12/logs") == []


def test_a_finished_runs_artifacts_and_run_time_are_read_once(hub, frozen):
    _finished(hub, [job(13, run_id=1)])
    hub.api.on("GET", f"{BASE}/actions/runs/1/artifacts", (200, {"artifacts": [
        {"id": 900, "name": "proof", "size_in_bytes": 1234, "expired": False,
         "expires_at": at(3600)}]}, {}))
    hub.api.on("GET", f"{BASE}/actions/runs/1/timing", (200, {"run_duration_ms": 61000}, {}))
    tick(hub)
    [r] = hub.feed.of("run")
    assert r["duration_ms"] == 61000
    assert r["artifacts"][0]["artifact_id"] == 900 and r["artifacts"][0]["untrusted"]["name"] == "proof"
    tick(hub)
    assert len(hub.api.calls("GET", f"{BASE}/actions/runs/1/artifacts")) == 1


def test_a_waiting_run_says_what_approval_it_waits_on(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(2, status="waiting", updated=1)})
    hub.api.on("GET", f"{BASE}/actions/runs/2/jobs", (200, {"jobs": []}, {}))
    hub.api.on("GET", f"{BASE}/actions/runs/2/pending_deployments", (200, [
        {"environment": {"id": 4, "name": "production"}, "wait_timer": 5,
         "wait_timer_started_at": at(1)}], {}))
    tick(hub)
    [r] = hub.feed.of("run")
    assert r["approvals"][0]["environment_id"] == 4
    assert r["approvals"][0]["untrusted"]["environment"] == "production"


def test_the_sweep_reads_the_repositorys_caches(hub, frozen):
    hub.api.on("GET", f"{BASE}/actions/cache/usage", (200, {
        "active_caches_size_in_bytes": 10_639_626_775, "active_caches_count": 14}, {}))
    hub.api.on("GET", f"{BASE}/actions/caches", (200, {"actions_caches": [
        {"key": "rust-tools-Linux", "ref": "refs/heads/main", "size_in_bytes": 1_020_334_780,
         "last_accessed_at": at(10), "created_at": at(5)}]}, {}))
    hub.api.on("GET", f"{BASE}/actions/cache/storage-limit", (200, {"max_cache_size_gb": 10}, {}))
    hub.api.on("GET", f"{BASE}/actions/cache/retention-limit",
               (200, {"max_cache_retention_days": 7}, {}))
    frozen.advance(minutes=11)
    tick(hub)
    [repo] = hub.feed.of("repo")
    assert repo["cache_bytes"] == 10_639_626_775 and repo["cache_count"] == 14
    assert repo["cache_limit_gb"] == 10 and repo["cache_retention_days"] == 7
    assert repo["caches"][0]["untrusted"]["key"] == "rust-tools-Linux"
    head = hub.feed.head()
    frozen.advance(minutes=11)
    tick(hub)
    assert [c for c in hub.feed.changes(head).json()["changes"] if c["kind"] == "repo"] == []


def test_a_refused_cache_read_still_leaves_the_repository_swept(hub, frozen):
    """The App may not hold what the cache limits need: a refusal there left
    the sweep unfinished, so the repository was swept again every pass and
    nothing marked it swept."""
    hub.api.on("GET", f"{BASE}/actions/cache/usage", (200, {
        "active_caches_size_in_bytes": 5, "active_caches_count": 1}, {}))
    hub.api.on("GET", f"{BASE}/actions/caches", (200, {"actions_caches": []}, {}))
    hub.api.on("GET", f"{BASE}/actions/cache/storage-limit",
               (403, {"message": "Resource not accessible by integration"}, {}))
    hub.api.on("GET", f"{BASE}/actions/cache/retention-limit",
               (403, {"message": "Resource not accessible by integration"}, {}))
    frozen.advance(minutes=11)
    before = repo_doc(hub)["last_reconciled_at"]
    tick(hub)
    repo = repo_doc(hub)
    assert repo["last_reconciled_at"] > before
    assert repo["cache_bytes"] == 5 and repo["cache_limit_gb"] is None
    swept = counts(hub).get("reconcile", 0)
    tick(hub)
    assert counts(hub).get("reconcile", 0) == swept, "not swept again at once"


def test_a_new_attempt_keeps_the_earlier_attempts_jobs(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(3, status="completed",
                                                       conclusion="failure", updated=1)})
    event(hub.c, "workflow_job", {"workflow_job": job(20, run_id=3, conclusion="failure")})
    event(hub.c, "workflow_run", {"workflow_run": run(3, status="in_progress", attempt=2,
                                                       updated=50)})
    hub.api.on("GET", f"{BASE}/actions/runs/3/jobs", (200, {"jobs": [
        job(21, run_id=3, attempt=2, status="in_progress")]}, {}))
    tick(hub)
    [r] = hub.feed.of("run")
    assert [j["job_id"] for j in r["jobs"]] == [21]
    assert r["attempts"][0]["attempt"] == 1
    assert r["attempts"][0]["jobs"][0]["job_id"] == 20
    assert r["attempts"][0]["jobs"][0]["conclusion"] == "failure"


# -- the log route ---------------------------------------------------------------------------

def _log_page(hub, job_id, **params):
    return hub.feed.get(f"/api/v1/github/repos/{REPO_ID}/jobs/{job_id}/log", **params)


def test_the_log_route_pages_a_kept_log_without_asking_github_again(hub, frozen):
    _finished(hub, [_failed_job()])
    _log_routes(hub.api)
    tick(hub)
    r = _log_page(hub, 10, start=3, count=2)
    assert r.status_code == 200
    page = r.json()
    assert page["total_lines"] == 7 and page["start"] == 3 and page["more"] is True
    assert "No CEF ELF" in page["lines"][1] and "ghp_" not in page["lines"][0]
    assert len(hub.api.calls("GET", f"{BASE}/actions/jobs/10/logs")) == 1


def test_an_evicted_log_is_read_from_github_again(hub, frozen, monkeypatch):
    _finished(hub, [_failed_job()])
    _log_routes(hub.api)
    tick(hub)
    hub.db(lambda db: db.github_logs.delete_many({}))
    assert _log_page(hub, 10).status_code == 200
    assert len(hub.api.calls("GET", f"{BASE}/actions/jobs/10/logs")) == 2


def test_a_running_jobs_log_is_refused_and_an_unknown_job_is_not_found(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(4, status="in_progress", updated=1)})
    event(hub.c, "workflow_job", {"workflow_job": job(30, run_id=4, status="in_progress")})
    hub.api.on("GET", f"{BASE}/actions/runs/4/jobs", (200, {"jobs": [
        job(30, run_id=4, status="in_progress")]}, {}))
    r = _log_page(hub, 30)
    assert r.status_code == 409 and r.json()["error"]["code"] == "job_running"
    assert _log_page(hub, 999).status_code == 404


# -- the kept logs: least recently used goes first ------------------------------------------

def test_logs_are_evicted_least_recently_used_when_over_the_cap(hub, frozen, monkeypatch):
    jobs = [_failed_job(40, 1), _failed_job(41, 1), _failed_job(42, 1)]
    _finished(hub, jobs)
    for j in jobs:
        _log_routes(hub.api, j["id"])
    tick(hub)
    kept = hub.db(lambda db: db.github_logs.count_documents({}))
    assert kept == 3
    frozen.advance(seconds=5)
    assert _log_page(hub, 40).status_code == 200          # used: now the newest
    monkeypatch.setattr(details, "LOG_CACHE_MAX_BYTES", 2 * len(log_text().encode()))
    hub.c.portal.call(hub.c.app.state.github_reconciler.details.logs.evict)
    ids = sorted(d["_id"] for d in hub.db(lambda db: db.github_logs.find({}).to_list(None)))
    assert 40 in ids and len(ids) == 2


def test_logs_unused_for_seven_days_are_evicted(hub, frozen):
    _finished(hub, [_failed_job()])
    _log_routes(hub.api)
    tick(hub)
    frozen.advance(days=8)
    hub.c.portal.call(hub.c.app.state.github_reconciler.details.logs.evict)
    assert hub.db(lambda db: db.github_logs.count_documents({})) == 0


def test_logs_give_way_least_recently_used_while_the_drive_is_short(hub, frozen, monkeypatch):
    jobs = [_failed_job(50, 1), _failed_job(51, 1)]
    _finished(hub, jobs)
    for j in jobs:
        _log_routes(hub.api, j["id"])
    tick(hub)
    frozen.advance(seconds=5)
    assert _log_page(hub, 50).status_code == 200
    short = iter([True, False])

    async def drive_short(self):
        return next(short, False)
    monkeypatch.setattr(details.LogStore, "_drive_short", drive_short)
    assert hub.c.portal.call(hub.c.app.state.github_reconciler.details.logs.evict) == 1
    ids = [d["_id"] for d in hub.db(lambda db: db.github_logs.find({}).to_list(None))]
    assert ids == [50]


def test_find_gives_the_lines_holding_the_words_with_the_lines_around_them():
    lines = [f"line {i}" for i in range(100)]
    lines[40] = "##[error]No CEF ELF found"
    lines[44] = "another ERROR here"
    out = details.found(lines, "error", start=0, count=200)
    assert out["matches"] == 2 and out["more"] is False
    assert out["numbers"] == list(range(35, 50)), "windows joined where they touch"
    assert out["lines"][5] == "##[error]No CEF ELF found"
    small = details.found(lines, "error", start=0, count=11)
    assert small["numbers"] == list(range(35, 46)) and small["more"] is True
    assert small["next_start"] == 44
    assert details.found(lines, "error", start=45, count=200)["matches"] == 0


def test_the_log_route_finds_lines(hub, frozen):
    _finished(hub, [_failed_job()])
    _log_routes(hub.api)
    tick(hub)
    r = _log_page(hub, 10, find="no cef elf")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matches"] == 1 and len(body["numbers"]) == len(body["lines"])
    assert any("No CEF ELF" in line for line in body["lines"])
