"""Parsing of the GitHub App's key material, shared by `config` (which
validates the environment) and the App's own modules. No dependency on the
rest of the server, so `config` can import it. Nothing here logs or returns a
value in an error: callers name the variable, never its content."""
from __future__ import annotations

import base64
import hashlib

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

STORE_KEY_BYTES = 32
WEBHOOK_SECRET_MIN = 32


def normalize_pem(value: str) -> str:
    """A PEM from an environment variable, where newlines are often written
    as the two characters backslash and n."""
    return value.replace("\\n", "\n").strip()


def parse_private_key(pem: str) -> RSAPrivateKey:
    try:
        key = load_pem_private_key(normalize_pem(pem).encode(), password=None)
    except Exception:
        raise ValueError("not a readable private key") from None
    if not isinstance(key, RSAPrivateKey):
        raise ValueError("not an RSA private key")
    return key


def decode_store_key(value: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception:
        raise ValueError("not base64url") from None
    if len(raw) != STORE_KEY_BYTES:
        raise ValueError(f"not {STORE_KEY_BYTES} bytes")
    return raw


def key_id(key: bytes) -> str:
    """Names a store key without revealing it: the start of its SHA-256."""
    return hashlib.sha256(key).hexdigest()[:8]
