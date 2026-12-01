"""Runtime configuration, read once from the environment and validated.

Required: PORT, PUBLIC_BASE_URL, MONGODB_URI, MONGODB_DATABASE,
GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET. TEAM_NAME and
INITIAL_ADMIN_GITHUB_ID only matter before the team exists (bootstrap).
TEST_SESSION_KEY_SHA256 turns on the staging test sign-in
(`staging_sessions`); it is refused unless RAILWAY_ENVIRONMENT_NAME is
`staging`.
Messages between members are always on. The TEAM_SERVER_* file settings (`messaging_ports.ATTACHMENT_SETTINGS`)
may only lower the contract's defaults.

Problems are reported by variable NAME only, never with a value, because
several of these values are credentials.
"""
from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping, Optional
from urllib.parse import urlsplit

from teamserver import github_app_keys as keys

if TYPE_CHECKING:
    from teamserver.attachments import AttachmentSettings

REQUIRED = ("PORT", "PUBLIC_BASE_URL", "MONGODB_URI", "MONGODB_DATABASE",
            "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET")
TEAM_NAME_MAX = 100
_DB_NAME = re.compile(r"^[A-Za-z0-9_-]{1,63}$")
# An explicit local-development exception: a plain-HTTP loopback base URL is
# accepted only when this is set. Never set in Railway.
DEV_INSECURE_FLAG = "TEAM_SERVER_DEV_INSECURE"
# The staging test sign-in: the SHA-256 of its key, only ever in staging.
TEST_KEY_DIGEST = "TEST_SESSION_KEY_SHA256"
ENVIRONMENT_NAME = "RAILWAY_ENVIRONMENT_NAME"
STAGING = "staging"
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
# The GitHub App. Normally created through the manifest flow and kept
# encrypted in the database under APP_STORE_KEY; the three APP_ENV names are
# an operator's override and are used instead of a stored App.
APP_ENV = ("GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GITHUB_APP_WEBHOOK_SECRET")
APP_WEBHOOK_SECRET_PREVIOUS = "GITHUB_APP_WEBHOOK_SECRET_PREVIOUS"
APP_STORE_KEY = "GITHUB_APP_STORE_KEY"
APP_STORE_KEY_PREVIOUS = "GITHUB_APP_STORE_KEY_PREVIOUS"


class ConfigError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Config:
    port: int
    public_base_url: str
    mongodb_uri: str
    mongodb_database: str
    github_client_id: str
    github_client_secret: str
    team_name: Optional[str]
    initial_admin_github_id: Optional[int]
    dev_insecure: bool = False
    github_api_url: str = "https://api.github.com"
    github_web_url: str = "https://github.com"
    environment_name: Optional[str] = None
    test_session_key_sha256: Optional[str] = None
    # None: the contract's defaults (attachments.DEFAULT_SETTINGS).
    attachment_settings: Optional["AttachmentSettings"] = None
    # The operator's override of the stored GitHub App (all three or none),
    # and the keys that seal the stored one. See github_app_store.
    github_app_id: Optional[int] = None
    github_app_private_key: Optional[str] = None
    github_app_webhook_secret: Optional[str] = None
    github_app_webhook_secret_previous: Optional[str] = None
    github_app_store_key: Optional[bytes] = None
    github_app_store_key_previous: Optional[bytes] = None
    # The reconciliation worker (github_reconcile.py). Always on in service;
    # the tests turn it off and run its passes themselves.
    github_reconcile: bool = True

    @property
    def github_app_from_environment(self) -> bool:
        return all((self.github_app_id, self.github_app_private_key,
                    self.github_app_webhook_secret))

    @property
    def secure(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def origin(self) -> str:
        return self.public_base_url

    @property
    def callback_url(self) -> str:
        return self.public_base_url + "/auth/github/callback"

    @property
    def test_sessions_enabled(self) -> bool:
        """Both conditions, checked here as well as in `load`, so a Config
        built any other way cannot open the staging test sign-in either."""
        return (self.environment_name == STAGING
                and bool(self.test_session_key_sha256))

    @property
    def bootstrap_configured(self) -> bool:
        return self.initial_admin_github_id is not None and bool(self.team_name)

    def __repr__(self) -> str:  # never print credentials
        return (f"Config(public_base_url={self.public_base_url!r}, "
                f"mongodb_database={self.mongodb_database!r}, "
                f"bootstrap_configured={self.bootstrap_configured})")

    __str__ = __repr__


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _base_url_problem(value: str, dev_insecure: bool) -> Optional[str]:
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return "PUBLIC_BASE_URL must be an absolute https URL"
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
        return "PUBLIC_BASE_URL must be an origin with no path, query or credentials"
    if parts.scheme == "http" and not (dev_insecure and _is_loopback_host(parts.hostname)):
        return ("PUBLIC_BASE_URL must use https (plain http is allowed only for a "
                f"loopback host with {DEV_INSECURE_FLAG}=1)")
    return None


def _github_app_settings(get, problems: list[str]):
    """Validate the GitHub App's variables; problems name the variable only.
    Returns (app id, store key, previous store key)."""
    present = [n for n in APP_ENV if get(n)]
    previous = get(APP_WEBHOOK_SECRET_PREVIOUS)
    app_id: Optional[int] = None
    if present and len(present) < len(APP_ENV):
        for name in APP_ENV:
            if name not in present:
                problems.append(f"{name} is missing (the GitHub App override needs "
                                f"all of {', '.join(APP_ENV)})")
    elif present:
        try:
            app_id = int(get("GITHUB_APP_ID"))
            if app_id <= 0:
                raise ValueError
        except ValueError:
            problems.append("GITHUB_APP_ID must be a numeric GitHub App ID")
            app_id = None
        try:
            keys.parse_private_key(get("GITHUB_APP_PRIVATE_KEY"))
        except ValueError:
            problems.append("GITHUB_APP_PRIVATE_KEY is not a readable RSA private key")
        for name in ("GITHUB_APP_WEBHOOK_SECRET", APP_WEBHOOK_SECRET_PREVIOUS):
            if get(name) and len(get(name)) < keys.WEBHOOK_SECRET_MIN:
                problems.append(f"{name} must be at least "
                                f"{keys.WEBHOOK_SECRET_MIN} characters")
    elif previous:
        problems.append(f"{APP_WEBHOOK_SECRET_PREVIOUS} is set without the "
                        "GitHub App override")
    decoded = {}
    for name in (APP_STORE_KEY, APP_STORE_KEY_PREVIOUS):
        if get(name):
            try:
                decoded[name] = keys.decode_store_key(get(name))
            except ValueError:
                problems.append(f"{name} must be {keys.STORE_KEY_BYTES} random "
                                "bytes, base64url")
    if get(APP_STORE_KEY_PREVIOUS) and not get(APP_STORE_KEY):
        problems.append(f"{APP_STORE_KEY_PREVIOUS} is set without {APP_STORE_KEY}")
    return app_id, decoded.get(APP_STORE_KEY), decoded.get(APP_STORE_KEY_PREVIOUS)


def load(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    problems: list[str] = []
    get = lambda k: (env.get(k) or "").strip()  # noqa: E731
    for name in REQUIRED:
        if not get(name):
            problems.append(f"{name} is missing")
    dev_insecure = get(DEV_INSECURE_FLAG).lower() in ("1", "true", "yes")

    port = 0
    if get("PORT"):
        try:
            port = int(get("PORT"))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            problems.append("PORT must be a number from 1 to 65535")
    base = get("PUBLIC_BASE_URL").rstrip("/")
    if base:
        p = _base_url_problem(base, dev_insecure)
        if p:
            problems.append(p)
    uri = get("MONGODB_URI")
    if uri and not uri.startswith(("mongodb://", "mongodb+srv://")):
        problems.append("MONGODB_URI must be a mongodb:// or mongodb+srv:// URI")
    dbname = get("MONGODB_DATABASE")
    if dbname and not _DB_NAME.match(dbname):
        problems.append("MONGODB_DATABASE has characters MongoDB does not allow")

    admin_id: Optional[int] = None
    if get("INITIAL_ADMIN_GITHUB_ID"):
        try:
            admin_id = int(get("INITIAL_ADMIN_GITHUB_ID"))
            if admin_id <= 0:
                raise ValueError
        except ValueError:
            problems.append("INITIAL_ADMIN_GITHUB_ID must be a numeric GitHub user ID")
    team_name = get("TEAM_NAME") or None
    if team_name and len(team_name) > TEAM_NAME_MAX:
        problems.append(f"TEAM_NAME is longer than {TEAM_NAME_MAX} characters")
    if admin_id is not None and not team_name:
        problems.append("TEAM_NAME is required with INITIAL_ADMIN_GITHUB_ID")
    environment = get(ENVIRONMENT_NAME) or None
    test_digest = get(TEST_KEY_DIGEST).lower() or None
    if test_digest and environment != STAGING:
        problems.append(f"{TEST_KEY_DIGEST} is set outside the {STAGING} environment")
    elif test_digest and not _SHA256_HEX.match(test_digest):
        problems.append(f"{TEST_KEY_DIGEST} must be a SHA-256 hex digest")
    app_id, app_store_key, app_store_key_previous = _github_app_settings(get, problems)
    # Imported here: attachments -> sessions -> team imports this module.
    from teamserver.attachments import AttachmentSettings
    attachment_settings = None
    try:
        attachment_settings = AttachmentSettings.from_env(env)
    except ValueError as e:
        problems.extend(str(e).split("; "))
    if problems:
        raise ConfigError(problems)
    return Config(
        port=port, public_base_url=base, mongodb_uri=uri,
        mongodb_database=dbname, github_client_id=get("GITHUB_CLIENT_ID"),
        github_client_secret=get("GITHUB_CLIENT_SECRET"), team_name=team_name,
        initial_admin_github_id=admin_id, dev_insecure=dev_insecure,
        github_api_url=get("GITHUB_API_URL") or "https://api.github.com",
        github_web_url=get("GITHUB_WEB_URL") or "https://github.com",
        environment_name=environment, test_session_key_sha256=test_digest,
        attachment_settings=attachment_settings,
        github_app_id=app_id,
        github_app_private_key=get("GITHUB_APP_PRIVATE_KEY") or None,
        github_app_webhook_secret=get("GITHUB_APP_WEBHOOK_SECRET") or None,
        github_app_webhook_secret_previous=get(APP_WEBHOOK_SECRET_PREVIOUS) or None,
        github_app_store_key=app_store_key,
        github_app_store_key_previous=app_store_key_previous,
    )
