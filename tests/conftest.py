import asyncio
import functools
import http.server
import json
import os
import tempfile
import threading
import urllib.parse
from pathlib import Path

import pytest
import pytest_asyncio

from tests.fixtures.local_config import read_local_skips
from tests.fixtures.memory_secrets import MemorySecrets
from tests.loopback_server import LoopbackThreadingHTTPServer
from tests.settings_fixtures import hold_setting

# server.py copies a .env's settings once, the moment it is imported, and test
# modules import it at collection, before any fixture runs. Pointing
# JARVIS_ENV_FILE at a file that does not exist, here, means even that first
# import never reads the developer's real settings. Each test then gets its
# own file below.
NO_DOTENV_UNDER_TEST = Path(tempfile.gettempdir()) / "jarvis-tests" / "no-dotenv" / ".env"
os.environ["JARVIS_ENV_FILE"] = str(NO_DOTENV_UNDER_TEST)


def pytest_report_header(config):
    """Say up front when this machine's own file is skipping tests."""
    skips = read_local_skips()
    if skips:
        return (f"tests/local-config.toml skips: tests={skips.tests} "
                f"markers={skips.markers}")


def pytest_collection_modifyitems(config, items):
    """Skip what tests/local-config.toml lists. No file, no skips."""
    try:
        skips = read_local_skips()
    except ValueError as e:
        raise pytest.UsageError(str(e)) from e
    if not skips:
        return
    mark = pytest.mark.skip(reason=skips.reason)
    for item in items:
        if skips.skips(item.nodeid, {m.name for m in item.iter_markers()}):
            item.add_marker(mark)


@pytest.fixture(autouse=True)
def _settings_start_from_the_suite_s_own(tmp_path):
    """Every test starts from the suite's own settings, held for this process
    (tests/settings_fixtures.py) and let go after: the untrusted-content
    refusal off (as shipped; `refusal_on` turns it on), no brain started
    (no `claude` under test), indexing off (on for users; a test that wants
    it says so), no usage read (no keychain, no call to Anthropic), no
    folder discovery (it reads the user's histories), an empty Codex home
    and a projects folder of the test's own (never the user's ~/Projects)."""
    from jarvis import settings_service
    settings_service.let_go()
    for key, value in (("refuse_untrusted_actions", False), ("brain_autostart", False),
                       ("knowledge_enabled", False), ("usage_poll", False),
                       ("folder_discovery", False),
                       ("codex_sessions_home", str(tmp_path / "codex-sessions-home")),
                       ("projects_dir", str(tmp_path / "projects-root"))):
        hold_setting(key, value)
    yield
    settings_service.let_go()


@pytest.fixture(autouse=True)
def _english_until_a_test_chooses(monkeypatch):
    """Every test starts in English, whatever language one before it chose
    (language_setting.change sets it for the process)."""
    from jarvis import spoken_words
    monkeypatch.setattr(spoken_words, "_active", spoken_words.ENGLISH)


@pytest.fixture(autouse=True)
def _nobody_has_been_here_until_a_test_says(monkeypatch):
    """Every test starts with no human activity recorded, whatever a test
    before it heard (the recorder is one per process, and whether he is
    engaged decides what the attention policy does)."""
    from jarvis import human_activity
    monkeypatch.setattr(human_activity, "recorder", human_activity.HumanActivity())


@pytest.fixture
def spanish(monkeypatch):
    """Speak Spanish to JARVIS for one test: the active language is "es"."""
    from jarvis import spoken_words
    monkeypatch.setattr(spoken_words, "active_language", lambda: spoken_words.SPANISH)


@pytest.fixture
def refusal_on():
    """Opt in to the untrusted-content refusal for one test or module."""
    hold_setting("refuse_untrusted_actions", True)


@pytest.fixture(autouse=True)
def _no_brain_s_model_list_carried_over(monkeypatch):
    """Each brain's model list is read at most once a minute in a process
    (model_tiers.listed_models, step_cache._listed); a list one test read is
    never another's."""
    from jarvis import model_tiers, step_cache
    monkeypatch.setattr(model_tiers, "_LISTED", {})
    monkeypatch.setattr(step_cache, "_LISTED", {})


# Each brain's models as the suite's brains list them: no test asks a real
# Codex app server for its list. A test that needs another list sets its own.
SUITE_MODELS = {"claude": ["fable", "opus", "sonnet", "haiku"],
                "codex": ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"]}


@pytest.fixture(autouse=True)
def _each_brain_lists_the_suite_s_models(monkeypatch):
    from jarvis import model_tiers
    monkeypatch.setattr(model_tiers, "listed_models",
                        lambda engine: list(SUITE_MODELS.get(engine, [])))


@pytest.fixture(autouse=True)
def _never_start_the_engine_s_process(monkeypatch):
    """jarvis.server.lifespan must not start the knowledge engine's process
    under test (the brain is held off by `_settings_start_from_the_suite_s_own`)."""
    monkeypatch.setenv("JARVIS_ENGINE_AUTOSTART", "0")


@pytest.fixture(autouse=True)
def _never_report_as_the_session_running_the_suite(monkeypatch):
    """An agent's commands read who they are and where JARVIS is from the
    environment (env_names WIRING: JARVIS_ACCESS_KEY, JARVIS_AGENT_SESSION,
    CLAUDE_CODE_SESSION_ID, JARVIS_URL). Run from an agent's own session the
    suite inherits that agent's, so a report command under test sent its
    real access key in place of failing for want of a key
    (test_agent_keys's report commands test). Every test starts with none;
    one that wants them sets them itself."""
    for name in ("JARVIS_ACCESS_KEY", "JARVIS_AGENT_SESSION", "CLAUDE_CODE_SESSION_ID",
                 "JARVIS_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _never_watch_this_mac_s_real_sessions(monkeypatch, tmp_path):
    """The session watcher started by the app's lifespan reads every Claude
    config root's rosters and transcripts (session_watch.DEFAULT_ROOTS, which
    JARVIS_CLAUDE_CONFIG_DIRS only adds to) and lists the Codex processes
    running on this Mac (`ps`, then `lsof` for each). Under test it reads two
    empty roots of the same names and finds no Codex process, as on CI, so a
    TestClient's exit no longer waits on the real machine. A test that wants
    sessions still supplies its own roots or processes.

    The processes are replaced through CodexSessions.__init__'s defaults:
    `processes=list_processes` is bound when the class is defined, so patching
    `codex_sessions.list_processes` would change nothing.
    """
    from jarvis import codex_sessions, session_watch
    roots = tmp_path / "claude-roots"
    monkeypatch.setattr(session_watch, "DEFAULT_ROOTS",
                        tuple(str(roots / Path(r).name) for r in session_watch.DEFAULT_ROOTS))
    init = codex_sessions.CodexSessions.__init__
    home, _processes, codex = init.__defaults__
    monkeypatch.setattr(init, "__defaults__", (home, lambda: [], codex))


@pytest.fixture(autouse=True)
def _never_post_a_real_notification(monkeypatch, request):
    """No test may spam the developer's Notification Centre.

    Patched on the `notifier` module object itself rather than on `server`, so
    the `importlib.reload(server_module)` that several test fixtures do cannot
    hand the real implementation back. test_notifier.py is exempt: it tests
    notify() itself and mocks the subprocess boundary directly.
    """
    if request.module.__name__.endswith("test_notifier"):
        return
    from jarvis import notifier

    async def _blocked(*args, **kwargs):
        raise AssertionError("a test tried to post a real macOS notification; "
                             "mock notifier.notify")

    monkeypatch.setattr(notifier, "notify", _blocked)


@pytest.fixture(autouse=True)
def _never_write_to_the_live_dotenv(monkeypatch, tmp_path):
    """No test may read the developer's live `.env` (the one-time copy into
    Settings reads it). A test that wants its own file still sets the
    variable itself.
    """
    monkeypatch.setenv("JARVIS_ENV_FILE", str(tmp_path / "dotenv" / ".env"))


@pytest.fixture(autouse=True)
def _agent_keys_never_touch_a_real_home(request, monkeypatch, tmp_path):
    """Agents' keys (agent_keys.py) are made by a stand-in for ssh-keygen
    (tests/agent_key_fixtures.FakeKeygen), except in a test marked
    `ssh_keygen`, and kept under this test's own folder unless the test
    names a CLAUDE_CONFIG_DIR itself: never in a real config home."""
    from jarvis import agent_keys
    from tests.agent_key_fixtures import FakeKeygen
    if request.node.get_closest_marker("ssh_keygen") is None:
        monkeypatch.setattr(agent_keys, "RUNNER", FakeKeygen())
    real = agent_keys._claude_home
    monkeypatch.setattr(agent_keys, "_claude_home", lambda: real()
                        if os.environ.get("CLAUDE_CONFIG_DIR") else tmp_path / "agent-home")
    monkeypatch.setattr(agent_keys, "_codex_home", lambda: tmp_path / "agent-codex-home")


@pytest.fixture(autouse=True)
def _never_touch_the_real_keychain(monkeypatch):
    """The team connection's credential store is the login Keychain
    (team_client.KeychainStore, through `security`), or on Windows the
    Credential Manager (team_client.CredentialManagerStore). Every test gets
    a fresh connection over an in-memory store instead, and the Credential
    Manager's own calls refuse, so a test of its store must fake them."""
    from jarvis import team_client
    monkeypatch.setattr(team_client, "connection",
                        team_client.TeamConnection(store=MemorySecrets()))
    monkeypatch.setattr(team_client, "KeychainStore", MemorySecrets)
    monkeypatch.setattr(team_client, "CredentialManagerStore", MemorySecrets)

    def _refuse(*_):
        raise AssertionError("a test reached the real Credential Manager")
    for name in ("_cred_read", "_cred_write", "_cred_delete"):
        monkeypatch.setattr(team_client, name, _refuse)


@pytest.fixture(autouse=True)
def _never_update_or_restart_the_real_checkout(monkeypatch, tmp_path):
    """No test may fetch, merge or install in the developer's checkout, nor
    re-exec the test run as a JARVIS server.

    self_update reads the checkout from `repo_root()`; under test that is a
    folder that does not exist, so every check says "not on GitHub" unless a
    test points it at a temporary repository of its own. The restart's
    `os.execv` is patched on the `os` module itself, so the
    `importlib.reload(server)` several fixtures do cannot hand it back.
    """
    from jarvis import self_update
    monkeypatch.setattr(self_update, "repo_root", lambda: tmp_path / "no-checkout")
    monkeypatch.setattr(os, "execv", lambda *a: None)


@pytest.fixture(autouse=True)
def _never_write_to_the_live_data_dir(monkeypatch, tmp_path):
    """No test may write into the user's real `data/`.

    Most tests already set JARVIS_DATA_DIR (and still do — this only fills in
    a safe default), but a test that merely drives the brain writes there too
    now that a rate-limit event is persisted: without this, running the suite
    overwrote the live usage reading with a fixture's fake one.
    """
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data-dir"))
    # Nor load the real speech model: with no speech models folder set it is
    # looked for in that empty data folder, so the server starts with speech
    # input failed.


@pytest.fixture(autouse=True)
def _records_in_a_throwaway_engine(monkeypatch):
    """Every test's records live in an engine of its own: opened in this
    process over the test's data folder the first time a store touches it
    (`records.uds`), with every fsync skipped (it is thrown away), and
    closed when the test ends."""
    from jarvis import records
    monkeypatch.setenv("JARVIS_ENGINE_EPHEMERAL", "1")
    records.bind(None)
    yield
    records.bind(None)
    records.close_all()


@pytest_asyncio.fixture(autouse=True)
async def _no_run_left_mid_flight():
    """No test may end with a run's driver still starting its child.

    The CI hang, twice, on the macOS runner's Python 3.12 and never on 3.13:
    a test spawned a run, asserted on the row, and returned in the same
    millisecond — while `RunExecutor._drive` was still inside
    `asyncio.create_subprocess_exec`, before the child existed. The loop's
    teardown then cancelled that task mid-spawn, and 3.12's subprocess
    transport never completes a cancellation delivered there: the suite sat
    in `_cancel_all_tasks` until GitHub killed the job 25 minutes later.
    3.13 completes it, which is why no local run ever showed it.

    So every driver alive at the end of a test is waited for here, inside
    the test's own loop, before the runner closes it. A test's fake `claude`
    exits in milliseconds, so the wait is normally nothing; a driver that
    is queued or reading forever is cancelled only after it has had time to
    get past the spawn, which is the one place cancellation must not land.
    """
    yield
    me = asyncio.current_task()

    def _alive(qualname: str) -> list:
        return [t for t in asyncio.all_tasks()
                if t is not me and not t.done()
                and getattr(t.get_coro(), "__qualname__", "") == qualname]

    # First, the exact place: asyncio's own pipe-connection task, which
    # exists only between fork and "the child is up". Whoever spawned it
    # (a run driver, the brain, a fake `osascript`) is parked on it. Let it
    # finish — milliseconds — and yield once so the spawner moves on.
    connecting = _alive("BaseSubprocessTransport._connect_pipes")
    if connecting:
        await asyncio.wait(connecting, timeout=5)
        await asyncio.sleep(0)
    # Then a run driver still going: give it time to end on its own (a
    # test's fake claude exits at once) before it is cancelled somewhere
    # safe to cancel.
    drivers = _alive("RunExecutor._drive")
    if not drivers:
        return
    _done, pending = await asyncio.wait(drivers, timeout=10)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.wait(pending, timeout=5)


# The voice page, served on loopback from `jarvis/web` with 30 agents at
# /api/agents. Every page test module shares it. The page is the one
# `npm run build` makes (CI's setup has already run it), rebuilt only when a
# source is newer, by the dashboard tests' own `build_bundle`: a second,
# bespoke `vite build` into a temporary folder made byte-identical output.
PAGE_AGENTS = {"agents": [{"session_id": str(i), "name": f"agent {i}", "active": True}
                          for i in range(30)]}


@pytest.fixture(scope="session")
def page_url():
    from tests import dashboard_page
    reason = dashboard_page.why_unavailable()
    if reason:
        pytest.skip(reason)
    web = dashboard_page.build_bundle()
    handler = functools.partial(_PageHandler, directory=str(web))
    httpd = LoopbackThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/index.html"
    httpd.shutdown()


# His voice input settings as a JARVIS with nothing chosen answers them
# (voice_control.py): without them the page never offers Start listening.
def _page_voice_input() -> dict:
    from jarvis import voice_control
    return voice_control.defaults()


PAGE_VOICE_INPUT = _page_voice_input()
PAGE_ANSWERS = {"/api/agents": PAGE_AGENTS, "/api/settings/voice-input": PAGE_VOICE_INPUT}


class _PageHandler(http.server.SimpleHTTPRequestHandler):
    """The built page read-only, and /api/agents and the voice input
    settings answered here, so nothing is written into the package."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        answer = PAGE_ANSWERS.get(urllib.parse.urlparse(self.path).path)
        if answer is None:
            return super().do_GET()
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ── one browser for the page tests ─────────────────────────────────────────
#
# Every page test (and every dashboard test) used to start its own Playwright
# driver (a Node process) and launch its own Chromium: 1.90 s a test, measured,
# against 0.43 s for a fresh context in a browser already open. So the session
# keeps one driver and one headless Chromium per set of launch arguments, and
# each test borrows it through `page_playwright`: `p.chromium.launch(...)`
# gives the test a browser whose `new_page` / `new_context` are the shared
# browser's own (so each page has its own new context, with the viewport, init
# scripts, routes and storage the test gives it, as before), and whose `close`
# closes only those contexts.
#
# Sharing needs one event loop, so a test that takes `page_playwright` runs on
# the session's loop: `@pytest.mark.asyncio(loop_scope="session")`.
#
# What sharing could spread, it does not: a Chromium whose graphics process
# crashed switches WebGL off for every later page (see CLAUDE.md), so after
# each test WebGL is looked for on one of its pages, and a browser without it
# is closed and launched afresh for the next test. A failed test also has
# every shared browser launched afresh, so nothing it left behind reaches the
# next one.

# A page test's Chromium draws nothing in 3D unless the test is marked
# `webgl`. Headless Chromium draws the orbs in software, 130-220 ms a frame on
# the page's main thread, and everything else the page does waits behind those
# frames: the page tests ran 41 minutes on CI with it on. Without WebGL the
# orbs stand still (as on a Mac whose graphics have gone) and the page runs on.
# Only the tests that look at the orbs' drawing, the rays or the graphics row
# are marked `webgl` and get it. Every launch a page test makes takes these
# arguments: the shared browser's (`page_playwright`) and Playwright's own
# (`_page_tests_draw_no_3d` below).
NO_3D_ARGS = ("--disable-webgl", "--disable-3d-apis")


def wants_webgl(node) -> bool:
    """Whether this test's Chromium draws in 3D: every test but a page test
    not marked `webgl`."""
    return node.get_closest_marker("page") is None or node.get_closest_marker("webgl") is not None


def page_launch_args(args, webgl: bool) -> tuple:
    """A page test's launch arguments: as given, plus NO_3D_ARGS unless it
    draws in 3D."""
    args = tuple(args or ())
    return args if webgl else args + tuple(a for a in NO_3D_ARGS if a not in args)


@pytest.fixture(autouse=True)
def _page_tests_draw_no_3d(request, monkeypatch):
    """A page test not marked `webgl` launches Chromium without WebGL, however
    it launches it (`async_playwright()` directly, as many do)."""
    if wants_webgl(request.node):
        return
    try:
        from playwright.async_api import BrowserType
    except ImportError:                     # the test skips itself without Playwright
        return
    launch = BrowserType.launch

    async def without_3d(self, *a, args=None, **kw):
        return await launch(self, *a, args=list(page_launch_args(args, False)), **kw)

    monkeypatch.setattr(BrowserType, "launch", without_3d)


_WEBGL = """() => { try { return !!document.createElement('canvas').getContext('webgl'); }
                    catch (e) { return false; } }"""
_FAILED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.failed:
        item.stash[_FAILED] = True
    return report


class _SharedChromium:
    """The session's one Playwright driver, and one headless Chromium per set
    of launch arguments, launched when first asked for."""

    def __init__(self, driver):
        self._driver = driver
        self._browsers: dict[tuple, object] = {}
        self.loop = asyncio.get_running_loop()

    async def browser(self, args: tuple):
        browser = self._browsers.get(args)
        if browser is None or not browser.is_connected():
            browser = await self._driver.chromium.launch(headless=True, args=list(args))
            self._browsers[args] = browser
        return browser

    async def relaunch(self, *args_sets: tuple) -> None:
        """Close these browsers (all, with none named), so the next test that
        asks for one gets a new launch."""
        for args in args_sets or tuple(self._browsers):
            browser = self._browsers.pop(args, None)
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass


class _BorrowedBrowser:
    """The shared browser, as one test sees it: its pages and contexts are
    new ones, and closing it closes only those."""

    def __init__(self, shared: _SharedChromium, browser, args: tuple):
        self._shared = shared
        self._browser = browser
        self.args = args
        self._contexts: list = []

    async def new_page(self, **options):
        page = await self._browser.new_page(**options)
        self._contexts.append(page.context)
        return page

    async def new_context(self, **options):
        context = await self._browser.new_context(**options)
        self._contexts.append(context)
        return context

    async def has_webgl(self) -> bool:
        """Whether a new canvas still gets WebGL, asked on a page this test
        left open (or a new one, if it left none)."""
        pages = [page for context in self._contexts for page in context.pages
                 if not page.is_closed()]
        try:
            if pages:
                return await pages[-1].evaluate(_WEBGL)
            context = await self.new_context()
            return await (await context.new_page()).evaluate(_WEBGL)
        except Exception:
            return False

    async def close(self) -> None:
        if not self._contexts:
            return
        lost_webgl = "--disable-webgl" not in self.args and not await self.has_webgl()
        contexts, self._contexts = self._contexts, []
        for context in contexts:
            try:
                await context.close()
            except Exception:
                pass
        if lost_webgl:
            await self._shared.relaunch(self.args)


class _PagePlaywright:
    """Playwright for one page test, in the shape the tests already drive:
    `async with page_playwright as p:` then `await p.chromium.launch(...)`."""

    def __init__(self, shared: _SharedChromium, webgl: bool):
        self._shared = shared
        self._webgl = webgl
        self._borrowed: list[_BorrowedBrowser] = []
        self.chromium = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def launch(self, *, headless: bool = True, args=()):
        assert headless, "the page tests run headless"
        assert asyncio.get_running_loop() is self._shared.loop, \
            'a test that takes page_playwright runs @pytest.mark.asyncio(loop_scope="session")'
        args = page_launch_args(args, self._webgl)
        borrowed = _BorrowedBrowser(self._shared, await self._shared.browser(args), args)
        self._borrowed.append(borrowed)
        return borrowed

    async def close(self) -> None:
        for borrowed in self._borrowed:
            await borrowed.close()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def _chromium_for_the_session():
    async_api = pytest.importorskip("playwright.async_api")
    async with async_api.async_playwright() as driver:
        shared = _SharedChromium(driver)
        try:
            yield shared
        finally:
            await shared.relaunch()


@pytest_asyncio.fixture(loop_scope="session")
async def page_playwright(request, _chromium_for_the_session):
    playwright = _PagePlaywright(_chromium_for_the_session, wants_webgl(request.node))
    yield playwright
    await playwright.close()
    if request.node.stash.get(_FAILED, False):
        await _chromium_for_the_session.relaunch()


@pytest.fixture
def authored_package_source(monkeypatch):
    """Exercise factory rendering/delivery after authorship in existing tests.

    test_package_author separately exercises the fresh author and both real
    provider adapters. This fixture is opt-in, never a global author bypass:
    the given source is handed to the build as a fresh author's; what the
    factory asks the author again is in the list this returns.
    """
    from jarvis import package_author

    asked: list[str] = []

    def prepare(handoff, engine, out, **kw):
        if kw.get("finish"):
            import asyncio

            async def turn(prompt):
                asked.append(prompt)
            asyncio.run(kw["finish"](kw["source"], turn))
        return kw["source"]
    monkeypatch.setattr(package_author, "prepare", prepare)
    return asked


@pytest.fixture(autouse=True)
def _never_write_the_real_agent_homes(monkeypatch):
    """Every start brings the session skill current in the real Claude Code
    and Codex homes (server._keep_session_skill_current); no test does. A
    test of it calls `server.KEEP_SESSION_SKILL_CURRENT`."""
    from jarvis import server
    monkeypatch.setattr(server, "_keep_session_skill_current", lambda: None)
