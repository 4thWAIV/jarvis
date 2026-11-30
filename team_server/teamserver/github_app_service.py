"""The GitHub App as the rest of the server sees it: which credentials are in
force, the manifest flow's two ends, and the status. One instance on
`app.state.github_app`."""
from __future__ import annotations

import logging
import re
from typing import Optional

import httpx2
from pymongo.asynchronous.database import AsyncDatabase

from teamserver import clock, github_manifest as manifest, team as team_mod
from teamserver.config import Config
from teamserver.errors import Problem, conflict
from teamserver.github_app import GitHubAppClient
from teamserver.github_app_keys import key_id
from teamserver.github_app_store import (AppCredentials, AppStore,
                                         CredentialsUnreadable)
from teamserver.github_models import (GithubAppView, GithubInstallation,
                                      GithubInstallations, GithubRate,
                                      GithubStatus)

log = logging.getLogger("teamserver.github_app")
_CODE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


class GithubAppService:
    def __init__(self, config: Config,
                 transport: Optional[httpx2.AsyncBaseTransport] = None):
        self.config = config
        self.client = GitHubAppClient(config, self.credentials, transport)
        self._creds: Optional[AppCredentials] = None
        self.state = "not_configured"
        self.sealed_under: Optional[str] = None
        self._installations: list[GithubInstallation] = []
        self._installations_at = None

    def credentials(self) -> Optional[AppCredentials]:
        return self._creds

    def _store(self, db: AsyncDatabase) -> AppStore:
        return AppStore(db, self.config.github_app_store_key,
                        self.config.github_app_store_key_previous)

    # -- which credentials are in force --------------------------------------------

    async def load(self, db: AsyncDatabase) -> None:
        """Read the credentials in force: the operator's override, else the
        stored App (sealed again under the current key when it was sealed under
        the previous one). Never raises for an App that cannot be read: that is
        the status."""
        self._creds, self.state, self.sealed_under = None, "not_configured", None
        c = self.config
        if c.github_app_from_environment:
            self._creds = AppCredentials(
                app_id=c.github_app_id,
                private_key=c.github_app_private_key,
                webhook_secret=c.github_app_webhook_secret,
                webhook_secret_previous=c.github_app_webhook_secret_previous,
                source="environment")
            self.state = "ready"
            return
        store = self._store(db)
        try:
            creds, under = await store.load()
        except CredentialsUnreadable as e:
            self.state = e.reason
            log.error("the stored GitHub App cannot be read: %s", e.reason)
            return
        if creds is None:
            return
        if under == "previous":
            await store.reseal(creds)
            under = "current"
            log.info("the stored GitHub App was sealed again under the current key")
        self._creds, self.state, self.sealed_under = creds, "ready", under

    # -- the manifest flow ------------------------------------------------------------

    async def start(self, db: AsyncDatabase, admin_id: int, owner: str) -> tuple[str, object]:
        if self.config.github_app_from_environment:
            raise conflict("app_from_environment",
                           "The GitHub App is set by the operator's environment; "
                           "it cannot be created here.")
        if self.config.github_app_store_key is None:
            raise Problem(409, "store_key_missing",
                          "The team server has no key to keep the App's credentials "
                          "under; the operator must set GITHUB_APP_STORE_KEY first.")
        if self.state in ("ready", "credentials_unreadable"):
            raise conflict("app_exists",
                           "A GitHub App is already registered. Forget it first to "
                           "create another.")
        state, expires = await manifest.begin(db, admin_id, owner)
        return manifest.create_url(self.config, state), expires

    async def create_page(self, db: AsyncDatabase, state: str) -> Optional[str]:
        doc = await manifest.peek(db, state)
        if doc is None:
            return None
        team = await team_mod.get(db)
        return manifest.create_page(self.config, (team or {}).get("name", "team"),
                                    doc["owner"], state)

    async def complete(self, db: AsyncDatabase, code: Optional[str],
                       state: Optional[str]) -> str:
        """The redirect from GitHub: the page to show. The state is consumed
        before the code is used."""
        doc = await manifest.consume(db, state)
        if not code or not _CODE.match(code):
            raise Problem(400, "github_app_code_rejected",
                          "GitHub did not send a usable code; start again.")
        data = await self.client.convert_manifest(code)
        try:
            app_id, slug = int(data["id"]), str(data["slug"])
            pem, secret = str(data["pem"]), str(data["webhook_secret"])
        except (KeyError, TypeError, ValueError):
            raise Problem(502, "github_app_answer_unusable",
                          "GitHub's answer did not hold the App's details; "
                          "start again.") from None
        owner = data.get("owner") or {}
        name = str(data.get("name") or slug)
        await self._store(db).save(
            app_id=app_id, slug=slug, name=name,
            owner_login=str(owner.get("login") or doc["owner"]),
            owner_type=str(owner.get("type") or "Organization"),
            html_url=str(data.get("html_url") or ""), private_key=pem,
            webhook_secret=secret, created_by=doc["admin_github_id"])
        await db.audit.insert_one(team_mod.audit_event(
            "github_app_registered", doc["admin_github_id"], None, app_id=app_id,
            slug=slug, owner=doc["owner"]))
        await self.load(db)
        self.client.forget_tokens()
        return manifest.created_page(name, manifest.install_url(self.config, slug))

    async def forget(self, db: AsyncDatabase, admin_id: int) -> bool:
        if self.config.github_app_from_environment:
            raise conflict("app_from_environment",
                           "The GitHub App is set by the operator's environment.")
        forgotten = await self._store(db).delete()
        if forgotten:
            await db.audit.insert_one(team_mod.audit_event(
                "github_app_forgotten", admin_id, None))
        await self.load(db)
        self.client.forget_tokens()
        self._installations, self._installations_at = [], None
        return forgotten

    # -- installations and status --------------------------------------------------

    def _install_link(self) -> Optional[str]:
        c = self._creds
        return manifest.install_url(self.config, c.slug) if c and c.slug else None

    async def refresh_installations(self) -> GithubInstallations:
        raw = await self.client.installations()
        link = self._install_link() or ""
        self._installations = [GithubInstallation(
            id=int(i["id"]), account_login=(i.get("account") or {}).get("login", ""),
            account_type=(i.get("account") or {}).get("type", ""),
            repository_selection=i.get("repository_selection", ""),
            permissions={str(k): str(v) for k, v in (i.get("permissions") or {}).items()},
            suspended=bool(i.get("suspended_at")), install_url=link) for i in raw]
        self._installations_at = clock.now()
        return GithubInstallations(installations=self._installations,
                                   observed_at=self._installations_at)

    async def refresh_quietly(self) -> None:
        """At start: learn the installations so the status can name each
        budget's organization. A failure is only logged."""
        try:
            await self.refresh_installations()
        except Problem as e:
            log.warning("installations not read at start: %s", e.code)

    def status(self) -> GithubStatus:
        now = clock.now()
        c = self._creds
        view = None
        if c is not None:
            view = GithubAppView(
                app_id=c.app_id, slug=c.slug, name=c.name, owner_login=c.owner_login,
                owner_type=c.owner_type, html_url=c.html_url,
                install_url=self._install_link(), source=c.source,
                created_at=c.created_at, created_by=c.created_by)
        book = self.client.rates
        rates = [GithubRate(
            installation_id=r.installation_id,
            account_login=book.accounts.get(r.installation_id),
            resource=r.resource, limit=r.limit, remaining=r.remaining, used=r.used,
            reset_at=r.reset_at, observed_at=r.observed_at,
            level=book.level(r.installation_id, now),
            blocked_until=(r.blocked_until if r.blocked_until
                           and r.blocked_until > now else None))
            for r in sorted(book.records.values(),
                            key=lambda r: (r.installation_id is None,
                                           r.installation_id or 0))]
        return GithubStatus(
            state=self.state, app=view,
            store_key_configured=self.config.github_app_store_key is not None,
            sealed_under=self.sealed_under, installations=self._installations,
            installations_observed_at=self._installations_at, rate=rates,
            requests_last_hour=book.counts(now))
