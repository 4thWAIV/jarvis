"""GitHub's app manifest flow: the manifest the team server serves, and the
one-use state that ties GitHub's redirect back to the administrator who
started it.

The administrator's browser posts the manifest to GitHub (`create_page`), GitHub
shows its own filled-in page, and on Create redirects to
`/github-app/created?code=...&state=...`. The state is 256 random bits kept as
a SHA-256 digest with the administrator's ID and the owning organization; it
is the credential of the create page (which needs no session) and is
consumed once by the redirect.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from html import escape
from typing import Optional
from urllib.parse import quote

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from teamserver import clock, pages
from teamserver.config import Config
from teamserver.db import TRANSACTION_PURGE_AFTER
from teamserver.errors import Problem
from teamserver.secrets_util import digest, new_secret

STATE_LIFETIME = timedelta(minutes=10)
NAME_MAX = 34                        # GitHub's limit for an App's name
PERMISSIONS = {"metadata": "read", "actions": "read", "checks": "read",
               "statuses": "read", "pull_requests": "read", "contents": "read"}
# `ping`, `installation` and `installation_repositories` are delivered
# without being asked for and are not listed.
EVENTS = ["workflow_run", "workflow_job", "check_run", "check_suite", "status",
          "pull_request", "pull_request_review", "push", "release", "repository"]
WEBHOOK_PATH = "/api/v1/github/webhook"
CREATE_PATH = "/github-app/create/"
CREATED_PATH = "/github-app/created"
INSTALLED_PATH = "/github-app/installed"


def invalid_state() -> Problem:
    return Problem(400, "invalid_state",
                   "This link is no longer valid; start again from JARVIS.")


def app_name(team_name: str, environment: Optional[str]) -> str:
    """The team's name, marked as the environment's when it is not
    production, within GitHub's length limit."""
    prefix = "JARVIS CI "
    suffix = " (staging)" if environment == "staging" else ""
    room = NAME_MAX - len(prefix) - len(suffix)
    clean = "".join(ch for ch in team_name if ch.isprintable()).strip()
    return prefix + clean[:room].rstrip() + suffix


def manifest(config: Config, team_name: str) -> dict:
    base = config.public_base_url
    return {
        "name": app_name(team_name, config.environment_name),
        "url": base,
        "description": "Reads CI and pull request state for the team's JARVIS.",
        "hook_attributes": {"url": base + WEBHOOK_PATH, "active": True},
        "redirect_url": base + CREATED_PATH,
        "setup_url": base + INSTALLED_PATH,
        "setup_on_update": False,
        # Installable on any account, so each organization can install it;
        # not listed anywhere, found only by its link.
        "public": True,
        "default_permissions": dict(PERMISSIONS),
        "default_events": list(EVENTS),
    }


def post_url(config: Config, owner: str, state: str) -> str:
    return (f"{config.github_web_url}/organizations/{quote(owner, safe='')}"
            f"/settings/apps/new?state={quote(state, safe='')}")


def install_url(config: Config, slug: str) -> str:
    return f"{config.github_web_url}/apps/{quote(slug, safe='')}/installations/new"


def create_url(config: Config, state: str) -> str:
    return config.public_base_url + CREATE_PATH + state


async def begin(db: AsyncDatabase, admin_id: int, owner: str) -> tuple[str, datetime]:
    state = new_secret()
    now = clock.now()
    await db.github_app_states.insert_one({
        "_id": digest(state), "admin_github_id": admin_id, "owner": owner,
        "created_at": now, "expires_at": now + STATE_LIFETIME,
        "purge_at": now + STATE_LIFETIME + TRANSACTION_PURGE_AFTER,
        "consumed_at": None})
    return state, now + STATE_LIFETIME


async def peek(db: AsyncDatabase, state: str) -> Optional[dict]:
    """The state's record while it is unexpired and unused, else None."""
    if not state or len(state) > 128:
        return None
    return await db.github_app_states.find_one(
        {"_id": digest(state), "consumed_at": None,
         "expires_at": {"$gt": clock.now()}})


async def consume(db: AsyncDatabase, state: Optional[str]) -> dict:
    """Use the state once; a second use, an unknown or an expired one is
    refused."""
    if not state or len(state) > 128:
        raise invalid_state()
    now = clock.now()
    doc = await db.github_app_states.find_one_and_update(
        {"_id": digest(state), "consumed_at": None, "expires_at": {"$gt": now}},
        {"$set": {"consumed_at": now}}, return_document=ReturnDocument.BEFORE)
    if doc is None:
        raise invalid_state()
    return doc


def create_page(config: Config, team_name: str, owner: str, state: str) -> str:
    """One form, one button: the manifest and the state posted to GitHub. No
    script, so the page's policy needs only GitHub as a form target."""
    import json
    return pages.page("Create the GitHub App", (
        "<h1>Create the GitHub App</h1>"
        f"<p>GitHub will show a page for the App, filled in, owned by "
        f"<strong>{escape(owner)}</strong>. Check it and press Create.</p>"
        f"<form method=\"post\" action=\"{escape(post_url(config, owner, state))}\">"
        f"<input type=\"hidden\" name=\"manifest\" "
        f"value=\"{escape(json.dumps(manifest(config, team_name)))}\">"
        "<div class=\"row\"><button class=\"btn primary\" type=\"submit\">"
        "Continue to GitHub</button></div></form>"))


def created_page(app_name_: str, install_link: str) -> str:
    return pages.page("GitHub App created", (
        "<h1>GitHub App created</h1>"
        f"<p><strong>{escape(app_name_)}</strong> is registered with this team "
        "server. Install it on each organization whose repositories you will "
        "watch.</p>"
        f"<div class=\"row\"><a class=\"btn primary\" href=\"{escape(install_link)}\">"
        "Install on an organization</a></div>"
        "<p class=\"muted\">Then return to JARVIS, Settings, Team, and add the "
        "repositories.</p>"))
