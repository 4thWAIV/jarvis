"""github_read.py — reading CI and pull request state from this JARVIS's copy.

Design: docs/planning/github-intake/design.md, "Agents waiting without
polling GitHub" and "What agents can see". The one set of reads behind the
page's `/api/github/*` (github_api.py), the brain's tools and the agents'
tools (`ci_runs`, `ci_run`, `ci_wait`, `pull_request_status`, `github_repos`
in server.py): every one answers from `github_state.GithubState` and
never makes a request, to GitHub or to the team server.

An answer is two parts, never mixed (`Answer`): `facts`, JARVIS's own
(IDs, status words, conclusions, SHAs, numbers, times: every word passes
through `_word` or `_sha`, so GitHub cannot put a sentence there), and
`untrusted`, everything people can write (workflow, job, step and check
names, branch names, titles, commit messages, logins, the watched
repositories' names), keyed by what it names. `render` puts the second
inside the caller's untrusted wrapper (server._wrap_untrusted); the route
returns both as they are for the page to draw as text.

A repository not on the watched list answers `not_watched` and names the
list; one the App can no longer read answers `repo_unavailable`. Every
answer says how fresh it is (`feed_age_sec`, `stale`) and what the state
covers (`runs_since`, `truncated`).
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from jarvis import github_state
from jarvis import github_wire as wire

# The longest an agent's `ci_wait` holds (the design: at most 300 s) and the
# default; the brain's is far shorter so it never holds a turn.
AGENT_WAIT_MAX_SEC = 300
BRAIN_WAIT_MAX_SEC = 15
# If no run appears for the commit within this, the answer is `no_run`.
APPEAR_SEC_DEFAULT = 60
# One answer lists at most this many runs, and a run at most this many jobs.
RUNS_MAX = 20
JOBS_MAX = 60
# A run in one of these is settled; anything else (queued, in_progress,
# waiting, requested, pending, or `unknown` for a run seen only through its
# jobs) is still going.
DONE = "completed"
# A check or job that finished well.
PASSED = {"success", "neutral", "skipped"}

_WORD = re.compile(r"[a-z0-9_]{1,40}")
_SHA = re.compile(r"[0-9a-f]{7,64}")


def _word(value: object) -> Optional[str]:
    """A status word as GitHub's enumerations spell them; anything else is
    `other`, so a hostile value never reaches JARVIS's own lines."""
    if value is None:
        return None
    text = str(value).lower()
    return text if _WORD.fullmatch(text) else "other"


def _sha(value: object) -> str:
    text = str(value or "").lower()
    return text if _SHA.fullmatch(text) else ""


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() if when else None


@dataclass
class Answer:
    facts: dict
    untrusted: dict[str, str] = field(default_factory=dict)

    @property
    def status(self) -> str:
        return str(self.facts.get("status", ""))

    def to_json(self) -> dict:
        return {**self.facts, "untrusted": self.untrusted}


def _refuse(status: str, **facts) -> Answer:
    return Answer({"status": status, **facts})


# -- scope and freshness ---------------------------------------------------------------

def _gate(feed: github_state.GithubFeed, state: github_state.GithubState,
          signed_in: bool) -> Optional[Answer]:
    """Why nothing can be read now, or None when the state is there."""
    if not signed_in:
        return _refuse("unavailable", reason="not_signed_in")
    if not feed.offered:
        return _refuse("unavailable", reason="not_offered")
    if not state.loaded:
        return _refuse("unavailable", reason="loading")
    return None


def _freshness(state: github_state.GithubState, repo: Optional[wire.GithubRepo] = None) -> dict:
    age = state.feed_age()
    cover = state.coverage
    out = {"feed_age_sec": None if age is None else round(age), "stale": state.stale()}
    if cover is not None:
        out["runs_since"] = _iso(cover.runs_since)
        if repo is not None:
            out["truncated"] = repo.repo_id in cover.truncated
    return out


Scoped = tuple[Optional[wire.GithubRepo], Optional[Answer]]


def scope(feed: github_state.GithubFeed, state: github_state.GithubState, repo: object,
          signed_in: bool) -> Scoped:
    """The watched repository named, or the answer that says why not."""
    gate = _gate(feed, state, signed_in)
    if gate is not None:
        return None, gate
    name = str(repo or "").strip()
    if not re.fullmatch(wire.REPO_FULL_NAME, name):
        return None, _refuse("invalid_repo", **_freshness(state))
    found = state.repo_named(name)
    if found is None:
        listed = state.repos()
        return None, Answer(
            {"status": "not_watched", "watched_count": len(listed), **_freshness(state)},
            {"watched": "\n".join(r.full_name for r in listed) or "(none)"})
    if found.status != "active":
        return None, Answer({"status": "repo_unavailable", "repo_id": found.repo_id,
                             "repo_status": _word(found.status), **_freshness(state, found)})
    return found, None


# -- one run ---------------------------------------------------------------------------

def _elapsed(start: Optional[datetime], end: Optional[datetime]) -> Optional[int]:
    """Seconds from `start` to `end`, or to now while it has not ended."""
    if start is None:
        return None
    return max(0, round(((end or datetime.now(timezone.utc)) - start).total_seconds()))


def _times(created: Optional[datetime], started: Optional[datetime],
           completed: Optional[datetime]) -> dict:
    out = {"created_at": _iso(created), "started_at": _iso(started),
           "completed_at": _iso(completed), "elapsed_sec": _elapsed(started, completed)}
    return {k: v for k, v in out.items() if v is not None}


def _log(job: wire.GithubJob, untrusted: dict) -> dict:
    """What the team server read from the finished job's log, once: each
    actions/cache use (hit, miss, saved; the keys are other people's words),
    a failed job's annotations, and in the untrusted part its error lines and
    the last lines of each failed step. `ci_job_log` reads the log itself."""
    log = job.log
    out = {"state": _word(log.state), "read_at": _iso(log.read_at), "lines": log.lines,
           "size_bytes": log.size_bytes}
    if log.caches:
        out["caches"] = []
        for i, c in enumerate(log.caches, 1):
            out["caches"].append({"n": i, "outcome": _word(c.outcome)})
            if c.untrusted.get("key"):
                untrusted[f"job {job.job_id} cache {i} key"] = c.untrusted["key"]
    if log.annotations:
        out["annotations"] = []
        for i, a in enumerate(log.annotations, 1):
            out["annotations"].append({"n": i, "level": _word(a.level),
                                       "start_line": a.start_line, "end_line": a.end_line})
            for key in ("path", "title", "message"):
                if a.untrusted.get(key):
                    untrusted[f"job {job.job_id} annotation {i} {key}"] = a.untrusted[key]
    for key in ("errors", "failed_tail"):
        if log.untrusted.get(key):
            untrusted[f"job {job.job_id} {key}"] = log.untrusted[key]
    return {k: v for k, v in out.items() if v is not None}


def _job(job: wire.GithubJob, untrusted: dict, steps: str, link: str) -> dict:
    """A job as GitHub gave it: its state and times, its runner (`runner_id`
    null until GitHub assigns one; its name, group and the labels it asked
    for are other people's words) and how current this copy is: `seen`
    (webhook, or refresh: read from GitHub's jobs list) and `as_of`, when
    GitHub last said so."""
    failed = [s.number for s in job.steps
              if s.status == DONE and s.conclusion not in PASSED]
    out = {"job_id": job.job_id, "status": _word(job.status),
           "conclusion": _word(job.conclusion), "attempt": job.run_attempt,
           **_times(job.created_at, job.started_at, job.completed_at),
           "runner_id": job.runner_id,
           "runner_assigned": job.runner_id is not None or bool(job.untrusted.get("runner_name")),
           "seen": _word(job.seen), "as_of": _iso(job.as_of)}
    if failed:
        out["failed_steps"] = failed
    for key in ("name", "runner_name", "runner_group_name", "labels"):
        if job.untrusted.get(key):
            untrusted[f"job {job.job_id} {key}"] = job.untrusted[key]
    if link:
        untrusted[f"job {job.job_id} link"] = f"{link}/job/{job.job_id}"
    if job.log is not None:
        out["log"] = _log(job, untrusted)
    elif job.status == DONE and job.conclusion != "skipped":
        out["log"] = {"state": "not_read_yet"}
    show = job.steps if steps == "all" else [
        s for s in job.steps if s.number in failed or s.status == "in_progress"]
    if show:
        out["steps"] = []
        for s in show:
            out["steps"].append({"number": s.number, "status": _word(s.status),
                                 "conclusion": _word(s.conclusion),
                                 **_times(None, s.started_at, s.completed_at)})
            if s.untrusted.get("name"):
                untrusted[f"job {job.job_id} step {s.number} name"] = s.untrusted["name"]
    return out


def _brief(job: wire.GithubJob, untrusted: dict) -> dict:
    """A job that needs no reading, on one line: it passed, or was skipped."""
    out = {"job_id": job.job_id, "status": _word(job.status),
           "conclusion": _word(job.conclusion),
           "elapsed_sec": _elapsed(job.started_at, job.completed_at)}
    if job.untrusted.get("name"):
        untrusted[f"job {job.job_id} name"] = job.untrusted["name"]
    return {k: v for k, v in out.items() if v is not None}


def _needs_reading(job: wire.GithubJob) -> bool:
    """A job the reader came for: failed, or not finished."""
    return job.status != DONE or job.conclusion not in PASSED


def _run(run: wire.GithubRun, untrusted: dict, *, steps: str = "failed",
         jobs: bool = True) -> dict:
    """A run. With `steps` "failed" (the default) its failed and unfinished
    jobs are given in full, with their failed or running steps and what
    their logs showed, every other job on one line, and its artifacts
    counted; with "all", every job, step and artifact in full."""
    out = {"run_id": run.run_id, "run_number": run.run_number, "attempt": run.run_attempt,
           "event": _word(run.event), "head_sha": _sha(run.head_sha),
           "status": _word(run.status), "conclusion": _word(run.conclusion),
           **_times(run.created_at, run.run_started_at,
                    run.updated_at if run.status == DONE else None),
           "updated_at": _iso(run.updated_at)}
    link = ""
    if untrusted.get("repo"):
        link = f"https://github.com/{untrusted['repo']}/actions/runs/{run.run_id}"
        untrusted[f"run {run.run_id} link"] = link
    if run.pull_numbers:
        out["pulls"] = list(run.pull_numbers)
    for key in ("workflow_name", "head_branch", "display_title", "head_commit_message", "actor"):
        if run.untrusted.get(key):
            untrusted[f"run {run.run_id} {key}"] = run.untrusted[key]
    if run.duration_ms is not None:
        out["duration_sec"] = round(run.duration_ms / 1000)
    if run.attempts:
        out["earlier_attempts"] = [_attempt(a) for a in run.attempts]
    if run.approvals:
        out["waiting_on_approval"] = []
        for i, a in enumerate(run.approvals, 1):
            out["waiting_on_approval"].append({
                "n": i, "environment_id": a.environment_id, "wait_timer_min": a.wait_timer,
                "wait_timer_started_at": _iso(a.wait_timer_started_at)})
            if a.untrusted.get("environment"):
                untrusted[f"run {run.run_id} approval {i} environment"] = a.untrusted["environment"]
    if run.artifacts is not None and steps != "all":
        out["artifacts"] = len(run.artifacts)
    elif run.artifacts is not None:
        out["artifacts"] = []
        for a in run.artifacts:
            out["artifacts"].append({"artifact_id": a.artifact_id, "size_bytes": a.size_in_bytes,
                                     "expired": a.expired, "expires_at": _iso(a.expires_at)})
            if a.untrusted.get("name"):
                untrusted[f"artifact {a.artifact_id} name"] = a.untrusted["name"]
    shown = run.jobs[:JOBS_MAX]
    failed = sum(1 for j in run.jobs if j.status == DONE and j.conclusion not in PASSED)
    out["jobs"] = len(run.jobs)
    if failed:
        out["jobs_failed"] = failed
    if jobs and run.jobs:
        out["job_list"] = [_job(j, untrusted, steps, link)
                           if steps == "all" or _needs_reading(j) else _brief(j, untrusted)
                           for j in shown]
        if len(run.jobs) > len(shown):
            out["jobs_truncated"] = True
    return out


def _attempt(a: wire.GithubAttempt) -> dict:
    """An earlier attempt: how its jobs ended, the failed ones by id (read
    with `ci_job_log`)."""
    failed = [j.job_id for j in a.jobs if j.status == DONE and j.conclusion not in PASSED]
    return {"attempt": a.attempt, "jobs": len(a.jobs), "failed_jobs": failed,
            "conclusion": "failure" if failed else
            ("success" if a.jobs and all(j.status == DONE for j in a.jobs) else "unknown")}


def _branch_of(run: wire.GithubRun) -> str:
    return run.untrusted.get("head_branch", "")


def _matching(runs: list[wire.GithubRun], *, branch: str = "", sha: str = "") -> list[wire.GithubRun]:
    out = runs
    if sha:
        out = [r for r in out if r.head_sha.lower().startswith(sha)]
    if branch:
        out = [r for r in out if _branch_of(r) == branch]
    return out


def _latest_commit(runs: list[wire.GithubRun]) -> list[wire.GithubRun]:
    """The runs of the newest commit among `runs` (they come newest first)."""
    if not runs:
        return []
    head = runs[0].head_sha
    return [r for r in runs if r.head_sha == head]


def _given_sha(sha: object) -> Optional[str]:
    text = str(sha or "").strip().lower()
    return text if _SHA.fullmatch(text) else None


def ci_runs(feed, state, repo, *, branch: object = "", sha: object = "", limit: object = 10,
            signed_in: bool = True) -> Answer:
    """The runs held for a repository, newest first, optionally of one branch
    or commit: each with its status, conclusion and jobs' counts (no steps:
    `ci_run` has them)."""
    found, refused = scope(feed, state, repo, signed_in)
    if refused is not None:
        return refused
    want_sha = _given_sha(sha) if sha else ""
    if sha and want_sha is None:
        return _refuse("invalid_sha", **_freshness(state, found))
    try:
        count = max(1, min(RUNS_MAX, int(limit)))
    except (TypeError, ValueError):
        count = 10
    runs = _matching(state.runs(found.repo_id), branch=str(branch or ""), sha=want_sha or "")
    untrusted: dict[str, str] = {"repo": found.full_name}
    listed = [_run(r, untrusted, jobs=False) for r in runs[:count]]
    return Answer({"status": "ok", "repo_id": found.repo_id, "runs": listed,
                   "runs_total": len(runs), **_freshness(state, found)}, untrusted)


def ci_run(feed, state, repo, *, run_id: object = None, sha: object = "", branch: object = "",
           steps: str = "failed", signed_in: bool = True) -> Answer:
    """One run with its jobs and steps by `run_id`; or, by `sha`, every run
    of that commit (one a workflow); or, by `branch`, every run of the
    branch's newest commit. Steps shown are the failed ones unless
    `steps` is `all`."""
    found, refused = scope(feed, state, repo, signed_in)
    if refused is not None:
        return refused
    steps = "all" if steps == "all" else "failed"
    untrusted: dict[str, str] = {"repo": found.full_name}
    if run_id not in (None, ""):
        try:
            run = state.run(found.repo_id, int(run_id))
        except (TypeError, ValueError):
            return _refuse("invalid_run_id", **_freshness(state, found))
        runs = [run] if run else []
    elif sha:
        want = _given_sha(sha)
        if want is None:
            return _refuse("invalid_sha", **_freshness(state, found))
        runs = _matching(state.runs(found.repo_id), sha=want)
    elif branch:
        runs = _latest_commit(_matching(state.runs(found.repo_id), branch=str(branch)))
    else:
        return _refuse("need_run_sha_or_branch", **_freshness(state, found))
    if not runs:
        return Answer({"status": "no_run", "repo_id": found.repo_id, **_freshness(state, found)},
                      untrusted)
    runs = runs[:RUNS_MAX]
    return Answer({"status": "ok", "repo_id": found.repo_id,
                   "runs": [_run(r, untrusted, steps=steps) for r in runs],
                   **_freshness(state, found)}, untrusted)


# -- pull requests ---------------------------------------------------------------------

def _checks_state(checks: Optional[wire.GithubChecks]) -> tuple[str, dict]:
    """`green` (every result passed), `failing` (one did not), `pending`
    (one is not finished) or `none` (GitHub has reported none), and the
    counts."""
    if checks is None or not checks.checks:
        return "none", {"total": 0}
    total = len(checks.checks)
    pending = sum(1 for c in checks.checks if c.status != DONE)
    failed = sum(1 for c in checks.checks if c.status == DONE and c.conclusion not in PASSED)
    passed = total - pending - failed
    state = "failing" if failed else "pending" if pending else "green"
    return state, {"total": total, "passed": passed, "failed": failed, "pending": pending}


def pull_request_status(feed, state, repo, number: object, *,
                        signed_in: bool = True) -> Answer:
    """Whether pull request N's checks are green, and its mergeable state:
    every check result GitHub reported for its head commit (`required` says
    which a ruleset requires, null when that is not known) and
    `mergeable_state` (clean, blocked, behind, dirty, unstable, unknown)."""
    found, refused = scope(feed, state, repo, signed_in)
    if refused is not None:
        return refused
    try:
        n = int(number)
    except (TypeError, ValueError):
        return _refuse("invalid_number", **_freshness(state, found))
    pull = state.pull(found.repo_id, n)
    if pull is None:
        return Answer({"status": "no_pull", "repo_id": found.repo_id, "number": n,
                       **_freshness(state, found)}, {"repo": found.full_name})
    untrusted: dict[str, str] = {"repo": found.full_name}
    for key in ("title", "base_ref", "head_ref", "author"):
        if pull.untrusted.get(key):
            untrusted[f"pull {n} {key}"] = pull.untrusted[key]
    checks = state.checks(found.repo_id, pull.head_sha)
    verdict, counts = _checks_state(checks)
    shown = []
    for c in (checks.checks if checks else [])[:JOBS_MAX]:
        shown.append({"key": _check_key(c.key), "source": _word(c.source),
                      "status": _word(c.status), "conclusion": _word(c.conclusion),
                      "required": c.required})
        if c.untrusted.get("name"):
            untrusted[f"check {_check_key(c.key)} name"] = c.untrusted["name"]
    facts = {"status": "ok", "repo_id": found.repo_id, "number": n, "state": _word(pull.state),
             "draft": pull.draft, "merged": pull.merged, "head_sha": _sha(pull.head_sha),
             "mergeable": pull.mergeable, "mergeable_state": _word(pull.mergeable_state),
             "review_state": _word(pull.review_state), "checks_state": verdict,
             "checks_green": verdict == "green", "checks": counts, "check_results": shown,
             "updated_at": _iso(pull.updated_at), **_freshness(state, found)}
    return Answer(facts, untrusted)


def _check_key(key: str) -> str:
    """A check's key, `check_run:<id>`, `check_suite:<id>` or
    `status:<context>`: the context is the one part people write, so it
    is the ordinal of the name in the untrusted block that identifies it,
    not the key's own text."""
    head, _, rest = str(key).partition(":")
    if head in ("check_run", "check_suite") and rest.isdigit():
        return f"{head}:{rest}"
    return f"{'status' if head == 'status' else 'check'}:{hashlib.sha256(rest.encode()).hexdigest()[:8]}"


# -- the repositories ------------------------------------------------------------------

def repos(feed, state, signed_in: bool = True) -> Answer:
    """The watched repositories as this JARVIS holds them, each with its
    status and what is held of it."""
    gate = _gate(feed, state, signed_in)
    if gate is not None:
        return gate
    listed = state.repos()
    untrusted = {f"repo {r.repo_id}": r.full_name for r in listed}
    out = [{"repo_id": r.repo_id, "status": _word(r.status),
            "last_delivery_at": _iso(r.last_delivery_at),
            "last_reconciled_at": _iso(r.last_reconciled_at),
            "runs": len(state.runs(r.repo_id)), "pulls": len(state.pulls(r.repo_id))}
           for r in listed]
    return Answer({"status": "ok", "repos": out, **_freshness(state)}, untrusted)


# -- waiting ---------------------------------------------------------------------------

def _evaluate(state, repo_id: int, run_id: Optional[int], sha: str, workflows: list[str],
              expect: int) -> tuple[str, list[wire.GithubRun]]:
    """`settled`, `running` or `absent`, and the runs it looked at."""
    if run_id is not None:
        run = state.run(repo_id, run_id)
        if run is None:
            return "absent", []
        return ("settled" if run.status == DONE else "running"), [run]
    runs = [r for r in state.runs(repo_id) if r.head_sha.lower().startswith(sha)]
    if any(r.status != DONE for r in runs):
        return "running", runs
    if workflows:
        have = {r.untrusted.get("workflow_name", "").lower() for r in runs}
        ok = all(w in have for w in workflows)
    else:
        ok = len(runs) >= max(1, expect)
    return ("settled" if ok else "absent"), runs


def _wanted(workflows: object) -> list[str]:
    if isinstance(workflows, str):
        workflows = [workflows]
    if not isinstance(workflows, (list, tuple)):
        return []
    return [str(w).strip().lower() for w in workflows if str(w).strip()][:20]


def _int(value: object, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


async def ci_wait(feed, state, repo, *, run_id: object = None, sha: object = "",
                  workflow: object = None, expect: object = None, timeout_sec: object = None,
                  appear_sec: object = None, cap_sec: int = AGENT_WAIT_MAX_SEC,
                  signed_in: Callable[[], bool] = lambda: True) -> Answer:
    """Hold until the run (or every run of the commit) completes, on this
    copy of the state: no request to GitHub, none to the team server. The
    answer is `settled` (each run's conclusion and each job's, with failed
    steps), `timeout` (the current state: call again with the same
    arguments, it is free), `no_run` (none appeared within `appear_sec`),
    `stale` (the feed has not been reached for a minute), `not_watched`,
    `repo_unavailable` or `unavailable`."""
    found, refused = scope(feed, state, repo, signed_in())
    if refused is not None:
        return refused
    window = _freshness(state, found)
    want_id: Optional[int] = None
    want_sha = ""
    if run_id not in (None, ""):
        try:
            want_id = int(run_id)
        except (TypeError, ValueError):
            return _refuse("invalid_run_id", **window)
    else:
        want_sha = _given_sha(sha) or ""
        if not want_sha:
            return _refuse("need_run_or_sha", **window)
    names = _wanted(workflow)
    count = _int(expect, 0, 0, 20)
    timeout = _int(timeout_sec, cap_sec, 1, cap_sec)
    appear = _int(appear_sec, APPEAR_SEC_DEFAULT, 0, cap_sec)
    started = time.monotonic()

    def answer(status: str, runs: list[wire.GithubRun], **more) -> Answer:
        untrusted: dict[str, str] = {"repo": found.full_name}
        listed = [_run(r, untrusted) for r in runs[:RUNS_MAX]]
        return Answer({"status": status, "repo_id": found.repo_id, "runs": listed,
                       "waited_sec": round(time.monotonic() - started, 1), **more,
                       **_freshness(state, found)}, untrusted)

    while True:
        if not signed_in():
            return _refuse("unavailable", reason="not_signed_in")
        kind, runs = _evaluate(state, found.repo_id, want_id, want_sha, names, count)
        if kind == "settled":
            return answer("settled", runs)
        if state.stale():
            return answer("stale", runs)
        elapsed = time.monotonic() - started
        if kind == "absent" and elapsed >= appear:
            return answer("no_run", runs)
        remaining = timeout - elapsed
        if remaining <= 0:
            return answer("timeout", runs)
        # Never sleep past the moment the feed would turn stale, or the
        # moment no run would be taken as never coming.
        age = state.feed_age() or 0.0
        slice_sec = min(remaining, max(0.1, github_state.STALE_AFTER_SEC - age + 0.1))
        if kind == "absent":
            slice_sec = min(slice_sec, max(0.05, appear - elapsed))
        await state.wait_change(slice_sec)


# -- rendering -------------------------------------------------------------------------

# A tool's whole reply is cut at 1,500 characters (server.TOOL_RESULT_CAP), so
# an answer is read a page at a time: each page holds a piece of the facts
# (JARVIS's own JSON, cut exactly, so the pieces join back) and a piece of
# what people wrote, each walled on its own, and its header says how to get
# the next. Sized so the header, both pieces and the wall's tags fit.
FACTS_PAGE = 680
UNTRUSTED_PAGE = 420
WORDS_MAX = 100


def _compact(value):
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def _line(words: str) -> str:
    """What a person wrote, on one line and bounded."""
    one = " ".join(str(words).split())
    return one[:WORDS_MAX] + "…" if len(one) > WORDS_MAX else one


def _entry(label: str, text: str) -> str:
    """One untrusted entry: a name or title on one bounded line; lines read
    from a log (a log's page, its error lines, a failed step's last lines)
    as a block, every line whole, since they are what the reader came for.
    Their length is bounded where they were read, and the pages carry them."""
    text = str(text)
    if "\n" in text:
        return f"{label}:\n{text}"
    return f"{label}: {_line(text)}"


def _cut(text: str, size: int) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


def _cut_lines(text: str, size: int) -> list[str]:
    """`text` in pieces of at most `size`, each ending at a line's end where
    one falls in its second half, so a page never splits a log line the
    reader has to put back together; the pieces still join back exactly."""
    out, i = [], 0
    while i < len(text):
        end = min(len(text), i + size)
        if end < len(text):
            nl = text.rfind("\n", i + size // 2, end)
            if nl != -1:
                end = nl + 1
        out.append(text[i:end])
        i = end
    return out or [""]


def page_sizes(room: Optional[int]) -> tuple[int, int]:
    """How much of the facts and of the untrusted words fit a page of
    `room` characters: the brain's pages (1,500) as above, an agent's in
    proportion, leaving the header and the wall's tags their room."""
    if room is None or room <= 1500:
        return FACTS_PAGE, UNTRUSTED_PAGE
    usable = room - 2000 + FACTS_PAGE + UNTRUSTED_PAGE
    return usable * 2 // 5, usable * 3 // 5


def pages(answer: Answer, room: Optional[int] = None) -> list[tuple[str, str]]:
    """The answer's pages: (a piece of the facts' JSON, a piece of the
    untrusted lines), as many as the longer of the two needs."""
    facts_size, words_size = page_sizes(room)
    facts = _cut(json.dumps(_compact(answer.facts), separators=(",", ":")), facts_size)
    words = _cut_lines("\n".join(_entry(label, text)
                                 for label, text in answer.untrusted.items()), words_size)
    count = max(len(facts), len(words))
    return [(facts[i] if i < len(facts) else "", words[i] if i < len(words) else "")
            for i in range(count)]


# -- caches and job logs -----------------------------------------------------------------

def ci_caches(feed, state, repo, *, signed_in: bool = True) -> Answer:
    """A watched repository's Actions caches as GitHub last said (each
    sweep): their total size and count, GitHub's limit and retention for
    them, and the newest used, each with its size and times (keys and refs
    in the untrusted part). Whether a job's cache hit is on the job, in
    `ci_run`'s `log`."""
    found, refused = scope(feed, state, repo, signed_in)
    if refused is not None:
        return refused
    untrusted: dict[str, str] = {"repo": found.full_name}
    caches = []
    for i, c in enumerate(found.caches, 1):
        caches.append({"n": i, "size_bytes": c.size_in_bytes,
                       "last_accessed_at": _iso(c.last_accessed_at),
                       "created_at": _iso(c.created_at)})
        for key in ("key", "ref"):
            if c.untrusted.get(key):
                untrusted[f"cache {i} {key}"] = c.untrusted[key]
    return Answer({"status": "ok" if found.caches_observed_at else "not_read_yet",
                   "repo_id": found.repo_id, "total_bytes": found.cache_bytes,
                   "count": found.cache_count, "limit_gb": found.cache_limit_gb,
                   "retention_days": found.cache_retention_days,
                   "observed_at": _iso(found.caches_observed_at), "caches": caches,
                   **_freshness(state, found)}, untrusted)


LOG_PAGE_LINES = 200


FIND_MAX = 200


async def ci_job_log(feed, state, repo, job_id: object, *, fetch, start: object = 0,
                     count: object = LOG_PAGE_LINES, find: object = "",
                     signed_in: bool = True) -> Answer:
    """Lines of a finished job's log, from the team server (which keeps it,
    or reads it from GitHub through the App): never a request to GitHub from
    here. Every line is other people's words. GitHub gives no log for a job
    still running (`job_running`). `fetch(path)` is the team server call:
    (status, body)."""
    found, refused = scope(feed, state, repo, signed_in)
    if refused is not None:
        return refused
    if not feed.logs_offered():
        return _refuse("unavailable", reason="logs_not_offered", **_freshness(state, found))
    try:
        job, first = int(job_id), max(0, int(start or 0))
        many = max(1, min(500, int(count or LOG_PAGE_LINES)))
    except (TypeError, ValueError):
        return _refuse("invalid_job_id", **_freshness(state, found))
    words = " ".join(str(find or "").split())[:FIND_MAX]
    query = f"?start={first}&count={many}"
    if words:
        query += "&find=" + urllib.parse.quote(words)
    status, body = await fetch(f"/api/v1/github/repos/{found.repo_id}/jobs/{job}/log{query}")
    if status != 200 or not isinstance(body, dict):
        code = ((body or {}).get("error") or {}).get("code") if isinstance(body, dict) else None
        return _refuse(_word(code) or "unavailable", job_id=job, **_freshness(state, found))
    lines = [str(x) for x in body.get("lines") or []]
    if words:
        numbers = [int(n) for n in body.get("numbers") or []]
        shown = [f"{n}: {line}" for n, line in zip(numbers, lines)]
        return Answer({"status": "ok", "repo_id": found.repo_id, "job_id": job,
                       "matches": body.get("matches"), "count": len(lines),
                       "total_lines": body.get("total_lines"), "more": bool(body.get("more")),
                       "next_start": body.get("next_start")},
                      {"repo": found.full_name, "find": words,
                       f"job {job} lines found (number: line)": "\n".join(shown) + "\n"})
    return Answer({"status": "ok", "repo_id": found.repo_id, "job_id": job,
                   "start": body.get("start"), "count": len(lines),
                   "total_lines": body.get("total_lines"), "more": bool(body.get("more")),
                   "next_start": first + len(lines) if body.get("more") else None},
                  {"repo": found.full_name, f"job {job} log": "\n".join(lines) + "\n"})


def render(answer: Answer, wrap: Callable[[str], str], tool: str, page: object = 1,
           room: Optional[int] = None) -> str:
    """One page of the answer as the brain and agents read it: JARVIS's own
    facts as JSON, then what people wrote inside the untrusted block
    (`wrap`: server._wrap_untrusted with the github name). A reply of more
    than one page says to call `tool` again with the next."""
    parts = pages(answer, room)
    n = _int(page, 1, 1, len(parts)) if str(page).isdigit() else 1
    if str(page).isdigit() and int(page) > len(parts):
        return f"This answer has {len(parts)} page(s); there is no page {int(page)}."
    facts, words = parts[n - 1]
    head = f"GitHub state held by JARVIS (no GitHub request made), page {n} of {len(parts)}."
    if n < len(parts):
        head += f" Call {tool} again with page {n + 1} for the rest; the pieces join back."
    text = f"{head}\n{facts}"
    if words:
        text += "\n" + wrap(words)
    return text
