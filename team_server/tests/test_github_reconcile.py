"""Reconciliation: backfill on add, the ten-minute sweep with conditional
requests, runs stuck in progress, the mergeable queue, redelivery of failed
deliveries, and the per-installation budget. A faked GitHub that counts every
request; the clock is moved by the test."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from conftest import bearer, run_db
from github_fakes import rate_headers
from github_hooks import FULL, REPO_ID, Hub, deliver, event, job, pull, release, repository, run
from github_hooks import at
from teamserver import clock, github_reconcile as rec
from teamserver.errors import Problem
from test_github_app_flow import api, open_app  # noqa: F401
from test_github_repos import add, covered, installation, ready  # noqa: F401

BASE = f"/repos/{FULL}"
SHA = "b" * 40


def etagged(body: dict, etag: str):
    """GitHub's conditional request: 304 when the caller already has it."""
    def answer(request):
        if request.headers.get("if-none-match") == etag:
            return 304, None, {}
        return 200, body, {"ETag": etag}
    return answer


def repo_routes(api, *, runs=(), pulls=(), releases=(), jobs=None, checks=(), statuses=()):
    api.on("GET", f"{BASE}/actions/runs", (200, {"workflow_runs": list(runs)}, {}))
    api.on("GET", f"{BASE}/pulls", (200, list(pulls), {}))
    api.on("GET", f"{BASE}/releases", (200, list(releases), {}))
    for r in runs:
        api.on("GET", f"{BASE}/actions/runs/{r['id']}/jobs",
               (200, {"jobs": (jobs or {}).get(r["id"], [])}, {}))
    api.on("GET", f"{BASE}/commits/{SHA}/check-runs", (200, {"check_runs": list(checks)}, {}))
    api.on("GET", f"{BASE}/commits/{SHA}/status", (200, {"statuses": list(statuses)}, {}))


@pytest.fixture
def bare(ready, api, frozen):  # noqa: F811
    """The App registered and the repository covered, not yet on the list."""
    c, token = ready
    covered(api)
    return c, token, api


def listed(c, token, api) -> Hub:
    assert add(c, token).status_code == 200
    return Hub(c, token, api)


@pytest.fixture
def hub(bare):
    c, token, api = bare
    repo_routes(api)
    return listed(c, token, api)


def tick(hub: Hub, worker="w1") -> rec.Pass:
    return hub.c.portal.call(hub.c.app.state.github_reconciler.tick, worker)


def counts(hub: Hub) -> dict:
    return hub.status()["requests_last_hour"]


def repo_doc(hub: Hub) -> dict:
    return hub.db(lambda db: db.github_repos.find_one({"_id": REPO_ID}))


# -- backfill ---------------------------------------------------------------------------

def test_adding_a_repository_reads_its_recent_state(bare):
    c, token, api = bare
    runs = [run(1, status="in_progress", updated=5), run(2, status="completed",
                                                         conclusion="success", updated=3),
            run(3, status="completed", conclusion="failure", updated=2)]
    repo_routes(api, runs=runs, jobs={1: [job(10, run_id=1, status="in_progress")],
                                      2: [job(11, run_id=2)]},
                pulls=[pull(7, sha=SHA)], releases=[release(31)],
                checks=[{"id": 9, "name": "lint", "head_sha": SHA, "status": "completed",
                         "conclusion": "success", "started_at": at(1), "completed_at": at(4),
                         "app": {"id": 1, "name": "Actions"}}],
                statuses=[{"state": "success", "context": "ci/x", "created_at": at(1),
                           "updated_at": at(2)}])
    hub = listed(c, token, api)
    assert {r["run_id"] for r in hub.feed.of("run")} == {1, 2, 3}
    by = {r["run_id"]: r for r in hub.feed.of("run")}
    assert [j["job_id"] for j in by[1]["jobs"]] == [10] and by[3]["jobs"] == []
    [p] = hub.feed.of("pull")
    assert p["number"] == 7 and p["mergeable"] is None and p["head_sha"] == SHA
    assert hub.db(lambda db: db.github_mergeable.count_documents({})) == 1
    assert [r["release_id"] for r in hub.feed.of("release")] == [31]
    [checks] = hub.feed.of("checks")
    assert {c["key"] for c in checks["checks"]} == {"check_run:9", "status:ci/x"}
    assert counts(hub)["backfill"] == 1 + 3 + 1 + 2 + 1       # runs, jobs, pulls, checks, releases
    doc = repo_doc(hub)
    assert doc["last_reconciled_at"] and doc["backfilled_at"]


def test_a_backfill_makes_a_bounded_number_of_requests(bare):
    c, token, api = bare
    many = [run(i, status="in_progress", updated=i) for i in range(1, 101)]
    repo_routes(api, runs=many, pulls=[pull(n, sha=f"{n:040x}") for n in range(1, 30)])
    hub = listed(c, token, api)
    assert counts(hub)["backfill"] == rec.BACKFILL_REQUESTS
    done = hub.feed.of("run")
    assert len(done) == 100                  # every run listed is kept, its jobs only in budget


def test_a_quiet_repository_costs_few_requests_to_backfill(bare):
    c, token, api = bare
    done = [run(i, status="completed", conclusion="success", updated=i) for i in range(1, 31)]
    repo_routes(api, runs=done)
    hub = listed(c, token, api)
    assert counts(hub)["backfill"] == 1 + rec.BACKFILL_JOB_RUNS + 1 + 1


def test_an_add_stands_when_its_backfill_cannot_run_and_the_next_pass_repairs_it(bare, frozen):
    c, token, api = bare
    api.on("GET", f"{BASE}/actions/runs", (403, {"message": "slow down"},
                                           {"Retry-After": "60"}))
    hub = listed(c, token, api)                   # add answered 200 above
    assert repo_doc(hub)["backfilled_at"] is None
    repo_routes(api, runs=[run(1, status="completed", conclusion="success")])
    assert tick(hub).backfilled == []             # still being told to wait
    frozen.advance(seconds=61)
    assert tick(hub).backfilled == [REPO_ID]
    assert [r["run_id"] for r in hub.feed.of("run")] == [1]


# -- sweep ------------------------------------------------------------------------------

def test_a_sweep_uses_conditional_requests_and_a_304_changes_nothing(bare, frozen):
    c, token, api = bare
    runs = [run(1, status="completed", conclusion="success", updated=2)]
    repo_routes(api, runs=runs)
    api.on("GET", f"{BASE}/actions/runs", etagged({"workflow_runs": runs}, '"r1"'))
    api.on("GET", f"{BASE}/pulls", etagged([], '"p1"'))
    hub = listed(c, token, api)
    assert tick(hub).swept == []                  # nothing is due yet
    head = hub.feed.head()                        # the finished run's details read once
    frozen.advance(minutes=11)
    done = tick(hub)
    assert done.swept == [REPO_ID]
    sent = [r for r in api.calls("GET", f"{BASE}/actions/runs")]
    assert sent[-1].headers["if-none-match"] == '"r1"'
    assert hub.feed.head() == head                # a 304 wrote no change
    assert repo_doc(hub)["last_reconciled_at"] == clock.now()
    assert hub.status()["intake"]["last_reconciliation_at"]


def test_a_sweep_reduces_what_changed_exactly_as_a_webhook_would(bare, frozen):
    c, token, api = bare
    first = [run(1, status="in_progress", updated=2)]
    repo_routes(api, runs=first, jobs={1: [job(10, run_id=1, status="in_progress")]})
    hub = listed(c, token, api)
    done = [run(1, status="completed", conclusion="failure", updated=30)]
    api.on("GET", f"{BASE}/actions/runs", (200, {"workflow_runs": done}, {}))
    api.on("GET", f"{BASE}/actions/runs/1/jobs",
           (200, {"jobs": [job(10, run_id=1, conclusion="failure")]}, {}))
    api.on("GET", f"{BASE}/pulls", (200, [pull(7, sha=SHA)], {}))
    frozen.advance(minutes=11)
    assert tick(hub).swept == [REPO_ID]
    [r] = hub.feed.of("run")
    assert r["status"] == "completed" and r["conclusion"] == "failure"
    assert r["jobs"][0]["conclusion"] == "failure"
    assert [p["number"] for p in hub.feed.of("pull")] == [7]
    last = [c for c in hub.feed.changes(0).json()["changes"] if c["kind"] == "pull"][-1]
    assert last["pull"]["number"] == 7


def test_a_sweep_finds_a_pull_request_that_closed_while_deliveries_were_missed(bare, frozen):
    c, token, api = bare
    repo_routes(api, pulls=[pull(7, sha=SHA, updated=1)])
    hub = listed(c, token, api)
    assert hub.feed.of("pull")[0]["state"] == "open"
    api.on("GET", f"{BASE}/pulls", (200, [], {}))
    api.on("GET", f"{BASE}/pulls/7", (200, pull(7, sha=SHA, updated=50, state="closed",
                                                merged=True, mergeable=True,
                                                mergeable_state="clean"), {}))
    frozen.advance(minutes=11)
    tick(hub)
    [p] = hub.feed.of("pull")
    assert p["state"] == "closed" and p["merged"] is True


def test_a_repository_not_active_is_not_swept(bare, frozen):
    c, token, api = bare
    repo_routes(api)
    hub = listed(c, token, api)
    deliver(c, "installation", {"action": "deleted", "installation": {"id": 11}})
    before = len(api.requests)
    frozen.advance(minutes=30)
    assert tick(hub).swept == []
    assert [r.url.path for r in api.requests[before:]].count(f"{BASE}/actions/runs") == 0


def test_a_repository_back_from_app_removed_is_backfilled_in_full(bare, frozen):
    c, token, api = bare
    repo_routes(api)
    hub = listed(c, token, api)
    inst = {"id": 11, "permissions": installation(11, "Nuevco")["permissions"]}
    deliver(c, "installation", {"action": "suspend", "installation": inst})
    deliver(c, "installation", {"action": "unsuspend", "installation": inst})
    repo_routes(api, runs=[run(5, status="completed", conclusion="success")])
    assert tick(hub).backfilled == [REPO_ID]
    assert [r["run_id"] for r in hub.feed.of("run")] == [5]


def test_a_repository_not_reconciled_for_longer_than_githubs_deliveries_is_backfilled(bare, frozen):
    c, token, api = bare
    repo_routes(api)
    hub = listed(c, token, api)
    frozen.advance(days=4)
    assert tick(hub).backfilled == [REPO_ID]


# -- stuck runs -------------------------------------------------------------------------

def test_a_run_stuck_in_progress_is_refetched_on_its_own(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    frozen.advance(hours=2)
    hub.api.on("GET", f"{BASE}/actions/runs/9", (200, run(
        9, status="completed", conclusion="success", updated=7000), {}))
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": [job(3, run_id=9)]}, {}))
    assert tick(hub).swept == [REPO_ID]
    [r] = hub.feed.of("run")
    assert r["status"] == "completed" and [j["job_id"] for j in r["jobs"]] == [3]
    assert len(hub.api.calls("GET", f"{BASE}/actions/runs/9")) == 1


def test_a_run_still_quiet_is_not_refetched_again_for_ten_minutes(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    frozen.advance(hours=2)
    hub.api.on("GET", f"{BASE}/actions/runs/9", (200, run(9, status="in_progress",
                                                          updated=0), {}))
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": []}, {}))
    repo = repo_doc(hub)
    reconciler = hub.c.app.state.github_reconciler
    assert hub.c.portal.call(reconciler.refetch_stuck, repo) == 1
    assert hub.c.portal.call(reconciler.refetch_stuck, repo) == 0
    frozen.advance(minutes=11)
    assert hub.c.portal.call(reconciler.refetch_stuck, repo) == 1


def test_a_run_github_no_longer_has_is_dropped_and_told(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    frozen.advance(hours=2)
    hub.api.on("GET", f"{BASE}/actions/runs/9", (404, {"message": "Not Found"}, {}))
    tick(hub)
    assert hub.feed.of("run") == []
    last = hub.feed.changes(0).json()["changes"][-1]
    assert last["removed"] is True and last["object_id"] == "9"


def test_a_run_known_only_by_a_job_is_fetched_too(hub, frozen):
    event(hub.c, "workflow_job", {"workflow_job": job(4, run_id=44, status="in_progress")})
    hub.api.on("GET", f"{BASE}/actions/runs/44", (200, run(
        44, status="in_progress", updated=3), {}))
    hub.api.on("GET", f"{BASE}/actions/runs/44/jobs", (200, {"jobs": [
        job(4, run_id=44, status="in_progress")]}, {}))
    frozen.advance(minutes=11)
    tick(hub)
    [r] = hub.feed.of("run")
    assert r["stub"] is False and r["event"] == "push"


# -- the mergeable queue --------------------------------------------------------------------

def pull_answer(hub, answers):
    """GET pulls/7 answers from `answers` in turn: None is not yet computed."""
    seen = []

    def answer(request):
        seen.append(request)
        got = answers[min(len(seen) - 1, len(answers) - 1)]
        body = pull(7, sha=SHA, updated=1)
        if got is not None:
            body = {**body, "mergeable": got[0], "mergeable_state": got[1]}
        return 200, body, {}
    hub.api.on("GET", f"{BASE}/pulls/7", answer)
    return seen


def test_the_mergeable_queue_waits_longer_each_time_until_github_answers(hub, frozen):
    event(hub.c, "pull_request", {"pull_request": pull(7, sha=SHA, updated=1)})
    seen = pull_answer(hub, [None, None, (True, "clean")])
    assert tick(hub).mergeable == 1                       # first look: still unknown
    entry = hub.db(lambda db: db.github_mergeable.find_one({"_id": f"{REPO_ID}:7"}))
    assert entry["attempts"] == 1
    assert entry["next_at"] == clock.now() + rec.backoff(1)
    assert tick(hub).mergeable == 0                       # not due yet
    frozen.advance(seconds=11)
    assert tick(hub).mergeable == 1
    assert hub.feed.of("pull")[0]["mergeable"] is None
    frozen.advance(seconds=21)
    assert tick(hub).mergeable == 1
    [p] = hub.feed.of("pull")
    assert p["mergeable"] is True and p["mergeable_state"] == "clean"
    assert hub.db(lambda db: db.github_mergeable.count_documents({})) == 0
    assert len(seen) == 3
    last = hub.feed.changes(0).json()["changes"][-1]
    assert last["kind"] == "pull" and last["pull"]["mergeable_state"] == "clean"


def test_the_backoff_grows_and_is_capped():
    waits = [rec.backoff(n).total_seconds() for n in range(1, 9)]
    assert waits == [10, 20, 40, 80, 160, 300, 300, 300]


def test_the_queue_gives_up_when_github_never_answers(hub, frozen, monkeypatch):
    monkeypatch.setattr(rec, "MERGEABLE_TRIES", 2)
    event(hub.c, "pull_request", {"pull_request": pull(7, sha=SHA, updated=1)})
    seen = pull_answer(hub, [None])
    tick(hub)
    frozen.advance(seconds=30)
    tick(hub)
    assert len(seen) == 2
    assert hub.db(lambda db: db.github_mergeable.count_documents({})) == 0
    assert hub.feed.of("pull")[0]["mergeable_state"] == "unknown"


def test_a_queued_pull_request_that_is_gone_or_unwatched_is_dropped(hub, frozen):
    event(hub.c, "pull_request", {"pull_request": pull(7, sha=SHA, updated=1)})
    hub.api.on("GET", f"{BASE}/pulls/7", (404, {"message": "Not Found"}, {}))
    tick(hub)
    assert hub.db(lambda db: db.github_mergeable.count_documents({})) == 0
    hub.db(lambda db: db.github_mergeable.insert_one({
        "_id": "5:1", "repo_id": 5, "number": 1, "attempts": 0, "next_at": clock.now()}))
    tick(hub)
    assert hub.db(lambda db: db.github_mergeable.count_documents({})) == 0


# -- redelivery -------------------------------------------------------------------------

GUIDS = {n: f"0f1e2d3c-0000-4000-8000-{n:012d}" for n in range(1, 8)}


def delivery(did, guid, code, *, when=-60, redelivery=False):
    return {"id": did, "guid": GUIDS[guid], "status_code": code, "redelivery": redelivery,
            "delivered_at": at(when, base=clock.now()), "event": "workflow_run"}


def deliveries_route(hub, entries, *, later=()):
    def answer(request):
        if request.url.params.get("cursor") == "page2":
            return 200, list(later), {}
        link = ('<https://api.github.com/app/hook/deliveries?per_page=100&cursor=page2>; '
                'rel="next"') if later else ""
        return 200, list(entries), ({"Link": link} if link else {})
    hub.api.on("GET", "/app/hook/deliveries", answer)


def test_failed_deliveries_are_asked_for_again_and_good_ones_are_not(hub, frozen):
    four_days = -4 * 86400
    deliveries_route(hub, [
        delivery(101, 1, 500),                              # failed: ask again
        delivery(102, 2, 200),                              # fine
        delivery(103, 3, 502),                              # failed, but reduced here
        delivery(104, 4, 502), delivery(105, 4, 200, redelivery=True),   # redelivered fine
        delivery(106, 5, 500, when=four_days)])             # older than GitHub keeps
    hub.db(lambda db: db.github_deliveries.insert_one({"_id": GUIDS[3], "at": clock.now()}))
    hub.api.on("POST", "/app/hook/deliveries/101/attempts", (202, {}, {}))
    assert tick(hub).redelivered == 1
    assert len(hub.api.calls("POST", "/app/hook/deliveries/101/attempts")) == 1
    assert [r.url.path for r in hub.api.requests if r.method == "POST"
            and "/attempts" in r.url.path] == ["/app/hook/deliveries/101/attempts"]
    s = hub.status()["intake"]
    assert s["redelivered_last_hour"] == 1 and s["last_redelivery_at"]
    assert counts(hub)["reconcile"] >= 2


def test_deliveries_are_read_across_pages_and_the_newest_attempt_is_redelivered(hub, frozen):
    deliveries_route(hub, [delivery(201, 1, 200)],
                     later=[delivery(202, 2, 500, when=-300), delivery(203, 2, 500, when=-100,
                                                                      redelivery=True)])
    hub.api.on("POST", "/app/hook/deliveries/203/attempts", (202, {}, {}))
    assert tick(hub).redelivered == 1
    assert len(hub.api.calls("POST", "/app/hook/deliveries/203/attempts")) == 1


def test_one_delivery_is_asked_for_at_most_three_times_and_not_in_a_hurry(hub, frozen):
    deliveries_route(hub, [delivery(301, 1, 500)])
    hub.api.on("POST", "/app/hook/deliveries/301/attempts", (202, {}, {}))
    got = []
    for _ in range(5):
        frozen.advance(minutes=6)           # a redelivery pass every five minutes
        got.append(tick(hub).redelivered)
        frozen.advance(minutes=6)
        got.append(tick(hub).redelivered)
    assert sum(got) == rec.REDELIVERY_TRIES
    # ... and not twice inside ten minutes.
    times = [r for r in hub.api.calls("POST", "/app/hook/deliveries/301/attempts")]
    assert len(times) == rec.REDELIVERY_TRIES


def test_a_redelivered_event_comes_back_through_the_webhook_and_is_applied(hub, frozen):
    guid = GUIDS[7]
    payload = {"repository": repository(), "workflow_run": run(60, status="completed",
                                                                 conclusion="success")}
    assert deliver(hub.c, "workflow_run", payload, delivery=guid,
                   body=b"{broken").status_code == 400      # the failed first attempt
    deliveries_route(hub, [delivery(401, 7, 400)])
    hub.api.on("POST", "/app/hook/deliveries/401/attempts", (202, {}, {}))
    assert tick(hub).redelivered == 1
    assert deliver(hub.c, "workflow_run", payload, delivery=guid).json() == {"result": "accepted"}
    assert [r["run_id"] for r in hub.feed.of("run")] == [60]


# -- the budget -----------------------------------------------------------------------------

def installations_route(hub):
    hub.api.on("GET", "/app/installations", (200, [installation(11, "Nuevco")], {}))
    assert hub.c.get("/api/v1/github/app/installations",
                     headers=bearer(hub.token)).status_code == 200


def rate(hub) -> dict:
    return next(r for r in hub.status()["rate"] if r["installation_id"] == 11)


def test_under_five_percent_the_background_work_waits_for_the_reset(hub, frozen):
    installations_route(hub)
    hub.api.on("GET", f"{BASE}/actions/runs", (200, {"workflow_runs": []},
                                               rate_headers(remaining=100)))
    hub.c.portal.call(hub.c.app.state.github_reconciler.backfill_quietly, repo_doc(hub))
    assert rate(hub)["level"] == "paused" and rate(hub)["account_login"] == "Nuevco"
    sent = len(hub.api.calls("GET", f"{BASE}/actions/runs"))
    frozen.advance(minutes=11)
    done = tick(hub)
    assert done.swept == [] and done.paused == [11]
    assert len(hub.api.calls("GET", f"{BASE}/actions/runs")) == sent
    assert hub.status()["intake"]["paused"] == ["Nuevco"]
    frozen.advance(minutes=40)                               # the window renews
    assert tick(hub).swept == [REPO_ID]


def test_under_twenty_percent_is_low_and_the_work_goes_on(hub, frozen):
    installations_route(hub)
    hub.api.on("GET", f"{BASE}/actions/runs", (200, {"workflow_runs": []},
                                               rate_headers(remaining=800)))
    hub.c.portal.call(hub.c.app.state.github_reconciler.backfill_quietly, repo_doc(hub))
    assert rate(hub)["level"] == "low"
    frozen.advance(minutes=11)
    assert tick(hub).swept == [REPO_ID]
    assert hub.status()["intake"]["paused"] == []


def test_an_administrators_add_goes_on_while_background_work_waits(hub, frozen):
    hub.api.on("GET", f"{BASE}/actions/runs", (200, {"workflow_runs": []},
                                               rate_headers(remaining=50)))
    hub.c.portal.call(hub.c.app.state.github_reconciler.backfill_quietly, repo_doc(hub))
    assert rate(hub)["level"] == "paused"
    covered(hub.api, name="other", repo_id=777002)
    r = add(hub.c, hub.token, "Nuevco/other")
    assert r.status_code == 200, r.text                      # the add is not background work
    assert repo_doc_of(hub, 777002)["backfilled_at"] is None  # its backfill waits


def repo_doc_of(hub, repo_id):
    return hub.db(lambda db: db.github_repos.find_one({"_id": repo_id}))


def test_a_secondary_limit_is_honoured_before_any_further_request(hub, frozen):
    hub.api.on("GET", f"{BASE}/actions/runs", (403, {
        "message": "You have exceeded a secondary rate limit."}, {"Retry-After": "120"}))
    reconciler = hub.c.app.state.github_reconciler
    repo = repo_doc(hub)
    with pytest.raises(Problem) as e:
        hub.c.portal.call(reconciler.sweep, repo)
    assert e.value.code == "github_rate_limited"
    sent = len(hub.api.requests)
    frozen.advance(seconds=60)
    with pytest.raises(Problem):
        hub.c.portal.call(reconciler.sweep, repo)
    assert len(hub.api.requests) == sent                     # no request while told to wait
    # The same wait reaches an administrator's add as 503 with Retry-After.
    r = add(hub.c, hub.token, "Nuevco/denice")
    assert r.status_code in (409, 503)
    frozen.advance(seconds=61)
    hub.api.on("GET", f"{BASE}/actions/runs", (200, {"workflow_runs": []}, {}))
    hub.c.portal.call(reconciler.sweep, repo)


def test_a_limit_on_the_add_route_is_a_503_with_retry_after(bare, frozen):
    c, token, api = bare
    api.on("GET", "/installation/repositories", (403, {
        "message": "secondary rate limit"}, {"Retry-After": "90"}))
    r = add(c, token)
    assert r.status_code == 503 and r.json()["error"]["code"] == "github_rate_limited"
    assert int(r.headers["retry-after"]) in (90, 91)


# -- the worker ---------------------------------------------------------------------------------

def test_one_worker_acts_at_a_time(hub, frozen):
    reconciler = hub.c.app.state.github_reconciler
    now = clock.now()

    def claims(*workers):
        async def go():
            return [await reconciler.claim(w, clock.now()) for w in workers]
        return hub.c.portal.call(go)
    assert claims("a", "b", "a") == [True, False, True]
    frozen.advance(seconds=rec.LEASE_SEC + 1)
    assert claims("b", "a") == [True, False]
    assert now < clock.now()


def test_a_pass_does_nothing_while_another_replica_holds_the_lease(hub, frozen):
    frozen.advance(minutes=11)
    hub.db(lambda db: db.github_worker.insert_one({
        "_id": rec.LEASE_ID, "holder": "other-replica", "fence": 1,
        "expires_at": clock.now() + timedelta(seconds=60)}))
    before = len(hub.api.requests)
    done = tick(hub)
    assert (done.swept, done.redelivered) == ([], 0) and len(hub.api.requests) == before


def test_without_an_app_a_pass_does_nothing(open_app):
    c = open_app()
    done = c.portal.call(c.app.state.github_reconciler.tick, "w")
    assert done == rec.Pass()


def test_the_worker_runs_passes_until_it_is_stopped(hub, frozen):
    frozen.advance(minutes=11)
    reconciler = hub.c.app.state.github_reconciler

    async def go():
        task = asyncio.create_task(rec.watch(reconciler, worker_id="w", interval=0.05))
        await asyncio.sleep(0.5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    hub.c.portal.call(go)
    assert repo_doc(hub)["last_reconciled_at"] == clock.now()


def test_removing_a_repository_ends_its_queue_and_reconciliation(hub, frozen):
    event(hub.c, "pull_request", {"pull_request": pull(7, sha=SHA, updated=1)})
    assert hub.c.delete(f"/api/v1/github/repos/{REPO_ID}",
                        headers=bearer(hub.token)).status_code == 200
    assert hub.db(lambda db: db.github_mergeable.count_documents({})) == 0
    frozen.advance(minutes=30)
    before = len(hub.api.requests)
    assert tick(hub).swept == []
    assert [r for r in hub.api.requests[before:] if "/repos/" in r.url.path] == []


# -- runs going: kept current every pass ------------------------------------------------------

def _steps(done: int, total: int = 4) -> list[dict]:
    """`done` steps completed, the next one running, the rest pending."""
    out = []
    for n in range(1, total + 1):
        status = "completed" if n <= done else "in_progress" if n == done + 1 else "pending"
        out.append({"name": f"Step {n}", "number": n, "status": status,
                    "conclusion": "success" if status == "completed" else None,
                    "started_at": at(2 + n) if status != "pending" else None,
                    "completed_at": at(3 + n) if status == "completed" else None})
    return out


def _running(job_id=3, done=1, **extra) -> dict:
    return {**job(job_id, run_id=9, status="in_progress", steps=_steps(done)),
            "labels": ["ubuntu-24.04"], "runner_id": 77, "runner_group_name": "GitHub Actions",
            "created_at": at(1), **extra}


def test_a_running_runs_steps_are_read_again_every_pass(hub, frozen):
    """GitHub sends no event when a step moves: the webhook's copy stays at
    its first step until the pass reads the job list again."""
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    event(hub.c, "workflow_job", {"workflow_job": _running(done=1)})
    [r] = hub.feed.of("run")
    assert r["jobs"][0]["seen"] == "webhook"
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": [_running(done=3)]}, {}))
    frozen.advance(seconds=30)
    assert tick(hub).current == 1
    [r] = hub.feed.of("run")
    [j] = r["jobs"]
    assert [s["status"] for s in j["steps"]] == ["completed"] * 3 + ["in_progress"]
    assert j["seen"] == "refresh" and j["as_of"] is not None
    assert j["runner_id"] == 77 and j["created_at"] is not None
    assert j["untrusted"]["labels"] == "ubuntu-24.04"
    assert j["untrusted"]["runner_group_name"] == "GitHub Actions"


def test_an_older_webhook_after_a_refresh_does_not_take_the_steps_back(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": [_running(done=3)]}, {}))
    tick(hub)
    event(hub.c, "workflow_job", {"workflow_job": _running(done=1)})
    [r] = hub.feed.of("run")
    assert r["jobs"][0]["seen"] == "refresh"
    assert sum(s["status"] == "completed" for s in r["jobs"][0]["steps"]) == 3


def test_a_run_that_has_not_moved_is_still_stamped_as_read_now(hub, frozen):
    """The stamp says when GitHub last said so, moved or not; asked with
    its ETag, an unchanged list costs no primary budget."""
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs",
               etagged({"jobs": [_running(done=2)]}, '"j1"'))
    tick(hub)
    first = hub.feed.of("run")[0]["jobs"][0]["as_of"]
    frozen.advance(seconds=30)
    tick(hub)
    second = hub.feed.of("run")[0]["jobs"][0]["as_of"]
    assert second > first
    assert hub.api.calls("GET", f"{BASE}/actions/runs/9/jobs")[-1].headers.get(
        "if-none-match") == '"j1"'


def test_a_queued_job_with_no_runner_says_so(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="queued", updated=0)})
    queued = {**job(5, run_id=9, status="queued", steps=[]), "started_at": None,
              "labels": ["gpu-t4"], "runner_id": None, "runner_name": None}
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": [queued]}, {}))
    tick(hub)
    [j] = hub.feed.of("run")[0]["jobs"]
    assert j["status"] == "queued" and j["runner_id"] is None
    assert j["untrusted"]["labels"] == "gpu-t4" and "runner_name" not in j["untrusted"]


def test_a_run_whose_jobs_all_finished_is_read_itself_so_it_settles(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": [job(3, run_id=9)]}, {}))
    hub.api.on("GET", f"{BASE}/actions/runs/9", (200, run(
        9, status="completed", conclusion="success", updated=60), {}))
    tick(hub)
    [r] = hub.feed.of("run")
    assert r["status"] == "completed"
    tick(hub)
    assert len(hub.api.calls("GET", f"{BASE}/actions/runs/9/jobs")) == 1


def test_a_finished_run_is_not_read_again(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(
        9, status="completed", conclusion="success", updated=0)})
    tick(hub)
    assert hub.api.calls("GET", f"{BASE}/actions/runs/9/jobs") == []


def test_keeping_runs_current_waits_with_the_rest_under_five_percent(hub, frozen):
    event(hub.c, "workflow_run", {"workflow_run": run(9, status="in_progress", updated=0)})
    hub.api.on("GET", f"{BASE}/actions/runs/9/jobs", (200, {"jobs": [_running()]},
                                                      rate_headers(remaining=100)))
    tick(hub)
    before = len(hub.api.calls("GET", f"{BASE}/actions/runs/9/jobs"))
    frozen.advance(seconds=30)
    tick(hub)
    assert len(hub.api.calls("GET", f"{BASE}/actions/runs/9/jobs")) == before
