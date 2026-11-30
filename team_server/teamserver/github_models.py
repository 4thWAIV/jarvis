"""API models for the GitHub App's registration and status (API major 1).
Nothing here carries a key, a secret or a token."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from teamserver.models import GITHUB_LOGIN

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
