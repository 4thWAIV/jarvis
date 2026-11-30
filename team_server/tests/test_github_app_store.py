"""The App's credentials sealed in the database."""
from __future__ import annotations

import asyncio
import os

import pytest

from conftest import run_db
from github_fakes import TEST_PEM, WEBHOOK_SECRET
from teamserver import app as _app  # noqa: F401
from teamserver.github_app_keys import key_id
from teamserver.github_app_store import (AppStore, CredentialsUnreadable, seal,
                                         unseal)

A, B = os.urandom(32), os.urandom(32)
SAVE = dict(app_id=4242, slug="jarvis-ci", name="JARVIS CI", owner_login="4thWAIV",
            owner_type="Organization", html_url="https://github.com/apps/jarvis-ci",
            private_key=TEST_PEM, webhook_secret=WEBHOOK_SECRET, created_by=1)


def test_a_sealed_value_opens_only_under_its_key_field_and_app():
    sealed = seal(A, "the secret", 7, "private_key")
    assert "the secret" not in repr(sealed) and sealed["kid"] == key_id(A)
    assert unseal([A], sealed, 7, "private_key")[0] == "the secret"
    for keys, app_id, field in (([B], 7, "private_key"), ([A], 8, "private_key"),
                                ([A], 7, "webhook_secret")):
        with pytest.raises(CredentialsUnreadable):
            unseal(keys, sealed, app_id, field)


def test_the_same_value_is_sealed_differently_each_time():
    assert seal(A, "x", 1, "f") != seal(A, "x", 1, "f")


def test_save_and_load_keep_no_plain_text(dbname):
    async def go(db):
        store = AppStore(db, A)
        assert await store.load() == (None, "current")
        await store.save(**SAVE)
        raw = await store.document()
        creds, under = await store.load()
        return raw, creds, under
    raw, creds, under = run_db(dbname, go)
    assert TEST_PEM not in repr(raw) and WEBHOOK_SECRET not in repr(raw)
    assert creds.private_key == TEST_PEM and creds.webhook_secret == WEBHOOK_SECRET
    assert under == "current" and creds.slug == "jarvis-ci"
    assert TEST_PEM not in repr(creds)


def test_rotation_reseals_under_the_new_key(dbname):
    async def go(db):
        await AppStore(db, A).save(**SAVE)
        rotating = AppStore(db, B, A)
        creds, under = await rotating.load()
        assert under == "previous"
        await rotating.reseal(creds)
        again, under_now = await rotating.load()
        only_new, _ = await AppStore(db, B).load()
        return under_now, again.private_key, only_new.private_key, await rotating.document()
    under_now, a, b, raw = run_db(dbname, go)
    assert under_now == "current" and a == b == TEST_PEM
    assert raw["private_key"]["kid"] == key_id(B)


def test_a_store_that_cannot_open_the_credentials_says_why(dbname):
    async def go(db):
        await AppStore(db, A).save(**SAVE)
        reasons = []
        for store in (AppStore(db, None), AppStore(db, B)):
            with pytest.raises(CredentialsUnreadable) as e:
                await store.load()
            reasons.append(e.value.reason)
        with pytest.raises(CredentialsUnreadable) as e:
            await AppStore(db, None).save(**SAVE)
        return reasons, e.value.reason
    reasons, save_reason = run_db(dbname, go)
    assert reasons == ["store_key_missing", "credentials_unreadable"]
    assert save_reason == "store_key_missing"
