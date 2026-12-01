"""Product sessions: opaque 256-bit credentials, stored only as SHA-256.

A session is valid while all of these hold, checked on every protected
request (never left to TTL cleanup):
  - not revoked, and `expires_at` is in the future. A session renews while
    it is used: each request moves `expires_at` to 12 hours from now
    (`IDLE_LIFETIME`), never past 30 days after issue (`ABSOLUTE_LIFETIME`),
    and the stored value is written at most every `RENEW_EVERY`
  - the team exists and its `session_epoch` equals the session's
    (an operator recovery bumps the epoch: every session ends)
  - the member is on the roster with the session's `generation`
    (suspension or an administrator's revocation bumps it)
  - the member is not suspended
Role checks read the current roster, not the session.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from pymongo.asynchronous.database import AsyncDatabase

from teamserver import clock, team as team_mod
from teamserver.errors import forbidden, unauthenticated
from teamserver.secrets_util import digest, new_secret

IDLE_LIFETIME = timedelta(hours=12)       # unused this long, a session ends
ABSOLUTE_LIFETIME = timedelta(days=30)    # in use or not, it ends this long after issue
RENEW_EVERY = timedelta(minutes=5)        # the stored expiry is written at most this often


@dataclass
class Principal:
    token: str
    session: dict
    team: dict
    member: dict

    @property
    def github_id(self) -> int:
        return self.member["github_id"]

    @property
    def is_admin(self) -> bool:
        return self.member["role"] == "admin" and self.member["state"] == "active"


async def issue(db: AsyncDatabase, team: dict, member: dict, kind: str,
                auth_at, device_name: Optional[str] = None) -> tuple[str, dict]:
    token = new_secret()
    now = clock.now()
    doc = {"_id": digest(token), "github_id": member["github_id"],
           "generation": member["session_generation"],
           "epoch": team["session_epoch"], "kind": kind,
           "device_name": device_name, "created_at": now,
           "expires_at": now + IDLE_LIFETIME, "auth_at": auth_at,
           "revoked_at": None}
    await db.sessions.insert_one(doc)
    return token, doc


async def authenticate(db: AsyncDatabase, token: Optional[str]) -> Principal:
    if not token or len(token) > 128:
        raise unauthenticated("session_missing", "Sign in to continue.")
    session = await db.sessions.find_one({"_id": digest(token)})
    if session is None or session.get("revoked_at") is not None:
        raise unauthenticated("session_invalid", "Sign in again.")
    now = clock.now()
    ends = session["created_at"] + ABSOLUTE_LIFETIME
    if session["expires_at"] <= now or ends <= now:
        raise unauthenticated("session_expired", "Your session expired; sign in again.")
    team = await team_mod.get(db)
    if team is None or team.get("session_epoch") != session["epoch"]:
        raise unauthenticated("session_revoked", "Sign in again.")
    member = team["members"].get(team_mod.key(session["github_id"]))
    if member is None or member["session_generation"] != session["generation"]:
        raise unauthenticated("session_revoked", "Sign in again.")
    if member["state"] == "suspended":
        raise forbidden("membership_suspended", "Your access to this team is suspended.")
    await _renew(db, session, now, ends)
    return Principal(token=token, session=session, team=team, member=member)


async def _renew(db: AsyncDatabase, session: dict, now, ends) -> None:
    """Move the session's expiry to now + idle lifetime, capped at its
    absolute end. `session["expires_at"]` always becomes the moved time (so
    every answer shows it); the database is written only once the stored
    value is `RENEW_EVERY` behind, and only while the session is still not
    revoked and its stored expiry is no later than the new one."""
    moved = min(now + IDLE_LIFETIME, ends)
    stored = session["expires_at"]
    session["expires_at"] = max(stored, moved)
    if moved - stored < RENEW_EVERY:
        return
    await db.sessions.update_one(
        {"_id": session["_id"], "revoked_at": None,
         "expires_at": {"$lte": moved - RENEW_EVERY}},
        {"$set": {"expires_at": moved}})


async def revoke(db: AsyncDatabase, token: str) -> None:
    await db.sessions.update_one({"_id": digest(token), "revoked_at": None},
                                 {"$set": {"revoked_at": clock.now()}})
