"""The Settings view, by what the user sees and does: opened from the ⋮
menu as a centre view, beside Conversation, covering neither the orb nor a
side column; the Fish Audio key saved (in use at once, no restart), and
tested; the voice id saved; name and honorific loaded and saved; a state
shown only when it is not the ordinary one (a server that does not answer,
a failing brain check); and, with no Fish key set, the first-time setup
that opens by itself and walks through the key, then the name, then gives
the centre back to Conversation. Then the Brains section, the menu, the
Updates section the menu's Check for updates opens, and both brains in
Diagnostics.

Headless Chromium on the built page, with the endpoints answered by the test.
"""

import json

import pytest

from tests.test_agents_list_fits import async_api  # noqa: F401
from tests.fixtures.waiting import settled, until_async

# A browser page test: run with `pytest -m page` (see pytest.ini).
pytestmark = pytest.mark.page


def _status(fish=True):
    return {"claude_code_installed": True, "server_port": 8340, "uptime_seconds": 3725,
            "env_keys_set": {"fish_audio": fish, "fish_voice_id": True, "user_name": "Tim"}}


def _card(name, title, added, default=False, active=False, signed_in=True, checks=None):
    card = {"name": name, "title": title, "added": added, "default": default, "active": active,
            "model": {"anthropic": "sonnet", "openai": "gpt-5.6-terra"}[name]}
    if added:
        card.update(models=[card["model"], "other-model"], signs_in_here=name == "openai",
                    account={"signed_in": signed_in, "plan": "max" if name == "anthropic" else "pro",
                             "detail": "Signed in." if signed_in else "Not signed in."},
                    checks=checks or [])
    return card


_UNCHOSEN = {"passed": "", "pending": "can be chosen once its tests pass",
             "failed": "can't be chosen: its tests failed"}


def _version(sha, pr, title, ci="passed"):
    """One version as self_update.Version.to_json gives it."""
    return {"sha": sha * 40, "pr": pr, "title": title, "date": "2026-11-01T15:00:00-06:00",
            "ci": ci, "name": f"PR {pr}", "can_choose": ci == "passed",
            "unchosen": _UNCHOSEN[ci]}


def _update_status(behind=3, blockers=()):
    """GET /api/update as self_update.Status.to_json answers it: PR 39
    running, and newest first PR 42 (tests running), PR 40 (failed) and
    PR 41 (passed)."""
    versions = [_version("b", 42, "Agent and page work packages", "pending"),
                _version("d", 40, "Record test timings in CI", "failed"),
                _version("e", 41, "Say the weather <b>sooner</b>")][:behind]
    return {"source": "github", "reason": "", "error": "", "branch": "main",
            "commit": "a" * 40, "latest": "b" * 40, "behind": behind,
            "current": _version("a", 39, "Find the running server from the workflow reporter"),
            "versions": versions, "target": "b" * 40 if behind else "",
            "chosen": versions[0] if versions else None,
            "ci": versions[0]["ci"] if versions else "", "blockers": list(blockers),
            "up_to_date": behind == 0, "can_update": False}


CLAUDE_CHECKS = [{"name": "claude_cli", "status": "ok", "message": "claude 2.1.306 on PATH.", "remedy": None}]
CODEX_FAILING = [{"name": "codex_login", "status": "fail", "message": "Not signed in to Codex.",
                  "remedy": "Sign in with ChatGPT."}]


class _Server:
    """The settings and brains endpoints, recording what the page posts."""

    def __init__(self, fish=True, status_ok=True, codex_added=False, codex_signed_in=False):
        self.fish, self.status_ok = fish, status_ok
        self.posts: list[tuple[str, dict]] = []
        self.prefs = {"user_name": "Tim", "honorific": "sir"}
        self.codex_added, self.codex_signed_in = codex_added, codex_signed_in
        self.default = "anthropic"
        self.update = _update_status()
        self.language, self.spanish_installed = "en", False
        # Laid over the start file's own view (start_settings.status): a trial, a going back.
        self.start: dict = {}
        self.engines = {"kinds": {"package_author": {"provider": "requester", "level": "default"},
                                  "run": {"provider": "claude", "level": "default"},
                                  "build": {"provider": "claude", "level": "default"},
                                  "agent_package": {"provider": "claude", "level": "default"},
                                  "owners": {"provider": "other_than_author",
                                             "level": "default"}},
                        "kinds_order": ["package_author", "run", "build", "agent_package",
                                        "owners"],
                        "default_levels": {"package_author": 2, "run": 3, "build": 3,
                                           "agent_package": 3, "owners": 3},
                        "now": {"package_author": {"engine": "claude", "level": 2,
                                                   "why": "requester"},
                                "run": {"engine": "codex", "level": 3, "why": "override"},
                                "build": {"engine": "claude", "level": 3, "why": "claude"},
                                "agent_package": {"engine": "claude", "level": 3, "why": "claude"},
                                "owners": {"engine": "codex", "level": 3,
                                           "why": "other_than_author"}},
                        "override_stressed": False, "least_stressed": "codex",
                        "engines": [{"engine": "claude", "provider": "anthropic", "ahead": -20.0,
                                     "stressed": True},
                                    {"engine": "codex", "provider": "openai", "ahead": 12.5,
                                     "stressed": False}]}

    def language_status(self):
        models = [{"language": "en", "label": "English", "archiveBytes": 57_267_600,
                   "installed": True, "install": None},
                  {"language": "es", "label": "Spanish", "archiveBytes": 124_394_665,
                   "installed": self.spanish_installed, "install": None}]
        return {"language": self.language, "speech": {"language": self.language,
                "state": "ready", "failure": None, "models": models}}

    def brains(self):
        return [_card("anthropic", "Claude", True, default=self.default == "anthropic", active=True,
                      checks=CLAUDE_CHECKS),
                _card("openai", "OpenAI (Codex)", self.codex_added, default=self.default == "openai",
                      signed_in=self.codex_signed_in, checks=None if self.codex_signed_in else CODEX_FAILING)]

    async def install(self, page):
        async def status(route):
            if not self.status_ok:
                await route.fulfill(status=500, body="no")
                return
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(_status(self.fish)))

        async def prefs(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                self.posts.append(("preferences", body))
                self.prefs.update(body)
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(self.prefs))

        async def keys(route):
            body = json.loads(route.request.post_data or "{}")
            self.posts.append(("keys", body))
            if body.get("key_name") == "fish_api_key":
                self.fish = True
            await route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

        async def test_fish(route):
            body = json.loads(route.request.post_data or "{}")
            self.posts.append(("test-fish", body))
            result = {"valid": body.get("key_value") == "good-key"}
            if body.get("key_value") == "voice-rejected":
                result["status_code"] = 400
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(result))

        async def brains(route):
            url = route.request.url
            if route.request.method == "GET":
                cards = self.brains()
                if "brief=1" in url:
                    cards = [{k: c[k] for k in ("name", "title", "added", "default", "active", "model")}
                             for c in cards]
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"brains": cards}))
                return
            body = json.loads(route.request.post_data or "{}")
            path = url.split("/api/brains")[1].split("?")[0]
            self.posts.append(("brains" + path, body))
            if path == "/openai" and body.get("action") == "add":
                self.codex_added = True
            if path == "/default":
                self.default = body.get("name")
            if path == "/openai/sign-in":
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"url": "https://auth.openai.com/oauth/authorize?x=1",
                                                     "sign_in_id": "login-1"}))
                return
            await route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

        async def language(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                self.posts.append(("language", body))
                self.language = body["language"]
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(self.language_status()))

        async def install(route):
            self.posts.append(("install", {}))
            self.spanish_installed = True
            await route.fulfill(status=200, content_type="application/json", body='{"model": {}}')

        await page.route("**/api/settings/language", language)
        await page.route("**/api/speech/models/es/install", install)

        async def update(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                self.posts.append(("update", body))
                chosen = next(v for v in self.update["versions"]
                              if v["sha"] == body.get("version"))
                await route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "status": self.update, "ok": True, "updated": True, "version": chosen,
                    "refused": "", "failed": "", "from_commit": "a" * 40,
                    "to_commit": chosen["sha"], "steps": [], "notes": [], "restart": True}))
                return
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(self.update))

        async def engines(route):
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                self.posts.append(("engines", body))
                if "override_stressed" in body:
                    self.engines["override_stressed"] = body["override_stressed"]
                else:
                    setting = dict(body)
                    kind = setting.pop("kind")
                    self.engines["kinds"][kind] = {**self.engines["kinds"][kind], **setting}
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(self.engines))

        await page.route("**/api/settings/engines", engines)
        await page.route("**/api/update", update)
        await page.route("**/api/brains**", brains)
        await page.route("**/api/settings/status", status)
        await page.route("**/api/settings/preferences", prefs)
        await page.route("**/api/settings/keys", keys)
        await page.route("**/api/settings/test-fish", test_fish)

        async def values(route):
            # Every setting as the server shows them (settings_service.view), at
            # their defaults; a change is recorded and answered the same.
            from jarvis import settings_service
            if route.request.method == "POST":
                self.posts.append(("values", json.loads(route.request.post_data or "{}")))
            view = settings_service.view()
            view["start"].update(self.start)
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(view))
        await page.route("**/api/settings/values**", values)
        await page.route_web_socket("**/ws/**", lambda ws: None)


async def _open(p, url, server):
    try:
        browser = await p.chromium.launch(headless=True)
    except Exception as e:                              # pragma: no cover
        pytest.skip(f"no headless Chromium: {e}")
    page = await browser.new_page(viewport={"width": 1440, "height": 900})
    await server.install(page)
    await page.goto(url)
    return browser, page


async def _open_settings(page):
    await page.click("#btn-menu")
    await page.get_by_role("button", name="Settings", exact=True).click()
    # The form is drawn before the preferences arrive, and their arrival
    # fills it; a test that types first has its typing replaced.
    await async_api.expect(page.get_by_placeholder("Your name")).to_have_value("Tim")


# A status dot's colour as seen: green, red, yellow, or off (the dim grey of
# no reading). Found by the words on its row; null when the row has none.
DOT = """(name) => {
  const rows = [...document.querySelectorAll('.settings-row, .settings-state, .check-row')];
  // The row naming it that has a status dot: other rows (the capture
  // cues' Test buttons) may share the word.
  const row = rows.find(r => r.textContent.includes(name) && r.querySelector('.status-dot'));
  if (!row) return null;
  const dot = row.querySelector('.status-dot');
  if (!dot) return null;
  const bg = getComputedStyle(dot).backgroundColor;
  return {"rgb(34, 197, 94)": "green", "rgb(239, 68, 68)": "red",
          "rgb(234, 179, 8)": "yellow"}[bg] || "off";
}"""


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_opens_from_the_menu_with_the_preferences_filled_in(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        assert await page.get_by_placeholder("Your name").input_value() == "Tim"
        assert await page.locator("select:has(option[value='none'])").input_value() == "sir"
        await async_api.expect(page.locator("#settings-server .settings-row", has_text="Uptime")).to_contain_text("1h")
        # A centre view: its own tab, selected, and nothing over the orb or
        # either column.
        await async_api.expect(page.locator(".centre-tabs [aria-selected=true]")).to_have_text("Settings")
        assert await settled(page, CENTRED) == {"orb": True, "inside": True}
        # The sections in the order a person comes to them.
        assert await page.locator(".settings-nav button").all_text_contents() == [
            "You", "Voice and language", "Brains", "Agents", "Projects", "Team", "Knowledge", "Safety",
            "Updates", "Server"]
        await browser.close()


# The orb is not covered (it is what the point there finds), and the view
# lies between the two columns.
CENTRED = """() => {
  const orb = document.getElementById('orb-control').getBoundingClientRect();
  const top = document.elementFromPoint(orb.left + orb.width / 2, orb.top + orb.height / 2);
  const view = document.getElementById('settings-view').getBoundingClientRect();
  const left = document.getElementById('left-column').getBoundingClientRect();
  const right = document.getElementById('right-column').getBoundingClientRect();
  return {orb: !!top && !!top.closest('#orb-control'),
          inside: view.left >= left.right - 1 && view.right <= right.left + 1};
}"""


@pytest.mark.asyncio(loop_scope="session")
async def test_saving_the_fish_key_needs_no_restart_and_testing_it_checks_it(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        key = page.locator(".settings-row", has=page.locator("#settings-fish-key"))
        assert await key.locator("#settings-fish-key").get_attribute("type") == "password"
        key_input = page.get_by_placeholder("Fish Audio key...")
        await key_input.fill("voice-rejected")
        await key.get_by_role("button", name="Test", exact=True).click()
        await async_api.expect(page.get_by_text("Fish Audio rejected the speech request.", exact=False)).to_be_visible()
        await key_input.fill("good-key")
        await key.get_by_role("button", name="Test", exact=True).click()
        await page.wait_for_function(f"({DOT})('Test') === 'green'")
        await async_api.expect(page.get_by_text("Fish Audio generated speech successfully.")).to_be_visible()
        await key.get_by_role("button", name="Save", exact=True).click()
        await async_api.expect(key_input).to_have_value("")
        await async_api.expect(page.get_by_text("Restart the server")).to_have_count(0)
        assert await until_async(lambda: ("test-fish", {"key_value": "good-key"}) in server.posts), server.posts
        assert await until_async(lambda: ("keys", {"key_name": "fish_api_key", "key_value": "good-key"}) in server.posts), server.posts

        await page.get_by_placeholder("612b878b113047d9a770c069c8b4fdfe").fill("voice-42")
        voice = page.locator(".settings-row", has=page.locator("#settings-voice-id"))
        await voice.get_by_role("button", name="Save", exact=True).click()
        assert await until_async(lambda: ("keys", {"key_name": "fish_voice_id", "key_value": "voice-42"}) in server.posts), server.posts
        await page.reload()
        await _open_settings(page)
        await async_api.expect(page.get_by_text("API key saved. Enter a new key here to replace it.")).to_be_visible()
        await async_api.expect(key_input).to_have_value("")
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_name_and_honorific_are_saved(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        await page.get_by_placeholder("Your name").fill("Timothy")
        await page.locator("select:has(option[value='none'])").select_option("none")
        await page.locator("#settings-you").get_by_role("button", name="Save", exact=True).click()
        assert await until_async(lambda: ("preferences", {"user_name": "Timothy", "honorific": "none"}) in server.posts), server.posts
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_espanol_waits_for_its_model_then_is_chosen(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        espanol = page.locator("#settings-language option[value='es']")
        await async_api.expect(espanol).to_be_disabled()
        await page.get_by_role("button", name="Download (124 MB)").click()
        # Installed is the ordinary state: the model's row goes, and Español
        # is on offer.
        await async_api.expect(espanol).to_be_enabled()
        await async_api.expect(page.get_by_text("Spanish speech model")).to_have_count(0)
        await page.locator("#settings-language").select_option("es")
        await async_api.expect(page.locator("#settings-language")).to_have_value("es")
        assert await until_async(lambda: ("install", {}) in server.posts), server.posts
        assert await until_async(lambda: ("language", {"language": "es"}) in server.posts), server.posts
        assert await page.locator("select:has(option[value='none']) option[value='señor']").count() == 1
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_a_state_is_shown_only_when_it_is_not_the_ordinary_one(page_playwright, page_url):
    async with page_playwright as p:
        server = _Server(codex_added=True)
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        server_section = page.locator("#settings-server")
        await async_api.expect(server_section.locator(".settings-row", has_text="Serving on port")).to_contain_text("8340")
        # A good reading, a saved key and a passing check say nothing more.
        assert await server_section.locator(".settings-state").count() == 0
        assert await page.evaluate(DOT, "Test") is None
        claude = page.locator(".brain-card[data-brain='anthropic']")
        await async_api.expect(claude.locator(".check-row")).to_have_count(0)
        # A failing check is said, with what to do.
        codex = page.locator(".brain-card[data-brain='openai']")
        await async_api.expect(codex.locator(".check-row")).to_contain_text("Not signed in to Codex.")
        assert await page.evaluate(DOT, "Signed in") == "red"
        await browser.close()

        server = _Server(status_ok=False)
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        await page.wait_for_function(f"({DOT})('No answer from the server.') === 'red'")
        # Drawn from the answer that never came: no figures, and not green.
        await async_api.expect(page.locator("#settings-server .settings-row", has_text="Serving on port")).to_contain_text("—")
        assert await page.evaluate(DOT, "Test") != "green"
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_with_no_fish_key_setup_opens_by_itself_and_walks_key_then_name(page_playwright, page_url):
    server = _Server(fish=False)
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await page.get_by_text("Let's get you set up").wait_for(timeout=10000)
        assert await page.get_by_placeholder("Fish Audio key...").is_visible()
        assert not await page.get_by_placeholder("Your name").is_visible()
        await page.get_by_role("button", name="Next: Set Your Name").click()
        assert await page.get_by_placeholder("Your name").is_visible()
        assert not await page.get_by_placeholder("Fish Audio key...").is_visible()
        await page.get_by_role("button", name="Finish Setup").click()
        await page.wait_for_selector("#settings-view", state="detached")
        assert not await page.get_by_placeholder("Your name").is_visible()
        # The centre is Conversation's again, and Settings' tab has gone.
        await async_api.expect(page.locator(".centre-tabs [aria-selected=true]")).to_have_text("Conversation")
        assert await page.locator(".centre-tabs [role=tab]", has_text="Settings").count() == 0
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_the_menu_offers_settings_and_restart_and_no_fix_yourself(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await page.click("#btn-menu")
        items = await page.evaluate("[...document.querySelectorAll('#menu-dropdown button')].map(b => b.textContent)")
        assert items == ["Settings", "Check for updates", "Restart Server"], items
        await page.mouse.click(700, 500)                  # anywhere else closes it
        assert await page.locator("#menu-dropdown").count() == 0
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_codex_is_added_signed_in_from_the_page_and_chosen_to_start_with(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        await page.get_by_role("button", name="+ Add OpenAI (Codex)").click()
        await page.wait_for_selector(".brain-card[data-brain='openai']")
        assert await until_async(lambda: ("brains/openai", {"action": "add"}) in server.posts), server.posts
        claude = page.locator(".brain-card[data-brain='anthropic']")
        assert await claude.locator(".brain-card-state").text_content() == "in use"

        async with page.context.expect_page() as opened:
            await page.get_by_role("button", name="Sign in with ChatGPT").click()
        tab = await opened.value
        assert tab.url.startswith("https://auth.openai.com/")
        await tab.close()

        # It turns on once the server has taken the choice.
        await page.locator(".brain-card[data-brain='openai'] input[type=radio]").click()
        await page.wait_for_function(
            "document.querySelector(\".brain-card[data-brain='openai'] input[type=radio]\").checked")
        assert await until_async(lambda: ("brains/default", {"name": "openai"}) in server.posts), server.posts
        await page.locator(".brain-card[data-brain='openai'] select").select_option("other-model")
        assert await until_async(lambda: ("brains/openai", {"model": "other-model"}) in server.posts), server.posts
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_each_kind_of_agent_has_its_brain_level_and_the_switch(page_playwright, page_url):
    """The approved picture (model-selection/settings-mockup.html): a table of
    each kind's brain, level and what runs right now, by brain and level and
    never a model's name; the owners alone offer the other brain from the
    author's; one switch."""
    server = _Server(codex_added=True, codex_signed_in=True)
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        runs = page.locator("#engine-run")
        await runs.wait_for()
        assert await runs.input_value() == "claude"
        assert await page.locator("#engine-package_author").input_value() == "requester"
        owners = await page.locator("#engine-owners option").evaluate_all(
            "os => os.map(o => o.value)")
        assert owners == ["other_than_author", "requester", "claude", "codex", "least_stress"]
        assert "other_than_author" not in await runs.locator("option").evaluate_all(
            "os => os.map(o => o.value)")
        levels = page.locator(".engine-table tbody tr").nth(0).locator("select").nth(1)
        assert await levels.locator("option").first.text_content() == "Default (level 2)"
        await runs.select_option("codex")
        assert await until_async(lambda: ("engines", {"kind": "run", "provider": "codex"})
                                 in server.posts), server.posts
        await page.locator(".engine-table tbody tr", has=runs).locator("select").nth(1) \
            .select_option("1")
        assert await until_async(lambda: ("engines", {"kind": "run", "level": 1})
                                 in server.posts), server.posts
        await page.locator("#engine-override").click()
        assert await until_async(lambda: ("engines", {"override_stressed": True})
                                 in server.posts), server.posts
        table = await page.locator(".engine-table").text_content()
        assert "OpenAI (Codex) · level 3" in table and "moved" in table
        assert "the other brain from the author's (Claude)" in table
        for family in ("Fable", "Opus", "Sonnet", "Haiku", "Astra", "Sol", "Terra", "Luna",
                       "gpt-"):
            assert family not in table, family
        paces = await page.locator(".engine-paces").text_content()
        assert "-20.0" in paces and "+12.5" in paces
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_diagnostics_shows_both_brains_with_the_one_in_use_marked(page_playwright, page_url):
    server = _Server(codex_added=True, codex_signed_in=True)
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await page.wait_for_function("document.querySelectorAll('.weekly-usage').length === 2",
                                     timeout=10000)
        got = await page.evaluate("""() => [...document.querySelectorAll('.weekly-usage')].map(b => [
          b.dataset.provider, b.querySelector('.weekly-role')?.textContent])""")
        assert got == [["anthropic", "BRAIN"], ["openai", "STANDBY"]], got
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_with_one_brain_diagnostics_shows_one_box_and_no_label(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await page.wait_for_timeout(1500)                 # time for a second box to show, were there one
        await async_api.expect(page.locator(".weekly-usage")).to_have_count(1)
        assert await page.locator(".weekly-role").count() == 0
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_check_for_updates_lists_the_versions_and_installs_the_chosen_one(page_playwright, page_url):
    server = _Server()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await page.click("#btn-menu")
        await page.get_by_role("button", name="Check for updates").click()
        section = page.locator("#settings-updates")
        await async_api.expect(section.locator(".update-current")).to_have_text(
            "Running PR 39: Find the running server from the workflow reporter aaaaaaa")
        # An older server that notes no running commit: the line alone.
        await async_api.expect(section.locator(".update-commit")).to_have_count(0)
        await async_api.expect(section).to_contain_text(
            "3 newer versions on main. Choose one to install.")
        rows = section.locator(".update-version")
        await async_api.expect(rows).to_have_count(3)
        # Newest first, the newest tagged; only one whose tests passed can
        # be chosen, and the newest such starts chosen.
        await async_api.expect(rows.nth(0)).to_contain_text("PR 42: Agent and page work packages")
        await async_api.expect(rows.nth(0).locator(".update-tag")).to_have_text("LATEST")
        await async_api.expect(rows.nth(0)).to_contain_text(
            "Nov 1 · bbbbbbb · can be chosen once its tests pass")
        await async_api.expect(rows.nth(0)).to_contain_text("Tests running")
        await async_api.expect(rows.nth(1)).to_contain_text("can't be chosen: its tests failed")
        await async_api.expect(rows.nth(1)).to_contain_text("Tests failed")
        assert await rows.nth(0).locator("input").is_disabled()
        assert await rows.nth(1).locator("input").is_disabled()
        assert await rows.nth(2).locator("input").is_checked()
        await async_api.expect(rows.nth(2)).to_contain_text("Tests passed")
        # A title is shown as text, never as markup.
        await async_api.expect(rows.nth(2)).to_contain_text("PR 41: Say the weather <b>sooner</b>")
        assert await section.locator(".update-version b").count() == 0

        await section.get_by_role("button", name="Install and restart").click()
        confirm = section.locator(".update-confirm")
        await async_api.expect(confirm).to_contain_text(
            "Install PR 41 and restart JARVIS? This brings in 1 pull request.")
        await async_api.expect(confirm).to_contain_text(
            "The page reloads by itself when JARVIS is back.")
        await async_api.expect(confirm).to_contain_text(
            "If a step fails, JARVIS moves back to PR 39 and nothing changes.")
        await async_api.expect(confirm).to_contain_text(
            "Going back to an older version is not offered.")
        assert not [p for p in server.posts if p[0] == "update"], "nothing before the yes"
        await section.get_by_role("button", name="Yes, install PR 41").click()
        await async_api.expect(section).to_contain_text("Updated to PR 41; restarting.")
        assert await until_async(lambda: ("update", {"version": "e" * 40}) in server.posts), server.posts
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_updates_says_up_to_date_and_what_stops_an_update(page_playwright, page_url):
    server = _Server()
    server.update = _update_status(behind=0)
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await page.click("#btn-menu")
        await page.get_by_role("button", name="Check for updates").click()
        section = page.locator("#settings-updates")
        await async_api.expect(section).to_contain_text("Up to date.")
        assert await section.get_by_role("button", name="Install and restart").count() == 0
        server.update = _update_status(blockers=[
            {"code": "modified", "text": "Tracked files have been changed here.",
             "detail": ["jarvis/server.py"]},
            {"code": "ci_not_passed", "text": "The latest commit's CI has not passed.",
             "detail": []}])
        await section.get_by_role("button", name="Check again").click()
        refused = section.locator(".update-refused")
        await async_api.expect(refused).to_have_text(
            "Tracked files have been changed here. jarvis/server.py")
        assert await section.get_by_role("button", name="Install and restart").is_disabled()
        await browser.close()


STEADY = "() => [document.documentElement.dataset.motion || null, localStorage.getItem('jarvis.motion')]"


@pytest.mark.asyncio(loop_scope="session")
async def test_steady_holds_the_page_still_for_this_browser_and_the_brain_asks_the_same(
        page_playwright, page_url):
    from tests.test_voice_page_conversation import _Voice
    server, voice = _Server(), _Voice()
    async with page_playwright as p:
        try:
            browser = await p.chromium.launch(headless=True)
        except Exception as e:                              # pragma: no cover
            pytest.skip(f"no headless Chromium: {e}")
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        await server.install(page)
        await page.route_web_socket("**/ws/voice", voice)
        await page.goto(page_url)
        assert await page.evaluate(STEADY) == [None, None]
        await _open_settings(page)
        steady = page.locator("#settings-steady")
        await steady.check()
        assert await page.evaluate(STEADY) == ["steady", "steady"]
        # A reload keeps it: it is read before anything draws.
        await page.reload()
        await page.wait_for_function("document.documentElement.dataset.motion === 'steady'")
        # The brain's set_motion: the page moves again, and Settings shows it.
        assert await until_async(lambda: voice.ws), "the voice socket never connected"
        voice.send({"type": "motion", "motion": "full"})
        await page.wait_for_function("!document.documentElement.dataset.motion")
        assert await page.evaluate(STEADY) == [None, None]
        await _open_settings(page)
        assert not await page.locator("#settings-steady").is_checked()
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_knowledge_settings_can_enable_pause_and_recover_errors(page_playwright, page_url):
    class KnowledgeServer(_Server):
        enabled = False
        refuse = False

        async def install(self, page):
            await super().install(page)

            async def knowledge(route):
                if route.request.method == "POST":
                    body = json.loads(route.request.post_data)
                    self.posts.append(("knowledge", body))
                    if self.refuse:
                        await route.fulfill(status=503, content_type="application/json",
                                            body=json.dumps({"message": "Storage did not answer"}))
                        return
                    self.enabled = body['enabled']
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"enabled": self.enabled, "state": "running"}))

            await page.route("**/api/knowledge/health", knowledge)
            await page.route("**/api/knowledge/settings", knowledge)
            await page.route("**/api/knowledge/embedder", lambda route: route.fulfill(
                content_type="application/json", body=json.dumps({
                    "name": "e5", "label": "Vector model", "installed": True,
                    "download_bytes": 100, "problem": None, "runtime_problem": None,
                    "install": None, "engine": {"running": True, "embedded": 5, "waiting": 0, "rows": 5}})))

    server = KnowledgeServer()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        await page.locator('.settings-nav').get_by_role('button', name='Knowledge', exact=True).click()
        toggle = page.locator('#knowledge-enabled')
        await async_api.expect(toggle).to_be_enabled()
        await toggle.click()
        await async_api.expect(toggle).to_be_checked()
        assert ('knowledge', {'enabled': True}) in server.posts
        await page.reload()
        await _open_settings(page)
        await async_api.expect(page.locator('#knowledge-enabled')).to_be_checked()
        server.refuse = True
        await page.locator('#knowledge-enabled').click()
        await async_api.expect(page.get_by_role('alert')).to_contain_text('Storage did not answer')
        await async_api.expect(page.locator('#knowledge-enabled')).to_be_checked()
        server.refuse = False
        await page.locator('#knowledge-enabled').click()
        await async_api.expect(page.locator('#knowledge-enabled')).not_to_be_checked()
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_knowledge_settings_show_how_far_the_index_build_is(page_playwright, page_url):
    """Settings → Knowledge shows the build as knowledge_api.build says it:
    the pass, items and sections done of their totals and the time left;
    held while he talks; done."""
    class BuildServer(_Server):
        build = {"state": "building", "items_embedded": 1200, "items_total": 1500, "items_waiting": 300,
                 "sections_embedded": 4000, "sections_total": 12000, "sections_waiting": 8000,
                 "pass": 2, "passes": 9, "band": 16,
                 "texts_waiting": 8300, "texts_per_sec": 3.0, "seconds_left": 3 * 3600,
                 "files_waiting": 0}

        async def install(self, page):
            await super().install(page)
            await page.route("**/api/knowledge/health", lambda route: route.fulfill(
                content_type="application/json", body=json.dumps({"enabled": True, "state": "running"})))

            async def embedder(route):
                await route.fulfill(content_type="application/json", body=json.dumps({
                    "name": "e5", "label": "Vector model", "installed": True,
                    "download_bytes": 100, "problem": None, "runtime_problem": None, "install": None,
                    "engine": {"running": True, "embedded": 5, "waiting": self.build["items_waiting"],
                               "rows": 5, "build": self.build}}))
            await page.route("**/api/knowledge/embedder", embedder)

    server = BuildServer()
    async with page_playwright as p:
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        await page.locator('.settings-nav').get_by_role('button', name='Knowledge', exact=True).click()
        line = page.locator('[data-build]')
        await async_api.expect(line).to_contain_text('pass 2 of 9')
        await async_api.expect(line).to_contain_text('1,200 of 1,500 items and 4,000 of 12,000 sections done')
        await async_api.expect(line).to_contain_text('3h left')
        await async_api.expect(line).to_contain_text('the next 16 sections of every item')
        server.build = {**server.build, "state": "held"}
        await async_api.expect(line).to_contain_text('paused while you talk', timeout=15000)
        server.build = {**server.build, "state": "done", "items_embedded": 1500, "items_waiting": 0,
                        "sections_embedded": 12000, "sections_waiting": 0, "pass": None}
        await page.reload()
        await _open_settings(page)
        await page.locator('.settings-nav').get_by_role('button', name='Knowledge', exact=True).click()
        await async_api.expect(page.locator('[data-build="done"]')).to_contain_text('all 1,500 items and 12,000 sections done')
        await browser.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_server_counts_down_a_start_trial_and_says_when_jarvis_went_back(page_playwright, page_url):
    """Confirm or revert (start_settings): a changed start setup on trial
    counts down to going back; a going back is said, with where to and why."""
    import time
    worked = {"host": "127.0.0.1", "port": 8340, "https": True}
    tried = {"host": "127.0.0.1", "port": 8341, "https": True}
    async with page_playwright as p:
        server = _Server()
        server.start = {"trial": {"setup": tried, "fallback": worked, "began": time.time(),
                                  "deadline": time.time() + 45, "seconds_left": 45}}
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        trial = page.locator("#settings-server [data-start-trial]")
        await async_api.expect(trial).to_contain_text(
            "Trying the new start setup at https://127.0.0.1:8341")
        await async_api.expect(trial).to_contain_text("JARVIS goes back to https://127.0.0.1:8340")
        first = await trial.text_content()
        await page.wait_for_function(
            "(t) => document.querySelector('#settings-server [data-start-trial]').textContent !== t",
            arg=first)
        await browser.close()

        server = _Server()
        server.start = {"reverted": {"at": time.time() - 60, "when": "", "why": "unreached",
                                     "from": tried, "to": worked}, "window_sec": 60}
        browser, page = await _open(p, page_url, server)
        await _open_settings(page)
        reverted = page.locator("#settings-server [data-start-reverted]")
        await async_api.expect(reverted).to_contain_text(
            "no page reached https://127.0.0.1:8341 within 60 seconds, so JARVIS went back to "
            "https://127.0.0.1:8340")
        assert await page.locator("#settings-server [data-start-trial]").count() == 0
        await browser.close()
