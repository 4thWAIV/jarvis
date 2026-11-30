# GENERATED from team_server/teamserver/github_models.py by
# scripts/generate_messaging_contract.py. Do not edit: edit that file and
# regenerate. Both test suites check this copy is exact.
"""API models for the GitHub App's registration and status (API major 1).
Nothing here carries a key, a secret or a token."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


# Kept here, not imported, because JARVIS's copy of this module
# (jarvis/github_wire.py) must stand alone. `models.py` imports it from here.
GITHUB_LOGIN = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$"
# A repository is `owner/name`; a name is letters, digits, `.`, `_` and `-`.
REPO_FULL_NAME = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100}$"
# What an installation must grant: the App's own manifest asks for exactly
# these, read-only. A grant of `write` also satisfies `read`.
REQUIRED_PERMISSIONS = {"metadata": "read", "actions": "read", "checks": "read",
                        "statuses": "read", "pull_requests": "read",
                        "contents": "read"}
REPOS_MAX = 50
AppState = Literal["not_configured", "ready", "store_key_missing",
                   "credentials_unreadable"]
RateLevel = Literal["ok", "low", "paused"]


class GithubAppStart(BaseModel):
    owner: str = Field(pattern=GITHUB_LOGIN, description="The organization or account that will own the App.")


class GithubAppStarted(BaseModel):
    create_url: str
    expires_at: datetime


class GithubInstallation(BaseModel):
    id: int
    account_login: str
    account_type: str
    repository_selection: str
    permissions: dict[str, str]
    suspended: bool
    install_url: str


class GithubInstallations(BaseModel):
    installations: list[GithubInstallation]
    observed_at: datetime


class GithubAppForgotten(BaseModel):
    forgotten: bool


class GithubAppView(BaseModel):
    app_id: int
    slug: Optional[str] = None
    name: Optional[str] = None
    owner_login: Optional[str] = None
    owner_type: Optional[str] = None
    html_url: Optional[str] = None
    install_url: Optional[str] = None
    source: Literal["stored", "environment"]
    created_at: Optional[datetime] = None
    created_by: Optional[int] = None


class GithubRate(BaseModel):
    """One budget. Each organization's installation has its own; the App's own
    requests (made with its JWT) are one more, with no installation."""
    installation_id: Optional[int] = None
    account_login: Optional[str] = None
    resource: Optional[str] = None
    limit: Optional[int] = None
    remaining: Optional[int] = None
    used: Optional[int] = None
    reset_at: Optional[datetime] = None
    observed_at: datetime
    level: RateLevel
    blocked_until: Optional[datetime] = None


class GithubStatus(BaseModel):
    state: AppState
    app: Optional[GithubAppView] = None
    store_key_configured: bool
    sealed_under: Optional[Literal["current", "previous"]] = None
    installations: list[GithubInstallation] = []
    installations_observed_at: Optional[datetime] = None
    rate: list[GithubRate] = []
    requests_last_hour: dict[str, int] = {}


RepoStatus = Literal["active", "app_removed", "permissions_missing", "unreachable"]
REPO_STATUSES = ("active", "app_removed", "permissions_missing", "unreachable")
# The refusals adding or removing a watched repository answers with, and
# their HTTP status. `github_rate_limited` and `github_unavailable` (503) and
# `github_app_not_configured` (503) come from the GitHub wrapper.
REPO_ERRORS = {
    "app_not_installed": 409,
    "repo_not_found": 404,
    "repo_not_in_installation": 409,
    "permissions_missing": 409,
    "list_full": 409,
    "repo_already_watched": 409,
    "repo_not_watched": 404,
}


class GithubRepoAdd(BaseModel):
    name: str = Field(pattern=REPO_FULL_NAME,
                      description="The repository as `owner/name`.")


class GithubRepo(BaseModel):
    """One watched repository. Its numeric GitHub ID is its identity: the
    owner and name are what it is called now and follow a rename."""
    repo_id: int
    owner: str
    name: str
    full_name: str
    installation_id: int
    status: RepoStatus
    added_by: int
    added_at: datetime
    last_delivery_at: Optional[datetime] = None
    last_reconciled_at: Optional[datetime] = None


class GithubRepoList(BaseModel):
    repos: list[GithubRepo]
    limit: int


class GithubRepoRemoved(BaseModel):
    removed: bool
    repo_id: int
