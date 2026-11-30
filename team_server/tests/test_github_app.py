"""The App's client: its JWT, a token per installation, ETags, and each
installation's own rate limit, against a faked GitHub."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from conftest import make_config
from github_fakes import TEST_PEM, TEST_PUBLIC, FakeApi, rate_headers
from teamserver import app as _app  # noqa: F401
from teamserver import clock
from teamserver.errors import Problem
from teamserver.github_app import GitHubAppClient, make_jwt
from teamserver.github_app_store import AppCredentials

CREDS = AppCredentials(app_id=4242, private_key=TEST_PEM, webhook_secret="w" * 40,
                       webhook_secret_previous=None, source="stored")


def client_for(api: FakeApi, creds=CREDS) -> GitHubAppClient:
    return GitHubAppClient(make_config("unused"), lambda: creds, api.transport())


def run(coro):
    return asyncio.run(coro)


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def test_the_jwt_is_rs256_signed_by_the_app_and_lives_nine_minutes(frozen):
    token = make_jwt(TEST_PEM, 4242, frozen())
    header, claims, signature = token.split(".")
    assert json.loads(unb64(header)) == {"alg": "RS256", "typ": "JWT"}
    body = json.loads(unb64(claims))
    now = int(frozen().timestamp())
    assert body == {"iat": now - 60, "exp": now + 540, "iss": "4242"}
    TEST_PUBLIC.verify(unb64(signature), f"{header}.{claims}".encode(),
                       padding.PKCS1v15(), hashes.SHA256())


def test_an_installation_token_is_made_once_and_reused_until_it_nears_expiry(frozen):
    api = FakeApi()
    api.installation_tokens(11, lifetime_min=60)
    api.on("GET", "/repos/o/r/actions/runs", (200, {"workflow_runs": []}, {}))
    c = client_for(api)

    async def go():
        await c.request(11, "GET", "/repos/o/r/actions/runs", purpose="reconcile")
        await c.request(11, "GET", "/repos/o/r/actions/runs", purpose="reconcile")
    run(go())
    assert api.tokens_made == 1
    sent = api.calls("GET", "/repos/o/r/actions/runs")
    assert sent[0].headers["Authorization"] == "Bearer ghs_test_11_1"
    frozen.advance(minutes=59, seconds=30)
    run(go())
    assert api.tokens_made == 2


def test_each_installation_has_its_own_token_and_its_own_budget(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    api.installation_tokens(12)
    api.on("GET", "/a", lambda r: (200, {}, rate_headers(remaining=4000)))
    api.on("GET", "/b", lambda r: (200, {}, rate_headers(remaining=40)))
    c = client_for(api)
    c.rates.accounts.update({11: "Nuevco", 12: "denice-aios"})

    async def go():
        await c.request(11, "GET", "/a", purpose="reconcile")
        await c.request(12, "GET", "/b", purpose="reconcile")
    run(go())
    now = clock.now()
    assert c.rates.records[11].remaining == 4000 and c.rates.records[12].remaining == 40
    assert c.rates.level(11, now) == "ok"
    assert c.rates.level(12, now) == "paused"          # 40 of 5000 is under 5 percent
    # Background work for the low installation is refused before any call;
    # the other organization's work and interactive work go on.
    before = len(api.requests)
    with pytest.raises(Problem) as e:
        run(c.request(12, "GET", "/b", purpose="reconcile"))
    assert e.value.code == "github_rate_limited" and len(api.requests) == before
    run(c.request(12, "GET", "/b", purpose="log"))
    run(c.request(11, "GET", "/a", purpose="reconcile"))


def test_the_low_and_paused_thresholds(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    c = client_for(api)
    for remaining, level in ((5000, "ok"), (1001, "ok"), (999, "low"), (251, "low"),
                             (249, "paused")):
        api.on("GET", "/x", lambda r, n=remaining: (200, {}, rate_headers(remaining=n)))
        run(c.request(11, "GET", "/x", purpose="log"))
        assert c.rates.level(11, clock.now()) == level, remaining


def test_a_budget_that_has_reset_is_ok_again(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    api.on("GET", "/x", lambda r: (200, {}, rate_headers(
        remaining=10, reset=frozen() + timedelta(minutes=10))))
    c = client_for(api)
    run(c.request(11, "GET", "/x", purpose="log"))
    assert c.rates.level(11, clock.now()) == "paused"
    frozen.advance(minutes=11)
    assert c.rates.level(11, clock.now()) == "ok"


def test_etag_is_sent_and_a_304_returns_what_was_read(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    seen = []

    def answer(request):
        seen.append(request.headers.get("If-None-Match"))
        if request.headers.get("If-None-Match") == '"v1"':
            return 304, None, rate_headers()
        return 200, {"workflow_runs": [1, 2]}, {"ETag": '"v1"', **rate_headers()}
    api.on("GET", "/runs", answer)
    c = client_for(api)

    async def go():
        first = await c.request(11, "GET", "/runs", purpose="reconcile",
                                params={"per_page": 30})
        second = await c.request(11, "GET", "/runs", purpose="reconcile",
                                 params={"per_page": 30})
        other = await c.request(11, "GET", "/runs", purpose="reconcile",
                                params={"per_page": 5})
        return first, second, other
    first, second, other = run(go())
    assert seen == [None, '"v1"', None]
    assert first.data == second.data == {"workflow_runs": [1, 2]}
    assert second.not_modified and not first.not_modified and not other.not_modified


def test_a_limit_is_waited_out_before_any_further_request(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    api.on("GET", "/x", (403, {"message": "You have exceeded a secondary rate limit."},
                         {"Retry-After": "90"}))
    c = client_for(api)
    with pytest.raises(Problem) as e:
        run(c.request(11, "GET", "/x", purpose="log"))
    assert e.value.code == "github_rate_limited" and e.value.status == 503
    assert e.value.extra["retry_after"] > 0
    made = len(api.requests)
    with pytest.raises(Problem):
        run(c.request(11, "GET", "/x", purpose="log"))
    assert len(api.requests) == made                 # refused without a call
    frozen.advance(seconds=91)
    api.on("GET", "/x", (200, {"ok": True}, {}))
    assert run(c.request(11, "GET", "/x", purpose="log")).data == {"ok": True}


def test_an_exhausted_primary_limit_blocks_until_its_reset(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    reset = frozen() + timedelta(minutes=20)
    api.on("GET", "/x", (403, {"message": "API rate limit exceeded"},
                         rate_headers(remaining=0, reset=reset)))
    c = client_for(api)
    with pytest.raises(Problem):
        run(c.request(11, "GET", "/x", purpose="log"))
    assert c.rates.blocked_until(11, clock.now()) == reset


def test_a_secondary_limit_with_no_wait_given_blocks_a_minute(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    api.on("GET", "/x", (403, {"message": "You have exceeded a secondary rate limit"}, {}))
    c = client_for(api)
    with pytest.raises(Problem):
        run(c.request(11, "GET", "/x", purpose="log"))
    assert c.rates.blocked_until(11, clock.now()) == frozen() + timedelta(seconds=60)


def test_a_revoked_token_is_replaced_once(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    calls = []

    def answer(request):
        calls.append(request.headers["Authorization"])
        return (401, {"message": "Bad credentials"}, {}) if len(calls) == 1 \
            else (200, {"ok": 1}, {})
    api.on("GET", "/x", answer)
    c = client_for(api)
    assert run(c.request(11, "GET", "/x", purpose="log")).data == {"ok": 1}
    assert calls == ["Bearer ghs_test_11_1", "Bearer ghs_test_11_2"]


def test_a_404_is_an_answer_and_other_failures_are_problems(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    api.on("GET", "/gone", (404, {"message": "Not Found"}, {}))
    api.on("GET", "/broken", (500, {"message": "boom"}, {}))
    c = client_for(api)
    assert run(c.request(11, "GET", "/gone", purpose="log")).status == 404
    with pytest.raises(Problem) as e:
        run(c.request(11, "GET", "/broken", purpose="log"))
    assert e.value.code == "github_unavailable"


def test_requests_are_counted_by_purpose_for_an_hour(frozen):
    api = FakeApi()
    api.installation_tokens(11)
    api.on("GET", "/x", (200, {}, {}))
    c = client_for(api)

    async def go():
        for purpose in ("log", "log", "reconcile"):
            await c.request(11, "GET", "/x", purpose=purpose)
    run(go())
    assert c.rates.counts(clock.now()) == {"token": 1, "log": 2, "reconcile": 1}
    frozen.advance(minutes=61)
    assert c.rates.counts(clock.now()) == {}


def test_installations_are_listed_by_account_and_remembered(frozen):
    api = FakeApi()
    api.on("GET", "/app/installations", (200, [
        {"id": 11, "account": {"login": "Nuevco", "type": "Organization"},
         "repository_selection": "all", "permissions": {"actions": "read"}},
        {"id": 12, "account": {"login": "denice-aios", "type": "Organization"},
         "repository_selection": "selected", "permissions": {}}],
        rate_headers(limit=15000, remaining=14999)))
    c = client_for(api)
    found = run(c.installations())
    assert [i["id"] for i in found] == [11, 12]
    assert c.rates.accounts == {11: "Nuevco", 12: "denice-aios"}
    assert api.requests[0].headers["Authorization"].startswith("Bearer ey")
    assert c.rates.records[None].limit == 15000       # the App's own budget


def test_no_token_or_key_is_logged(frozen, caplog):
    api = FakeApi()
    api.installation_tokens(11)
    api.on("GET", "/x", (500, {"message": "token ghs_test_11_1 rejected"}, {}))
    c = client_for(api)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(Problem):
            run(c.request(11, "GET", "/x", purpose="log"))
    text = caplog.text
    assert "ghs_test_11_1" not in text and "BEGIN" not in text
    assert "Bearer" not in text


def test_without_credentials_a_request_is_refused_by_name():
    c = GitHubAppClient(make_config("unused"), lambda: None, FakeApi().transport())
    with pytest.raises(Problem) as e:
        run(c.installations())
    assert e.value.code == "github_app_not_configured"


def test_the_manifest_code_is_exchanged_without_a_credential():
    api = FakeApi()
    api.on("POST", "/app-manifests/abc12345/conversions", (201, {"id": 1, "slug": "s"}, {}))
    c = client_for(api, creds=None)
    assert run(c.convert_manifest("abc12345")) == {"id": 1, "slug": "s"}
    assert "authorization" not in api.requests[0].headers
    with pytest.raises(Problem) as e:
        run(c.convert_manifest("used0000"))
    assert e.value.code == "github_app_code_rejected"
