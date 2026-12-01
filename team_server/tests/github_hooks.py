"""What the intake tests share: GitHub-shaped payloads, a signed delivery, and
a reader of the snapshot and the change feed. Every secret and key is
generated for the test; nothing here is a real credential."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from conftest import bearer, pair, run_db
from github_fakes import WEBHOOK_SECRET
from teamserver import clock
from teamserver.github_intake import sign

APP_ID = 4242
REPO_ID = 777001
FULL = "Nuevco/denice"
PATH = "/api/v1/github/webhook"


def at(n: float = 0, base: datetime | None = None) -> str:
    """A GitHub timestamp `n` seconds after an hour ago (or `base`)."""
    base = base or (clock.now() - timedelta(hours=1))
    return (base + timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def repository(repo_id=REPO_ID, full=FULL, archived=False) -> dict:
    return {"id": repo_id, "full_name": full, "name": full.split("/")[1],
            "owner": {"login": full.split("/")[0]}, "archived": archived}


def run(run_id=9001, *, status="in_progress", conclusion=None, attempt=1, updated=0,
        sha="a" * 40, branch="main", event="push", name="CI", title="Fix the thing",
        pulls=(), **extra) -> dict:
    return {"id": run_id, "name": name, "workflow_id": 55, "event": event,
            "head_sha": sha, "head_branch": branch, "run_number": 12,
            "run_attempt": attempt, "status": status, "conclusion": conclusion,
            "created_at": at(0), "updated_at": at(updated), "run_started_at": at(1),
            "display_title": title, "head_commit": {"message": title + "\n\nbody"},
            "actor": {"login": "octocat"},
            "pull_requests": [{"number": n} for n in pulls], **extra}


def job(job_id=1, *, run_id=9001, status="completed", conclusion="success", attempt=1,
        started=2, completed=9, name="build", sha="a" * 40, steps=None) -> dict:
    steps = steps if steps is not None else [
        {"name": "Set up job", "status": "completed", "conclusion": "success",
         "number": 1, "started_at": at(2), "completed_at": at(3)},
        {"name": "Run tests", "status": "completed", "conclusion": conclusion,
         "number": 2, "started_at": at(3), "completed_at": at(8)}]
    return {"id": job_id, "run_id": run_id, "run_attempt": attempt, "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "started_at": at(started),
            "completed_at": at(completed) if status == "completed" else None,
            "name": name, "head_sha": sha, "head_branch": "main",
            "workflow_name": "CI", "steps": steps, "runner_name": "runner-1"}


def pull(number=7, *, sha="b" * 40, state="open", base="main", head="feature",
         updated=0, title="Add the thing", draft=False, merged=False, **extra) -> dict:
    return {"number": number, "state": state, "draft": draft, "merged": merged,
            "title": title, "user": {"login": "octocat"},
            "head": {"sha": sha, "ref": head, "repo": {"id": REPO_ID}},
            "base": {"ref": base}, "created_at": at(0), "updated_at": at(updated),
            "closed_at": at(updated) if state == "closed" else None,
            "merged_at": at(updated) if merged else None,
            "mergeable": None, "mergeable_state": "unknown", **extra}


def release(release_id=31, *, tag="v1.0.0", name="One", published=0, draft=False) -> dict:
    return {"id": release_id, "tag_name": tag, "name": name, "draft": draft,
            "prerelease": False, "target_commitish": "main",
            "created_at": at(0), "published_at": at(published), "author": {"login": "octocat"}}


def deliver(c, event: str, payload: dict, *, secret: str = WEBHOOK_SECRET,
            delivery: str | None = None, app_id: int | None = APP_ID,
            signed: bool = True, body: bytes | None = None, headers: dict | None = None):
    """One GitHub delivery, signed with `secret` unless told not to."""
    body = body if body is not None else json.dumps(payload).encode()
    h = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery or str(uuid.uuid4()),
         "Content-Type": "application/json"}
    if app_id is not None:
        h["X-GitHub-Hook-Installation-Target-ID"] = str(app_id)
    if signed:
        h["X-Hub-Signature-256"] = sign(secret, body)
    h.update(headers or {})
    return c.post(PATH, content=body, headers=h)


def event(c, name: str, payload: dict, **kw):
    """A delivery for the watched repository, which must be accepted."""
    r = deliver(c, name, {"repository": repository(), **payload}, **kw)
    assert r.status_code == 200, r.text
    return r


class Feed:
    """A paired JARVIS reading the snapshot and the change feed."""

    def __init__(self, c, admin_token: str):
        self.c = c
        self.token = pair(c, admin_token)

    def get(self, path: str, **params):
        return self.c.get(path, params=params, headers=bearer(self.token))

    def records(self, **params) -> list[dict]:
        out, cursor = [], None
        while True:
            r = self.get("/api/v1/github/snapshot", limit=2, **({"cursor": cursor} if cursor
                                                                else {}), **params)
            assert r.status_code == 200, r.text
            page = r.json()
            out.extend(page["records"])
            cursor = page["cursor"]
            if cursor is None:
                return out

    def of(self, kind: str, **params) -> list[dict]:
        return [r[kind] for r in self.records(**params) if r["kind"] == kind and not r["removed"]]

    def changes(self, since=0, wait=0, **params):
        return self.get("/api/v1/github/changes", since=since, wait=wait, **params)

    def head(self) -> int:
        return self.get("/api/v1/github/snapshot", limit=1).json()["seq"]


class Hub:
    def __init__(self, c, token, api):
        self.c, self.token, self.api = c, token, api
        self.feed = Feed(c, token)

    def db(self, fn):
        return run_db(self.c.app.state.config.mongodb_database, fn)

    def status(self) -> dict:
        return self.c.get("/api/v1/github/status", headers=bearer(self.token)).json()
