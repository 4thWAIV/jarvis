"""github_api.py — the page's `/api/github/*`: reads of this JARVIS's copy
of the team server's GitHub state (github_state.py), through the same
functions the brain's and agents' tools use (github_read.py).

Read-only: the watched list is changed through `/api/team/github/repos`
(team_api.py). Every answer is `github_read.Answer.to_json()`: JARVIS's own
`facts`, and `untrusted`, what people wrote on GitHub, which the page draws
as text and never as markup. Nothing here asks GitHub or the team server.
"""
from __future__ import annotations

from typing import Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from jarvis import github_read, github_state, team_client

PREFIX = "/api/github"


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


def mount(app: FastAPI) -> None:
    app.add_api_route(PREFIX + "/state", get_state, methods=["GET"])
    app.add_api_route(PREFIX + "/repos", get_repos, methods=["GET"])
    app.add_api_route(PREFIX + "/runs", get_runs, methods=["GET"])
    app.add_api_route(PREFIX + "/runs/{run_id}", get_run, methods=["GET"])
    app.add_api_route(PREFIX + "/pulls/{number}", get_pull, methods=["GET"])
