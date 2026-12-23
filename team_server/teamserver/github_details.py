"""What GitHub keeps about finished jobs and runs, read once by the team
server so agents never go to GitHub for it (issue #221; the intake design's
piece `logs-and-artifacts`, its decision `log-storage` as amended
2026-12-08: every finished job's log is read once, and kept least recently
used under storage pressure).

Each reconciliation pass, per watched repository, within the App's budget
(purpose `details`, which pauses with the rest of the background work):

- A finished job's log, once: redacted, kept (the last `LOG_KEEP_BYTES`) in
  GridFS (`github_logs` bucket, record `github_logs`), and what it says put
  on the job (`log`): each actions/cache hit, miss and save with its key,
  its `##[error]` lines, the last lines of each failed step, and a failed
  job's annotations.
- A finished run's artifacts and run time, once; a waiting run's approvals,
  each pass while it waits.
- Each sweep, the repository's caches, their total, and GitHub's limit
  and retention for them.

The log route serves a kept log a page at a time, reading it from GitHub
again when it was evicted. Logs are evicted least recently used while their
total is over `LOG_CACHE_MAX_BYTES` or the database's drive has less than
`FS_FREE_FLOOR` of it free, and any unused for `LOG_KEEP_DAYS`.

GitHub gives no log for a job still running.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from gridfs import AsyncGridFSBucket
from pymongo.asynchronous.database import AsyncDatabase

from teamserver import clock, github_reduce as reduce
from teamserver.errors import Problem
from teamserver.github_app import GitHubAppClient

log = logging.getLogger("teamserver.github_details")

BUCKET = "github_logs"
LOG_KEEP_BYTES = 10 * 1024 * 1024         # the last 10 MiB of a log (decision log-storage)
LOG_KEEP_DAYS = 7
LOG_CACHE_MAX_BYTES = 2 * 1024 ** 3       # every kept log together
FS_FREE_FLOOR = 0.15                      # evict while the drive has less than this free
LOGS_PER_PASS = 20                        # per repository
RUNS_PER_PASS = 20                        # finished runs read per repository
ERRORS_MAX = 20                           # ##[error] lines kept on a job
ERRORS_CHARS = 4000
TAIL_LINES = 40                           # of each failed step
TAIL_CHARS = 4000
CACHES_MAX = 30                           # a repository's caches listed, newest used first
PAGE_LINES_MAX = 500

_STAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) ?")
_CACHE = (("hit", re.compile(r"Cache restored from key: (\S+)")),
          ("miss", re.compile(r"Cache not found for input keys: (.+?)\s*$")),
          ("saved", re.compile(r"Cache saved with key: (\S+)")))
_SECRETS = (
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._~+/=-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)


def redact(text: str) -> str:
    """Secrets GitHub did not already mask, as `***`."""
    for pattern in _SECRETS:
        text = pattern.sub("***", text)
    return text


# -- what a log says ---------------------------------------------------------------------

@dataclass
class Line:
    at: Optional[datetime]
    text: str


def lines_of(raw: str) -> list[Line]:
    out = []
    for line in raw.splitlines():
        m = _STAMP.match(line)
        out.append(Line(reduce.ts(m.group(1)) if m else None,
                        line[m.end():] if m else line))
    return out


def _within(line: Line, start: Optional[datetime], end: Optional[datetime]) -> bool:
    if line.at is None or start is None:
        return False
    return start - timedelta(seconds=1) <= line.at <= (end or line.at) + timedelta(seconds=1)


def _tail(lines: list[str], chars: int) -> str:
    out, n = [], 0
    for line in reversed(lines):
        n += len(line) + 1
        if n > chars:
            break
        out.append(line)
    return "\n".join(reversed(out))


def facts(raw: str, job: dict) -> dict:
    """What the log says: each cache use, the `##[error]` lines and the last
    lines of each failed step (found by the step's start and end times, which
    GitHub gives to the second, and ended at its last error line)."""
    lines = lines_of(raw)
    caches, seen = [], set()
    for line in lines:
        for outcome, pattern in _CACHE:
            m = pattern.search(line.text)
            if m and (outcome, m.group(1)) not in seen:
                seen.add((outcome, m.group(1)))
                caches.append({"outcome": outcome,
                               "untrusted": reduce.untrusted(key=m.group(1))})
    errors = [l.text.split("##[error]", 1)[1] for l in lines if "##[error]" in l.text]
    tails = []
    for step in job.get("steps") or []:
        if step.get("conclusion") not in ("failure", "timed_out", "cancelled"):
            continue
        own = [l.text for l in lines if _within(l, step.get("started_at"),
                                                 step.get("completed_at"))]
        last_error = max((i for i, t in enumerate(own) if "##[error]" in t), default=None)
        if last_error is not None:
            own = own[:last_error + 1]        # what came after is the next step's
        if own:
            tails.append(f"step {step['number']}:\n" + "\n".join(own[-TAIL_LINES:]))
    if not tails and job.get("conclusion") == "failure":
        tails.append("\n".join(l.text for l in lines[-TAIL_LINES:]))
    untrusted = {}
    if errors:
        untrusted["errors"] = _tail(errors[:ERRORS_MAX], ERRORS_CHARS)
    if tails:
        untrusted["failed_tail"] = _tail("\n".join(tails).splitlines(), TAIL_CHARS)
    return {"caches": caches, "lines": len(lines), "untrusted": untrusted}


def annotation(obj: dict) -> dict:
    return {"level": str(obj.get("annotation_level") or "notice"),
            "start_line": reduce._int(obj.get("start_line")),
            "end_line": reduce._int(obj.get("end_line")),
            "untrusted": reduce.untrusted(path=obj.get("path"), title=obj.get("title"),
                                          message=obj.get("message"))}


# -- the kept logs -------------------------------------------------------------------------

class LogStore:
    """Each kept log, by job: its bytes in GridFS and a record with its size
    and when it was last used, which the eviction orders by."""

    def __init__(self, db: AsyncDatabase):
        self.db = db
        self.records = db.github_logs
        self.bucket = AsyncGridFSBucket(db, bucket_name=BUCKET)

    async def put(self, job_id: int, repo_id: int, data: bytes) -> None:
        old = await self.records.find_one({"_id": job_id})
        file_id = await self.bucket.upload_from_stream(f"job-{job_id}.log", data)
        now = clock.now()
        await self.records.replace_one(
            {"_id": job_id},
            {"_id": job_id, "repo_id": repo_id, "file_id": file_id, "size": len(data),
             "read_at": now, "last_used_at": now}, upsert=True)
        if old is not None:
            await self._delete_file(old["file_id"])

    async def get(self, job_id: int) -> Optional[bytes]:
        doc = await self.records.find_one_and_update(
            {"_id": job_id}, {"$set": {"last_used_at": clock.now()}})
        if doc is None:
            return None
        try:
            stream = await self.bucket.open_download_stream(doc["file_id"])
            return await stream.read()
        except Exception:
            await self.records.delete_one({"_id": job_id})
            return None

    async def _delete_file(self, file_id) -> None:
        try:
            await self.bucket.delete(file_id)
        except Exception:
            pass

    async def _drive_short(self) -> bool:
        try:
            stats = await self.db.command("dbStats")
        except Exception:
            return False
        used, total = stats.get("fsUsedSize"), stats.get("fsTotalSize")
        return bool(total) and (total - used) / total < FS_FREE_FLOOR

    async def evict(self) -> int:
        """Least recently used first, while over the cap or the drive is
        short, and every log unused for `LOG_KEEP_DAYS`. Returns how many."""
        n = 0
        old = clock.now() - timedelta(days=LOG_KEEP_DAYS)
        async for doc in self.records.find({"last_used_at": {"$lt": old}}):
            await self._drop(doc)
            n += 1
        while True:
            total = 0
            rows = await self.records.aggregate(
                [{"$group": {"_id": None, "bytes": {"$sum": "$size"}}}])
            async for row in rows:
                total = row["bytes"]
            if total == 0 or (total <= LOG_CACHE_MAX_BYTES and not await self._drive_short()):
                return n
            doc = await self.records.find_one({}, sort=[("last_used_at", 1)])
            if doc is None:
                return n
            await self._drop(doc)
            n += 1

    async def _drop(self, doc: dict) -> None:
        await self.records.delete_one({"_id": doc["_id"]})
        await self._delete_file(doc["file_id"])

    async def forget_repo(self, repo_id: int) -> None:
        async for doc in self.records.find({"repo_id": repo_id}):
            await self._drop(doc)


# -- reading them ------------------------------------------------------------------------

class Details:
    """Over the intake, whose database is bound once the app starts."""

    def __init__(self, intake):
        self.intake = intake
        self._logs: Optional[LogStore] = None

    @property
    def client(self) -> GitHubAppClient:
        return self.intake.app.client

    @property
    def state(self):
        return self.intake.state

    @property
    def logs(self) -> LogStore:
        if self._logs is None or self._logs.db is not self.intake.db:
            self._logs = LogStore(self.intake.db)
        return self._logs

    async def _get(self, repo: dict, path: str, purpose: str = "details",
                   params: Optional[dict] = None):
        return await self.client.request(repo["installation_id"], "GET",
                                         f"/repos/{repo['full_name']}{path}",
                                         purpose=purpose, params=params)

    async def fetch_log(self, repo: dict, job_id: int, purpose: str) -> Optional[str]:
        """A finished job's log from GitHub, redacted and kept; None when
        GitHub has none."""
        data, _ = await self.client.download(
            repo["installation_id"], f"/repos/{repo['full_name']}/actions/jobs/{job_id}/logs",
            purpose=purpose, keep_bytes=LOG_KEEP_BYTES)
        if data is None:
            return None
        text = redact(data.decode("utf-8", errors="replace"))
        await self.logs.put(job_id, repo["_id"], text.encode())
        return text

    async def read_job(self, repo: dict, run_id: int, job: dict) -> None:
        text = await self.fetch_log(repo, job["job_id"], "details")
        now = clock.now()
        if text is None:
            found = {"state": "unavailable", "read_at": now}
        else:
            found = {"state": "read", "read_at": now, "size_bytes": len(text.encode()),
                     **facts(text, job)}
        if job.get("conclusion") == "failure":
            a = await self._get(repo, f"/check-runs/{job['job_id']}/annotations",
                                params={"per_page": 50})
            found["annotations"] = [annotation(x) for x in (a.data or [])
                                    if isinstance(x, dict)]
        await self.state.set_job_log(repo["_id"], run_id, job["job_id"], found)

    async def read_run(self, repo: dict, run: dict) -> None:
        a = await self._get(repo, f"/actions/runs/{run['_id']}/artifacts",
                            params={"per_page": 100})
        items = (a.data or {}).get("artifacts") if isinstance(a.data, dict) else None
        artifacts = [{"artifact_id": x["id"], "size_in_bytes": reduce._int(x.get("size_in_bytes")),
                      "expired": bool(x.get("expired")), "expires_at": reduce.ts(x.get("expires_at")),
                      "untrusted": reduce.untrusted(name=x.get("name"))}
                     for x in items or [] if isinstance(x, dict) and reduce._int(x.get("id"))]
        t = await self._get(repo, f"/actions/runs/{run['_id']}/timing")
        duration = reduce._int((t.data or {}).get("run_duration_ms")) \
            if isinstance(t.data, dict) else None
        await self.state.set_run_read(repo["_id"], run["_id"],
                                      {"artifacts": artifacts, "duration_ms": duration})

    async def read_approvals(self, repo: dict, run: dict) -> None:
        a = await self._get(repo, f"/actions/runs/{run['_id']}/pending_deployments")
        approvals = []
        for x in a.data if isinstance(a.data, list) else []:
            env = x.get("environment") if isinstance(x.get("environment"), dict) else {}
            approvals.append({"environment_id": reduce._int(env.get("id")),
                              "wait_timer": reduce._int(x.get("wait_timer")),
                              "wait_timer_started_at": reduce.ts(x.get("wait_timer_started_at")),
                              "untrusted": reduce.untrusted(environment=env.get("name"))})
        await self.state.set_run_read(repo["_id"], run["_id"], {"approvals": approvals})

    async def pass_for(self, repo: dict) -> int:
        """What this pass reads for one repository; returns how many reads."""
        n = 0
        for run in await self.state.runs_waiting(repo["_id"], RUNS_PER_PASS):
            await self.read_approvals(repo, run)
            n += 1
        for run in await self.state.runs_unread(repo["_id"], RUNS_PER_PASS):
            await self.read_run(repo, run)
            n += 1
        jobs = await self.state.jobs_unread(repo["_id"], LOGS_PER_PASS + 1)
        if len(jobs) > LOGS_PER_PASS:
            log.info("repository %s has more than %d finished jobs to read; the rest "
                     "wait for the next pass", repo["_id"], LOGS_PER_PASS)
        for run_id, job in jobs[:LOGS_PER_PASS]:
            await self.read_job(repo, run_id, job)
            n += 1
        return n

    async def _read(self, repo: dict, path: str, params: Optional[dict] = None) -> dict:
        """One of the caches' reads, its JSON or {} when GitHub refuses it
        (the App may not hold what a repository's cache limits need); a
        rate limit is still waited out by the caller."""
        try:
            a = await self._get(repo, path, params=params)
        except Problem as e:
            if e.code == "github_rate_limited":
                raise
            log.info("github caches: %s refused (%s)", path, e.code)
            return {}
        return a.data if isinstance(a.data, dict) else {}

    async def read_caches(self, repo: dict) -> None:
        usage = await self._read(repo, "/actions/cache/usage")
        c = await self._read(repo, "/actions/caches",
                             {"per_page": CACHES_MAX, "sort": "last_accessed_at",
                              "direction": "desc"})
        limit = await self._read(repo, "/actions/cache/storage-limit")
        retention = await self._read(repo, "/actions/cache/retention-limit")
        listed = c.get("actions_caches")
        caches = [{"size_in_bytes": reduce._int(x.get("size_in_bytes")),
                   "last_accessed_at": reduce.ts(x.get("last_accessed_at")),
                   "created_at": reduce.ts(x.get("created_at")),
                   "untrusted": reduce.untrusted(key=x.get("key"), ref=x.get("ref"))}
                  for x in listed or [] if isinstance(x, dict)]
        await self.state.set_repo_caches(repo["_id"], {
            "cache_bytes": reduce._int(usage.get("active_caches_size_in_bytes")),
            "cache_count": reduce._int(usage.get("active_caches_count")),
            "cache_limit_gb": reduce._int(limit.get("max_cache_size_gb")),
            "cache_retention_days": reduce._int(retention.get("max_cache_retention_days")),
            "caches": caches, "caches_observed_at": clock.now()})

    async def page(self, repo: dict, job_id: int, *, start: int, count: int,
                   find: str = "") -> Optional[dict]:
        """Lines `start` to `start + count` of a finished job's log, read
        from GitHub again when it is not kept; None when GitHub has none.
        With `find`, the lines from `start` holding those words instead,
        each with the lines around it (`found`)."""
        data = await self.logs.get(job_id)
        text = data.decode("utf-8", errors="replace") if data is not None else \
            await self.fetch_log(repo, job_id, "log")
        if text is None:
            return None
        lines = text.splitlines()
        count = max(1, min(PAGE_LINES_MAX, count))
        start = max(0, start)
        if find.strip():
            return {"job_id": job_id, "start": start, "total_lines": len(lines),
                    **found(lines, find, start=start, count=count)}
        return {"job_id": job_id, "start": start, "lines": lines[start:start + count],
                "total_lines": len(lines), "more": start + count < len(lines)}


AROUND = 5


def found(lines: list[str], words: str, *, start: int, count: int) -> dict:
    """The lines from `start` holding `words` (case ignored), each with
    `AROUND` lines before and after, joined where they touch; at most
    `count` lines, `next_start` going on from the first match left out."""
    want = words.strip().casefold()
    hits = [i for i in range(start, len(lines)) if want in lines[i].casefold()]
    numbers: list[int] = []
    next_start = None
    for i in hits:
        window = [n for n in range(max(start, i - AROUND), min(len(lines), i + AROUND + 1))
                  if not numbers or n > numbers[-1]]
        if numbers and len(numbers) + len(window) > count:
            next_start = i
            break
        numbers.extend(window[:count - len(numbers)])
    return {"find": words.strip(), "matches": len(hits), "numbers": numbers,
            "lines": [lines[n] for n in numbers], "more": next_start is not None,
            "next_start": next_start}
