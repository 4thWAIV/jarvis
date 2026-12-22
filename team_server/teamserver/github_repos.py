"""The watched repositories: the list an administrator keeps, in the
`github_repos` collection, one document per repository keyed by its numeric
GitHub ID.

Adding `owner/name` asks the App, never the administrator's own GitHub
account: which installation covers the repository, whether that
installation lists it, and whether it grants every permission the App asks
for. A repository in an organization where the App is not installed is
refused naming that organization and giving the install link, so the
administrator knows what to install and where. Reading is open to every
member (decision `who-can-read`); adding and removing are the routes'
administrator check.
"""
from __future__ import annotations

import logging
from typing import Awaitable, Callable, Optional

from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from teamserver import clock, team as team_mod
from teamserver.errors import Problem
from teamserver.github_app_service import GithubAppService
from teamserver.github_models import (REPO_ERRORS, REPOS_MAX, REQUIRED_PERMISSIONS,
                                      GithubRepo, GithubRepoList,
                                      GithubRepoRemoved)

log = logging.getLogger("teamserver.github_repos")
PAGE = 100
PAGES_MAX = 10            # an installation lists at most this many pages here
_LEVEL = {"read": 1, "write": 2, "admin": 3}


def _problem(code: str, message: str, **extra) -> Problem:
    return Problem(REPO_ERRORS[code], code, message, **extra)


def shortfall(granted: dict) -> list[str]:
    """The permissions the installation lacks, each as `name: level`."""
    return [f"{name}: {need}" for name, need in REQUIRED_PERMISSIONS.items()
            if _LEVEL.get(str(granted.get(name)), 0) < _LEVEL[need]]


def view(doc: dict) -> GithubRepo:
    return GithubRepo(
        repo_id=doc["_id"], owner=doc["owner"], name=doc["name"],
        full_name=doc["full_name"], installation_id=doc["installation_id"],
        status=doc["status"], added_by=doc["added_by"], added_at=doc["added_at"],
        last_delivery_at=doc.get("last_delivery_at"),
        last_reconciled_at=doc.get("last_reconciled_at"),
        archived=bool(doc.get("archived", False)),
        cache_bytes=doc.get("cache_bytes"), cache_count=doc.get("cache_count"),
        cache_limit_gb=doc.get("cache_limit_gb"),
        cache_retention_days=doc.get("cache_retention_days"),
        caches=doc.get("caches") or [], caches_observed_at=doc.get("caches_observed_at"))


async def listing(db: AsyncDatabase) -> GithubRepoList:
    docs = await db.github_repos.find().sort("full_name_lower", 1).to_list(None)
    return GithubRepoList(repos=[view(d) for d in docs], limit=REPOS_MAX)


async def _listed_in(app: GithubAppService, installation_id: int,
                     full_name: str) -> Optional[dict]:
    """The installation's own entry for the repository, or None when it does
    not list it."""
    wanted = full_name.lower()
    for page in range(1, PAGES_MAX + 1):
        a = await app.client.request(installation_id, "GET",
                                     "/installation/repositories", purpose="add",
                                     params={"per_page": PAGE, "page": page})
        data = a.data if isinstance(a.data, dict) else {}
        batch = data.get("repositories") or []
        for r in batch:
            if str(r.get("full_name", "")).lower() == wanted:
                return r
        if len(batch) < PAGE:
            return None
    return None


async def _installation_for(app: GithubAppService, owner: str, name: str) -> dict:
    """The installation covering `owner/name`, as GitHub describes it, else
    the refusal that says what to do."""
    a = await app.client.app_request("GET", f"/repos/{owner}/{name}/installation",
                                     purpose="add")
    if a.status == 200 and isinstance(a.data, dict) and a.data.get("id"):
        return a.data
    found = next((i for i in (await app.refresh_installations()).installations
                  if i.account_login.lower() == owner.lower()), None)
    link = app.install_link()
    if found is None:
        raise _problem(
            "app_not_installed",
            f"The GitHub App is not installed on {owner}. An owner of {owner} must "
            f"install it" + (f" at {link}" if link else "") + f", and then {owner}/{name} "
            "can be added.", organization=owner, install_url=link)
    if found.repository_selection == "all":
        raise _problem("repo_not_found",
                       f"GitHub has no repository {owner}/{name} that the App can see.")
    raise _problem(
        "repo_not_in_installation",
        f"The App is installed on {owner} for selected repositories and {owner}/{name} "
        f"is not one of them. An owner of {owner} must add it to the App's repositories"
        + (f" at {link}" if link else "") + ".", organization=owner, install_url=link)


async def add(db: AsyncDatabase, app: GithubAppService, admin_id: int,
              full_name: str, backfill: Optional[Callable[[dict], Awaitable]] = None
              ) -> GithubRepo:
    owner, _, name = full_name.partition("/")
    if name in (".", ".."):
        raise Problem(422, "invalid_request", "That is not a repository name.")
    if await db.github_repos.count_documents({}) >= REPOS_MAX:
        raise _problem("list_full", f"The list holds at most {REPOS_MAX} repositories. "
                       "Remove one first.", limit=REPOS_MAX)
    inst = await _installation_for(app, owner, name)
    installation_id = int(inst["id"])
    entry = await _listed_in(app, installation_id, full_name)
    if entry is None:
        raise _problem(
            "repo_not_in_installation",
            f"The App's installation on {owner} does not list {owner}/{name}. An owner "
            f"of {owner} must add it to the App's repositories"
            + (f" at {app.install_link()}" if app.install_link() else "") + ".",
            organization=owner, install_url=app.install_link())
    missing = shortfall(inst.get("permissions") or {})
    if missing:
        raise _problem(
            "permissions_missing",
            "The App's installation on " + owner + " has not accepted the permissions "
            "the App now asks for: " + ", ".join(missing) + ". An owner of " + owner +
            " must accept the update on GitHub.", permissions=missing,
            organization=owner, install_url=app.install_link())
    repo_id = int(entry["id"])
    canonical = str(entry["full_name"])
    doc = {"_id": repo_id, "owner": canonical.partition("/")[0],
           "name": canonical.partition("/")[2], "full_name": canonical,
           "full_name_lower": canonical.lower(), "installation_id": installation_id,
           "status": "active", "added_by": admin_id, "added_at": clock.now(),
           "last_delivery_at": None, "last_reconciled_at": None, "backfilled_at": None,
           "archived": False, "rev": 1}
    try:
        await db.github_repos.insert_one(doc)
    except DuplicateKeyError:
        raise _problem("repo_already_watched",
                       f"{canonical} is already on the list.") from None
    await db.audit.insert_one(team_mod.audit_event(
        "github_repo_added", admin_id, None, repo_id=repo_id, full_name=canonical,
        installation_id=installation_id))
    if backfill is not None:
        await backfill(doc)        # a bounded read of its recent state; never fails the add
        doc = await db.github_repos.find_one({"_id": repo_id}) or doc
    return view(doc)


async def remove(db: AsyncDatabase, admin_id: int, repo_id: int,
                 forget: Optional[Callable[[int], Awaitable]] = None) -> GithubRepoRemoved:
    doc = await db.github_repos.find_one_and_delete({"_id": repo_id})
    if doc is None:
        raise _problem("repo_not_watched", "That repository is not on the list.")
    await db.audit.insert_one(team_mod.audit_event(
        "github_repo_removed", admin_id, None, repo_id=repo_id,
        full_name=doc["full_name"]))
    if forget is not None:
        await forget(repo_id)      # its state goes; every JARVIS is told
    return GithubRepoRemoved(removed=True, repo_id=repo_id)


async def ids_of(db: AsyncDatabase, repo: str) -> list[int]:
    """The one listed repository `repo` names, by numeric ID or `owner/name`."""
    doc = await db.github_repos.find_one(
        {"_id": int(repo)} if repo.isdigit() else {"full_name_lower": repo.lower()})
    if doc is None:
        raise _problem("repo_not_watched", "That repository is not on the list.")
    return [doc["_id"]]
