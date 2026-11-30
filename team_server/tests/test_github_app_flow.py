"""The manifest flow, the stored App and the status route, end to end against a
real MongoDB and a faked GitHub."""
from __future__ import annotations

import base64
import html
import json
import os
import re
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from conftest import (ADMIN, ALICE, BASE, bearer, browser_token, make_config,
                      run_db, wait_initialized, wait_messaging)
from github_fakes import TEST_PEM, WEBHOOK_SECRET, FakeApi, rate_headers
from teamserver.app import create_app
from teamserver.ratelimit import RateLimiter

KEY = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
OTHER_KEY = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
CODE = "a1b2c3d4e5f6a7b8c9d0"
CONVERTED = {"id": 4242, "slug": "jarvis-ci-test-team", "name": "JARVIS CI Test Team",
             "html_url": "https://github.com/apps/jarvis-ci-test-team",
             "owner": {"login": "4thWAIV", "type": "Organization"},
             "pem": TEST_PEM, "webhook_secret": WEBHOOK_SECRET,
             "client_id": "Iv1.client", "client_secret": "client-secret-value"}


def decoded_key(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@pytest.fixture
def api() -> FakeApi:
    a = FakeApi()
    a.on("POST", f"/app-manifests/{CODE}/conversions", (201, CONVERTED, {}))
    return a


@pytest.fixture
def open_app(dbname, github, api):
    opened = []

    def make(**over) -> TestClient:
        over.setdefault("github_app_store_key", decoded_key(KEY))
        app = create_app(make_config(dbname, **over), github=github,
                         github_transport=api.transport(),
                         limiter=RateLimiter(limits={k: (10_000, 60) for k in (
                             "login", "pairing_start", "pairing_exchange",
                             "pairing_decide", "admin")}))
        c = TestClient(app, base_url=BASE)
        c.__enter__()
        opened.append(c)
        wait_initialized(c)
        wait_messaging(c)
        return c
    yield make
    for c in opened:
        c.__exit__(None, None, None)


@pytest.fixture
def admin(open_app, github):
    c = open_app()
    return c, browser_token(c, github, ADMIN)


def start(c, token, owner="4thWAIV"):
    return c.post("/api/v1/github/app/manifest", headers=bearer(token),
                  json={"owner": owner})


def register(c, token, api_state=None):
    r = start(c, token)
    assert r.status_code == 200, r.text
    state = r.json()["create_url"].rsplit("/", 1)[1]
    done = c.get("/github-app/created", params={"code": CODE, "state": state})
    assert done.status_code == 200, done.text
    return state, done


def test_status_before_any_app_says_not_configured(admin):
    c, token = admin
    s = c.get("/api/v1/github/status", headers=bearer(token)).json()
    assert s["state"] == "not_configured" and s["app"] is None
    assert s["store_key_configured"] is True and s["rate"] == []


def test_the_create_page_posts_the_manifest_to_github_for_the_organization(admin):
    c, token = admin
    r = start(c, token)
    assert r.status_code == 200
    url = r.json()["create_url"]
    assert url.startswith(BASE + "/github-app/create/")
    page = c.get(urlsplit(url).path)
    assert page.status_code == 200
    assert "form-action https://github.com" in page.headers["content-security-policy"]
    assert not re.search(r"<script(?![^>]*\bsrc=)", page.text)     # no inline script
    action = re.search(r'action="([^"]+)"', page.text).group(1)
    state = url.rsplit("/", 1)[1]
    assert html.unescape(action) == (
        f"https://github.com/organizations/4thWAIV/settings/apps/new?state={state}")
    manifest = json.loads(html.unescape(
        re.search(r'name="manifest" value="([^"]+)"', page.text).group(1)))
    assert manifest["public"] is True
    assert manifest["hook_attributes"] == {"url": BASE + "/api/v1/github/webhook",
                                           "active": True}
    assert manifest["redirect_url"] == BASE + "/github-app/created"
    assert manifest["setup_url"] == BASE + "/github-app/installed"
    assert set(manifest["default_permissions"].values()) == {"read"}
    assert set(manifest["default_permissions"]) == {
        "metadata", "actions", "checks", "statuses", "pull_requests", "contents"}
    assert "administration" not in manifest["default_permissions"]
    assert {"workflow_run", "workflow_job", "pull_request", "release"} <= set(
        manifest["default_events"])
    assert len(manifest["name"]) <= 34 and manifest["name"].startswith("JARVIS CI")


def test_the_create_page_is_gone_for_an_unknown_or_expired_state(admin, frozen):
    c, token = admin
    assert c.get("/github-app/create/nonsense").status_code == 404
    state = start(c, token).json()["create_url"].rsplit("/", 1)[1]
    frozen.advance(minutes=11)
    assert c.get(f"/github-app/create/{state}").status_code == 404


def test_the_redirect_stores_the_app_sealed_and_shows_the_install_link(admin, api):
    c, token = admin
    state, done = register(c, token)
    assert "https://github.com/apps/jarvis-ci-test-team/installations/new" in done.text
    assert api.calls("POST", f"/app-manifests/{CODE}/conversions")
    raw = run_db(c.app.state.config.mongodb_database,
                 lambda db: db.github_app.find_one({"_id": "app"}))
    text = repr(raw)
    assert TEST_PEM not in text and WEBHOOK_SECRET not in text
    assert "client-secret-value" not in text and "Iv1.client" not in text
    assert raw["app_id"] == 4242 and raw["created_by"] == ADMIN.id
    s = c.get("/api/v1/github/status", headers=bearer(token))
    assert s.json()["state"] == "ready" and s.json()["sealed_under"] == "current"
    assert s.json()["app"]["slug"] == "jarvis-ci-test-team"
    assert s.json()["app"]["install_url"].endswith("/installations/new")
    for secret in (TEST_PEM, WEBHOOK_SECRET, "client-secret-value"):
        assert secret not in s.text and secret not in done.text
    audit = run_db(c.app.state.config.mongodb_database,
                   lambda db: db.audit.count_documents({"action": "github_app_registered"}))
    assert audit == 1


def test_a_state_is_used_once(admin):
    c, token = admin
    state, _ = register(c, token)
    again = c.get("/github-app/created", params={"code": CODE, "state": state})
    assert again.status_code == 400
    assert c.get("/github-app/created", params={"code": CODE, "state": "x"}).status_code == 400


def test_an_expired_state_is_refused(admin, frozen):
    c, token = admin
    state = start(c, token).json()["create_url"].rsplit("/", 1)[1]
    frozen.advance(minutes=11)
    assert c.get("/github-app/created",
                 params={"code": CODE, "state": state}).status_code == 400


def test_a_code_github_refuses_is_said_and_nothing_is_stored(admin, api):
    c, token = admin
    state = start(c, token).json()["create_url"].rsplit("/", 1)[1]
    r = c.get("/github-app/created", params={"code": "used00000000", "state": state})
    assert r.status_code == 400
    assert c.get("/api/v1/github/status", headers=bearer(token)).json()["state"] == "not_configured"


def test_only_administrators_start_it_and_only_when_signed_in(open_app, github):
    c = open_app()
    admin = browser_token(c, github, ADMIN)
    assert c.put(f"/api/v1/team/members/{ALICE.id}", headers=bearer(admin), json={
        "expected_revision": c.get("/api/v1/team/members",
                                   headers=bearer(admin)).json()["revision"],
    }).status_code == 200
    alice = browser_token(c, github, ALICE)
    assert start(c, alice).status_code == 403
    assert c.post("/api/v1/github/app/manifest", json={"owner": "x"}).status_code == 401
    assert c.get("/api/v1/github/status").status_code == 401
    assert c.get("/api/v1/github/status", headers=bearer(alice)).status_code == 200
    assert c.delete("/api/v1/github/app", headers=bearer(alice)).status_code == 403
    assert c.get("/api/v1/github/app/installations",
                 headers=bearer(alice)).status_code == 403


def test_the_owner_must_be_a_github_login(admin):
    c, token = admin
    for bad in ("", "a/b", "../x", "x" * 40, "-x"):
        assert start(c, token, bad).status_code == 422


def test_without_a_store_key_the_app_cannot_be_created(open_app, github):
    c = open_app(github_app_store_key=None)
    token = browser_token(c, github, ADMIN)
    r = start(c, token)
    assert r.status_code == 409 and r.json()["error"]["code"] == "store_key_missing"
    assert c.get("/api/v1/github/status",
                 headers=bearer(token)).json()["store_key_configured"] is False


def test_a_second_app_is_refused_until_the_first_is_forgotten(admin):
    c, token = admin
    register(c, token)
    r = start(c, token)
    assert r.status_code == 409 and r.json()["error"]["code"] == "app_exists"
    assert c.delete("/api/v1/github/app", headers=bearer(token)).json() == {"forgotten": True}
    assert c.get("/api/v1/github/status", headers=bearer(token)).json()["state"] == "not_configured"
    assert start(c, token).status_code == 200
    assert c.delete("/api/v1/github/app", headers=bearer(token)).json() == {"forgotten": False}


def test_a_restart_with_a_rotated_key_seals_the_app_again(open_app, github, admin):
    c, token = admin
    register(c, token)
    name = c.app.state.config.mongodb_database
    rotated = open_app(github_app_store_key=decoded_key(OTHER_KEY),
                       github_app_store_key_previous=decoded_key(KEY))
    s = rotated.get("/api/v1/github/status",
                    headers=bearer(browser_token(rotated, github, ADMIN))).json()
    assert s["state"] == "ready" and s["sealed_under"] == "current"
    from teamserver.github_app_keys import key_id
    raw = run_db(name, lambda db: db.github_app.find_one({"_id": "app"}))
    assert raw["private_key"]["kid"] == key_id(decoded_key(OTHER_KEY))
    assert raw["webhook_secret"]["kid"] == key_id(decoded_key(OTHER_KEY))
    # With only the new key the credentials still open.
    only_new = open_app(github_app_store_key=decoded_key(OTHER_KEY))
    assert only_new.get("/api/v1/github/status", headers=bearer(
        browser_token(only_new, github, ADMIN))).json()["state"] == "ready"


def test_a_lost_store_key_is_reported_and_recoverable(open_app, github, admin):
    c, token = admin
    register(c, token)
    lost = open_app(github_app_store_key=decoded_key(OTHER_KEY))
    t = browser_token(lost, github, ADMIN)
    assert lost.get("/api/v1/github/status", headers=bearer(t)).json()["state"] == "credentials_unreadable"
    assert start(lost, t).json()["error"]["code"] == "app_exists"
    assert lost.delete("/api/v1/github/app", headers=bearer(t)).json() == {"forgotten": True}
    assert start(lost, t).status_code == 200
    keyless = open_app(github_app_store_key=None)
    t2 = browser_token(keyless, github, ADMIN)
    assert keyless.get("/api/v1/github/status", headers=bearer(t2)).json()["state"] == "not_configured"


def test_the_operators_override_is_used_and_the_flow_is_refused(open_app, github):
    c = open_app(github_app_id=777, github_app_private_key=TEST_PEM,
                 github_app_webhook_secret=WEBHOOK_SECRET)
    t = browser_token(c, github, ADMIN)
    s = c.get("/api/v1/github/status", headers=bearer(t)).json()
    assert s["state"] == "ready" and s["app"]["source"] == "environment"
    assert s["app"]["app_id"] == 777
    assert start(c, t).json()["error"]["code"] == "app_from_environment"
    assert c.delete("/api/v1/github/app", headers=bearer(t)).status_code == 409
    assert TEST_PEM not in json.dumps(s) and WEBHOOK_SECRET not in json.dumps(s)


def test_installations_are_listed_by_organization_with_their_own_budgets(admin, api):
    c, token = admin
    register(c, token)
    api.on("GET", "/app/installations", (200, [
        {"id": 11, "account": {"login": "Nuevco", "type": "Organization"},
         "repository_selection": "all", "permissions": {"actions": "read"}},
        {"id": 12, "account": {"login": "denice-aios", "type": "Organization"},
         "repository_selection": "selected", "permissions": {"actions": "read"},
         "suspended_at": "2026-12-01T00:00:00Z"}], rate_headers()))
    r = c.get("/api/v1/github/app/installations", headers=bearer(token))
    assert r.status_code == 200
    found = {i["account_login"]: i for i in r.json()["installations"]}
    assert found["Nuevco"]["id"] == 11 and found["Nuevco"]["suspended"] is False
    assert found["denice-aios"]["suspended"] is True
    assert found["Nuevco"]["install_url"].endswith("/apps/jarvis-ci-test-team/installations/new")
    # Each installation's budget is kept apart and named by its organization.
    api.installation_tokens(11)
    api.installation_tokens(12)
    api.on("GET", "/x", lambda req: (200, {}, rate_headers(remaining=4000)))
    api.on("GET", "/y", lambda req: (200, {}, rate_headers(remaining=100)))
    import asyncio
    client = c.app.state.github_app.client

    async def go():
        await client.request(11, "GET", "/x", purpose="log")
        await client.request(12, "GET", "/y", purpose="log")
    asyncio.run(go())
    rate = {x["account_login"]: x for x in
            c.get("/api/v1/github/status", headers=bearer(token)).json()["rate"]
            if x["installation_id"]}
    assert rate["Nuevco"]["level"] == "ok" and rate["Nuevco"]["remaining"] == 4000
    assert rate["denice-aios"]["level"] == "paused" and rate["denice-aios"]["remaining"] == 100
    s = c.get("/api/v1/github/status", headers=bearer(token)).json()
    assert s["requests_last_hour"]["log"] == 2
    assert {i["account_login"] for i in s["installations"]} == {"Nuevco", "denice-aios"}


def test_the_installed_page_says_so_and_needs_no_session(admin):
    c, _ = admin
    r = c.get("/github-app/installed")
    assert r.status_code == 200 and "installed" in r.text.lower()
