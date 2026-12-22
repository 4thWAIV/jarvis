"""github_state.py — this JARVIS's copy of the team server's GitHub state.

Design: docs/planning/github-intake/design.md, "Delivery to each JARVIS".
The team server (team_server/) receives GitHub's webhooks and keeps the
latest state of each watched repository; JARVIS loads its snapshot once
(`GET /api/v1/github/snapshot`) and then follows its change log with a long
poll (`GET /api/v1/github/changes?since=&wait=`). The state is held in
memory only: the team server is authoritative, so nothing is written here.
A cursor older than the log's retention answers 410 `snapshot_required` and
the snapshot is loaded again. Every record is a whole object (an upsert,
never a patch), applied only if it is not older than the one held
(`rev`), and a removal is a record too.

Everything that reads the state (the page's `/api/github/*`, the brain's
and the agents' tools in github_read.py) reads this copy. Nothing here or
there ever calls GitHub, and an agent's wait (`wait_change`) is a wait on
this copy, never a request to the team server or to GitHub.

`GithubFeed` follows the team connection the way messaging_runtime does:
the feed runs while this JARVIS is signed in to a team server that offers
`github.v1` and stops, and forgets, once it is signed out. If the feed has
not been reached for `STALE_AFTER_SEC`, every answer says `stale`.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional, Protocol

from pydantic import ValidationError

from jarvis import github_wire as wire
from jarvis import team_client

log = logging.getLogger("jarvis.github_state")

PREFIX = "/api/v1/github"
# How long the team server holds a changes request (CHANGES_WAIT_MAX there).
WAIT_SEC = wire.CHANGES_WAIT_MAX
# The call's own deadline: the wait, and a margin for the round trip.
CALL_TIMEOUT_SEC = WAIT_SEC + 15
# The feed unreachable this long and every answer says it is stale.
STALE_AFTER_SEC = 60.0
# How long a team server's capabilities are trusted.
CAPABILITIES_TTL_SEC = 30.0
FOLLOW_EVERY_SEC = 5.0
# How often the team server's intake status (budget, deliveries, repository
# states) is read for Diagnostics; a status read costs no GitHub request.
STATUS_EVERY_SEC = 60.0
RETRY_FIRST_SEC, RETRY_MAX_SEC = 1.0, 30.0
# Pages of the snapshot asked for at once.
SNAPSHOT_PAGE = wire.SNAPSHOT_PAGE_MAX

Clock = Callable[[], float]


class FeedError(Exception):
    """The team server could not give the state: `code` is its refusal's
    code (or `unreachable`, `unreadable`)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Gap(FeedError):
    """The cursor is older than the change log's retention (410
    `snapshot_required`): the snapshot is loaded again."""

    def __init__(self):
        super().__init__("snapshot_required")


class Transport(Protocol):
    """What the feed needs of the team server: the seam tests fake."""

    async def capabilities(self) -> list[str]: ...

    async def snapshot(self, cursor: Optional[str]) -> wire.GithubSnapshot: ...

    async def changes(self, since: int, wait: int) -> wire.GithubChanges: ...

    async def intake_status(self) -> Optional[dict]: ...


def _code_of(payload: Any) -> str:
    error = payload.get("error") if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    # A code, never a sentence: it reaches Diagnostics' detail.
    return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,40}", code) else "refused"


class TeamTransport:
    """The real transport: the paired team connection's device session."""

    def __init__(self, connection: Optional[team_client.TeamConnection] = None):
        self.connection = connection or team_client.connection

    async def _get(self, path: str, timeout: float = team_client.REQUEST_TIMEOUT_SEC) -> Any:
        try:
            status, payload = await self.connection.call("GET", path, timeout=timeout)
        except team_client.TeamError:
            raise FeedError("unreachable") from None
        if status == 410:
            raise Gap()
        if status != 200:
            raise FeedError(_code_of(payload))
        return payload

    async def capabilities(self) -> list[str]:
        return await self.connection.server_capabilities()

    async def snapshot(self, cursor: Optional[str]) -> wire.GithubSnapshot:
        query = f"?limit={SNAPSHOT_PAGE}" + (f"&cursor={cursor}" if cursor else "")
        return _parsed(wire.GithubSnapshot, await self._get(f"{PREFIX}/snapshot{query}"))

    async def changes(self, since: int, wait: int) -> wire.GithubChanges:
        return _parsed(wire.GithubChanges, await self._get(
            f"{PREFIX}/changes?since={int(since)}&wait={int(wait)}", CALL_TIMEOUT_SEC))

    async def intake_status(self) -> Optional[dict]:
        try:
            status, payload = await self.connection.call("GET", f"{PREFIX}/status")
        except team_client.TeamError:
            return None
        return payload if status == 200 and isinstance(payload, dict) else None


def _parsed(model, payload):
    try:
        return model.model_validate(payload)
    except ValidationError:
        # An answer this JARVIS cannot read (a newer server's field it does
        # not know): no state, never a guess.
        raise FeedError("unreadable") from None


Key = tuple[str, int, str]


class GithubState:
    """The state held in memory, and its freshness. Single-threaded: used on
    the server's event loop only."""

    def __init__(self, clock: Clock = time.monotonic):
        self.clock = clock
        self._records: dict[Key, wire.GithubRecord] = {}
        self.seq = 0
        self.loaded = False
        self.coverage: Optional[wire.GithubCoverage] = None
        self.last_ok: Optional[float] = None      # the feed last answered (even with nothing new)
        self.last_change: Optional[float] = None  # a record last arrived
        self.failures = 0
        self.last_error = ""
        self.intake: Optional[dict] = None        # the team server's status, for Diagnostics
        self.intake_at: Optional[float] = None
        self._changed = asyncio.Event()

    # -- writing (the feed only) -----------------------------------------------------

    def clear(self) -> None:
        self._records = {}
        self.seq = 0
        self.loaded = False
        self.coverage = None
        self.last_ok = self.last_change = None
        self.failures = 0
        self.last_error = ""
        self.intake = self.intake_at = None
        self._wake()

    def _wake(self) -> None:
        old, self._changed = self._changed, asyncio.Event()
        old.set()

    def apply(self, record: wire.GithubRecord) -> bool:
        """Take one record: a removal drops its object (a repository's, all
        its state); anything else replaces what is held unless that is newer.
        True when the state changed."""
        key: Key = (record.kind, record.repo_id, record.object_id)
        if record.removed:
            if record.kind == "repo":
                gone = [k for k in self._records if k[1] == record.repo_id]
            else:
                gone = [key] if key in self._records else []
            for k in gone:
                del self._records[k]
            return bool(gone)
        held = self._records.get(key)
        if held is not None and record.kind != "repo" and record.rev < held.rev:
            return False
        self._records[key] = wire.GithubRecord.model_validate(record.model_dump())
        return True

    def replace_with(self, records: list[wire.GithubRecord], seq: int,
                     coverage: wire.GithubCoverage) -> None:
        """A whole snapshot: what it holds and nothing else."""
        self._records = {}
        for r in records:
            self.apply(r)
        self.seq = seq
        self.coverage = coverage
        self.loaded = True
        self.last_change = self.clock()
        self._wake()

    def advance(self, changes: wire.GithubChanges) -> None:
        moved = False
        for c in changes.changes:
            moved = self.apply(c) or moved
        self.seq = max(self.seq, changes.seq)
        if moved:
            self.last_change = self.clock()
            self._wake()

    def reached(self) -> None:
        self.last_ok = self.clock()
        self.failures = 0
        self.last_error = ""

    def failed(self, code: str) -> None:
        self.failures += 1
        self.last_error = code
        # Waiters hear of it, so a wait that has gone stale ends.
        self._wake()

    # -- reading ---------------------------------------------------------------------

    def feed_age(self) -> Optional[float]:
        """Seconds since the feed last answered; None before it ever has."""
        return None if self.last_ok is None else max(0.0, self.clock() - self.last_ok)

    def stale(self) -> bool:
        age = self.feed_age()
        return age is None or age > STALE_AFTER_SEC

    def repos(self) -> list[wire.GithubRepo]:
        found = [r.repo for r in self._records.values() if r.kind == "repo" and r.repo]
        return sorted(found, key=lambda r: r.full_name.lower())

    def repo_named(self, full_name: str) -> Optional[wire.GithubRepo]:
        wanted = full_name.strip().lower()
        for repo in self.repos():
            if repo.full_name.lower() == wanted:
                return repo
        return None

    def runs(self, repo_id: int) -> list[wire.GithubRun]:
        found = [r.run for r in self._records.values()
                 if r.kind == "run" and r.repo_id == repo_id and r.run]
        return sorted(found, key=lambda r: (r.created_at is None, r.created_at, r.run_id),
                      reverse=True)

    def run(self, repo_id: int, run_id: int) -> Optional[wire.GithubRun]:
        found = self._records.get(("run", repo_id, str(run_id)))
        return found.run if found else None

    def pulls(self, repo_id: int) -> list[wire.GithubPull]:
        return sorted((r.pull for r in self._records.values()
                       if r.kind == "pull" and r.repo_id == repo_id and r.pull),
                      key=lambda p: p.number, reverse=True)

    def pull(self, repo_id: int, number: int) -> Optional[wire.GithubPull]:
        found = self._records.get(("pull", repo_id, str(number)))
        return found.pull if found else None

    def checks(self, repo_id: int, head_sha: str) -> Optional[wire.GithubChecks]:
        found = self._records.get(("checks", repo_id, head_sha))
        return found.checks if found else None

    def releases(self, repo_id: int) -> list[wire.GithubRelease]:
        return sorted((r.release for r in self._records.values()
                       if r.kind == "release" and r.repo_id == repo_id and r.release),
                      key=lambda r: r.release_id, reverse=True)

    def count(self) -> int:
        return len(self._records)

    async def wait_change(self, timeout: float) -> bool:
        """Wait for the state to change (or for the feed to fail): True when
        it did, False at the timeout. A wait on this copy only."""
        event = self._changed
        try:
            await asyncio.wait_for(event.wait(), timeout=max(0.0, timeout))
        except asyncio.TimeoutError:
            return False
        return True


class GithubFeed:
    """Follows the team connection and keeps `state` current."""

    def __init__(self, state: GithubState, transport: Optional[Transport] = None,
                 signed_in: Optional[Callable[[], bool]] = None,
                 generation: Optional[Callable[[], int]] = None,
                 clock: Clock = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 on_change: Optional[Callable[[], None]] = None):
        self.state = state
        self.transport: Transport = transport or TeamTransport()
        self._signed_in = signed_in or team_client.connection.signed_in
        self._generation = generation or (lambda: team_client.connection.generation)
        self.clock = clock
        self._sleep = sleep
        self.on_change = on_change or (lambda: None)
        self._caps: Optional[tuple[float, list[str]]] = None
        self._task: Optional[asyncio.Task] = None
        self._follower: Optional[asyncio.Task] = None
        self._running_for: Optional[int] = None
        self._status_at: Optional[float] = None
        self.offered = False

    # -- one step of the feed (tests drive this) -------------------------------------

    async def load_snapshot(self) -> None:
        """The whole snapshot, a page at a time; the state is replaced only
        once every page is read, so a failure part way leaves the old one."""
        records: list[wire.GithubRecord] = []
        cursor: Optional[str] = None
        seq = 0
        while True:
            page = await self.transport.snapshot(cursor)
            seq = page.seq if cursor is None else min(seq, page.seq)
            records += page.records
            coverage = page.coverage
            cursor = page.cursor
            if not cursor:
                break
        self.state.replace_with(records, seq, coverage)
        self.state.reached()

    async def step(self, wait: int = WAIT_SEC) -> None:
        """One round: the snapshot if none is held, then one changes request
        (held by the team server up to `wait` seconds). Raises FeedError."""
        if not self.state.loaded:
            await self.load_snapshot()
            self.on_change()
        try:
            changes = await self.transport.changes(self.state.seq, wait)
        except Gap:
            self.state.loaded = False
            raise
        before = self.state.count(), self.state.seq
        self.state.advance(changes)
        self.state.reached()
        if (self.state.count(), self.state.seq) != before:
            self.on_change()
        while changes.more:
            changes = await self.transport.changes(self.state.seq, 0)
            self.state.advance(changes)
            self.on_change()

    async def _run(self) -> None:
        delay = RETRY_FIRST_SEC
        while True:
            try:
                await self.step()
                delay = RETRY_FIRST_SEC
            except asyncio.CancelledError:
                raise
            except Gap:
                log.info("github: the change log moved past this copy; loading the snapshot again")
                self.state.failed("snapshot_required")
                delay = RETRY_FIRST_SEC
            except FeedError as e:
                self.state.failed(e.code)
                self.on_change()
                await self._sleep(delay)
                delay = min(RETRY_MAX_SEC, delay * 2)
            except Exception as e:
                log.warning("github: the feed failed (%s)", type(e).__name__)
                self.state.failed("error")
                await self._sleep(delay)
                delay = min(RETRY_MAX_SEC, delay * 2)

    # -- following the team connection -----------------------------------------------

    async def offers(self) -> bool:
        """Whether the team server in use offers github.v1 (read at most
        every CAPABILITIES_TTL_SEC)."""
        now = self.clock()
        if self._caps is None or now - self._caps[0] >= CAPABILITIES_TTL_SEC:
            try:
                caps = await self.transport.capabilities()
            except Exception:
                caps = self._caps[1] if self._caps else []
            self._caps = (now, caps)
        return wire.GITHUB_CAPABILITY in self._caps[1]

    def logs_offered(self) -> bool:
        """Whether the team server in use, as last read, serves job logs
        (github.logs.v1)."""
        return self._caps is not None and wire.GITHUB_LOGS_CAPABILITY in self._caps[1]

    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def follow_once(self) -> None:
        """Run the feed while this JARVIS is signed in to a team server that
        offers github.v1, for the pairing it began under; stop it, and forget
        the state, once it is signed out or paired elsewhere."""
        signed = self._signed_in()
        generation = self._generation() if signed else None
        if self.running() and (not signed or generation != self._running_for):
            await self._stop_feed()
            self._caps = None
        if not signed:
            self.offered = False
            return
        self.offered = await self.offers()
        if self.offered and not self.running():
            self._running_for = generation
            self._task = asyncio.create_task(self._run())
            log.info("github: following the team server's change feed")
            self.on_change()
        elif not self.offered and self.running():
            await self._stop_feed()
        if self.running():
            await self._refresh_status()

    async def _refresh_status(self) -> None:
        now = self.clock()
        if self._status_at is not None and now - self._status_at < STATUS_EVERY_SEC:
            return
        self._status_at = now
        got = await self.transport.intake_status()
        if got is not None:
            self.state.intake = got
            self.state.intake_at = now
            self.on_change()

    async def _stop_feed(self) -> None:
        await team_client.cancel_task(self._task)
        self._task = None
        self._status_at = None
        self.state.clear()
        self.on_change()

    async def _follow(self) -> None:
        while True:
            try:
                await self.follow_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("github: following the team connection failed (%s)", type(e).__name__)
            await self._sleep(FOLLOW_EVERY_SEC)

    def start(self) -> None:
        if self._follower is None:
            self._follower = asyncio.create_task(self._follow())

    async def stop(self) -> None:
        await team_client.cancel_task(self._follower)
        self._follower = None
        await self._stop_feed()
        self.offered = False


state = GithubState()
feed = GithubFeed(state)


# -- what Diagnostics reads --------------------------------------------------------------

# A repository's last sweep older than this is worth a look (the team server
# sweeps every ten minutes: design, "Reconciliation").
RECONCILE_STALE_SEC = 30 * 60.0


def trouble(intake: Optional[dict], now: Optional[float] = None) -> list[dict]:
    """What is wrong with the intake on the team server, from its status
    (`GET /api/v1/github/status`), each `{code, ...values}` in the order the
    design names them: a budget under the warning level (an organization),
    deliveries refused, the sweep not run lately, a listed repository that
    is not active. Empty while all is well."""
    if not isinstance(intake, dict):
        return []
    found: list[dict] = []
    for rate in intake.get("rate") or []:
        if isinstance(rate, dict) and rate.get("level") in ("low", "paused"):
            login = str(rate.get("account_login") or "")
            found.append({"code": "budget",
                          "organization": login if re.fullmatch(wire.GITHUB_LOGIN, login) else "",
                          "level": rate["level"], "remaining": rate.get("remaining"),
                          "limit": rate.get("limit")})
    inner = intake.get("intake") or {}
    refused = inner.get("refused_last_hour") or 0
    if refused:
        found.append({"code": "refused", "count": int(refused)})
    repos = [r for r in inner.get("repos") or [] if isinstance(r, dict)]
    last = inner.get("last_reconciliation_at")
    if repos and isinstance(last, str):
        try:
            when = datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp()
            if (time.time() if now is None else now) - when > RECONCILE_STALE_SEC:
                found.append({"code": "sweep_stale", "since": last})
        except ValueError:
            pass
    elif repos and last is None:
        found.append({"code": "sweep_stale", "since": ""})
    off = sum(1 for r in repos if r.get("status") != "active")
    if off:
        found.append({"code": "repos_inactive", "count": off})
    return found


def health(feed: "GithubFeed", signed_in: bool) -> Optional[dict]:
    """The feed and the intake as Diagnostics' team server row reads them;
    None while signed out or on a server that does not offer github.v1 (the
    checks are idle)."""
    if not signed_in or not feed.offered:
        return None
    s = feed.state
    return {"running": feed.running(), "loaded": s.loaded, "seq": s.seq, "records": s.count(),
            "age": s.feed_age(), "stale": s.stale(), "failures": s.failures,
            "error": s.last_error, "trouble": trouble(s.intake)}
