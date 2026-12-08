"""The latest state of every watched repository, and the change log JARVIS
follows.

Collections
  github_runs       one run (its jobs and their steps embedded), by run ID
  github_pulls      one pull request, by `<repo id>:<number>`
  github_checks     every check result for one commit, by `<repo id>:<sha>`
  github_releases   one release, by release ID
  github_changes    one record per change, by sequence (TTL one hour)
  github_meta       `_id: "changes"`: the newest sequence

Each write of an object is one optimistic replace (`rev` is the version it
replaced) followed by one change record carrying the object's whole latest
document, so a reader upserts and never patches. Writes and their records go
through one lock, which keeps sequence order equal to write order inside this
process (the design's single replica; the `rev` on every record lets a reader
drop one that arrives behind a newer one regardless).

Delivery payloads are never stored: only what `github_reduce` made of them.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timedelta
from typing import Callable, Optional

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from teamserver import clock, github_reduce as reduce
from teamserver.errors import Problem
from teamserver.github_models import (CHANGES_PAGE_MAX, CHECKS_KEEP_DAYS,
                                      PULLS_CLOSED_KEEP_DAYS, RECORD_KINDS,
                                      RELEASES_KEEP_MAX, RUNS_KEEP_DAYS,
                                      RUNS_KEEP_MAX, SNAPSHOT_PAGE_DEFAULT,
                                      SNAPSHOT_PAGE_MAX, FEED_ERRORS,
                                      GithubChange, GithubChanges, GithubChecks,
                                      GithubCoverage, GithubPull, GithubRecord,
                                      GithubRelease, GithubRun, GithubSnapshot)

log = logging.getLogger("teamserver.github_store")
WRITE_TRIES = 8
RECENT = timedelta(days=7)               # finished jobs and runs read by github_details
POLL_FALLBACK_SEC = 2.0
INTERNAL = ("_id", "rev", "reviews", "refetched_at", "stamp_at")


def feed_error(code: str, message: str) -> Problem:
    return Problem(FEED_ERRORS[code], code, message)


# -- a document as the wire shows it -----------------------------------------------------

def _clean(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k not in INTERNAL}


def run_view(doc: dict) -> GithubRun:
    return GithubRun.model_validate(_clean(doc))


def pull_view(doc: dict) -> GithubPull:
    return GithubPull.model_validate(_clean(doc))


def checks_view(doc: dict) -> GithubChecks:
    return GithubChecks.model_validate(_clean(doc))


def release_view(doc: dict) -> GithubRelease:
    return GithubRelease.model_validate(_clean(doc))


def _stamp(kind: str, doc: dict) -> str:
    """How new the object is, as a string that sorts: for the object's own
    clock, never the arrival time."""
    def iso(t: Optional[datetime]) -> str:
        return (t or reduce.MIN_TIME).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if kind == "run":
        return f"{doc['run_attempt']:04d}|{iso(doc.get('updated_at'))}"
    if kind in ("pull", "checks"):
        return iso(doc.get("updated_at"))
    if kind == "release":
        return iso(doc.get("published_at") or doc.get("created_at"))
    return ""


def record_of(kind: str, repo_id: int, object_id: str, doc: Optional[dict], *,
              repo_view=None, removed: bool = False) -> GithubRecord:
    fields: dict = {"kind": kind, "repo_id": repo_id, "object_id": object_id,
                    "removed": removed, "rev": (doc or {}).get("rev", 0),
                    "stamp": _stamp(kind, doc) if doc else ""}
    if doc is not None and not removed:
        fields[kind] = {
            "run": lambda: run_view(doc), "pull": lambda: pull_view(doc),
            "checks": lambda: checks_view(doc), "release": lambda: release_view(doc),
            "repo": lambda: repo_view}[kind]()
    return GithubRecord(**fields)


# -- the change log --------------------------------------------------------------------

class ChangeLog:
    """Appends records and holds long polls. The wait is an in-process event
    set by whoever appends, with a short read of the newest sequence as a
    fallback."""

    def __init__(self, db: AsyncDatabase):
        self.db = db
        self.lock = asyncio.Lock()
        self._event = asyncio.Event()

    def _wake(self) -> None:
        old, self._event = self._event, asyncio.Event()
        old.set()

    async def head(self) -> int:
        doc = await self.db.github_meta.find_one({"_id": "changes"})
        return int(doc["seq"]) if doc else 0

    async def append(self, record: GithubRecord) -> int:
        """Called with `self.lock` held, after the object's own write."""
        from pymongo import ReturnDocument
        meta = await self.db.github_meta.find_one_and_update(
            {"_id": "changes"}, {"$inc": {"seq": 1}}, upsert=True,
            return_document=ReturnDocument.AFTER)
        seq = int(meta["seq"])
        body = record.model_dump(mode="python")
        await self.db.github_changes.insert_one({"_id": seq, "at": clock.now(), **body})
        self._wake()
        return seq

    async def read(self, since: int, limit: int = CHANGES_PAGE_MAX) -> GithubChanges:
        head = await self.head()
        if since > head:
            raise feed_error("snapshot_required",
                             "That position is beyond this server's change log; load "
                             "the snapshot again.")
        if since == head:
            return GithubChanges(seq=head, more=False, changes=[])
        limit = max(1, min(limit, CHANGES_PAGE_MAX))
        docs = await self.db.github_changes.find({"_id": {"$gt": since}}).sort(
            "_id", 1).limit(limit + 1).to_list(None)
        if not docs or docs[0]["_id"] != since + 1:
            # The log keeps an hour: what came after `since` has been dropped.
            raise feed_error("snapshot_required",
                             "That position is older than the change log keeps; load "
                             "the snapshot again.")
        more = len(docs) > limit
        docs = docs[:limit]
        changes = [GithubChange.model_validate({**{k: v for k, v in d.items() if k != "_id"},
                                                "seq": d["_id"]}) for d in docs]
        return GithubChanges(seq=changes[-1].seq, more=more, changes=changes)

    async def wait(self, since: int, wait_sec: float,
                   limit: int = CHANGES_PAGE_MAX) -> GithubChanges:
        """Newer changes at once, else hold until there are or `wait_sec`
        passes."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, wait_sec)
        while True:
            event = self._event
            page = await self.read(since, limit)
            if page.changes or loop.time() >= deadline:
                return page
            try:
                await asyncio.wait_for(event.wait(), min(POLL_FALLBACK_SEC,
                                                         max(0.0, deadline - loop.time())))
            except asyncio.TimeoutError:
                pass


# -- the state -------------------------------------------------------------------------

class State:
    """Reads and writes the latest state, one change record per real change."""

    def __init__(self, db: AsyncDatabase, changes: ChangeLog):
        self.db = db
        self.changes = changes

    # -- one optimistic write ----------------------------------------------------------

    async def _write(self, coll, key, build: Callable[[Optional[dict]], Optional[dict]]
                     ) -> Optional[dict]:
        """Replace the document with what `build(old)` makes of it. None from
        `build` leaves it alone. Returns the stored document, or None."""
        for _ in range(WRITE_TRIES):
            old = await coll.find_one({"_id": key})
            new = build(old)
            if new is None:
                return None
            new = {**new, "_id": key, "rev": (old["rev"] + 1) if old else 1}
            try:
                if old is None:
                    await coll.insert_one(new)
                elif (await coll.replace_one({"_id": key, "rev": old["rev"]},
                                             new)).matched_count != 1:
                    continue
            except DuplicateKeyError:
                continue
            return new
        raise Problem(503, "dependency_unavailable",
                      "The team server could not settle a write; try again.")

    async def _record(self, kind: str, repo_id: int, object_id: str, doc: dict) -> None:
        await self.changes.append(record_of(kind, repo_id, object_id, doc))

    # -- runs and jobs -----------------------------------------------------------------

    async def apply_run(self, repo_id: int, obj: dict) -> bool:
        new = reduce.read_run(repo_id, obj)
        if new is None:
            return False
        async with self.changes.lock:
            doc = await self._write(self.db.github_runs, new["run_id"],
                                    lambda old: reduce.merge_run(old, new))
            if doc is not None:
                await self._record("run", repo_id, str(new["run_id"]), doc)
            return doc is not None

    async def apply_job(self, repo_id: int, job_obj: dict) -> bool:
        job = reduce.read_job(job_obj)
        run_id = job_obj.get("run_id")
        if job is None or not isinstance(run_id, int):
            return False
        stub = reduce.run_stub(repo_id, job_obj)

        def build(old: Optional[dict]) -> Optional[dict]:
            if old is None:
                if stub is None:
                    return None
                old = {**stub, "jobs": []}
                changed = True
            else:
                old = {**old, "jobs": [dict(j) for j in old["jobs"]]}
                changed = False
            changed = reduce.merge_job(old, job) or changed
            return old if changed else None

        async with self.changes.lock:
            doc = await self._write(self.db.github_runs, run_id, build)
            if doc is not None:
                await self._record("run", repo_id, str(run_id), doc)
            return doc is not None

    async def apply_jobs(self, repo_id: int, run_id: int, job_objs: list[dict]) -> bool:
        """A run's jobs read from GitHub now (`seen` refresh), in one write and
        one change record: each job replaces its copy when newer by
        `job_is_newer`, so a copy read now always carries the time it was read."""
        now = clock.now()
        jobs = [j for o in job_objs
                if (j := reduce.read_job(o, seen="refresh", as_of=now)) is not None]
        if not jobs:
            return False

        def build(old: Optional[dict]) -> Optional[dict]:
            if old is None:
                return None                   # the run arrives by its own read
            old = {**old, "jobs": [dict(j) for j in old["jobs"]]}
            changed = False
            for job in jobs:
                changed = reduce.merge_job(old, job) or changed
            return old if changed else None

        async with self.changes.lock:
            doc = await self._write(self.db.github_runs, run_id, build)
            if doc is not None:
                await self._record("run", repo_id, str(run_id), doc)
            return doc is not None

    # -- what github_details reads of finished jobs and runs ------------------------------

    async def _change_run(self, repo_id: int, run_id: int, change) -> bool:
        """`change(run)` edits a copy of the run in place and says whether it
        changed anything; one write and one change record when it did."""
        def build(old: Optional[dict]) -> Optional[dict]:
            if old is None:
                return None
            run = {**old, "jobs": [dict(j) for j in old["jobs"]]}
            return run if change(run) else None

        async with self.changes.lock:
            doc = await self._write(self.db.github_runs, run_id, build)
            if doc is not None:
                await self._record("run", repo_id, str(run_id), doc)
            return doc is not None

    async def set_job_log(self, repo_id: int, run_id: int, job_id: int, found: dict) -> bool:
        def change(run: dict) -> bool:
            for job in run["jobs"]:
                if job["job_id"] == job_id:
                    job["log"] = found
                    return True
            return False
        return await self._change_run(repo_id, run_id, change)

    async def set_run_read(self, repo_id: int, run_id: int, fields: dict) -> bool:
        def change(run: dict) -> bool:
            if all(run.get(k) == v for k, v in fields.items()):
                return False
            run.update(fields)
            return True
        return await self._change_run(repo_id, run_id, change)

    async def runs_waiting(self, repo_id: int, limit: int) -> list[dict]:
        """Runs waiting on an approval, newest first."""
        return await self.db.github_runs.find(
            {"repo_id": repo_id, "status": "waiting"}, {"_id": 1}
        ).sort("_id", -1).limit(limit).to_list(None)

    async def runs_unread(self, repo_id: int, limit: int) -> list[dict]:
        """Finished runs of the last `RECENT` whose artifacts and run time
        have not been read, newest first."""
        return await self.db.github_runs.find(
            {"repo_id": repo_id, "status": "completed", "stub": {"$ne": True},
             "artifacts": {"$exists": False}, "updated_at": {"$gte": clock.now() - RECENT}},
            {"_id": 1}).sort("_id", -1).limit(limit).to_list(None)

    async def jobs_unread(self, repo_id: int, limit: int) -> list[tuple[int, dict]]:
        """Finished jobs of the last `RECENT` whose log has not been read
        (a skipped job has none), newest run first, as (run id, job)."""
        unread = {"status": "completed", "log": {"$exists": False},
                  "conclusion": {"$ne": "skipped"}}
        out: list[tuple[int, dict]] = []
        async for run in self.db.github_runs.find(
                {"repo_id": repo_id, "updated_at": {"$gte": clock.now() - RECENT},
                 "jobs": {"$elemMatch": unread}}).sort("_id", -1):
            for job in run["jobs"]:
                if job["status"] == "completed" and "log" not in job \
                        and job.get("conclusion") != "skipped":
                    out.append((run["_id"], job))
                    if len(out) >= limit:
                        return out
        return out

    async def set_repo_caches(self, repo_id: int, fields: dict) -> None:
        """A repository's caches, told to every JARVIS with its record when
        they changed (the time read alone is no change)."""
        doc = await self.db.github_repos.find_one({"_id": repo_id})
        if doc is None:
            return
        same = all(doc.get(k, [] if k == "caches" else None) == v
                   for k, v in fields.items() if k != "caches_observed_at")
        if same:
            await self.db.github_repos.update_one(
                {"_id": repo_id}, {"$set": {"caches_observed_at": fields["caches_observed_at"]}})
            return
        doc = await self.db.github_repos.find_one_and_update(
            {"_id": repo_id}, {"$set": fields, "$inc": {"rev": 1}},
            return_document=ReturnDocument.AFTER)
        if doc is not None:
            await self.announce_repo(doc)

    async def active_runs(self, repo_id: int, limit: int) -> list[dict]:
        """The repository's runs not complete, newest first."""
        return await self.db.github_runs.find(
            {"repo_id": repo_id, "status": {"$ne": "completed"}, "stub": {"$ne": True}},
            {"_id": 1, "status": 1}).sort("_id", -1).limit(limit).to_list(None)

    async def drop_run(self, repo_id: int, run_id: int) -> None:
        """GitHub no longer has the run."""
        async with self.changes.lock:
            gone = await self.db.github_runs.find_one_and_delete({"_id": run_id})
            if gone is not None:
                await self.changes.append(record_of("run", repo_id, str(run_id), None,
                                                    removed=True))

    async def mark_refetched(self, run_id: int) -> None:
        await self.db.github_runs.update_one({"_id": run_id},
                                             {"$set": {"refetched_at": clock.now()}})

    async def stuck_runs(self, repo_id: int, older_than: timedelta,
                         again_after: timedelta, limit: int = 20) -> list[dict]:
        """Runs not complete that have not moved for `older_than` (and were
        not refetched within `again_after`), and runs known only by a job."""
        now = clock.now()
        docs = await self.db.github_runs.find({
            "repo_id": repo_id, "status": {"$ne": "completed"},
            "$or": [{"updated_at": {"$lt": now - older_than}}, {"stub": True}],
        }).limit(limit * 2).to_list(None)
        fresh = [d for d in docs
                 if not d.get("refetched_at") or d["refetched_at"] < now - again_after]
        return fresh[:limit]

    # -- pull requests -----------------------------------------------------------------

    async def apply_pull(self, repo_id: int, obj: dict, *, fetched: bool = False,
                         review: Optional[tuple[int, str]] = None) -> Optional[dict]:
        """Reduce a pull request. `fetched`: `obj` is a REST fetch of the one
        pull request, whose mergeable answer counts. Returns the stored
        document when something changed."""
        new = reduce.read_pull(repo_id, obj)
        if new is None:
            return None
        if fetched:
            new = reduce.with_mergeable(new, obj)
        key = f"{repo_id}:{new['number']}"

        def build(old: Optional[dict]) -> Optional[dict]:
            merged = reduce.merge_pull(old, new)
            if merged is None:
                return None
            if review is not None:
                merged = reduce.with_review(merged, *review)
            return merged if reduce.pull_changed(old, merged) else None

        async with self.changes.lock:
            doc = await self._write(self.db.github_pulls, key, build)
            if doc is not None:
                await self._record("pull", repo_id, key, doc)
            return doc

    async def open_pulls(self, repo_id: int) -> list[dict]:
        return await self.db.github_pulls.find(
            {"repo_id": repo_id, "state": "open"}).to_list(None)

    async def pull(self, repo_id: int, number: int) -> Optional[dict]:
        return await self.db.github_pulls.find_one({"_id": f"{repo_id}:{number}"})

    # -- checks ------------------------------------------------------------------------

    async def apply_check(self, repo_id: int, found: Optional[tuple[str, dict]]) -> bool:
        if found is None:
            return False
        sha, check = found
        key = f"{repo_id}:{sha}"

        def build(old: Optional[dict]) -> Optional[dict]:
            doc = {"repo_id": repo_id, "head_sha": sha,
                   "checks": [dict(c) for c in (old or {}).get("checks", [])]}
            if not reduce.merge_check(doc["checks"], check):
                return None
            doc["updated_at"] = max((c["updated_at"] or reduce.MIN_TIME)
                                    for c in doc["checks"])
            return doc

        async with self.changes.lock:
            doc = await self._write(self.db.github_checks, key, build)
            if doc is not None:
                await self._record("checks", repo_id, key, doc)
            return doc is not None

    # -- releases ----------------------------------------------------------------------

    async def apply_release(self, repo_id: int, obj: dict, *, deleted: bool = False) -> bool:
        new = reduce.read_release(repo_id, obj)
        if new is None:
            return False
        async with self.changes.lock:
            if deleted:
                gone = await self.db.github_releases.find_one_and_delete(
                    {"_id": new["release_id"]})
                if gone is None:
                    return False
                await self.changes.append(record_of(
                    "release", repo_id, str(new["release_id"]), gone, removed=True))
                return True

            def build(old: Optional[dict]) -> Optional[dict]:
                keys = ("draft", "prerelease", "published_at", "untrusted")
                if old is not None and all(old.get(k) == new.get(k) for k in keys):
                    return None
                return new
            doc = await self._write(self.db.github_releases, new["release_id"], build)
            if doc is not None:
                await self._record("release", repo_id, str(new["release_id"]), doc)
            return doc is not None

    # -- a repository's state, whole -----------------------------------------------------

    async def forget_repo(self, repo_id: int) -> None:
        """The repository left the list: its state goes, and every JARVIS is
        told with one record."""
        async with self.changes.lock:
            for coll in (self.db.github_runs, self.db.github_pulls,
                         self.db.github_checks, self.db.github_releases,
                         self.db.github_mergeable):
                await coll.delete_many({"repo_id": repo_id})
            from teamserver.github_details import LogStore
            await LogStore(self.db).forget_repo(repo_id)
            await self.changes.append(GithubRecord(
                kind="repo", repo_id=repo_id, object_id=str(repo_id), rev=0, stamp="",
                removed=True))

    async def announce_repo(self, repo_doc: dict) -> None:
        """A repository's own record changed (status, name, archived)."""
        from teamserver.github_repos import view
        async with self.changes.lock:
            await self.changes.append(GithubRecord(
                kind="repo", repo_id=repo_doc["_id"], object_id=str(repo_doc["_id"]),
                rev=repo_doc.get("rev", 0), stamp="", repo=view(repo_doc)))

    # -- retention ---------------------------------------------------------------------

    async def prune(self) -> list[int]:
        """Keep what the design keeps: runs 14 days and 200 a repository,
        checks 14 days (except the head of an open pull request), closed pull
        requests 30 days, the 20 newest releases. A removed object is told as
        a record. Returns the repositories whose runs were cut to the cap."""
        now = clock.now()
        truncated: list[int] = []
        async with self.changes.lock:
            old_runs = await self.db.github_runs.find(
                {"updated_at": {"$lt": now - timedelta(days=RUNS_KEEP_DAYS)}},
                {"repo_id": 1}).to_list(None)
            for d in old_runs:
                await self.db.github_runs.delete_one({"_id": d["_id"]})
                await self.changes.append(record_of(
                    "run", d["repo_id"], str(d["_id"]), None, removed=True))
            for repo_id in await self.db.github_runs.distinct("repo_id"):
                n = await self.db.github_runs.count_documents({"repo_id": repo_id})
                if n <= RUNS_KEEP_MAX:
                    continue
                truncated.append(repo_id)
                extra = await self.db.github_runs.find({"repo_id": repo_id}, {"_id": 1}).sort(
                    "updated_at", 1).limit(n - RUNS_KEEP_MAX).to_list(None)
                for d in extra:
                    await self.db.github_runs.delete_one({"_id": d["_id"]})
                    await self.changes.append(record_of(
                        "run", repo_id, str(d["_id"]), None, removed=True))
            heads = {(p["repo_id"], p["head_sha"]) for p in
                     await self.db.github_pulls.find({"state": "open"}).to_list(None)}
            for d in await self.db.github_checks.find({"updated_at": {
                    "$lt": now - timedelta(days=CHECKS_KEEP_DAYS)}}).to_list(None):
                if (d["repo_id"], d["head_sha"]) in heads:
                    continue
                await self.db.github_checks.delete_one({"_id": d["_id"]})
                await self.changes.append(record_of(
                    "checks", d["repo_id"], d["_id"], None, removed=True))
            for d in await self.db.github_pulls.find({"state": "closed", "$or": [
                    {"closed_at": {"$lt": now - timedelta(days=PULLS_CLOSED_KEEP_DAYS)}},
                    {"closed_at": None, "updated_at": {
                        "$lt": now - timedelta(days=PULLS_CLOSED_KEEP_DAYS)}}]}
                    ).to_list(None):
                await self.db.github_pulls.delete_one({"_id": d["_id"]})
                await self.changes.append(record_of(
                    "pull", d["repo_id"], d["_id"], None, removed=True))
            for repo_id in await self.db.github_releases.distinct("repo_id"):
                docs = await self.db.github_releases.find({"repo_id": repo_id}).sort(
                    [("published_at", -1), ("created_at", -1)]).to_list(None)
                for d in docs[RELEASES_KEEP_MAX:]:
                    await self.db.github_releases.delete_one({"_id": d["_id"]})
                    await self.changes.append(record_of(
                        "release", repo_id, str(d["_id"]), None, removed=True))
        await self.db.github_meta.update_one(
            {"_id": "truncated"}, {"$set": {"repos": truncated, "at": now}}, upsert=True)
        return truncated

    async def truncated(self) -> list[int]:
        doc = await self.db.github_meta.find_one({"_id": "truncated"})
        return list(doc["repos"]) if doc else []

    def coverage(self, truncated: list[int]) -> GithubCoverage:
        now = clock.now()
        return GithubCoverage(
            runs_since=now - timedelta(days=RUNS_KEEP_DAYS), runs_per_repo_max=RUNS_KEEP_MAX,
            checks_since=now - timedelta(days=CHECKS_KEEP_DAYS),
            pulls_closed_since=now - timedelta(days=PULLS_CLOSED_KEEP_DAYS),
            releases_per_repo_max=RELEASES_KEEP_MAX, truncated=truncated)

    # -- the snapshot --------------------------------------------------------------------

    async def snapshot(self, repo_ids: Optional[list[int]], cursor: Optional[str],
                       limit: int = SNAPSHOT_PAGE_DEFAULT) -> GithubSnapshot:
        """The state for the listed repositories (or the one asked for), a
        page at a time. The change sequence is read once, before the first
        page, and carried in the cursor: changes after it are replayed from
        the feed, and replaying an upsert twice is harmless."""
        from teamserver.github_repos import view
        limit = max(1, min(limit, SNAPSHOT_PAGE_MAX))
        if cursor is None:
            seq, kind_at, after = await self.changes.head(), 0, None
        else:
            try:
                raw = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
                seq, kind_at, after = int(raw["seq"]), int(raw["kind"]), raw["after"]
                if not 0 <= kind_at < len(RECORD_KINDS):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise feed_error("invalid_cursor", "That snapshot cursor is not valid.") \
                    from None
        scope = {"repo_id": {"$in": repo_ids}} if repo_ids is not None else {}
        repo_scope = {"_id": {"$in": repo_ids}} if repo_ids is not None else {}
        records: list[GithubRecord] = []
        while kind_at < len(RECORD_KINDS) and len(records) < limit:
            kind = RECORD_KINDS[kind_at]
            coll = {"repo": self.db.github_repos, "run": self.db.github_runs,
                    "pull": self.db.github_pulls, "checks": self.db.github_checks,
                    "release": self.db.github_releases}[kind]
            query = dict(repo_scope if kind == "repo" else scope)
            if after is not None:
                query["_id"] = {**query.get("_id", {}), "$gt": after}
            want = limit - len(records)
            docs = await coll.find(query).sort("_id", 1).limit(want).to_list(None)
            for d in docs:
                rid = d["_id"] if kind == "repo" else d["repo_id"]
                records.append(record_of(
                    kind, rid, str(d["_id"]), d,
                    repo_view=view(d) if kind == "repo" else None))
                after = d["_id"]
            if len(docs) < want:
                kind_at, after = kind_at + 1, None          # this kind is exhausted
        nxt = None
        if kind_at < len(RECORD_KINDS):
            nxt = base64.urlsafe_b64encode(json.dumps(
                {"seq": seq, "kind": kind_at, "after": after}).encode()).rstrip(b"=").decode()
        return GithubSnapshot(seq=seq, cursor=nxt, records=records,
                              coverage=self.coverage(await self.truncated()))
