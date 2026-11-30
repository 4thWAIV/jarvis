"""The registered GitHub App's credentials, kept in the database sealed with
AES-256-GCM.

The team server cannot set its own hosting environment, so the private key
and webhook secret the manifest flow returns go in one document,
`github_app`, each sealed under `GITHUB_APP_STORE_KEY` (32 random bytes held
in the environment, never in the database). A sealed value is
`{kid, nonce, ct}`: `kid` names the key (the start of its SHA-256), the nonce
is random per value, and the field name and App ID are associated data, so
a value cannot be moved to another field or App and still open.

Rotation: the new key becomes `GITHUB_APP_STORE_KEY` and the old one
`GITHUB_APP_STORE_KEY_PREVIOUS`; `reseal` opens a value sealed under the
previous key and seals it again under the current one.
"""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pymongo.asynchronous.database import AsyncDatabase

from teamserver import clock
from teamserver.github_app_keys import key_id

DOC_ID = "app"
SEALED_FIELDS = ("private_key", "webhook_secret")


class CredentialsUnreadable(Exception):
    """The stored App cannot be opened: no store key, or one that did not
    seal it. Never carries a value."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason     # "store_key_missing" | "credentials_unreadable"


@dataclass(frozen=True)
class AppCredentials:
    app_id: int
    private_key: str
    webhook_secret: str
    webhook_secret_previous: Optional[str]
    source: str                      # "stored" | "environment"
    slug: Optional[str] = None
    name: Optional[str] = None
    owner_login: Optional[str] = None
    owner_type: Optional[str] = None
    html_url: Optional[str] = None
    created_at: Optional[datetime] = None
    created_by: Optional[int] = None

    def __repr__(self) -> str:       # never print a secret
        return f"AppCredentials(app_id={self.app_id}, source={self.source!r})"

    __str__ = __repr__


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _aad(app_id: int, field: str) -> bytes:
    return f"github-app:{app_id}:{field}".encode()


def seal(key: bytes, plaintext: str, app_id: int, field: str) -> dict:
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode(), _aad(app_id, field))
    return {"kid": key_id(key), "nonce": _b64(nonce), "ct": _b64(ct)}


def unseal(keys: list[bytes], sealed: dict, app_id: int, field: str) -> tuple[str, bytes]:
    """Returns (plaintext, the key that opened it). Raises
    CredentialsUnreadable without saying which part failed."""
    by_id = {key_id(k): k for k in keys}
    key = by_id.get(sealed.get("kid"))
    if key is None:
        raise CredentialsUnreadable("credentials_unreadable")
    try:
        raw = AESGCM(key).decrypt(_unb64(sealed["nonce"]), _unb64(sealed["ct"]),
                                  _aad(app_id, field))
    except (InvalidTag, KeyError, ValueError):
        raise CredentialsUnreadable("credentials_unreadable") from None
    return raw.decode(), key


class AppStore:
    def __init__(self, db: AsyncDatabase, current: Optional[bytes],
                 previous: Optional[bytes] = None):
        self.db = db
        self.current = current
        self.previous = previous

    @property
    def keys(self) -> list[bytes]:
        return [k for k in (self.current, self.previous) if k]

    async def document(self) -> Optional[dict]:
        return await self.db.github_app.find_one({"_id": DOC_ID})

    async def save(self, *, app_id: int, slug: str, name: str, owner_login: str,
                   owner_type: str, html_url: str, private_key: str,
                   webhook_secret: str, created_by: int) -> None:
        if self.current is None:
            raise CredentialsUnreadable("store_key_missing")
        doc = {"_id": DOC_ID, "schema_version": 1, "app_id": app_id, "slug": slug,
               "name": name, "owner_login": owner_login, "owner_type": owner_type,
               "html_url": html_url, "created_at": clock.now(),
               "created_by": created_by,
               "private_key": seal(self.current, private_key, app_id, "private_key"),
               "webhook_secret": seal(self.current, webhook_secret, app_id,
                                      "webhook_secret")}
        await self.db.github_app.replace_one({"_id": DOC_ID}, doc, upsert=True)

    async def delete(self) -> bool:
        return (await self.db.github_app.delete_one({"_id": DOC_ID})).deleted_count == 1

    async def load(self) -> tuple[Optional[AppCredentials], str]:
        """(credentials, sealed_under) where sealed_under is "current" or
        "previous" (`reseal` has not run yet). None when no App is stored."""
        doc = await self.document()
        if doc is None:
            return None, "current"
        if not self.keys:
            raise CredentialsUnreadable("store_key_missing")
        app_id = doc["app_id"]
        under = "current"
        opened = {}
        for field in SEALED_FIELDS:
            value, key = unseal(self.keys, doc[field], app_id, field)
            opened[field] = value
            if key != self.current:
                under = "previous"
        creds = AppCredentials(
            app_id=app_id, private_key=opened["private_key"],
            webhook_secret=opened["webhook_secret"], webhook_secret_previous=None,
            source="stored", slug=doc.get("slug"), name=doc.get("name"),
            owner_login=doc.get("owner_login"), owner_type=doc.get("owner_type"),
            html_url=doc.get("html_url"), created_at=doc.get("created_at"),
            created_by=doc.get("created_by"))
        return creds, under

    async def reseal(self, creds: AppCredentials) -> None:
        """Seal both values again under the current key."""
        await self.db.github_app.update_one(
            {"_id": DOC_ID},
            {"$set": {
                "private_key": seal(self.current, creds.private_key, creds.app_id,
                                    "private_key"),
                "webhook_secret": seal(self.current, creds.webhook_secret,
                                       creds.app_id, "webhook_secret")}})
