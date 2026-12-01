"""The webhook: verify a delivery, drop duplicates and repositories nobody
watches, reduce the rest into the latest state and write one change record.

Order of checks (design, "Webhook endpoint"): the signature header is present
and well formed; the HMAC-SHA256 of the raw bytes under the webhook secret (or
the previous one, during a rotation) matches, compared on bytes before any
JSON is read; the installation target header is this App's ID. A failure
answers 401 with nothing in it and logs the delivery ID only. Delivery
payloads are never stored; only what `github_reduce` made of them is, and only
for repositories on the list.

A delivery is remembered (`github_deliveries`, seven days) only once it has
been reduced, so GitHub's own redelivery of one that failed is processed, not
dropped as a duplicate. Reducers are idempotent by object stamp, so two
copies racing change nothing twice.
"""
from __future__ import annotations

import hmac
import json
import logging
import re
from collections import deque
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Optional

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from teamserver import clock, github_reduce as reduce
from teamserver.errors import Problem
from teamserver.github_app_service import GithubAppService
from teamserver.github_models import (GithubIntakeStatus, GithubWebhookAnswer,
                                      GithubRepoList)
from teamserver.github_store import ChangeLog, State

log = logging.getLogger("teamserver.github_intake")
_SIGNATURE = re.compile(r"^sha256=[0-9a-f]{64}$")
_DELIVERY = re.compile(r"^[0-9A-Fa-f-]{8,64}$")
_EVENT = re.compile(r"^[a-z_]{1,64}$")
REFUSED_WINDOW = timedelta(hours=1)
# GitHub's own review states, as a webhook writes them.
REVIEW_STATES = ("approved", "changes_requested", "commented", "dismissed")
RELEASE_ACTIONS = ("created", "published", "unpublished", "edited", "prereleased",
                   "released")


def not_accepted() -> Problem:
    """What a refused delivery is told: nothing."""
    return Problem(401, "not_accepted", "Not accepted.")


def sign(secret: str, body: bytes) -> str:
    """The `X-Hub-Signature-256` value for `body` (tests and tools use it too)."""
    return "sha256=" + hmac.new(secret.encode(), body, sha256).hexdigest()


class Stats:
    """What the status route reports, held in memory and refilled by the next
    delivery or pass."""

    def __init__(self):
        self.refused: deque[datetime] = deque()
        self.redelivered: deque[datetime] = deque()
        self.last_verified: Optional[datetime] = None
        self.last_reconciliation: Optional[datetime] = None
        self.last_redelivery: Optional[datetime] = None

    @staticmethod
    def _count(window: deque, now: datetime) -> int:
        while window and now - window[0] > REFUSED_WINDOW:
            window.popleft()
        return len(window)

    def refused_last_hour(self, now: datetime) -> int:
        return self._count(self.refused, now)

    def redelivered_last_hour(self, now: datetime) -> int:
        return self._count(self.redelivered, now)


class GithubIntake:
    """One per server (`app.state.github_intake`). `bind` gives it the database
    once that is ready."""

    def __init__(self, app: GithubAppService):
        self.app = app
        self.stats = Stats()
        self.db: Optional[AsyncDatabase] = None
        self.changes: Optional[ChangeLog] = None
        self.state: Optional[State] = None

    def bind(self, db: AsyncDatabase) -> None:
        self.db = db
        self.changes = ChangeLog(db)
        self.state = State(db, self.changes)

    # -- verification --------------------------------------------------------------------

    def signature_ok(self, header: Optional[str], body: bytes) -> bool:
        creds = self.app.credentials()
        if creds is None or not header or not _SIGNATURE.match(header):
            return False
        secrets = [creds.webhook_secret]
        if creds.webhook_secret_previous:
            secrets.append(creds.webhook_secret_previous)
        wanted = header.encode()
        return any([hmac.compare_digest(sign(s, body).encode(), wanted) for s in secrets])

    def refuse(self, delivery: Optional[str]) -> Problem:
        self.stats.refused.append(clock.now())
        # The delivery ID only, and only when it is shaped like one.
        log.warning("webhook delivery refused: %s",
                    delivery if delivery and _DELIVERY.match(delivery) else "-")
        return not_accepted()

    # -- one delivery --------------------------------------------------------------------

    async def receive(self, headers, body: bytes) -> tuple[int, GithubWebhookAnswer]:
        creds = self.app.credentials()
        if creds is None:
            raise Problem(404, "not_found", "Not found.")
        delivery = headers.get("x-github-delivery")
        if not self.signature_ok(headers.get("x-hub-signature-256"), body):
            raise self.refuse(delivery)
        target = headers.get("x-github-hook-installation-target-id", "")
        if not target.isdigit() or int(target) != creds.app_id:
            raise self.refuse(delivery)
        event = headers.get("x-github-event", "")
        if not _EVENT.match(event) or not delivery or not _DELIVERY.match(delivery):
            raise Problem(400, "invalid_delivery", "That delivery has no usable headers.")
        self.stats.last_verified = clock.now()
        if await self.db.github_deliveries.find_one({"_id": delivery}):
            return 200, GithubWebhookAnswer(result="duplicate")
        try:
            payload = json.loads(body)
        except ValueError:
            raise Problem(400, "invalid_delivery", "That delivery is not JSON.") from None
        if not isinstance(payload, dict):
            raise Problem(400, "invalid_delivery", "That delivery is not an object.")
        result = await self.reduce_event(event, payload)
        try:
            await self.db.github_deliveries.insert_one(
                {"_id": delivery, "at": clock.now(), "event": event, "result": result})
        except DuplicateKeyError:
            pass                       # the same delivery raced; reducers are idempotent
        return (202 if result == "ignored" else 200), GithubWebhookAnswer(result=result)

    async def reduce_event(self, event: str, payload: dict) -> str:
        if event == "ping":
            return "pong"
        if event == "installation":
            await self.installation_event(payload)
            return "accepted"
        if event == "installation_repositories":
            await self.installation_repositories_event(payload)
            return "accepted"
        repository = payload.get("repository")
        repo_id = repository.get("id") if isinstance(repository, dict) else None
        if not isinstance(repo_id, int):
            return "ignored"
        repo = await self.db.github_repos.find_one({"_id": repo_id})
        if repo is None:
            return "ignored"             # not on the list: write nothing
        repo = await self.touch(repo, repository)
        handler = getattr(self, f"on_{event}", None)
        if handler is None:
            return "ignored"
        await handler(repo, payload)
        return "accepted"

    # -- the repository's own record ---------------------------------------------------------

    async def touch(self, repo: dict, payload_repo: dict) -> dict:
        """Note the delivery, and follow a rename the payload shows."""
        sets: dict = {"last_delivery_at": clock.now()}
        full = payload_repo.get("full_name")
        renamed = isinstance(full, str) and "/" in full and full != repo["full_name"]
        if renamed:
            sets.update(self._names(full))
        doc = await self._set_repo(repo, sets, announce=renamed)
        return doc

    @staticmethod
    def _names(full: str) -> dict:
        owner, _, name = full.partition("/")
        return {"owner": owner, "name": name, "full_name": full,
                "full_name_lower": full.lower()}

    async def _set_repo(self, repo: dict, sets: dict, *, announce: bool) -> dict:
        update: dict = {"$set": sets}
        if announce:
            update["$inc"] = {"rev": 1}
        try:
            doc = await self.db.github_repos.find_one_and_update(
                {"_id": repo["_id"]}, update, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            log.warning("a watched repository's new name is already on the list")
            sets.pop("full_name_lower", None)
            sets.pop("full_name", None)
            doc = await self.db.github_repos.find_one_and_update(
                {"_id": repo["_id"]}, {"$set": sets}, return_document=ReturnDocument.AFTER)
        if doc is None:
            return repo                  # removed from the list while this ran
        if announce:
            await self.state.announce_repo(doc)
        return doc

    async def set_status(self, repo: dict, status: str) -> dict:
        """Move a repository to `status`. Coming back to active clears its
        backfill so the next pass reads it in full (design, "Start and gaps")."""
        if repo["status"] == status:
            return repo
        sets = {"status": status}
        if status == "active":
            sets["backfilled_at"] = None
        return await self._set_repo(repo, sets, announce=True)

    # -- installations ---------------------------------------------------------------------

    async def installation_event(self, payload: dict) -> None:
        action = payload.get("action")
        inst = payload.get("installation") if isinstance(payload.get("installation"), dict) else {}
        iid = inst.get("id")
        if not isinstance(iid, int):
            return
        repos = await self.db.github_repos.find({"installation_id": iid}).to_list(None)
        if action in ("deleted", "suspend"):
            for r in repos:
                await self.set_status(r, "app_removed")
        elif action in ("created", "unsuspend", "new_permissions_accepted"):
            from teamserver.github_repos import shortfall
            status = ("permissions_missing" if shortfall(inst.get("permissions") or {})
                      else "active")
            for r in repos:
                await self.set_status(r, status)

    async def installation_repositories_event(self, payload: dict) -> None:
        for key, status in (("repositories_removed", "app_removed"),
                            ("repositories_added", "active")):
            for item in payload.get(key) or []:
                rid = item.get("id") if isinstance(item, dict) else None
                repo = (await self.db.github_repos.find_one({"_id": rid})
                        if isinstance(rid, int) else None)
                if repo is not None:
                    await self.set_status(repo, status)

    # -- events ---------------------------------------------------------------------------

    async def on_workflow_run(self, repo: dict, p: dict) -> None:
        if isinstance(p.get("workflow_run"), dict):
            await self.state.apply_run(repo["_id"], p["workflow_run"])

    async def on_workflow_job(self, repo: dict, p: dict) -> None:
        if isinstance(p.get("workflow_job"), dict):
            await self.state.apply_job(repo["_id"], p["workflow_job"])

    async def on_check_run(self, repo: dict, p: dict) -> None:
        if isinstance(p.get("check_run"), dict):
            await self.state.apply_check(repo["_id"], reduce.read_check_run(p["check_run"]))

    async def on_check_suite(self, repo: dict, p: dict) -> None:
        if isinstance(p.get("check_suite"), dict):
            await self.state.apply_check(repo["_id"], reduce.read_check_suite(p["check_suite"]))

    async def on_status(self, repo: dict, p: dict) -> None:
        await self.state.apply_check(repo["_id"], reduce.read_status(p))

    async def on_pull_request(self, repo: dict, p: dict) -> None:
        if isinstance(p.get("pull_request"), dict):
            await self.take_pull(repo, p["pull_request"])

    async def on_pull_request_review(self, repo: dict, p: dict) -> None:
        review = p.get("review") if isinstance(p.get("review"), dict) else {}
        user = review.get("user") if isinstance(review.get("user"), dict) else {}
        state = str(review.get("state") or "").lower()
        who = (user.get("id"), state)
        await self.take_pull(repo, p.get("pull_request"),
                         review=who if isinstance(who[0], int) and state in REVIEW_STATES
                         else None)

    async def take_pull(self, repo: dict, obj, review=None) -> None:
        if not isinstance(obj, dict):
            return
        await self.state.apply_pull(repo["_id"], obj, review=review)
        number = obj.get("number")
        held = await self.state.pull(repo["_id"], number) if isinstance(number, int) else None
        # GitHub works out mergeability after the event; a pull request whose
        # answer is not known is fetched for it, by the queue, never here.
        if held and held["state"] == "open" and held["mergeable"] is None:
            await self.queue_mergeable(repo["_id"], held["number"])

    async def on_push(self, repo: dict, p: dict) -> None:
        ref = p.get("ref")
        if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
            return
        branch = ref[len("refs/heads/"):]
        for pull in await self.state.open_pulls(repo["_id"]):
            if pull["untrusted"].get("base_ref") == branch:
                await self.queue_mergeable(repo["_id"], pull["number"])

    async def on_release(self, repo: dict, p: dict) -> None:
        obj = p.get("release")
        action = p.get("action")
        if not isinstance(obj, dict):
            return
        if action == "deleted":
            await self.state.apply_release(repo["_id"], obj, deleted=True)
        elif action in RELEASE_ACTIONS:
            await self.state.apply_release(repo["_id"], obj)

    async def on_repository(self, repo: dict, p: dict) -> None:
        action = p.get("action")
        payload_repo = p.get("repository") or {}
        if action in ("archived", "unarchived"):
            await self._set_repo(repo, {"archived": action == "archived"}, announce=True)
        elif action == "deleted":
            await self.set_status(repo, "unreachable")
        elif action in ("renamed", "transferred"):
            full = payload_repo.get("full_name")
            if isinstance(full, str) and "/" in full and full != repo["full_name"]:
                await self._set_repo(repo, self._names(full), announce=True)

    # -- the mergeable queue -----------------------------------------------------------------

    async def queue_mergeable(self, repo_id: int, number: int) -> None:
        """Ask for the pull request's mergeable state to be fetched. One entry
        a pull request; one already waiting keeps its place and its backoff."""
        await self.db.github_mergeable.update_one(
            {"_id": f"{repo_id}:{number}"},
            {"$setOnInsert": {"repo_id": repo_id, "number": number, "attempts": 0,
                              "next_at": clock.now(), "queued_at": clock.now()}},
            upsert=True)

    # -- what the status route adds ------------------------------------------------------------

    async def status(self) -> GithubIntakeStatus:
        from teamserver import github_repos
        now = clock.now()
        book = self.app.client.rates
        paused = sorted(book.accounts.get(r.installation_id, str(r.installation_id))
                        for r in book.records.values()
                        if r.installation_id is not None
                        and book.level(r.installation_id, now) == "paused")
        listing: GithubRepoList = await github_repos.listing(self.db)
        return GithubIntakeStatus(
            last_verified_delivery_at=self.stats.last_verified,
            refused_last_hour=self.stats.refused_last_hour(now),
            last_reconciliation_at=self.stats.last_reconciliation,
            last_redelivery_at=self.stats.last_redelivery,
            redelivered_last_hour=self.stats.redelivered_last_hour(now),
            mergeable_queue=await self.db.github_mergeable.count_documents({}),
            paused=paused, repos=listing.repos)
