"""team_api.py — the Team section's routes, /api/team*, over team_client.

The page reads status (`GET /api/team`, polled while Settings is open),
starts and cancels pairing, disconnects and — for administrators — manages
members, which is forwarded to the team server with the session from the Keychain. No route ever returns the session credential. The routes sit
behind web_auth.OriginGuard like every other, and no access-key category
includes them.

`GET /api/team/network` is the Network view's one source: the last network
snapshot the team server sent, unchanged, in team_client's envelope.
`node_update` is what this backend sends it, from the local collectors
(host_resources, brain_accounts, human_activity, and bundle_capabilities'
advertisement of what it can open), which no route returns.
The team lifecycle (`start`, `stop`) owns the status poll, the network
exchange, the host sampler and the spoken sign-in reminder.
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import itertools
import platform
import re
import socket
import uuid
from typing import Annotated, Any, Awaitable, Callable, Literal, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StringConstraints

from jarvis import (brain_accounts, bundle_capabilities, data_paths, host_resources,
                    human_activity, team_client, team_reminder)
from jarvis.team_client import TeamError

PREFIX = "/api/team"


class ConnectBody(BaseModel):
    server_url: str = Field(min_length=1, max_length=300)


class ResolveBody(BaseModel):
    login: str = Field(min_length=1, max_length=39)


class MemberBody(BaseModel):
    expected_revision: int = Field(ge=1)
    role: Optional[Literal["admin", "member"]] = None
    status: Optional[Literal["approved", "suspended", "removed"]] = None


def device_name() -> str:
    host = socket.gethostname().split(".")[0] or "this Mac"
    return f"JARVIS on {host}"[:64]


def jarvis_version() -> str:
    """This JARVIS's package version (NodeUpdate.jarvis_version, max 32)."""
    try:
        return importlib.metadata.version("jarvis")[:32]
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def os_name() -> str:
    """The operating system, as `platform` words it (NodeUpdate.os, max 40)."""
    return platform.platform(terse=True)[:40]


# One per process: the team server takes a new boot ID as a restart, and
# refuses updates from an older one (data_paths.node_id is the lasting ID).
BOOT_ID = str(uuid.uuid4())
_update_seq = itertools.count()


def next_update_seq() -> int:
    """The next node update's `seq`: rising within this boot, from 0."""
    return next(_update_seq)


def node_update(account_key: Optional[str]) -> dict:
    """This backend's NodeUpdate for the team server's network, built from
    the local collectors; `account_key` is the team's key from the status
    (none yet: no brains)."""
    return {"node_id": data_paths.node_id(), "boot_id": BOOT_ID,
            "seq": next_update_seq(), "label": device_name(),
            "jarvis_version": jarvis_version(), "os": os_name(),
            "resources": host_resources.sampler.current(),
            "brains": brain_accounts.brains(account_key),
            "activity": human_activity.recorder.current(),
            "attachments": bundle_capabilities.local_capabilities()}


def _refusal(e: TeamError) -> dict:
    """A refusal's body: its English as `message`, as before, and beside it
    its code, values and the team server's own words (`said`, or null)."""
    return {"error": {"code": "team", "message": str(e), "said": e.problem.to_json()}}


def _refused(e: TeamError, status: int = 400) -> JSONResponse:
    return JSONResponse(_refusal(e), status_code=status)


async def team_call(method: str, path: str, body=None) -> tuple[int, Any]:
    """One member-management call to the team server, for the routes below
    and the brain's team tools alike: (status, JSON body). A connection that
    cannot make it answers 502 (unreachable) or 409, with the refusal."""
    try:
        return await team_client.connection.call(method, path, body)
    except TeamError as e:
        return (502 if e.unreachable else 409), _refusal(e)


# The member calls, each one team server route. The page's routes return
# them as they are; server.py's team tools word them for speech.

def members_call() -> Awaitable[tuple[int, Any]]:
    return team_call("GET", "/api/v1/team/members")


def resolve_call(login: str) -> Awaitable[tuple[int, Any]]:
    return team_call("POST", "/api/v1/team/members/resolve", {"login": login})


def change_call(github_id: int, change: dict) -> Awaitable[tuple[int, Any]]:
    """`change` is a MemberBody's fields: expected_revision, and role and/or status."""
    return team_call("PUT", f"/api/v1/team/members/{int(github_id)}", change)


def revoke_call(github_id: int) -> Awaitable[tuple[int, Any]]:
    return team_call("POST", f"/api/v1/team/members/{int(github_id)}/revoke-sessions")


# The GitHub App the team server reads CI and pull requests through
# (design docs/planning/github-intake/design.md, "The GitHub App"). The
# owner of the App and the organizations it is installed on are the
# team's; the team server holds the credentials, JARVIS only asks.
GITHUB_OWNER = "4thWAIV"
GITHUB_ORGANIZATIONS = ("Nuevco", "4thWAIV", "denice-aios")
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}")


class RepoBody(BaseModel):
    # The team server's own pattern for `owner/name`.
    name: Annotated[str, StringConstraints(
        strip_whitespace=True,
        pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100}$")]


def install_link(slug: Optional[str]) -> Optional[str]:
    """GitHub's install page for the App `slug`; None for anything that is
    not a slug, so no other address is ever offered as a link."""
    if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
        return None
    return f"https://github.com/apps/{slug}/installations/new"


def organizations_of(status: dict) -> list[dict]:
    """Each organization the App is for, with the installation the team
    server saw there (or None) and its install link: the team's three, then
    any other account it is installed on."""
    link = install_link(((status.get("app") or {}).get("slug")))
    seen = {str(i.get("account_login", "")).lower(): i
            for i in status.get("installations") or [] if isinstance(i, dict)}
    names = list(GITHUB_ORGANIZATIONS) + sorted(
        i["account_login"] for key, i in seen.items()
        if key not in {o.lower() for o in GITHUB_ORGANIZATIONS})
    return [{"login": n, "install_url": link, "installation": seen.get(n.lower())}
            for n in names]


async def github_status_call() -> tuple[int, Any]:
    """The App's state (GET /api/v1/github/status), with the organizations
    it is for and their install links added. Any signed-in member may read it."""
    status, payload = await team_call("GET", "/api/v1/github/status")
    if status == 200 and isinstance(payload, dict):
        payload = {**payload, "organizations": organizations_of(payload)}
    return status, payload


def github_start_call() -> Awaitable[tuple[int, Any]]:
    """Start creating the App: the team server answers the address to open
    (`create_url`, valid ten minutes). Nothing is opened here."""
    return team_call("POST", "/api/v1/github/app/manifest", {"owner": GITHUB_OWNER})


def github_repos_call() -> Awaitable[tuple[int, Any]]:
    return team_call("GET", "/api/v1/github/repos")


def github_add_repo_call(name: str) -> Awaitable[tuple[int, Any]]:
    return team_call("POST", "/api/v1/github/repos", {"name": name})


def github_remove_repo_call(repo_id: int) -> Awaitable[tuple[int, Any]]:
    return team_call("DELETE", f"/api/v1/github/repos/{int(repo_id)}")


def _answer(called: tuple[int, Any]) -> JSONResponse:
    status, payload = called
    return JSONResponse(payload, status_code=status)


async def get_team():
    return team_client.connection.snapshot()


async def get_network():
    return Response(team_client.connection.network_status(), media_type="application/json")


async def connect(body: ConnectBody):
    try:
        return await team_client.connection.begin_pairing(body.server_url, device_name())
    except TeamError as e:
        return _refused(e)


async def cancel():
    await team_client.connection.cancel_pairing()
    return team_client.connection.snapshot()


async def disconnect():
    result = await team_client.connection.disconnect()
    return {**result, "team": team_client.connection.snapshot()}


async def refresh():
    await team_client.connection.poll_once()
    return team_client.connection.snapshot()


async def list_members():
    return _answer(await members_call())


async def resolve_member(body: ResolveBody):
    return _answer(await resolve_call(body.login))


async def change_member(github_id: int, body: MemberBody):
    return _answer(await change_call(github_id, body.model_dump(exclude_none=True)))


async def revoke_sessions(github_id: int):
    return _answer(await revoke_call(github_id))


async def github_status():
    return _answer(await github_status_call())


async def github_start():
    return _answer(await github_start_call())


async def github_repos():
    return _answer(await github_repos_call())


async def github_add_repo(body: RepoBody):
    return _answer(await github_add_repo_call(body.name.strip()))


async def github_remove_repo(repo_id: int):
    return _answer(await github_remove_repo_call(repo_id))


def mount(app: FastAPI) -> None:
    app.add_api_route(PREFIX, get_team, methods=["GET"])
    app.add_api_route(PREFIX + "/network", get_network, methods=["GET"])
    app.add_api_route(PREFIX + "/connect", connect, methods=["POST"])
    app.add_api_route(PREFIX + "/cancel", cancel, methods=["POST"])
    app.add_api_route(PREFIX + "/disconnect", disconnect, methods=["POST"])
    app.add_api_route(PREFIX + "/refresh", refresh, methods=["POST"])
    app.add_api_route(PREFIX + "/members", list_members, methods=["GET"])
    app.add_api_route(PREFIX + "/members/resolve", resolve_member, methods=["POST"])
    app.add_api_route(PREFIX + "/members/{github_id}", change_member, methods=["PUT"])
    app.add_api_route(PREFIX + "/members/{github_id}/revoke-sessions", revoke_sessions,
                      methods=["POST"])
    app.add_api_route(PREFIX + "/github", github_status, methods=["GET"])
    app.add_api_route(PREFIX + "/github/app", github_start, methods=["POST"])
    app.add_api_route(PREFIX + "/github/repos", github_repos, methods=["GET"])
    app.add_api_route(PREFIX + "/github/repos", github_add_repo, methods=["POST"])
    app.add_api_route(PREFIX + "/github/repos/{repo_id}", github_remove_repo, methods=["DELETE"])


_sampler: Optional[asyncio.Task] = None
_reminder: Optional[asyncio.Task] = None


def start(on_network: Optional[Callable[[], None]] = None,
          attention: Optional[team_reminder.Attention] = None) -> None:
    """The status poll, the network exchange and the host sampler, each its
    own task. `on_network` is told each time the network cache changes.
    Given `attention` (the attention record), the sign-in reminder's item
    too (team_reminder.py)."""
    global _sampler, _reminder
    if _sampler is None or _sampler.done():
        _sampler = asyncio.create_task(host_resources.sampler.run())
    team_client.connection.start(node_update=node_update, on_network=on_network)
    if attention is not None and (_reminder is None or _reminder.done()):
        _reminder = asyncio.create_task(
            team_reminder.remind_once(attention, team_client.connection.signed_in))


async def stop() -> None:
    global _sampler, _reminder
    await team_client.connection.stop()
    for task in (_sampler, _reminder):
        await team_client.cancel_task(task)
    _sampler = _reminder = None
