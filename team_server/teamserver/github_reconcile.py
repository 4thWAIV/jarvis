"""Reconciliation: the state repaired when a webhook was missed, and what a
webhook cannot carry.

Six jobs, all through the App and never the administrator's own GitHub
account, all counted against the installation's own budget:

1. Redelivery. At start and every five minutes, the App's recent deliveries
   (`GET /app/hook/deliveries`) are read and GitHub is asked to deliver again
   (`POST /app/hook/deliveries/{id}/attempts`) any that never got a 2xx. A
   redelivery comes back through the webhook route, so it passes the same
   signature and duplicate checks.
2. Sweep. Every ten minutes, per active repository, conditional requests for
   the newest runs and the open pull requests. A 304 changes nothing; a change
   is reduced exactly as a webhook would be. A run that has not moved for an
   hour is refetched on its own.
3. Backfill. When a repository is added, comes back from `app_removed`, or has
   not been reconciled for longer than GitHub keeps deliveries: its recent
   runs, open pull requests and latest releases, in a bounded number of
   requests.
4. The mergeable queue. GitHub works out a pull request's mergeable state after
   the event, so the webhook only queues the pull request; this drains the
   queue with a growing wait until GitHub answers.
5. Runs going. Every pass (30 s), each run not complete has its jobs read
   again (`keep_current`), since GitHub sends no event when a step moves;
   the copy says when it was read (`as_of`, `seen` refresh). A list read
   before is asked for with its ETag, so a run that has not moved costs no
   primary budget.
6. What GitHub keeps about finished jobs and runs (`github_details`): each
   finished job's log once, a finished run's artifacts and run time, a
   waiting run's approvals, and each sweep the repository's caches.

Under 20 percent of an installation's budget the status says so; under 5
percent its background work (sweep, backfill, mergeable) waits for the reset,
while an administrator's own requests continue (`github_app.BACKGROUND`). A
pass runs under a lease so one replica acts at a time; the reducers are
idempotent by stamp, so a pass that overlaps another changes nothing twice.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from teamserver import clock, github_reduce as reduce
from teamserver.github_details import Details
from teamserver.errors import Problem
from teamserver.github_app import Answer
from teamserver.github_intake import GithubIntake

log = logging.getLogger("teamserver.github_reconcile")
TICK_SEC = 30
LEASE_ID = "reconcile"
LEASE_SEC = 120
REDELIVER_EVERY = timedelta(minutes=5)
SWEEP_EVERY = timedelta(minutes=10)
PRUNE_EVERY = timedelta(hours=1)
GITHUB_KEEPS_DELIVERIES = timedelta(days=3)
STUCK_AFTER = timedelta(hours=1)
REFETCH_AGAIN_AFTER = timedelta(minutes=10)
REDELIVERY_PAGES = 3
REDELIVERIES_PER_PASS = 50
REDELIVERY_TRIES = 3                      # one delivery, asked for again at most this often
REDELIVERY_SPACING = timedelta(minutes=10)
RUNS_PER_PAGE = 30
BACKFILL_REQUESTS = 40                    # at most, for one repository
BACKFILL_JOB_RUNS = 10
BACKFILL_HEADS = 10
SWEEP_JOB_RUNS = 20
ACTIVE_RUNS_MAX = 20                      # runs kept current each pass, per repository
STRAY_PULLS = 10                          # open here, missing from GitHub's open list
MERGEABLE_BATCH = 20
MERGEABLE_TRIES = 8
MERGEABLE_BACKOFF_SEC = 5
MERGEABLE_BACKOFF_MAX_SEC = 300
_NEXT = re.compile(r'<[^>]*[?&]cursor=([^&>]+)[^>]*>\s*;\s*rel="next"')


@dataclass
class Pass:
    """What one pass did, for the log and for tests."""
    redelivered: int = 0
    swept: list[int] = field(default_factory=list)
    backfilled: list[int] = field(default_factory=list)
    mergeable: int = 0
    paused: list[int] = field(default_factory=list)      # installations skipped for their budget
    current: int = 0                                     # runs going whose jobs were read again
    details: int = 0                                     # finished jobs and runs read (github_details)


class Budget:
    """A cap on the requests one backfill may make."""

    def __init__(self, n: int):
        self.left = n

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(MERGEABLE_BACKOFF_MAX_SEC,
                                 MERGEABLE_BACKOFF_SEC * 2 ** attempts))


def _items(answer: Answer, key: Optional[str] = None) -> list:
    data = answer.data
    if key is not None:
        data = data.get(key) if isinstance(data, dict) else None
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


class Reconciler:
    def __init__(self, intake: GithubIntake):
        self.intake = intake
        self.app = intake.app
        self._pruned_at: Optional[datetime] = None
        self.details = Details(intake)

    @property
    def db(self):
        return self.intake.db

    @property
    def state(self):
        return self.intake.state

    async def _get(self, repo: dict, path: str, purpose: str,
                   params: Optional[dict] = None) -> Answer:
        return await self.app.client.request(
            repo["installation_id"], "GET", f"/repos/{repo['full_name']}{path}",
            purpose=purpose, params=params)

    # -- shared readers ------------------------------------------------------------------

    async def _jobs(self, repo: dict, run_id: int, purpose: str) -> list[dict]:
        """A run's latest jobs read now and kept in one write; returns them."""
        a = await self._get(repo, f"/actions/runs/{run_id}/jobs", purpose,
                            {"per_page": 100, "filter": "latest"})
        jobs = _items(a, "jobs")
        await self.state.apply_jobs(repo["_id"], run_id, jobs)
        return jobs

    async def keep_current(self, repo: dict) -> int:
        """Every run not complete has its jobs read again, so its steps are as
        GitHub has them now (GitHub sends no event when a step moves). A run
        whose jobs are all complete is read itself too, so its own status
        settles. Returns how many runs were read."""
        runs = await self.state.active_runs(repo["_id"], ACTIVE_RUNS_MAX + 1)
        if len(runs) > ACTIVE_RUNS_MAX:
            log.warning("repository %s has more than %d runs going; the newest %d are "
                        "kept current", repo["_id"], ACTIVE_RUNS_MAX, ACTIVE_RUNS_MAX)
        for run in runs[:ACTIVE_RUNS_MAX]:
            jobs = await self._jobs(repo, run["_id"], "reconcile")
            if jobs and all(j.get("status") == "completed" for j in jobs):
                a = await self._get(repo, f"/actions/runs/{run['_id']}", "reconcile")
                if isinstance(a.data, dict):
                    await self.state.apply_run(repo["_id"], a.data)
        return min(len(runs), ACTIVE_RUNS_MAX)

    async def _checks_for(self, repo: dict, sha: str, purpose: str,
                          budget: Optional[Budget] = None) -> None:
        """Every check run and commit status GitHub has for `sha`."""
        if budget is None or budget.take():
            a = await self._get(repo, f"/commits/{sha}/check-runs", purpose,
                                {"per_page": 100})
            for obj in _items(a, "check_runs"):
                await self.state.apply_check(repo["_id"], reduce.read_check_run(obj))
        if budget is None or budget.take():
            a = await self._get(repo, f"/commits/{sha}/status", purpose, {"per_page": 100})
            for obj in _items(a, "statuses"):
                await self.state.apply_check(repo["_id"],
                                             reduce.read_status({**obj, "sha": sha}))

    async def _mark(self, repo: dict, *, backfilled: bool) -> None:
        sets = {"last_reconciled_at": clock.now()}
        if backfilled:
            sets["backfilled_at"] = clock.now()
        await self.db.github_repos.update_one({"_id": repo["_id"]}, {"$set": sets})
        self.intake.stats.last_reconciliation = sets["last_reconciled_at"]

    # -- backfill ------------------------------------------------------------------------

    async def backfill(self, repo: dict) -> int:
        """The repository's recent state, in at most `BACKFILL_REQUESTS`
        requests. Returns how many it made."""
        budget = Budget(BACKFILL_REQUESTS)
        purpose = "backfill"
        if budget.take():
            a = await self._get(repo, "/actions/runs", purpose, {"per_page": RUNS_PER_PAGE})
            runs = _items(a, "workflow_runs")
            for obj in runs:
                await self.state.apply_run(repo["_id"], obj)
            looked = 0
            for obj in runs:
                if looked >= BACKFILL_JOB_RUNS and obj.get("status") == "completed":
                    continue
                if not budget.take():
                    break
                looked += 1
                await self._jobs(repo, obj["id"], purpose)
        pulls: list[dict] = []
        if budget.take():
            a = await self._get(repo, "/pulls", purpose, {"state": "open", "per_page": 100})
            pulls = _items(a)
            for obj in pulls:
                await self.intake.take_pull(repo, obj)
        for obj in pulls[:BACKFILL_HEADS]:
            head = obj.get("head") if isinstance(obj.get("head"), dict) else {}
            if isinstance(head.get("sha"), str):
                await self._checks_for(repo, head["sha"], purpose, budget)
        if budget.take():
            a = await self._get(repo, "/releases", purpose, {"per_page": 20})
            for obj in _items(a):
                await self.state.apply_release(repo["_id"], obj)
        await self._mark(repo, backfilled=True)
        return BACKFILL_REQUESTS - budget.left

    async def backfill_quietly(self, repo: dict) -> None:
        """Right after an add: the add stands whatever happens here. A failure
        leaves the repository un-backfilled, which the next pass repairs."""
        try:
            await self.backfill(repo)
        except Problem as e:
            log.warning("backfill of a new repository waits: %s", e.code)
        except Exception as e:
            log.warning("backfill of a new repository failed: %s", type(e).__name__)

    # -- sweep ---------------------------------------------------------------------------

    async def sweep(self, repo: dict) -> bool:
        purpose = "reconcile"
        a = await self._get(repo, "/actions/runs", purpose, {"per_page": RUNS_PER_PAGE})
        if not a.not_modified:
            looked = 0
            for obj in _items(a, "workflow_runs"):
                changed = await self.state.apply_run(repo["_id"], obj)
                if changed and looked < SWEEP_JOB_RUNS:
                    looked += 1
                    await self._jobs(repo, obj["id"], purpose)
        a = await self._get(repo, "/pulls", purpose, {"state": "open", "per_page": 100})
        if not a.not_modified:
            listed = set()
            for obj in _items(a):
                listed.add(obj.get("number"))
                await self.intake.take_pull(repo, obj)
            strays = [p for p in await self.state.open_pulls(repo["_id"])
                      if p["number"] not in listed][:STRAY_PULLS]
            for p in strays:
                await self._fetch_pull(repo, p["number"], purpose)
        await self.refetch_stuck(repo)
        # Marked before the caches are read: they are extra, and a refusal
        # there must never leave the repository unswept (swept again on
        # every pass).
        await self._mark(repo, backfilled=False)
        await self.details.read_caches(repo)
        return True

    async def _fetch_pull(self, repo: dict, number: int, purpose: str) -> Optional[dict]:
        a = await self._get(repo, f"/pulls/{number}", purpose)
        if a.status == 404 or not isinstance(a.data, dict):
            return None
        await self.state.apply_pull(repo["_id"], a.data, fetched=True)
        return a.data

    async def refetch_stuck(self, repo: dict) -> int:
        """Runs still in progress long after their last word, and runs known
        only by a job, read on their own."""
        n = 0
        for doc in await self.state.stuck_runs(repo["_id"], STUCK_AFTER, REFETCH_AGAIN_AFTER):
            a = await self._get(repo, f"/actions/runs/{doc['_id']}", "reconcile")
            if a.status == 404:
                await self.state.drop_run(repo["_id"], doc["_id"])
                continue
            if isinstance(a.data, dict):
                await self.state.apply_run(repo["_id"], a.data)
                await self._jobs(repo, doc["_id"], "reconcile")
            await self.state.mark_refetched(doc["_id"])
            n += 1
        return n

    # -- the mergeable queue ----------------------------------------------------------------

    async def drain_mergeable(self, skip: Optional[set[int]] = None) -> tuple[int, set[int]]:
        """Fetch the pull requests that wait for GitHub's mergeable answer.
        Returns how many were fetched and the installations that were out of
        budget (their entries wait)."""
        now = clock.now()
        paused: set[int] = set(skip or ())
        done = 0
        entries = await self.db.github_mergeable.find({"next_at": {"$lte": now}}).sort(
            "next_at", 1).limit(MERGEABLE_BATCH).to_list(None)
        for e in entries:
            repo = await self.db.github_repos.find_one({"_id": e["repo_id"]})
            if repo is None or repo["status"] != "active":
                await self.db.github_mergeable.delete_one({"_id": e["_id"]})
                continue
            if repo["installation_id"] in paused:
                continue
            try:
                a = await self._get(repo, f"/pulls/{e['number']}", "mergeable")
            except Problem as p:
                if p.code == "github_rate_limited":
                    paused.add(repo["installation_id"])
                    continue
                raise
            done += 1
            data = a.data if isinstance(a.data, dict) else None
            if a.status == 404 or data is None:
                await self.db.github_mergeable.delete_one({"_id": e["_id"]})
                continue
            await self.state.apply_pull(repo["_id"], data, fetched=True)
            attempts = e["attempts"] + 1
            if reduce.mergeable_known(data) or attempts >= MERGEABLE_TRIES:
                await self.db.github_mergeable.delete_one({"_id": e["_id"]})
            else:
                await self.db.github_mergeable.update_one(
                    {"_id": e["_id"]},
                    {"$set": {"attempts": attempts, "next_at": now + backoff(attempts)}})
        return done, paused

    # -- redelivery -------------------------------------------------------------------------

    async def redeliver(self) -> int:
        """Ask GitHub to deliver again every recent delivery that never got a
        2xx. Returns how many it asked for."""
        now = clock.now()
        self.intake.stats.last_redelivery = now
        by_guid: dict[str, list[dict]] = {}
        cursor: Optional[str] = None
        for _ in range(REDELIVERY_PAGES):
            params = {"per_page": 100, **({"cursor": cursor} if cursor else {})}
            a = await self.app.client.app_request("GET", "/app/hook/deliveries",
                                                  purpose="reconcile", params=params)
            batch = _items(a)
            for d in batch:
                guid = d.get("guid")
                when = reduce.ts(d.get("delivered_at"))
                if isinstance(guid, str) and isinstance(d.get("id"), int) and when \
                        and now - when <= GITHUB_KEEPS_DELIVERIES:
                    by_guid.setdefault(guid, []).append({**d, "_at": when})
            link = {k.lower(): v for k, v in a.headers.items()}.get("link", "")
            nxt = _NEXT.search(link)
            oldest = min((reduce.ts(d.get("delivered_at")) or now for d in batch), default=now)
            if not batch or not nxt or now - oldest > GITHUB_KEEPS_DELIVERIES:
                break
            cursor = nxt.group(1)
        asked = 0
        for guid, entries in by_guid.items():
            if asked >= REDELIVERIES_PER_PASS:
                break
            if any(isinstance(e.get("status_code"), int) and 200 <= e["status_code"] < 300
                   for e in entries):
                continue
            if await self.db.github_deliveries.find_one({"_id": guid}):
                continue                      # reduced here, whatever GitHub saw
            held = await self.db.github_redeliveries.find_one({"_id": guid})
            if held and (held["attempts"] >= REDELIVERY_TRIES
                         or now - held["at"] < REDELIVERY_SPACING):
                continue
            newest = max(entries, key=lambda e: e["_at"])
            a = await self.app.client.app_request(
                "POST", f"/app/hook/deliveries/{newest['id']}/attempts",
                purpose="reconcile")
            if a.status >= 300:
                continue
            asked += 1
            self.intake.stats.redelivered.append(now)
            await self.db.github_redeliveries.update_one(
                {"_id": guid}, {"$set": {"at": now}, "$inc": {"attempts": 1}}, upsert=True)
        return asked

    # -- one pass ---------------------------------------------------------------------------

    async def claim(self, worker_id: str, now: datetime) -> bool:
        try:
            doc = await self.db.github_worker.find_one_and_update(
                {"_id": LEASE_ID,
                 "$or": [{"expires_at": {"$lte": now}}, {"holder": worker_id}]},
                {"$set": {"holder": worker_id,
                          "expires_at": now + timedelta(seconds=LEASE_SEC)},
                 "$inc": {"fence": 1}},
                upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:             # held, live, by another replica
            return False
        return doc is not None

    def due(self, repo: dict, now: datetime) -> Optional[str]:
        """What a repository needs now: a backfill, a sweep or nothing."""
        if repo["status"] != "active":
            return None
        last = repo.get("last_reconciled_at")
        if repo.get("backfilled_at") is None or last is None \
                or now - last > GITHUB_KEEPS_DELIVERIES:
            return "backfill"
        return "sweep" if now - last >= SWEEP_EVERY else None

    async def tick(self, worker_id: str) -> Pass:
        out = Pass()
        now = clock.now()
        if self.app.state != "ready" or not await self.claim(worker_id, now):
            return out
        stats = self.intake.stats
        if stats.last_redelivery is None or now - stats.last_redelivery >= REDELIVER_EVERY:
            out.redelivered = await self._guarded(self.redeliver(), 0)
        for repo in await self.db.github_repos.find({"status": "active"}).sort(
                "_id", 1).to_list(None):
            if repo["installation_id"] in out.paused:
                continue
            need = self.due(repo, now)
            if need is None:
                continue
            ok = await self._guarded(
                self.backfill(repo) if need == "backfill" else self.sweep(repo),
                None, paused=out.paused, installation=repo["installation_id"])
            if ok is not None:
                (out.backfilled if need == "backfill" else out.swept).append(repo["_id"])
        for repo in await self.db.github_repos.find({"status": "active"}).sort(
                "_id", 1).to_list(None):
            if repo["installation_id"] in out.paused:
                continue
            out.current += await self._guarded(
                self.keep_current(repo), 0, paused=out.paused,
                installation=repo["installation_id"])
            if repo["installation_id"] not in out.paused:
                out.details += await self._guarded(
                    self.details.pass_for(repo), 0, paused=out.paused,
                    installation=repo["installation_id"])
        await self._guarded(self.details.logs.evict(), 0)
        out.mergeable, paused = await self._guarded(self.drain_mergeable(set(out.paused)),
                                                    (0, set()))
        out.paused = sorted(set(out.paused) | paused)
        if self._pruned_at is None or now - self._pruned_at >= PRUNE_EVERY:
            self._pruned_at = now
            await self._guarded(self.state.prune(), None)
        return out

    async def _guarded(self, work, default, *, paused: Optional[list] = None,
                       installation: Optional[int] = None):
        """Run one piece of a pass; a limit or a failure is logged and the rest
        of the pass goes on."""
        try:
            return await work
        except asyncio.CancelledError:
            raise
        except Problem as e:
            if e.code == "github_rate_limited" and paused is not None \
                    and installation is not None:
                paused.append(installation)
            log.warning("reconciliation step waits: %s", e.code)
        except Exception as e:
            log.warning("reconciliation step failed: %s", type(e).__name__)
        return default


async def watch(reconciler: Reconciler, *, worker_id: str, interval: float = TICK_SEC) -> None:
    """The worker: a pass every `interval` for the app's lifespan. The first
    runs at once, which is the pass at start."""
    while True:
        try:
            done = await reconciler.tick(worker_id)
            if done.redelivered or done.swept or done.backfilled or done.mergeable:
                log.info("github reconciliation: %s", done)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("github reconciliation failed: %s", type(e).__name__)
        await asyncio.sleep(interval)
