"""What a GitHub object becomes in the team server's state: pure functions, no
database. A webhook payload and a REST answer describe a run, a job, a pull
request or a release in the same shape, so one set of readers serves both the
webhook route and reconciliation.

Free text anyone can write (titles, branch and tag names, workflow, job, step
and check names, logins, commit messages) goes into each record's `untrusted`
map and nowhere else (see github_models). Everything else is a fact: an ID, a
status, a SHA, a time. A field GitHub does not send is left out, never
invented.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from teamserver import clock

MIN_TIME = datetime(1970, 1, 1, tzinfo=timezone.utc)
TEXT_MAX = 2000                  # one free-text value, cut to this many characters
# A job moves forward through these and never back.
# What github_details reads of a run, kept across its deliveries.
RUN_READ = ("artifacts", "approvals", "duration_ms")
JOB_RANK = {"queued": 0, "waiting": 1, "pending": 1, "in_progress": 2, "completed": 3}
SUMMARY = {"changes_requested": 3, "approved": 2, "commented": 1}


def ts(value) -> Optional[datetime]:
    """An ISO time as GitHub writes it, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def text(value) -> Optional[str]:
    return value[:TEXT_MAX] if isinstance(value, str) else None


def untrusted(**fields) -> dict[str, str]:
    """Only the free text that is there."""
    return {k: t for k, v in fields.items() if (t := text(v)) is not None}


def _int(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _login(user) -> Optional[str]:
    return user.get("login") if isinstance(user, dict) else None


# -- runs -----------------------------------------------------------------------------

def run_stamp(run: dict) -> tuple[int, datetime]:
    return (run.get("run_attempt") or 0, run.get("updated_at") or MIN_TIME)


def read_run(repo_id: int, obj: dict) -> Optional[dict]:
    """A workflow run, from `workflow_run` or the REST run object."""
    run_id = _int(obj.get("id"))
    if run_id is None or not isinstance(obj.get("head_sha"), str):
        return None
    commit = obj.get("head_commit") if isinstance(obj.get("head_commit"), dict) else {}
    pulls = [p["number"] for p in obj.get("pull_requests") or []
             if isinstance(p, dict) and _int(p.get("number")) is not None]
    return {
        "repo_id": repo_id, "run_id": run_id, "workflow_id": _int(obj.get("workflow_id")),
        "run_number": _int(obj.get("run_number")),
        "run_attempt": _int(obj.get("run_attempt")) or 1,
        "event": str(obj.get("event") or ""), "head_sha": obj["head_sha"],
        "status": str(obj.get("status") or "unknown"),
        "conclusion": obj.get("conclusion") if isinstance(obj.get("conclusion"), str) else None,
        "created_at": ts(obj.get("created_at")), "updated_at": ts(obj.get("updated_at")),
        "run_started_at": ts(obj.get("run_started_at")), "pull_numbers": pulls,
        "stub": False,
        "untrusted": untrusted(
            workflow_name=obj.get("name"), head_branch=obj.get("head_branch"),
            display_title=obj.get("display_title"),
            head_commit_message=commit.get("message"),
            actor=_login(obj.get("actor"))),
    }


def run_stub(repo_id: int, job: dict) -> Optional[dict]:
    """A job can arrive before its run. The run is then only what the job
    knows of it, marked a stub; the run's own delivery replaces it."""
    run_id = _int(job.get("run_id"))
    if run_id is None or not isinstance(job.get("head_sha"), str):
        return None
    return {"repo_id": repo_id, "run_id": run_id, "workflow_id": None, "run_number": None,
            "run_attempt": _int(job.get("run_attempt")) or 1, "event": "",
            "head_sha": job["head_sha"], "status": "unknown", "conclusion": None,
            "created_at": None, "updated_at": None, "run_started_at": None,
            "pull_numbers": [], "stub": True,
            "untrusted": untrusted(workflow_name=job.get("workflow_name"),
                                   head_branch=job.get("head_branch"))}


def merge_run(old: Optional[dict], new: dict) -> Optional[dict]:
    """The run after `new`, or None when `new` is not newer: a run is replaced
    only by a delivery with a later attempt or a later `updated_at`, and a stub
    by anything real. The jobs of the attempt now current stay; an earlier
    attempt's move to `attempts`. What was read of the finished run
    (`RUN_READ`) stays for the same attempt."""
    if old is not None:
        if new["stub"]:
            return None                       # a stub never replaces anything
        if not old.get("stub") and run_stamp(new) <= run_stamp(old):
            return None
    jobs = list((old or {}).get("jobs") or [])
    keep = [j for j in jobs if j["run_attempt"] >= new["run_attempt"]]
    attempts = list((old or {}).get("attempts") or [])
    earlier = [j for j in jobs if j["run_attempt"] < new["run_attempt"]]
    for n in sorted({j["run_attempt"] for j in earlier}):
        if not any(a["attempt"] == n for a in attempts):
            attempts.append({"attempt": n, "jobs": [j for j in earlier if j["run_attempt"] == n]})
    kept = {k: old[k] for k in RUN_READ if old and k in old}
    if old is not None and old.get("run_attempt") != new["run_attempt"]:
        kept = {}                             # a new attempt's own are read again
    return {**new, **kept, "jobs": keep, "attempts": sorted(attempts, key=lambda a: a["attempt"])}


# -- jobs -----------------------------------------------------------------------------

def read_job(obj: dict, *, seen: str = "webhook",
             as_of: Optional[datetime] = None) -> Optional[dict]:
    """A job as GitHub gives it, from `workflow_job` (`seen` webhook) or the
    REST jobs list (`seen` refresh), stamped with when the team server heard
    it (`as_of`)."""
    job_id = _int(obj.get("id"))
    if job_id is None:
        return None
    steps = []
    for s in obj.get("steps") or []:
        if isinstance(s, dict) and _int(s.get("number")) is not None:
            steps.append({
                "number": s["number"], "status": str(s.get("status") or "queued"),
                "conclusion": s.get("conclusion") if isinstance(s.get("conclusion"), str) else None,
                "started_at": ts(s.get("started_at")), "completed_at": ts(s.get("completed_at")),
                "untrusted": untrusted(name=s.get("name"))})
    labels = [x for x in obj.get("labels") or [] if isinstance(x, str)]
    return {"job_id": job_id, "run_attempt": _int(obj.get("run_attempt")) or 1,
            "status": str(obj.get("status") or "queued"),
            "conclusion": obj.get("conclusion") if isinstance(obj.get("conclusion"), str) else None,
            "created_at": ts(obj.get("created_at")),
            "started_at": ts(obj.get("started_at")), "completed_at": ts(obj.get("completed_at")),
            "runner_id": _int(obj.get("runner_id")),
            "seen": seen, "as_of": as_of or clock.now(),
            "steps": steps,
            "untrusted": untrusted(name=obj.get("name"), runner_name=obj.get("runner_name"),
                                   runner_group_name=obj.get("runner_group_name"),
                                   labels=", ".join(labels) if labels else None)}


def step_progress(job: dict) -> tuple[int, int]:
    """How far a job's steps have gone: steps completed, then steps begun.
    Steps only move forward, so a copy with less progress is an older one."""
    done = sum(1 for s in job.get("steps") or [] if s["status"] == "completed")
    begun = sum(1 for s in job.get("steps") or [] if s["status"] != "queued"
                and s["status"] != "pending")
    return done, begun


def job_is_newer(old: dict, new: dict) -> bool:
    """A job is replaced by one with a later status; with the same status, by
    a later `completed_at` (a later start for one not yet complete); with
    those the same, by one whose steps have gone further; with those the
    same too, by a later read of it (`as_of`), so the stamp says when GitHub
    last said so."""
    a, b = JOB_RANK.get(old["status"], -1), JOB_RANK.get(new["status"], -1)
    if b != a:
        return b > a
    key = "completed_at" if new["status"] == "completed" else "started_at"
    t_old, t_new = old.get(key) or MIN_TIME, new.get(key) or MIN_TIME
    if t_new != t_old:
        return t_new > t_old
    p_old, p_new = step_progress(old), step_progress(new)
    if p_new != p_old:
        return p_new > p_old
    return (new.get("as_of") or MIN_TIME) > (old.get("as_of") or MIN_TIME)


def merge_job(run: dict, job: dict) -> bool:
    """Put `job` into `run["jobs"]` when it is newer than the one there; True
    when the run changed. A job of an earlier attempt than the run's is
    ignored."""
    if job["run_attempt"] < run["run_attempt"]:
        return False
    jobs = run["jobs"]
    for i, held in enumerate(jobs):
        if held["job_id"] == job["job_id"]:
            if not job_is_newer(held, job):
                return False
            if held.get("log") and not job.get("log"):
                job = {**job, "log": held["log"]}      # read once, kept
            jobs[i] = job
            return True
    jobs.append(job)
    jobs.sort(key=lambda j: (j["started_at"] or MIN_TIME, j["job_id"]))
    return True


# -- pull requests ----------------------------------------------------------------------

def read_pull(repo_id: int, obj: dict) -> Optional[dict]:
    """A pull request from its payload or REST object. Whether it can merge is
    GitHub's to compute after the event, so what the payload says of it is
    never trusted here: it is read as unknown unless `trust_mergeable`."""
    number = _int(obj.get("number"))
    head = obj.get("head") if isinstance(obj.get("head"), dict) else {}
    base = obj.get("base") if isinstance(obj.get("base"), dict) else {}
    if number is None or not isinstance(head.get("sha"), str):
        return None
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    return {
        "repo_id": repo_id, "number": number,
        "state": "closed" if obj.get("state") == "closed" else "open",
        "draft": bool(obj.get("draft")), "merged": bool(obj.get("merged") or obj.get("merged_at")),
        "head_sha": head["sha"], "head_repo_id": _int(head_repo.get("id")),
        "mergeable": None, "mergeable_state": "unknown",
        "created_at": ts(obj.get("created_at")), "updated_at": ts(obj.get("updated_at")),
        "closed_at": ts(obj.get("closed_at")), "merged_at": ts(obj.get("merged_at")),
        "untrusted": untrusted(title=obj.get("title"), base_ref=base.get("ref"),
                               head_ref=head.get("ref"), author=_login(obj.get("user")))}


def with_mergeable(pull: dict, obj: dict) -> dict:
    """The pull request with the mergeable answer of a REST fetch of it, which
    is GitHub's computed one (null while it still computes)."""
    value = obj.get("mergeable")
    state = obj.get("mergeable_state")
    out = dict(pull)
    out["mergeable"] = value if isinstance(value, bool) else None
    out["mergeable_state"] = state if isinstance(state, str) and value is not None else "unknown"
    return out


def mergeable_known(obj: dict) -> bool:
    return isinstance(obj.get("mergeable"), bool)


def merge_pull(old: Optional[dict], new: dict) -> Optional[dict]:
    """The pull request after `new`; None when `new` is older than what is
    held. What was known of its mergeability and reviews is kept while its
    head and base are the same ones; a new head or base makes it unknown
    again."""
    if old is None:
        return {**new, "review_state": None, "reviews": {}}
    if (new["updated_at"] or MIN_TIME) < (old["updated_at"] or MIN_TIME):
        return None
    out = {**new, "reviews": old.get("reviews") or {}, "review_state": old.get("review_state")}
    same = (old["head_sha"] == new["head_sha"]
            and old["untrusted"].get("base_ref") == new["untrusted"].get("base_ref"))
    if same and new["mergeable"] is None:
        out["mergeable"], out["mergeable_state"] = old["mergeable"], old["mergeable_state"]
    if not same:
        out["reviews"], out["review_state"] = {}, None
    return out


def with_review(pull: dict, reviewer: int, state: str) -> dict:
    """The pull request with one reviewer's latest review. The summary is
    changes_requested while any reviewer's latest asks for changes, else
    approved while any approves, else commented."""
    reviews = {**(pull.get("reviews") or {}), str(reviewer): state}
    best = max(reviews.values(), key=lambda s: SUMMARY.get(s, 0))
    return {**pull, "reviews": reviews, "review_state": best}


def pull_changed(old: Optional[dict], new: dict) -> bool:
    keys = ("state", "draft", "merged", "head_sha", "mergeable", "mergeable_state",
            "review_state", "updated_at", "closed_at", "merged_at", "untrusted")
    return old is None or any(old.get(k) != new.get(k) for k in keys)


# -- checks -----------------------------------------------------------------------------

def read_check_run(obj: dict) -> Optional[tuple[str, dict]]:
    cid, sha = _int(obj.get("id")), obj.get("head_sha")
    if cid is None or not isinstance(sha, str):
        return None
    app = obj.get("app") if isinstance(obj.get("app"), dict) else {}
    done = ts(obj.get("completed_at"))
    return sha, {"key": f"check_run:{cid}", "source": "check_run",
                 "status": str(obj.get("status") or "queued"),
                 "conclusion": obj.get("conclusion") if isinstance(obj.get("conclusion"), str) else None,
                 "started_at": ts(obj.get("started_at")), "completed_at": done,
                 "updated_at": done or ts(obj.get("started_at")),
                 "app_id": _int(app.get("id")), "required": None,
                 "untrusted": untrusted(name=obj.get("name"), app_name=app.get("name"))}


def read_check_suite(obj: dict) -> Optional[tuple[str, dict]]:
    sid, sha = _int(obj.get("id")), obj.get("head_sha")
    if sid is None or not isinstance(sha, str):
        return None
    app = obj.get("app") if isinstance(obj.get("app"), dict) else {}
    return sha, {"key": f"check_suite:{sid}", "source": "check_suite",
                 "status": str(obj.get("status") or "queued"),
                 "conclusion": obj.get("conclusion") if isinstance(obj.get("conclusion"), str) else None,
                 "started_at": ts(obj.get("created_at")), "completed_at": None,
                 "updated_at": ts(obj.get("updated_at")), "app_id": _int(app.get("id")),
                 "required": None, "untrusted": untrusted(app_name=app.get("name"))}


def read_status(obj: dict) -> Optional[tuple[str, dict]]:
    """A commit status event (or one of a combined-status answer): pending is
    in progress, the rest are complete."""
    sha, context = obj.get("sha"), obj.get("context")
    if not isinstance(sha, str) or not isinstance(context, str):
        return None
    state = obj.get("state")
    done = state in ("success", "failure", "error")
    updated = ts(obj.get("updated_at")) or ts(obj.get("created_at"))
    return sha, {"key": f"status:{context[:TEXT_MAX]}", "source": "status",
                 "status": "completed" if done else "in_progress",
                 "conclusion": {"success": "success", "failure": "failure",
                                "error": "failure"}.get(state) if done else None,
                 "started_at": ts(obj.get("created_at")), "completed_at": updated if done else None,
                 "updated_at": updated, "app_id": None, "required": None,
                 "untrusted": untrusted(name=context, description=obj.get("description"))}


def merge_check(held: list[dict], new: dict) -> bool:
    """Put one check result into the commit's list when it is newer than the
    one with its key; True when the list changed."""
    for i, old in enumerate(held):
        if old["key"] == new["key"]:
            if (new["updated_at"] or MIN_TIME) < (old["updated_at"] or MIN_TIME):
                return False
            same = (old["status"], old["conclusion"], old["updated_at"],
                    old["untrusted"]) == (new["status"], new["conclusion"],
                                          new["updated_at"], new["untrusted"])
            if same:
                return False
            held[i] = new
            return True
    held.append(new)
    held.sort(key=lambda c: c["key"])
    return True


# -- releases ---------------------------------------------------------------------------

def read_release(repo_id: int, obj: dict) -> Optional[dict]:
    rid = _int(obj.get("id"))
    if rid is None:
        return None
    return {"repo_id": repo_id, "release_id": rid, "draft": bool(obj.get("draft")),
            "prerelease": bool(obj.get("prerelease")),
            "created_at": ts(obj.get("created_at")), "published_at": ts(obj.get("published_at")),
            "untrusted": untrusted(tag_name=obj.get("tag_name"), name=obj.get("name"),
                                   target_commitish=obj.get("target_commitish"),
                                   author=_login(obj.get("author")))}
