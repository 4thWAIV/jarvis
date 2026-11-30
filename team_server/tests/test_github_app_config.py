"""The GitHub App's variables: validated at load, named never shown."""
from __future__ import annotations

import base64
import os

import pytest

from github_fakes import TEST_PEM, WEBHOOK_SECRET
from teamserver import app as _app  # noqa: F401  (import order: db <-> team)
from teamserver.config import ConfigError, load

GOOD = {"PORT": "8080", "PUBLIC_BASE_URL": "https://team.example",
        "MONGODB_URI": "mongodb://127.0.0.1/", "MONGODB_DATABASE": "teamdb",
        "GITHUB_CLIENT_ID": "cid", "GITHUB_CLIENT_SECRET": "client-secret"}
OVERRIDE = {"GITHUB_APP_ID": "4242", "GITHUB_APP_PRIVATE_KEY": TEST_PEM,
            "GITHUB_APP_WEBHOOK_SECRET": WEBHOOK_SECRET}


def store_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()


def problems(env) -> list[str]:
    with pytest.raises(ConfigError) as e:
        load(env)
    return e.value.problems


def test_no_app_variables_is_a_valid_config_with_the_feature_off():
    c = load(GOOD)
    assert not c.github_app_from_environment and c.github_app_store_key is None


def test_the_override_loads_and_a_pem_with_escaped_newlines_is_accepted():
    escaped = TEST_PEM.strip().replace("\n", "\\n")
    c = load({**GOOD, **OVERRIDE, "GITHUB_APP_PRIVATE_KEY": escaped})
    assert c.github_app_from_environment and c.github_app_id == 4242
    assert "BEGIN" not in repr(c) and WEBHOOK_SECRET not in repr(c)


@pytest.mark.parametrize("missing", list(OVERRIDE))
def test_a_partial_override_names_what_is_missing(missing):
    env = {**GOOD, **{k: v for k, v in OVERRIDE.items() if k != missing}}
    assert any(p.startswith(f"{missing} is missing") for p in problems(env))


def test_malformed_values_are_named_and_never_printed():
    env = {**GOOD, "GITHUB_APP_ID": "abc", "GITHUB_APP_PRIVATE_KEY": "not a key at all",
           "GITHUB_APP_WEBHOOK_SECRET": "short-secret-value"}
    found = problems(env)
    assert "GITHUB_APP_ID must be a numeric GitHub App ID" in found
    assert "GITHUB_APP_PRIVATE_KEY is not a readable RSA private key" in found
    assert any(p.startswith("GITHUB_APP_WEBHOOK_SECRET must be at least") for p in found)
    assert not any("not a key at all" in p or "short-secret-value" in p for p in found)


def test_previous_webhook_secret_needs_the_override():
    found = problems({**GOOD, "GITHUB_APP_WEBHOOK_SECRET_PREVIOUS": WEBHOOK_SECRET})
    assert any("GITHUB_APP_WEBHOOK_SECRET_PREVIOUS is set without" in p for p in found)
    c = load({**GOOD, **OVERRIDE, "GITHUB_APP_WEBHOOK_SECRET_PREVIOUS": "p" * 40})
    assert c.github_app_webhook_secret_previous == "p" * 40


def test_store_keys_are_checked():
    key = store_key()
    c = load({**GOOD, "GITHUB_APP_STORE_KEY": key,
              "GITHUB_APP_STORE_KEY_PREVIOUS": store_key()})
    assert len(c.github_app_store_key) == 32 and len(c.github_app_store_key_previous) == 32
    assert "GITHUB_APP_STORE_KEY must be 32 random bytes, base64url" in problems(
        {**GOOD, "GITHUB_APP_STORE_KEY": "tooshort"})
    assert any("GITHUB_APP_STORE_KEY_PREVIOUS is set without GITHUB_APP_STORE_KEY" in p
               for p in problems({**GOOD, "GITHUB_APP_STORE_KEY_PREVIOUS": key}))
