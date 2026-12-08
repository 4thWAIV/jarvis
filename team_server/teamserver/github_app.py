"""The team server's GitHub App: its JWT, one installation token per
installation, and the one wrapper every request to GitHub goes through.

Each organization installs the App separately and has its own installation,
token and rate limit. `GitHubAppClient.request` always names the installation
it acts for, keeps that installation's budget apart (`RateBook`), sends
`If-None-Match` for a list it has read before (a 304 costs no primary budget),
and refuses before calling when GitHub has said to wait. Tokens, keys and
bodies are never logged.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import httpx2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from teamserver import clock
from teamserver.config import Config
from teamserver.errors import Problem
from teamserver.github import (TIMEOUT, _refusal, _reset_at,
                               github_rate_limited, github_unavailable)
from teamserver.github_app_keys import parse_private_key
from teamserver.github_app_store import AppCredentials

log = logging.getLogger("teamserver.github_app")
API_VERSION = "2022-11-28"
JWT_LIFETIME_SEC = 540            # GitHub allows at most ten minutes
JWT_BACKDATE_SEC = 60             # for clock drift
TOKEN_MARGIN = timedelta(seconds=60)
LOW_FRACTION = 0.20               # below this: low (Diagnostics degrades)
PAUSE_FRACTION = 0.05             # below this: background work pauses
SECONDARY_WAIT_SEC = 60           # when GitHub gives no Retry-After
COUNT_WINDOW = timedelta(hours=1)
ETAG_ENTRIES = 1000
PURPOSES = ("add", "backfill", "reconcile", "mergeable", "details", "log", "artifact",
            "installations", "token", "other")
# "details": what a pass reads of finished jobs and runs (their logs too);
# "log": a log read on demand, which goes on while any budget remains.
BACKGROUND = frozenset({"backfill", "reconcile", "mergeable", "details"})


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_jwt(private_key_pem: str, app_id: int, now: datetime) -> str:
    """The App's RS256 JWT: it identifies the App to GitHub and lives nine
    minutes."""
    issued = int(now.timestamp())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64(json.dumps({"iat": issued - JWT_BACKDATE_SEC,
                              "exp": issued + JWT_LIFETIME_SEC,
                              "iss": str(app_id)}).encode())
    signing_input = f"{header}.{claims}".encode()
    key = parse_private_key(private_key_pem)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64(signature)}"


# -- rate limits ----------------------------------------------------------------

@dataclass
class RateRecord:
    installation_id: Optional[int]
    observed_at: datetime
    resource: Optional[str] = None
    limit: Optional[int] = None
    remaining: Optional[int] = None
    used: Optional[int] = None
    reset_at: Optional[datetime] = None
    blocked_until: Optional[datetime] = None


class RateBook:
    """What GitHub last said about each budget, and what was asked of it.
    Held in memory: the next request refills it."""

    def __init__(self):
        self.records: dict[Optional[int], RateRecord] = {}
        self.accounts: dict[int, str] = {}
        self._counts: deque[tuple[datetime, str]] = deque()

    def count(self, purpose: str, now: datetime) -> None:
        self._counts.append((now, purpose))
        self._trim(now)

    def _trim(self, now: datetime) -> None:
        while self._counts and now - self._counts[0][0] > COUNT_WINDOW:
            self._counts.popleft()

    def counts(self, now: datetime) -> dict[str, int]:
        self._trim(now)
        out: dict[str, int] = {}
        for _, purpose in self._counts:
            out[purpose] = out.get(purpose, 0) + 1
        return out

    def record(self, installation_id: Optional[int], headers, now: datetime) -> None:
        limit = _int_header_of(headers, "X-RateLimit-Limit")
        remaining = _int_header_of(headers, "X-RateLimit-Remaining")
        reset = _int_header_of(headers, "X-RateLimit-Reset")
        if limit is None and remaining is None:
            return
        rec = self.records.get(installation_id) or RateRecord(installation_id, now)
        rec.observed_at = now
        rec.resource = headers.get("X-RateLimit-Resource", rec.resource)
        rec.limit, rec.remaining = limit, remaining
        rec.used = _int_header_of(headers, "X-RateLimit-Used")
        rec.reset_at = (datetime.fromtimestamp(reset, timezone.utc)
                        if reset is not None else rec.reset_at)
        self.records[installation_id] = rec

    def block(self, installation_id: Optional[int], until: datetime,
              now: datetime) -> None:
        rec = self.records.get(installation_id) or RateRecord(installation_id, now)
        rec.blocked_until = until
        self.records[installation_id] = rec

    def blocked_until(self, installation_id: Optional[int],
                      now: datetime) -> Optional[datetime]:
        rec = self.records.get(installation_id)
        if rec is None:
            return None
        if rec.blocked_until and rec.blocked_until > now:
            return rec.blocked_until
        if (rec.remaining == 0 and rec.reset_at and rec.reset_at > now):
            return rec.reset_at
        return None

    def level(self, installation_id: Optional[int], now: datetime) -> str:
        rec = self.records.get(installation_id)
        if rec is None or not rec.limit or rec.remaining is None:
            return "ok"
        if rec.reset_at and rec.reset_at <= now:
            return "ok"          # the window has renewed
        share = rec.remaining / rec.limit
        if share < PAUSE_FRACTION:
            return "paused"
        return "low" if share < LOW_FRACTION else "ok"


def _int_header_of(headers, name: str) -> Optional[int]:
    try:
        return int(headers[name])
    except (KeyError, ValueError, TypeError):
        return None


# -- the client -----------------------------------------------------------------

@dataclass
class Answer:
    status: int
    data: object = None
    not_modified: bool = False
    headers: dict = field(default_factory=dict)


class GitHubAppClient:
    def __init__(self, config: Config,
                 credentials: Callable[[], Optional[AppCredentials]],
                 transport: Optional[httpx2.AsyncBaseTransport] = None):
        self._config = config
        self._credentials = credentials
        self._transport = transport          # tests only: GitHub faked
        self.rates = RateBook()
        self._tokens: dict[int, tuple[str, datetime]] = {}
        self._token_locks: dict[int, asyncio.Lock] = {}
        self._etags: OrderedDict[tuple, tuple[str, object]] = OrderedDict()

    # -- plumbing ---------------------------------------------------------------

    def creds(self) -> AppCredentials:
        c = self._credentials()
        if c is None:
            raise Problem(503, "github_app_not_configured",
                          "No GitHub App is set up on this team server.")
        return c

    async def _send(self, method: str, path: str, headers: dict,
                    params: Optional[dict] = None, body: Optional[dict] = None
                    ) -> httpx2.Response:
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": API_VERSION,
                   "User-Agent": "jarvis-team-server", **headers}
        try:
            async with httpx2.AsyncClient(base_url=self._config.github_api_url,
                                          timeout=TIMEOUT, follow_redirects=False,
                                          transport=self._transport) as http:
                return await http.request(method, path, headers=headers,
                                          params=params, json=body)
        except httpx2.HTTPError as e:
            log.warning("github request failed: %s", type(e).__name__)
            raise github_unavailable() from None

    def _note(self, installation_id: Optional[int], purpose: str,
              resp: httpx2.Response) -> None:
        now = clock.now()
        self.rates.count(purpose, now)
        self.rates.record(installation_id, resp.headers, now)

    def _refuse(self, installation_id: Optional[int], resp: httpx2.Response,
                what: str, redact: tuple[str, ...]) -> Problem:
        """A 403 or 429 is a limit, to be waited out; the wait is kept so no
        further request is made before it is over."""
        problem = _refusal(resp, what, redact)
        now = clock.now()
        if resp.status_code in (403, 429):
            wait = _int_header_of(resp.headers, "Retry-After")
            until = (now + timedelta(seconds=wait)) if wait else None
            if until is None and _int_header_of(resp.headers, "X-RateLimit-Remaining") == 0:
                until = _reset_at(resp)
            if until is None and "secondary rate limit" in resp.text.lower():
                until = now + timedelta(seconds=SECONDARY_WAIT_SEC)
            if until is not None:
                self.rates.block(installation_id, until, now)
                return github_rate_limited(until)
        return problem

    def _wait_if_told(self, installation_id: Optional[int], purpose: str) -> None:
        now = clock.now()
        until = self.rates.blocked_until(installation_id, now)
        if until is None and purpose in BACKGROUND \
                and self.rates.level(installation_id, now) == "paused":
            until = (self.rates.records[installation_id].reset_at
                     or now + timedelta(seconds=SECONDARY_WAIT_SEC))
        if until is not None:
            raise github_rate_limited(until)

    # -- the App's own requests (its JWT) ----------------------------------------

    async def app_request(self, method: str, path: str, *, purpose: str = "other",
                          params: Optional[dict] = None,
                          body: Optional[dict] = None) -> Answer:
        self._wait_if_told(None, purpose)
        c = self.creds()
        token = make_jwt(c.private_key, c.app_id, clock.now())
        resp = await self._send(method, path, {"Authorization": f"Bearer {token}"},
                                params, body)
        self._note(None, purpose, resp)
        if resp.status_code >= 400 and resp.status_code != 404:
            raise self._refuse(None, resp, "app request", (token,))
        return Answer(resp.status_code, _json(resp), headers=dict(resp.headers))

    async def installations(self) -> list[dict]:
        """Every installation of the App, by account."""
        out: list[dict] = []
        for page in range(1, 11):
            a = await self.app_request("GET", "/app/installations",
                                       purpose="installations",
                                       params={"per_page": 100, "page": page})
            batch = a.data if isinstance(a.data, list) else []
            out.extend(batch)
            if len(batch) < 100:
                break
        for i in out:
            login = (i.get("account") or {}).get("login")
            if login:
                self.rates.accounts[int(i["id"])] = login
        return out

    async def convert_manifest(self, code: str) -> dict:
        """The manifest flow's last step: no credential, the code is the
        proof. Single use; GitHub keeps it an hour."""
        resp = await self._send("POST", f"/app-manifests/{code}/conversions", {})
        self.rates.count("other", clock.now())
        if resp.status_code == 404:
            raise Problem(400, "github_app_code_rejected",
                          "GitHub did not accept that code. It may have been used or "
                          "may have expired; start again.")
        if resp.status_code != 201:
            raise _refusal(resp, "manifest conversion", (code,))
        data = _json(resp)
        return data if isinstance(data, dict) else {}

    # -- an installation's requests ------------------------------------------------

    async def installation_token(self, installation_id: int) -> str:
        lock = self._token_locks.setdefault(installation_id, asyncio.Lock())
        async with lock:
            cached = self._tokens.get(installation_id)
            if cached and cached[1] - TOKEN_MARGIN > clock.now():
                return cached[0]
            a = await self.app_request(
                "POST", f"/app/installations/{installation_id}/access_tokens",
                purpose="token")
            if a.status == 404:
                raise Problem(404, "installation_not_found",
                              "That installation no longer exists.")
            data = a.data if isinstance(a.data, dict) else {}
            token, expires = data.get("token"), data.get("expires_at")
            if not token or not expires:
                raise github_unavailable()
            self._tokens[installation_id] = (
                token, datetime.fromisoformat(expires.replace("Z", "+00:00")))
            return token

    async def request(self, installation_id: int, method: str, path: str, *,
                      purpose: str, params: Optional[dict] = None) -> Answer:
        """One request as an installation. A GET of something read before
        sends its ETag; a 304 answers with what was read. 404 is an Answer;
        a limit or any other failure is a Problem."""
        self._wait_if_told(installation_id, purpose)
        cache_key = (installation_id, path, tuple(sorted((params or {}).items())))
        for attempt in (1, 2):
            token = await self.installation_token(installation_id)
            headers = {"Authorization": f"Bearer {token}"}
            memo = self._etags.get(cache_key) if method == "GET" else None
            if memo:
                headers["If-None-Match"] = memo[0]
            resp = await self._send(method, path, headers, params)
            self._note(installation_id, purpose, resp)
            if resp.status_code == 401 and attempt == 1:
                self._tokens.pop(installation_id, None)    # revoked early
                continue
            break
        if resp.status_code == 304 and memo:
            self._etags.move_to_end(cache_key)
            return Answer(200, memo[1], not_modified=True, headers=dict(resp.headers))
        if resp.status_code >= 400 and resp.status_code != 404:
            raise self._refuse(installation_id, resp, "installation request", (token,))
        data = _json(resp)
        etag = resp.headers.get("ETag")
        if method == "GET" and resp.status_code == 200 and etag:
            self._etags[cache_key] = (etag, data)
            self._etags.move_to_end(cache_key)
            while len(self._etags) > ETAG_ENTRIES:
                self._etags.popitem(last=False)
        return Answer(resp.status_code, data, headers=dict(resp.headers))

    async def download(self, installation_id: int, path: str, *, purpose: str,
                       keep_bytes: int) -> tuple[Optional[bytes], int]:
        """A file GitHub answers with a redirect to its storage (a job's log):
        the last `keep_bytes` of it and its whole size, or (None, 0) when
        GitHub has none (404 or 410). The storage address is signed and takes
        no token."""
        self._wait_if_told(installation_id, purpose)
        token = await self.installation_token(installation_id)
        resp = await self._send("GET", path, {"Authorization": f"Bearer {token}"})
        self._note(installation_id, purpose, resp)
        if resp.status_code in (404, 410):
            return None, 0
        if resp.status_code >= 400:
            raise self._refuse(installation_id, resp, "download", (token,))
        where = resp.headers.get("Location")
        if resp.status_code not in (301, 302, 303, 307, 308) or not where:
            return resp.content[-keep_bytes:], len(resp.content)
        kept, size = bytearray(), 0
        try:
            async with httpx2.AsyncClient(timeout=TIMEOUT, follow_redirects=True,
                                          transport=self._transport) as http:
                async with http.stream("GET", where) as got:
                    if got.status_code in (404, 410):
                        return None, 0
                    if got.status_code >= 400:
                        raise github_unavailable()
                    async for chunk in got.aiter_bytes():
                        size += len(chunk)
                        kept.extend(chunk)
                        if len(kept) > 2 * keep_bytes:
                            del kept[:len(kept) - keep_bytes]
        except httpx2.HTTPError as e:
            log.warning("github download failed: %s", type(e).__name__)
            raise github_unavailable() from None
        return bytes(kept[-keep_bytes:]), size

    def forget_tokens(self) -> None:
        self._tokens.clear()
        self._etags.clear()


def _json(resp: httpx2.Response):
    try:
        return resp.json()
    except ValueError:
        return None
