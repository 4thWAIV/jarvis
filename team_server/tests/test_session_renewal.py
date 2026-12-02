"""Sessions renew while used: 12 hours idle, 30 days at most, the stored
expiry written at most every RENEW_EVERY; ending a session still ends it
at once."""
from __future__ import annotations

from datetime import timedelta

from conftest import ADMIN, ALICE, bearer, browser_token, change_member, pair, run_db
from teamserver import sessions
from teamserver.secrets_util import digest

ME = "/api/v1/status"


def stored(dbname, token):
    async def read(db):
        return await db.sessions.find_one({"_id": digest(token)})
    return run_db(dbname, read)


def expiry(client, token):
    r = client.get(ME, headers=bearer(token))
    assert r.status_code == 200, r.text
    return r.json()["session_expires_at"]


def test_use_extends_the_expiry_and_answers_show_it(client, github, frozen, dbname):
    tok = browser_token(client, github, ADMIN)
    first = stored(dbname, tok)["expires_at"]
    frozen.advance(hours=11)
    assert client.get(ME, headers=bearer(tok)).status_code == 200
    frozen.advance(hours=11)  # 22 h after sign-in, 11 h after use
    r = client.get(ME, headers=bearer(tok))
    assert r.status_code == 200
    moved = stored(dbname, tok)["expires_at"]
    assert moved == first + timedelta(hours=22)
    assert r.json()["session_expires_at"].startswith(moved.strftime("%Y-%m-%dT%H:%M:%S"))


def test_idle_past_12_hours_ends_it(client, github, frozen):
    tok = browser_token(client, github, ADMIN)
    frozen.advance(hours=6)
    assert client.get(ME, headers=bearer(tok)).status_code == 200
    frozen.advance(hours=12, minutes=1)
    r = client.get(ME, headers=bearer(tok))
    assert r.status_code == 401 and r.json()["error"]["code"] == "session_expired"


def test_30_days_ends_it_however_much_it_is_used(client, github, frozen, dbname):
    tok = browser_token(client, github, ADMIN)
    created = stored(dbname, tok)["created_at"]
    for _ in range(60):  # just inside every 12 hours, for 29.96 days
        frozen.advance(hours=11, minutes=59)
        assert client.get(ME, headers=bearer(tok)).status_code == 200
    frozen.t = created + sessions.ABSOLUTE_LIFETIME - timedelta(minutes=1)
    r = client.get(ME, headers=bearer(tok))
    assert r.status_code == 200
    assert stored(dbname, tok)["expires_at"] == created + sessions.ABSOLUTE_LIFETIME
    assert r.json()["session_expires_at"].startswith(
        (created + sessions.ABSOLUTE_LIFETIME).strftime("%Y-%m-%dT%H:%M:%S"))
    frozen.advance(minutes=2)
    r = client.get(ME, headers=bearer(tok))
    assert r.status_code == 401 and r.json()["error"]["code"] == "session_expired"


def test_device_sessions_renew_too(client, github, frozen, dbname):
    admin = browser_token(client, github, ADMIN)
    device = pair(client, admin)
    frozen.advance(hours=11)
    assert client.get(ME, headers=bearer(device)).status_code == 200
    frozen.advance(hours=11)
    assert client.get(ME, headers=bearer(device)).status_code == 200


def test_the_write_happens_at_most_once_per_interval(client, github, frozen, dbname):
    tok = browser_token(client, github, ADMIN)
    first = stored(dbname, tok)["expires_at"]
    for _ in range(10):  # every five seconds for under a minute
        frozen.advance(seconds=5)
        assert client.get(ME, headers=bearer(tok)).status_code == 200
    assert stored(dbname, tok)["expires_at"] == first  # nothing written
    frozen.advance(minutes=5)
    r = client.get(ME, headers=bearer(tok))
    written = stored(dbname, tok)["expires_at"]
    assert written > first
    frozen.advance(minutes=1)
    r2 = client.get(ME, headers=bearer(tok))
    assert stored(dbname, tok)["expires_at"] == written  # still inside the interval
    assert r2.json()["session_expires_at"] > r.json()["session_expires_at"]  # but shown moved


def test_revoked_and_suspended_end_at_once(client, github, frozen):
    admin = browser_token(client, github, ADMIN)
    device = pair(client, admin)
    assert client.get(ME, headers=bearer(device)).status_code == 200
    r = client.post("/api/v1/logout", headers=bearer(device))
    assert r.status_code in (200, 204)
    frozen.advance(minutes=10)
    assert client.get(ME, headers=bearer(device)).status_code == 401


def test_revoke_sessions_and_suspension_end_renewed_sessions(client, github, frozen):
    admin = browser_token(client, github, ADMIN)
    change_member(client, admin, ALICE.id, status="approved")
    alice = browser_token(client, github, ALICE)
    frozen.advance(hours=6)
    assert client.get(ME, headers=bearer(alice)).status_code == 200
    r = client.post(f"/api/v1/team/members/{ALICE.id}/revoke-sessions", headers=bearer(admin))
    assert r.status_code == 200
    assert client.get(ME, headers=bearer(alice)).status_code == 401
    alice = browser_token(client, github, ALICE)
    assert client.get(ME, headers=bearer(alice)).status_code == 200
    change_member(client, admin, ALICE.id, status="suspended")
    assert client.get(ME, headers=bearer(alice)).status_code in (401, 403)
