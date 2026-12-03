"""Runs agents on their engines and records everything they do.

One run pipeline, two engines. `RunExecutor` owns everything a run is:
its row, written first, its concurrency permit, its bounds, cancelling
and the terminal-state rule below. What differs between engines is a
`RunEngine`: `ClaudeEngine` here (`claude -p`, one process a run) and
`codex_engine.CodexEngine` (a thread on the running Codex app server).

Invariant: every state transition is written to the store *before* it is
published to subscribers. The WebSocket is a cache-invalidation hint, never
a source of truth.

Second invariant: a run ALWAYS reaches a terminal state. Every exit path out
of `_drive` — success, non-zero exit, timeout, spawn failure, cancellation,
or an unexpected exception anywhere in the pipeline — writes a terminal
status. A run stuck in `running` or `queued` is the failure this module
exists to eliminate.
"""

import asyncio
import logging
import math
import os
import time
from typing import Callable, Protocol

from jarvis import settings_service
from jarvis import claude_env, owned_process, session_steer
from jarvis import stream_parser, worker_activity

log = logging.getLogger("jarvis.run_executor")


def _skip_permissions() -> bool:
    """Settings, Agents: runs skip permission prompts (on by default), read
    at each run's start, the same setting server.py's runs read."""
    return settings_service.value("skip_permissions") is True

# Same precedent as brain.py's BrainConfig.from_env: never rely on the CLI's
# own default, always pass --model explicitly. Only the last guard: every
# way a run starts takes its brain and level from Settings, Brains, the
# level made its model by model_tiers (engine_choice, through
# server._engine_for), so this is reached only by a caller that names none.
_DEFAULT_MODEL = "sonnet"


class ModelRefused(Exception):
    """An engine's word that the brain refused the run's model before the
    run did anything (no answer, no output): the run is started again on
    the model that replaces it (RunExecutor._replacement), never failed for
    want of a model while one is left."""

    def __init__(self, model: str | None, error: str) -> None:
        super().__init__(error)
        self.model = model
        self.error = error


def model_refused(error: str) -> bool:
    """The brain's words for a model it will not run (sessions.model_refused,
    the one test)."""
    from jarvis.sessions import model_refused as refused
    return refused(error)

# Events are appended to the run's file in batches, off the event loop, so a
# chatty build does not make thousands of writes; each event is announced
# once its batch is in the file.
_EVENT_BATCH = 25
_EVENT_FLUSH_SEC = 0.5

# stderr is drained concurrently with stdout — a child that fills the stderr
# pipe buffer blocks forever otherwise — keeping only the tail.
_STDERR_CHARS = 2000
_STDERR_BYTES = _STDERR_CHARS * 4
_STDERR_DRAIN_SEC = 5.0

# How long the child may take to EXIT after it has closed stdout.
#
# EOF on stdout means the CLI has nothing left to say; all that remains is
# process teardown — flushing its session transcript, reaping its own MCP
# children. Thirty seconds is far more than any of that has ever needed and
# still bounds the damage: a child that closes stdout and then parks frees
# its concurrency permit within half a minute instead of holding it for the
# life of the server.
#
# This bound only ever applies to a child that reaches EOF, which is rarer
# than it sounds. See _IDLE_OUTPUT_SEC.
_EOF_EXIT_GRACE_SEC = 30.0

# How long the child may say NOTHING while still holding stdout open.
#
# The EOF grace above is the wrong bound for almost every way a run goes
# quiet, because almost none of them produce EOF. Measured at the asyncio
# level, one child shape per row:
#
#   os.close(1)                      -> EOF        the grace above fires
#   sys.stdout.close()               -> no EOF     nothing fires
#   stops writing, fd 1 still open   -> no EOF     nothing fires
#   exits, grandchild holds fd 1     -> no EOF     nothing fires
#   SIGSTOPs itself                  -> no EOF     nothing fires
#
# `sys.stdout.close()` is the surprising one and it is worth spelling out:
# CPython builds the raw FileIO behind `sys.stdout` with `closefd=False`
# (pylifecycle's create_stdio), so that closing the Python object cannot
# take fd 1 away from the C runtime. Closing it therefore tears down the
# buffered wrapper and leaves the pipe's write end wide open. It is not the
# `os.close(1)` case at all — it is the "stopped talking" case, and so are
# the other three. EOF never arrives, `_consume` never returns, and `_drive`
# parks in `wait_for(reader, timeout=timeout_sec)` with only the six-hour
# wall clock left. The run stays `running` and holds one of three permits.
#
# Thirty minutes, and it is chosen against the longest silence a *working*
# run can legitimately produce, not against how long a wedged one is
# tolerable. The CLI emits a stream-json event per turn and per tool result,
# so the gaps are: one Bash tool call, which the CLI allows up to ten
# minutes; one thinking turn; and the CLI's own retry backoff on a 429 or a
# 529. Ten minutes is the biggest of those by a wide margin, so thirty gives
# roughly threefold headroom over the worst legitimate case — while still
# being a twelfth of the wall-clock bound, so a run that keeps talking is
# never cut short by it and a wedged one gives its permit back in half an
# hour rather than six.
#
# Override with JARVIS_RUN_IDLE_SEC. As with the wall clock there is
# deliberately no way to ask for "no bound".
_IDLE_OUTPUT_SEC = 30 * 60

# How often the read loop wakes up to ask "has anything happened".
#
# Only reached when the child is silent — a line that is ready is returned
# at once — so this is the resolution of the idle bound and of the
# `returncode` check, not a poll of the pipe. One second costs nothing
# against a thirty-minute bound and reaps an exited-but-pipe-held child in
# about two.
_READ_POLL_SEC = 1.0

# The wall-clock bound every run gets when its caller names none.
#
# No production caller passes a timeout: `spawn_run` and `start_build` both
# omit it and `RunRequest.timeout_sec` defaults to 0, which used to mean
# "unbounded". For an unattended process holding one of three permits that is
# not a policy, it is the absence of one. Six hours is chosen to be longer
# than any real `start_build` (which is explicitly meant to run for hours and
# is the longest thing this pipeline starts) and shorter than a working day,
# so a wedged run is reclaimed the same day it is started rather than
# surviving until the next server restart. Override with
# JARVIS_RUN_TIMEOUT_SEC; a caller that names its own `timeout_sec` still
# wins. There is deliberately no way to ask for "no timeout".
_DEFAULT_TIMEOUT_SEC = 6 * 3600

# The ceiling on every bound below, whoever asks and however they ask.
#
# `> 0` is not "is a wall clock". `float("inf") > 0` is True, and so is
# `1e30 > 0` — so `JARVIS_RUN_TIMEOUT_SEC=inf` was accepted and the wall
# clock these functions exist to keep was simply gone, in direct
# contradiction of the paragraph above that says there is deliberately no way
# to ask for one. A day is the ceiling for the same reason six hours is the
# default: longer than any real `start_build`, and short enough that a wedged
# run is reclaimed before the next one starts.
MAX_BOUND_SEC = 24 * 3600


def _wall_clock(value: float) -> float | None:
    """`value` as a bound that a run can actually hit, or None if it is not
    one — zero, negative, NaN, or a number that is a wall clock in name
    only. Capped rather than refused at the top end: an operator who asked
    for a week meant "a long time", and a day is a long time.
    """
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return min(value, float(MAX_BOUND_SEC))


def _resolve_bound(explicit: float | None, setting: str, default: float,
                   what: str) -> float:
    """Explicit argument, else the setting (Settings, Agents), else the
    module default — and never anything that is not a wall clock. See
    `_wall_clock`.

    One function rather than two so that a third bound added later cannot
    quietly get the old `> 0` test. tests/test_bounds.py finds every
    `_resolve_*` in this module from the AST and holds it to this.
    """
    bounded = _wall_clock(explicit) if explicit is not None else None
    if bounded is not None:
        return bounded
    raw = settings_service.value(setting)
    if raw is not None:
        bounded = _wall_clock(raw)
        if bounded is not None:
            return bounded
        log.warning("%s=%r is not a length of time %s can be bounded by; "
                    "using %ss", setting, raw, what, default)
    return float(default)


def _resolve_default_timeout(explicit: float | None) -> float:
    """Explicit argument, else Settings' run_timeout_sec, else six hours.

    Never returns 0, a negative, or anything that is not finite and inside
    MAX_BOUND_SEC: an unbounded unattended process is the defect this exists
    to close, so a nonsensical override falls back to the module default
    rather than disabling the bound.
    """
    return _resolve_bound(explicit, "run_timeout_sec",
                          _DEFAULT_TIMEOUT_SEC, "a run")


def _resolve_idle(explicit: float | None) -> float:
    """Explicit argument, else Settings' run_idle_sec, else thirty minutes.

    Same rule as _resolve_default_timeout, for the same reason: a bound that
    can be set to zero — or to infinity — is a bound an operator can
    accidentally remove, and the thing it is protecting is a permit the whole
    pipeline shares.
    """
    return _resolve_bound(explicit, "run_idle_sec",
                          _IDLE_OUTPUT_SEC, "a silent run")


def bounds(timeout: float | None = None) -> tuple[float, float]:
    """A run's two bounds, (wall clock, idle): Settings' run_timeout_sec and
    run_idle_sec, resolved as every run's are (`timeout` in place of the
    first where a caller names one). A package run's role session calls are
    held to the same two (sessions.BrainChatSession): a run always reaches
    a terminal state, so no call of it waits without end."""
    return _resolve_default_timeout(timeout), _resolve_idle(None)


class _IdleTimeout(Exception):
    """The child held stdout open and said nothing for too long.

    Raised out of `_consume` rather than returned, so that it cannot be
    mistaken for the ordinary EOF return by any of the code between here and
    `_drive`'s handler.
    """


class RunEvents:
    """A run's events, as its engine reads them: appended to the run's file
    in batches off the event loop, and each announced (`run_event`) only
    once its batch is in the file, written before it is announced like
    every other transition.

    Store writes are synchronous. Doing one per event on the loop thread
    would stutter the voice path on a chatty build, so events are buffered
    and flushed via a worker thread."""

    def __init__(self, ex: "RunExecutor", run_id: str, seq: int):
        self._ex = ex
        self._run_id = run_id
        self.seq = seq
        self._pending: list[tuple[int, str, str]] = []
        self._unannounced: list[dict] = []
        self._last_flush = time.monotonic()

    @classmethod
    async def open(cls, ex: "RunExecutor", run_id: str) -> "RunEvents":
        return cls(ex, run_id, await asyncio.to_thread(ex._store.next_seq, run_id))

    def add(self, kind: str, event: dict, line: str) -> None:
        # Capped, not stored verbatim: STREAM_LINE_LIMIT is 64 MiB
        # and jarvis.db is permanent. See stream_parser.cap_payload —
        # it shrinks the long strings inside the event rather than
        # the line, so the payload still parses and still carries the
        # tool names `assess_outcome` reads.
        self._pending.append((self.seq, kind, stream_parser.cap_payload(line, event)))
        self._unannounced.append({"type": "run_event", "run_id": self._run_id,
                                  "seq": self.seq, "kind": kind, "payload": event})
        self.seq += 1

    def due(self) -> bool:
        return (len(self._pending) >= _EVENT_BATCH
                or time.monotonic() - self._last_flush >= _EVENT_FLUSH_SEC)

    async def flush(self) -> None:
        if self._pending:
            batch, self._pending = self._pending, []
            hints, self._unannounced = self._unannounced, []
            await asyncio.to_thread(self._ex._store.append_events, self._run_id, batch)
            for hint in hints:
                self._ex._publish(hint)
        self._last_flush = time.monotonic()


class RunEngine(Protocol):
    """What differs between the engines a run can go on. The executor owns
    the rest: the row written first, the permit, the bounds, cancelling,
    and the rule that every run reaches a terminal state, written to the
    store before it is announced.

    `drive` takes a QUEUED run, already holding its permit, through RUNNING
    to its terminal status, through the executor's `_start_write`,
    `_finish`, `_publish` and `_publish_run_updated`. It may raise: the
    executor then records the run FAILED (CANCELLED when it was being
    cancelled) and calls `release`. `stop` ends the work it has going for a
    run being cancelled and returns the fields to record with CANCELLED, or
    None when it has nothing going. `forget` drops what it kept of a run,
    on every way out."""

    name: str          # the run's `engine`
    provider: str      # its brain provider: whose plan it uses, whose activity it is

    def resolve_model(self, model: str | None) -> str: ...

    async def drive(self, run_id: str, prompt: str, project_path: str,
                    resume_from: str | None, timeout_sec: float,
                    model: str | None = None) -> None: ...

    async def stop(self, run_id: str) -> dict | None: ...

    async def steer(self, run_id: str, text: str) -> str: ...

    async def release(self, run_id: str) -> None: ...

    def forget(self, run_id: str) -> None: ...


class RunExecutor:
    def __init__(self, store, claude_path: str | None = None,
                 max_concurrent: int = 3, grace_sec: float = 10.0,
                 eof_grace_sec: float = _EOF_EXIT_GRACE_SEC,
                 default_timeout_sec: float | None = None,
                 idle_sec: float | None = None,
                 poll_sec: float = _READ_POLL_SEC,
                 engines: tuple = ()):
        self._store = store
        self._occupied_slots = 0
        self._max_concurrent = max_concurrent
        self._grace_sec = grace_sec
        self._eof_grace_sec = eof_grace_sec
        self._idle_sec = _resolve_idle(idle_sec)
        self._poll_sec = poll_sec if poll_sec and poll_sec > 0 \
            else _READ_POLL_SEC
        self._default_timeout = _resolve_default_timeout(default_timeout_sec)
        self._tasks: dict[str, asyncio.Task] = {}
        self._subscribers: list[Callable[[dict], None]] = []
        # Concurrency gate. A counting semaphore, not a poll over
        # active_count(): a burst of tasks that all reached the gate in the
        # same loop turn each counted the others as "active" and slept forever.
        self._occupied_slots = 0
        self._max_concurrent = max_concurrent
        self._slots = asyncio.Semaphore(max_concurrent)
        # Run ids whose cancellation has been *requested*. Recorded before the
        # signal is sent, so whichever coroutine reaches the terminal write
        # first still records CANCELLED and not "failed, exit -15".
        self._cancelling: set[str] = set()
        # The engines a run can go on, by name (`runs.engine`). Claude's is
        # always here; another is added by whoever owns its connection.
        self.claude = ClaudeEngine(self, claude_path)
        self._engines: dict[str, RunEngine] = {self.claude.name: self.claude}
        for engine in engines:
            self.add_engine(engine)

    # -- pub/sub ----------------------------------------------------------

    def subscribe(self, cb: Callable[[dict], None]) -> None:
        if cb not in self._subscribers:
            self._subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[dict], None]) -> None:
        if cb in self._subscribers:
            self._subscribers.remove(cb)

    def _publish(self, message: dict) -> None:
        """Never let a bad subscriber take down a run."""
        for cb in list(self._subscribers):
            try:
                cb(message)
            except Exception:
                log.warning("run subscriber raised; continuing", exc_info=True)

    # -- lifecycle --------------------------------------------------------

    def active_count(self) -> int:
        """How many driver tasks are still in flight.

        Informational only — concurrency is gated by `self._slots`. This
        counts queued tasks too, which is exactly why it must not gate.
        """
        return len([t for t in self._tasks.values() if not t.done()])

    def capacity(self) -> dict:
        """Owned process slots and queued drivers; neither implies inference."""
        occupied = self._occupied_slots
        return {"scope": "managed_runs", "total": self._max_concurrent,
                "occupied": occupied, "queued": max(0, self.active_count() - occupied),
                "free": max(0, self._max_concurrent - occupied),
                "external_slots": "unknown"}

    # -- engines ----------------------------------------------------------

    def add_engine(self, engine: "RunEngine") -> None:
        self._engines[engine.name] = engine

    def engine(self, name: str | None) -> "RunEngine | None":
        """The engine called `name` (a run's `engine`), Claude's for none."""
        return self._engines.get(name or ClaudeEngine.name)

    def _engine_of(self, run: dict) -> "RunEngine":
        engine = self.engine(run.get("engine"))
        if engine is None:
            raise ValueError(f"no {run.get('engine')!r} engine to run on")
        return engine

    async def start_existing(self, run_id: str, prompt: str,
                             project_path: str,
                             resume_from: str | None = None,
                             timeout_sec: float = 0,
                             model: str | None = None,
                             engine: str | None = None) -> str:
        """Drive a run row that was created by the caller.

        This is the body previously inlined in spawn(); the done-callback
        cleanup moves here unchanged.
        """
        # Everything between the row existing and its driver owning it is
        # guarded. `update_run` is a synchronous store write and store
        # writes raise — the engine unreachable, a full disk — and when this
        # one did, the row sat QUEUED with no driver behind it and no path to
        # a terminal state. That is the exact case CLAUDE.md warns callers
        # about, with this module as the offender.
        coro = None
        try:
            runner = self._engine_of({"engine": engine})
            resolved_model = await asyncio.to_thread(runner.resolve_model, model)
            # A caller that names no bound (every production caller does not)
            # gets the default one. See _resolve_default_timeout.
            bound = timeout_sec if timeout_sec and timeout_sec > 0 \
                else self._default_timeout
            # Persisted immediately — before the process even spawns — so a
            # still-queued run already shows what it will run on.
            await asyncio.to_thread(self._store.update_run, run_id,
                                    requested_model=resolved_model)
            coro = self._drive(run_id, prompt, project_path, resume_from,
                               bound, resolved_model, runner)
            task = asyncio.create_task(coro)
            coro = None                     # the task owns it now
        except BaseException as e:
            if coro is not None:
                coro.close()                # never leave it un-awaited
            self._fail_undriven(run_id, e)
            raise
        self._tasks[run_id] = task
        # Drop the reference once finished: this dict would otherwise grow for
        # the life of the server.
        # wait_for() falls back to the store when the task is already gone.
        def driver_done(finished):
            self._tasks.pop(run_id, None)
            if not finished.cancelled():
                # Containment failures are recorded/logged by _drive and
                # remain available to waiters. A fire-and-forget caller must
                # not also leave an unobserved Task exception behind.
                finished.exception()
        task.add_done_callback(driver_done)
        return run_id

    def _replacement(self, run_id: str, first: tuple[str, str | None],
                     tried: list[tuple[str, str]]):
        """The model that replaces a refused one (model_tiers.order, the
        approved order: the next stronger level on the same brain, the same
        level on the other brain, the next weaker level on the same brain),
        from the run's first brain, model and level; None when none is
        left. On a worker thread: a brain's list may start its app server."""
        from jarvis import engine_choice, model_tiers
        run = self._store.get_run(run_id) or {}
        engine, model = first
        level = run.get("level") or (model_tiers.tier_of(engine, model) if model else None) \
            or model_tiers.DEFAULT_TIER
        return model_tiers.replacement(engine, int(level), tried,
                                       other=engine_choice.other_engine(engine), model=model)

    def _fail_undriven(self, run_id: str, exc: BaseException) -> None:
        """Mark a run terminal when nothing will ever drive it.

        Best effort by necessity: the store is usually the very thing that
        just failed. It must never raise over the original exception — the
        caller has to see what actually went wrong.
        """
        log.exception("run %s could not be handed to a driver", run_id)
        try:
            self._finish_blocking(run_id, self._store.RunStatus.FAILED,
                                  error=repr(exc)[:_STDERR_CHARS])
        except Exception:
            log.exception("run %s could not be marked terminal either", run_id)

    async def spawn(self, prompt: str, project_name: str, project_path: str,
                    origin: str, resume_from: str | None = None,
                    timeout_sec: float = 0, model: str | None = None,
                    folder_id: str | None = None,
                    package_id: str | None = None,
                    project_id: str | None = None,
                    work_id: str | None = None,
                    engine: str | None = None, level: int | None = None) -> str:
        """`level`, the level the run was chosen at (engine_choice), kept on
        it: a model the brain refuses is replaced from it in the approved
        order, and a retry starts from it."""
        engine = engine or ClaudeEngine.name
        self._engine_of({"engine": engine})      # refused before any row exists
        run_id = await asyncio.to_thread(
            self._store.create_run, prompt, project_name, project_path,
            origin, resume_from, folder_id, package_id, project_id, work_id,
            engine, **({"level": level} if level is not None else {}))
        return await self.start_existing(run_id, prompt, project_path,
                                         resume_from, timeout_sec, model,
                                         engine)

    async def cancel(self, run_id: str) -> bool:
        """Cancel a run, queued or running.

        False only for an unknown run id or one already in a terminal state.

        True is a promise, not a status write: it means the run's work was
        either stopped and confirmed gone (the engine's `stop`), or confirmed
        never to have been started.
        It is never returned for a process that is still alive — that was the
        bug in the post-EOF window, where `_procs` had already been emptied
        and this method cheerfully reported a kill it had not performed.

        On Windows the owned Job must be confirmed empty; failure raises
        ContainmentError and records FAILED, never a successful cancellation.
        The POSIX exception is a child that SIGKILL did not visibly reap
        within `_terminate`'s second grace period. That is logged at ERROR
        by `_terminate` and reported as cancelled anyway; see its docstring
        for why waiting for ever is the worse of the two.
        """
        run = await asyncio.to_thread(self._store.get_run, run_id)
        if run is None or run["status"] in self._store.RunStatus.TERMINAL:
            return False

        # Record the intent BEFORE signalling. `_drive` resumes on stdout EOF
        # and can reach `_finish` before this coroutine does; it consults this
        # set, so the first writer still writes CANCELLED.
        self._cancelling.add(run_id)

        # The engine stops what it has going (Claude's: the child, reaped,
        # and on Windows its whole owned Job confirmed empty; Codex's: the
        # turn, interrupted) and says what to record of it. A Job that cannot
        # be confirmed empty is FAILED, never a successful cancellation.
        try:
            stopped = await self._engine_of(run).stop(run_id)
        except owned_process.ContainmentError as error:
            await self._finish(run_id, self._store.RunStatus.FAILED,
                               error=str(error))
            raise
        if stopped is not None:
            await self._finish(run_id, self._store.RunStatus.CANCELLED,
                               **stopped)
            return True

        # Nothing registered can also mean the engine's spawn is still in
        # flight. Cancel its driver, but retain and await ownership until
        # whatever it started has been stopped. Never report a queued
        # cancellation while a late spawn can still start doing work.
        task = self._tasks.get(run_id)
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
        latest = await asyncio.to_thread(self._store.get_run, run_id)
        if self._tasks.get(run_id) is None:
            self._cancelling.discard(run_id)
        if latest and latest["status"] in self._store.RunStatus.TERMINAL:
            return latest["status"] == self._store.RunStatus.CANCELLED
        await self._finish(run_id, self._store.RunStatus.CANCELLED)
        return True

    async def wait_for(self, run_id: str, timeout: float = 30) -> dict:
        task = self._tasks.get(run_id)
        if task is not None:
            # shield(): a caller's timeout must never cancel the run itself.
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            except asyncio.CancelledError:
                # The *run* was cancelled (queued-cancel path) — report its
                # recorded terminal state. If instead *we* were cancelled,
                # propagate.
                if not task.cancelled():
                    raise
        return await asyncio.to_thread(self._store.get_run, run_id)

    async def steer(self, run_id: str, text: str) -> str:
        """Steer a running run mid-turn with `text`, on its engine: one of
        `session_steer`'s outcomes. Only an engine that can (Codex's
        `turn/steer`) does; any other refuses, naming why."""
        run = await asyncio.to_thread(self._store.get_run, run_id)
        if run is None or run["status"] != self._store.RunStatus.RUNNING:
            return session_steer.failed("that run is not running")
        return await self._engine_of(run).steer(run_id, text)


    # -- internals --------------------------------------------------------

    async def _publish_run_updated(self, run_id: str) -> None:
        """Announce a field change on a still-running run.

        Only for changes that alter the row a client renders — the model from
        `system/init`, the accumulated token usage from each `assistant`
        turn, and cost/usage from `result`. NOT per streamed event: that
        would be one message per line of output (three quarters of them hook
        plumbing), and `run_event` already covers the stream. Like every
        other transition, the store write has already happened; this is the
        cache-invalidation hint after it, and carries the full row so the
        client never has to merge a delta.
        """
        run = await asyncio.to_thread(self._store.get_run, run_id)
        if run is not None:
            self._publish({"type": "run_updated", "run": run})

    def _start_write(self, run_id: str, pid: int | None, **fields) -> dict | None:
        """The RUNNING transition, as one unit on a worker thread: with the
        engine's own session for the run, when it has one, in the same write."""
        self._store.update_run(run_id,
                               status=self._store.RunStatus.RUNNING,
                               pid=pid, started_at=time.time(), **fields)
        return self._store.get_run(run_id)

    def _finish_write(self, run_id: str, status: str, **fields) -> dict | None:
        """The terminal transition, as one conditioned write in the store.

        Runs on a worker thread. Returns the finished row, or None when the
        run was already terminal and nothing was written — the first writer
        wins, which is what keeps a cancel racing `_drive` to a single status.
        """
        return self._store.finish_run(run_id, status, **fields)

    async def _finish(self, run_id: str, status: str, **fields) -> None:
        """Terminal transition: written off the loop, published on it.

        The write is a synchronous store call; on the loop thread it could
        stall the voice path, which shares this thread, so like every other
        store call in this module it is `to_thread`'d. The publish stays on the loop:
        `_publish` fans out to WebSocket subscribers.
        """
        row = await asyncio.to_thread(self._finish_write, run_id, status,
                                      **fields)
        if row is not None:
            self._publish({"type": "run_finished", "run": row})

    def _finish_blocking(self, run_id: str, status: str, **fields) -> None:
        """`_finish` for a path that may not be able to await.

        The error handlers below run inside `except BaseException`, where the
        task may already be cancelled — an `await` there raises
        CancelledError immediately and the terminal write would never happen,
        which is the exact failure this module exists to prevent. Blocking
        the loop for one write on a failure path is the lesser evil, and only
        error paths use it.
        """
        row = self._finish_write(run_id, status, **fields)
        if row is not None:
            self._publish({"type": "run_finished", "run": row})

    async def _drive(self, run_id: str, prompt: str, project_path: str,
                     resume_from: str | None, timeout_sec: float,
                     model: str | None = None,
                     engine: "RunEngine | None" = None) -> None:
        engine = engine or self.claude
        slot_held = False
        try:
            await self._slots.acquire()
            slot_held = True
            self._occupied_slots += 1

            if run_id in self._cancelling:
                # Cancelled while queued: never spawn anything.
                await self._finish(run_id, self._store.RunStatus.CANCELLED)
                return

            tried: list[tuple[str, str]] = []
            first = (engine.name, model)
            while True:
                try:
                    await engine.drive(run_id, prompt, project_path, resume_from,
                                       timeout_sec, model)
                    break
                except ModelRefused as refused:
                    tried.append((engine.name, refused.model or model or ""))
                    took = await asyncio.to_thread(self._replacement, run_id, first, tried)
                    if took is None or run_id in self._cancelling:
                        await self._finish(
                            run_id, self._store.RunStatus.CANCELLED if run_id in self._cancelling
                            else self._store.RunStatus.FAILED,
                            error=refused.error[:_STDERR_CHARS])
                        break
                    log.warning("run %s: %s refused %s (%s); started again on %s %s "
                                "(level %s)", run_id, engine.name, refused.model,
                                refused.error[:200], took.engine, took.model, took.tier)
                    engine.forget(run_id)
                    if took.engine != engine.name:
                        # Another brain cannot pick up this one's session:
                        # the prompt starts fresh there.
                        engine = self._engine_of({"engine": took.engine})
                        resume_from = None
                    model = took.model
                    await asyncio.to_thread(self._store.update_run, run_id, engine=took.engine,
                                            requested_model=took.model, is_error=0, error="",
                                            result_text="")
        except BaseException as e:
            # Anything unexpected — a store write raising "database is
            # locked", a decode error, CancelledError on shutdown — must
            # still leave the run terminal and the child reaped, and must be
            # logged rather than swallowed as "never retrieved".
            cancelled = run_id in self._cancelling
            if cancelled and isinstance(e, asyncio.CancelledError):
                # cancel() cancels the queued driver task on purpose. That
                # arrives here as CancelledError; it is a normal user action,
                # not a driver failure, and must not be logged at ERROR.
                log.info("run %s cancelled while queued", run_id)
            else:
                log.exception("run %s driver failed", run_id)
            # The engine lets go of whatever it still holds for the run:
            # Claude's child, killed and reaped (on Windows its whole owned
            # Job, confirmed empty), before the terminal write.
            cleanup_error = None
            try:
                await engine.release(run_id)
            except BaseException as error:
                cleanup_error = error
                log.exception("run %s cleanup failed", run_id)
            containment_failed = (isinstance(cleanup_error, owned_process.ContainmentError)
                                  or isinstance(e, owned_process.ContainmentError))
            status = (self._store.RunStatus.CANCELLED
                      if cancelled and not containment_failed
                      else self._store.RunStatus.FAILED)
            try:
                self._finish_blocking(run_id, status,
                                      error=repr(cleanup_error or e)[:_STDERR_CHARS])
            except Exception:
                log.exception("run %s could not be marked terminal", run_id)
            if containment_failed:
                raise cleanup_error or e
            if isinstance(e, (asyncio.CancelledError, SystemExit,
                              KeyboardInterrupt)):
                # The run is terminal and the child reaped; interpreter
                # shutdown and cancellation must still propagate.
                raise
        finally:
            engine.forget(run_id)
            self._cancelling.discard(run_id)
            if slot_held:
                # Released only after the child has been reaped, and on every
                # exit path: a leaked permit permanently shrinks capacity.
                self._occupied_slots -= 1
                self._slots.release()


class ClaudeEngine:
    """`claude -p --output-format stream-json`, one child process a run, on
    the user's Claude subscription (claude_env scrubs any API key)."""

    name = "claude"
    provider = "anthropic"

    def __init__(self, ex: "RunExecutor", claude_path: str | None = None):
        self._ex = ex
        self._claude_path = claude_path or claude_env.find_claude() or "claude"
        self._procs: dict[str, asyncio.subprocess.Process | owned_process.OwnedProcess] = {}

    @property
    def _grace_sec(self) -> float:
        return self._ex._grace_sec

    @property
    def _eof_grace_sec(self) -> float:
        return self._ex._eof_grace_sec

    @property
    def _idle_sec(self) -> float:
        return self._ex._idle_sec

    @property
    def _poll_sec(self) -> float:
        return self._ex._poll_sec

    def resolve_model(self, model: str | None) -> str:
        """Explicit argument, else 'sonnet' (the engine choice, Settings,
        Brains, names a run's model before it reaches here).

        Never returns falsy: the CLI's own default must never be relied on,
        so a --model flag is always emitted (brain.py sets this precedent
        for the voice path already).
        """
        return model or _DEFAULT_MODEL

    def _command(self, run_id: str, resume_from: str | None,
                model: str | None = None, session: str | None = None,
                resume_session: str | None = None) -> list[str]:
        """`session`, the run's Claude Code session (its run id, or a new
        one when a refused model's try came before it); `resume_session`,
        the session of the run it picks up from (its run id unless that run
        took another)."""
        base = claude_env.command_prefix(self._claude_path)
        cmd = base + ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                      "--session-id", session or run_id]
        if resume_from:
            # Verified against CLI 2.1.251: --session-id is rejected alongside
            # --resume unless --fork-session is also passed. Forking is also the
            # semantics we want — the retry inherits context but owns its own id.
            cmd += ["--resume", resume_session or resume_from, "--fork-session"]
        # Always explicit, never the CLI's own default — same reasoning as
        # brain.py always passing --model.
        cmd += ["--model", self.resolve_model(model)]
        if _skip_permissions():
            # Matches the five existing call sites. Without this a run blocks on
            # a permission prompt it has no TTY to answer, and hangs forever.
            cmd.append("--dangerously-skip-permissions")
        return cmd

    def _sessions(self, run_id: str, resume_from: str | None) -> tuple[str, str | None]:
        """This try's Claude Code session and the session it resumes. A
        run's first try is its run id; a try after a refused model is a
        new session (Claude Code refuses a session id it has seen), kept
        on the run as `engine_session` so a retry resumes the one that ran.
        On a worker thread: two store reads."""
        import uuid
        store = self._ex._store
        run = store.get_run(run_id) or {}
        session = run_id
        if run.get("started_at"):
            session = str(uuid.uuid4())
            store.update_run(run_id, engine_session=session)
        original = store.get_run(resume_from) if resume_from else None
        return session, ((original or {}).get("engine_session") or resume_from)

    @staticmethod
    def _refused(run: dict | None, stderr: str) -> bool:
        """The run failed only because the brain refused its model: its
        words say so and it produced nothing (no output tokens)."""
        if not run or (not run.get("is_error") and not stderr):
            return False
        if run.get("output_tokens"):
            return False
        return model_refused((run.get("result_text") or "") + "\n" + (stderr or ""))

    async def stop(self, run_id: str) -> dict | None:
        """The child of a run being cancelled, signalled and reaped; None
        when there is no child (queued, or already reaped)."""
        proc = self._procs.get(run_id)
        if proc is None:
            return None
        # `_terminate` stops an owned process's whole Job even when its root
        # has already exited (a dead parent does not mean its descendants
        # are gone), and raises ContainmentError when it cannot confirm it.
        await self._terminate(proc)
        # Either way the child is now reaped: `_terminate` does not return
        # until `proc.wait()` has (or has demonstrably stopped being able
        # to), and a non-None returncode already means it is gone.
        return {"exit_code": proc.returncode}

    async def steer(self, run_id: str, text: str) -> str:
        # `claude -p` reads its one prompt from stdin, which is closed once
        # it is written: there is nothing to steer a running turn through.
        return session_steer.failed("a Claude run cannot be steered mid-turn")

    async def release(self, run_id: str) -> None:
        """Kill and reap the child of a run whose driver failed. An owned
        process (Windows) has its whole Job stopped, held through repeated
        cancellation; ContainmentError when that cannot be confirmed."""
        proc = self._procs.get(run_id)
        if isinstance(proc, owned_process.OwnedProcess):
            await owned_process._settle(asyncio.create_task(
                proc.stop(timeout=self._grace_sec)))
            return
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
            try:
                await asyncio.wait_for(asyncio.shield(proc.wait()),
                                       timeout=self._grace_sec)
            except BaseException:
                log.debug("run %s could not be reaped", run_id,
                          exc_info=True)

    def forget(self, run_id: str) -> None:
        worker_activity.forget_managed(self.provider, run_id)
        self._procs.pop(run_id, None)

    async def _terminate(self, proc) -> None:
        """SIGTERM, then SIGKILL after the grace period.

        Returns once the child has been reaped, or once a second grace period
        has passed without it being reaped — whichever comes first.

        That second bound is new and it is a real trade. The wait after
        SIGKILL used to have no ceiling at all, which is fine as long as
        `proc.wait()` is guaranteed to resolve, and it is not: it resolves
        when asyncio's child watcher sees the process, so anything that
        reaps the pid first (a stray `os.waitpid`, a watcher torn down
        mid-flight) leaves that future pending for good. Unbounded, that
        parks `cancel()` and `_drive` forever and the permit never comes
        back — the exact failure this module exists to prevent, reached by a
        different road. Bounded, the caller may in principle be told a child
        is gone that is not; that is logged at ERROR, and it is strictly
        better than wedging the pipeline over it.
        """
        if isinstance(proc, owned_process.OwnedProcess):
            # A dead parent does not mean its descendants are gone. The Job
            # must be empty, even when returncode is already available.
            await proc.stop(timeout=self._grace_sec)
            return
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
        except (ProcessLookupError, OSError):
            pass
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()),
                                   timeout=self._grace_sec)
            return
        except asyncio.TimeoutError:
            pass
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()),
                                   timeout=self._grace_sec)
        except asyncio.TimeoutError:
            log.error("run child %s was not reaped within %ss of SIGKILL; "
                      "giving up the wait rather than holding its permit",
                      getattr(proc, "pid", "?"), self._grace_sec)

    async def _drain_stderr(self, proc, sink: bytearray) -> None:
        """Keep the stderr pipe empty so the child never blocks writing to it.

        Only the tail is kept: a run that dumps megabytes to stderr must not
        be able to grow this buffer without bound.
        """
        stream = proc.stderr
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            sink.extend(chunk)
            if len(sink) > _STDERR_BYTES:
                del sink[:-_STDERR_BYTES]

    async def _collect_stderr(self, task, sink: bytearray) -> str:
        """Await the drain task (bounded) and decode whatever it captured."""
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task),
                                       timeout=_STDERR_DRAIN_SEC)
            except asyncio.TimeoutError:
                # Something inherited the pipe and is holding it open; take
                # what we have rather than hanging the run.
                task.cancel()
            except asyncio.CancelledError:
                task.cancel()
                raise
            except Exception:
                log.debug("stderr drain failed", exc_info=True)
        return bytes(sink).decode(errors="replace")[-_STDERR_CHARS:]

    async def drive(self, run_id: str, prompt: str, project_path: str,
                    resume_from: str | None, timeout_sec: float,
                    model: str | None = None) -> None:
        await self._drive(run_id, prompt, project_path, resume_from,
                          timeout_sec, model)

    async def _drive(self, run_id: str, prompt: str, project_path: str,
                     resume_from: str | None, timeout_sec: float,
                     model: str | None = None) -> None:
        """One `claude -p` child, from its spawn to the run's verdict. The
        executor holds the permit and the unexpected-exception rule around
        it (RunExecutor._drive); this is today's code, moved."""
        ex = self._ex
        proc = None
        stderr_task = None
        stderr_sink = bytearray()
        session, resume_session = await asyncio.to_thread(self._sessions, run_id, resume_from)
        try:
            try:
                proc = await owned_process.create_subprocess_exec(
                    *self._command(run_id, resume_from, model, session, resume_session),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=project_path or None,
                    # NOT the inherited environment. A developer's shell may
                    # hold ANTHROPIC_API_KEY for the older lookup paths — which the
                    # CLI silently prefers over the subscription login, moving
                    # every run onto paid API billing without a word. Same
                    # scrub the brain has had since milestone 1; see
                    # claude_env.py.
                    env=claude_env.child_env(),
                    # asyncio's default 64 KiB StreamReader line limit is far
                    # smaller than a stream-json line can legitimately be
                    # (a big tool result, a long assistant message, a large
                    # diff). See claude_env.STREAM_LINE_LIMIT.
                    limit=claude_env.STREAM_LINE_LIMIT,
                )
            except (FileNotFoundError, NotADirectoryError, PermissionError) as e:
                await ex._finish(run_id, ex._store.RunStatus.FAILED,
                                   error=f"could not start claude: {e}")
                return

            self._procs[run_id] = proc
            # Drain stderr from the first byte: nothing else reads it until
            # the process has exited, and a chatty run fills the pipe buffer
            # and deadlocks long before that.
            stderr_task = asyncio.create_task(
                self._drain_stderr(proc, stderr_sink))

            # Off the loop like every other store call here: this is two
            # synchronous store calls.
            started = await asyncio.to_thread(
                ex._start_write, run_id, proc.pid)
            ex._publish({"type": "run_started", "run": started})

            try:
                proc.stdin.write(prompt.encode())
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

            reader = self._consume(run_id, proc)
            try:
                await asyncio.wait_for(reader, timeout=timeout_sec)
            except asyncio.TimeoutError:
                await self._terminate(proc)
                # Keep the stderr we just collected: a run that had to be
                # killed is the one most in need of the context, and this was
                # previously computed and discarded.
                stderr = await self._collect_stderr(stderr_task, stderr_sink)
                error = f"exceeded timeout of {timeout_sec}s"
                if stderr:
                    error = f"{error}\n{stderr}"
                await ex._finish(run_id, ex._store.RunStatus.TIMED_OUT,
                                   error=error)
                return
            except _IdleTimeout as e:
                # Alive, holding stdout, and silent past the idle bound. EOF
                # is never coming (see _IDLE_OUTPUT_SEC), so the EOF grace
                # below would never have run.
                log.warning("run %s: child %s %s; killing it",
                            run_id, proc.pid, e)
                await self._terminate(proc)
                stderr = await self._collect_stderr(stderr_task, stderr_sink)
                # TIMED_OUT rather than FAILED: it used up a time budget,
                # which is what a timeout is. The budget it used up is named
                # in the error so the two are never confused in the UI.
                error = (f"claude produced no output for {self._idle_sec}s "
                         f"and was still running; killed")
                if stderr:
                    error = f"{error}\n{stderr}"
                await ex._finish(run_id, ex._store.RunStatus.TIMED_OUT,
                                   error=error)
                return
            # NOT `self._procs.pop(run_id)` here. `_procs` is what `cancel()`
            # signals through, so the process must stay in it until it is
            # actually gone — otherwise cancel() takes the "already dead"
            # branch, writes CANCELLED, returns True, and never touches the
            # live child. The outer `finally` does the pop.

            # EOF on stdout is not the same as the process being over. A
            # child that closes stdout and keeps running (or one whose
            # descendants inherited the pipe) used to park this coroutine on
            # an unbounded `proc.wait()`: the run stayed `running` forever
            # and its concurrency permit was gone for good.
            eof_hang = False
            try:
                await asyncio.wait_for(asyncio.shield(proc.wait()),
                                       timeout=self._eof_grace_sec)
            except asyncio.TimeoutError:
                eof_hang = True
                log.warning("run %s: child %s closed stdout but did not exit "
                            "within %ss; killing it", run_id, proc.pid,
                            self._eof_grace_sec)
                await self._terminate(proc)
            if isinstance(proc, owned_process.OwnedProcess):
                # Normal parent exit also retires its owned descendants; do
                # this before a terminal write, keeping its original code.
                await proc.stop(timeout=self._grace_sec)
            stderr = await self._collect_stderr(stderr_task, stderr_sink)

            run = await asyncio.to_thread(ex._store.get_run, run_id)
            if run and run["status"] in ex._store.RunStatus.TERMINAL:
                return

            if run_id in ex._cancelling:
                # We won the race with cancel(). The exit code is whatever the
                # signal produced (-15); the *intent* was cancellation.
                await ex._finish(run_id, ex._store.RunStatus.CANCELLED,
                                   exit_code=proc.returncode)
            elif eof_hang:
                # Whatever it did before EOF, the process itself misbehaved
                # and we killed it, so its exit status says nothing. FAILED
                # rather than TIMED_OUT: it did not use up a time budget, it
                # refused to exit.
                error = (f"claude closed stdout but did not exit within "
                         f"{self._eof_grace_sec}s; killed")
                if stderr:
                    error = f"{error}\n{stderr}"
                await ex._finish(run_id, ex._store.RunStatus.FAILED,
                                   exit_code=proc.returncode, error=error)
            elif (proc.returncode != 0 or (run and run["is_error"])) and self._refused(run, stderr):
                # The brain would not run this model and nothing was done:
                # the executor starts it again on the model that replaces it.
                raise ModelRefused(model, (run or {}).get("result_text") or stderr
                                   or "the model was refused")
            elif proc.returncode == 0 and run and run["is_error"]:
                # Exit 0 is not a verdict. The CLI reports an auth failure as
                # `subtype: "success"` with `is_error: true` and STILL exits
                # 0 — brain.py has treated the identical field as fatal since
                # milestone 1 — so a run that never did anything was recorded
                # `succeeded`. `assess_outcome` cannot catch this either: a
                # run that wrote files and then errored looks like work done.
                # A run whose own final event says it errored is FAILED.
                error = (run["result_text"] or stderr
                         or "claude reported is_error on its result event")
                await ex._finish(run_id, ex._store.RunStatus.FAILED,
                                   exit_code=0, error=error[:_STDERR_CHARS])
            elif proc.returncode == 0:
                await ex._finish(run_id, ex._store.RunStatus.SUCCEEDED,
                                   exit_code=0)
            else:
                await ex._finish(run_id, ex._store.RunStatus.FAILED,
                                   exit_code=proc.returncode,
                                   error=stderr or f"exit code {proc.returncode}")
        finally:
            if stderr_task is not None and not stderr_task.done():
                stderr_task.cancel()

    async def _consume(self, run_id: str, proc) -> None:
        """Read the JSONL stream, persisting in batches off the event loop.

        Store writes are synchronous. Doing one per event on the loop thread
        would stutter the voice path on a chatty build, so events are buffered
        and flushed via a worker thread, and each is announced (`run_event`)
        only once its batch is in the run's file.
        """
        ex = self._ex
        events = await RunEvents.open(ex, run_id)
        # Tokens accumulated from the per-turn usage on `assistant` events, so
        # the dashboard can watch them climb. Dollars are NOT derived from
        # these: cost is recorded from `result`, never estimated.
        totals = {"input_tokens": 0, "output_tokens": 0,
                  "cache_read_tokens": 0, "cache_creation_tokens": 0}
        # Sticky, because `is_error` was written unconditionally on every
        # `result` event and `_drive` reads whichever one landed last. A
        # stream carrying `{"is_error": true}` and then `{"is_error": false}`
        # therefore came back `succeeded` — the CLI's own report of a failure
        # erased by its own next line. The stream is written by the CLI and
        # not by the model, so this is robustness rather than a live attack;
        # it is still the wrong direction to be wrong in. Once true, true.
        saw_error = False
        flush = events.flush

        # The reader is never simply awaited. EOF is only one of the ways a
        # child stops producing output and it is the rarest of them (see
        # _IDLE_OUTPUT_SEC), so every wait for a line is also a chance to ask
        # the two questions EOF would otherwise have answered: has the
        # process exited, and has it been quiet for too long.
        activity_stream = worker_activity.ManagedStream(run_id)
        line_task = None
        last_line = time.monotonic()
        # Consecutive quiet ticks during which the child has already exited.
        # Two rather than one so that anything it wrote just before exiting
        # has a full poll interval to arrive.
        exited_ticks = 0
        try:
            while True:
                if line_task is None:
                    line_task = asyncio.ensure_future(proc.stdout.readline())
                # `wait` rather than `wait_for`: a timeout must not cancel
                # the read. Cancelling a readline that is completing in the
                # same instant would discard the line it had just taken out
                # of the buffer, and one of those lines is the `result`
                # event the run's whole verdict is read from.
                done, _pending = await asyncio.wait({line_task},
                                                    timeout=self._poll_sec)
                if not done:
                    if proc.returncode is not None:
                        # The child is GONE — its exit status is known — and
                        # the pipe is still open, so a descendant inherited
                        # it. The real CLI spawns MCP children; any one of
                        # them outliving it produces exactly this, and it
                        # never reaches EOF.
                        exited_ticks += 1
                        if exited_ticks >= 2:
                            log.warning(
                                "run %s: child %s exited (%s) but something "
                                "still holds its stdout; not waiting for an "
                                "EOF that cannot come", run_id, proc.pid,
                                proc.returncode)
                            return
                        continue
                    idle = time.monotonic() - last_line
                    if idle >= self._idle_sec:
                        raise _IdleTimeout(
                            f"no output for {idle:.0f}s while still running")
                    continue

                exited_ticks = 0
                finished, line_task = line_task, None
                # An oversized line is the child talking, so it counts as
                # liveness even though it is dropped.
                last_line = time.monotonic()
                # A plain `async for raw in proc.stdout:` calls readline()
                # under the hood, and readline() raises ValueError when a
                # single line exceeds the StreamReader's limit — even the
                # raised claude_env.STREAM_LINE_LIMIT is not a guarantee,
                # just a much higher ceiling. That must not end the run: the
                # oversized line's bytes have already been discarded by
                # readline() itself (that's what keeps the stream aligned on
                # the next '\n'), so the fix is to log and keep reading.
                try:
                    raw = finished.result()
                except ValueError as e:
                    log.warning("run %s: skipping oversized stdout line "
                               "(%s)", run_id, e)
                    continue
                if not raw:
                    break
                line = raw.decode(errors="replace")
                event = stream_parser.parse_line(line)
                if event is None:
                    continue

                activity_stream.record(event)
                kind = stream_parser.event_kind(event)
                # Partial chunks exist to measure live activity. The complete
                # assistant blocks already persist the content and usage; do
                # not duplicate every token in the permanent run-event log.
                if kind == "stream_event" or (kind == "system" and event.get("subtype") == "thinking_tokens"):
                    continue
                events.add(kind, event, line.strip())

                if kind == "system" and event.get("subtype") == "init":
                    meta = stream_parser.extract_init_metadata(event)
                    if meta["model"]:
                        await flush()
                        await asyncio.to_thread(ex._store.update_run, run_id,
                                                model=meta["model"])
                        await ex._publish_run_updated(run_id)
                elif kind == "assistant":
                    # The CLI reports token usage on EVERY assistant turn but
                    # the dollar cost only once, in the terminal `result`. So
                    # these accumulate into the same columns `detail.ts`
                    # already renders — the numbers climb live with no
                    # frontend change — and the `result` below then
                    # overwrites the running estimate with the CLI's own
                    # authoritative totals. Dollars are never derived from
                    # these; cost is recorded from `result`, never estimated.
                    usage = stream_parser.extract_assistant_usage(event)
                    if any(usage.values()):
                        for key, value in usage.items():
                            totals[key] += value
                        await flush()
                        await asyncio.to_thread(ex._store.update_run,
                                                run_id, **totals)
                        await ex._publish_run_updated(run_id)
                elif kind == "result":
                    metrics = stream_parser.extract_result_metrics(event)
                    saw_error = saw_error or bool(metrics["is_error"])
                    await flush()
                    await asyncio.to_thread(
                        ex._store.update_run, run_id,
                        cost_usd=metrics["cost_usd"],
                        input_tokens=metrics["input_tokens"],
                        output_tokens=metrics["output_tokens"],
                        cache_read_tokens=metrics["cache_read_tokens"],
                        cache_creation_tokens=metrics["cache_creation_tokens"],
                        num_turns=metrics["num_turns"],
                        result_text=metrics["result_text"][:20000],
                        # The CLI's own verdict on the turn. It used to be
                        # extracted here and dropped on the floor, which is
                        # how an auth failure — reported as `subtype:
                        # "success"` with `is_error: true`, exit code 0 —
                        # came back as a succeeded run. `saw_error`, not
                        # `metrics["is_error"]`: a later clean result must
                        # not un-say an earlier failure.
                        is_error=int(saw_error),
                    )
                    await ex._publish_run_updated(run_id)

                if events.due():
                    await flush()
        finally:
            if line_task is not None:
                # Only ever pending on a path that is ending the run anyway
                # (idle, exited-but-held, cancellation): there is nothing
                # left for a line to change.
                line_task.cancel()
            activity_stream.close()
            # Never lose buffered events, even on cancellation or a read error.
            await flush()
