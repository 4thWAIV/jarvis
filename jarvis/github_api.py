"""github_api.py — the page's `/api/github/*`: reads of this JARVIS's copy
of the team server's GitHub state (github_state.py), through the same
functions the brain's and agents' tools use (github_read.py).

Read-only: the watched list is changed through `/api/team/github/repos`
(team_api.py). Every answer is `github_read.Answer.to_json()`: JARVIS's own
`facts`, and `untrusted`, what people wrote on GitHub, which the page draws
as text and never as markup. Nothing here asks GitHub; a job's log is the
one read from the team server (`job_log`, which keeps it).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from jarvis import github_read, github_state, team_client

PREFIX = "/api/github"
log = logging.getLogger("jarvis.github_api")


def _signed_in() -> bool:
    return team_client.connection.signed_in()


def _answer(answer: github_read.Answer) -> JSONResponse:
    return JSONResponse(answer.to_json())


def state_json(feed: github_state.GithubFeed, state: github_state.GithubState,
               signed_in: bool) -> dict:
    """What the feed holds and how fresh it is: the page's one reading of it."""
    out = {"signed_in": signed_in, "offered": feed.offered, "running": feed.running(),
           "loaded": state.loaded, "seq": state.seq, "records": state.count(),
           "feed_age_sec": None if state.feed_age() is None else round(state.feed_age()),
           "stale": state.stale(), "failures": state.failures, "error": state.last_error,
           "trouble": github_state.trouble(state.intake)}
    return out


async def get_state():
    return JSONResponse(state_json(github_state.feed, github_state.state, _signed_in()))


async def get_repos():
    return _answer(github_read.repos(github_state.feed, github_state.state, _signed_in()))


async def get_runs(repo: str, branch: str = "", sha: str = "", limit: int = 10):
    return _answer(github_read.ci_runs(github_state.feed, github_state.state, repo, branch=branch,
                                       sha=sha, limit=limit, signed_in=_signed_in()))


async def get_run(run_id: int, repo: str, steps: str = "failed"):
    return _answer(github_read.ci_run(github_state.feed, github_state.state, repo, run_id=run_id,
                                      steps=steps, signed_in=_signed_in()))


async def get_pull(number: int, repo: str):
    return _answer(github_read.pull_request_status(github_state.feed, github_state.state, repo,
                                                   number, signed_in=_signed_in()))


async def _team_server_get(path: str) -> tuple[int, Any]:
    """One read from the team server over this JARVIS's own session."""
    try:
        return await team_client.connection.call("GET", path)
    except Exception as e:
        log.warning("team server read failed: %s", type(e).__name__)
        return 503, {"error": {"code": "unavailable"}}


async def job_log(repo: Any, job_id: Any, start: Any = 0, count: Any = None,
                  find: Any = "") -> github_read.Answer:
    """A finished job's log, a page of lines (or the lines holding `find`),
    through the team server: the page's and the tools' one call."""
    return await github_read.ci_job_log(
        github_state.feed, github_state.state, repo, job_id, fetch=_team_server_get,
        start=start, count=count or github_read.LOG_PAGE_LINES, find=find,
        signed_in=_signed_in())


async def get_job_log(job_id: int, repo: str, start: int = 0,
                      count: int = github_read.LOG_PAGE_LINES, find: str = ""):
    return _answer(await job_log(repo, job_id, start, count, find))


async def get_caches(repo: str):
    return _answer(github_read.ci_caches(github_state.feed, github_state.state, repo,
                                         signed_in=_signed_in()))


def mount(app: FastAPI) -> None:
    app.add_api_route(PREFIX + "/state", get_state, methods=["GET"])
    app.add_api_route(PREFIX + "/repos", get_repos, methods=["GET"])
    app.add_api_route(PREFIX + "/runs", get_runs, methods=["GET"])
    app.add_api_route(PREFIX + "/runs/{run_id}", get_run, methods=["GET"])
    app.add_api_route(PREFIX + "/pulls/{number}", get_pull, methods=["GET"])
    app.add_api_route(PREFIX + "/jobs/{job_id}/log", get_job_log, methods=["GET"])
    app.add_api_route(PREFIX + "/caches", get_caches, methods=["GET"])
