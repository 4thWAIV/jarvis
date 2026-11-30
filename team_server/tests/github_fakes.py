"""A faked GitHub API for the App's tests: routes answer canned responses, every
request is kept, and generated test keys stand in for the App's key."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import httpx2
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from teamserver import clock

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TEST_PEM = _KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
    serialization.NoEncryption()).decode()
TEST_PUBLIC = _KEY.public_key()
WEBHOOK_SECRET = "w" * 40


def rate_headers(limit=5000, remaining=4990, reset: Optional[datetime] = None,
                 resource="core") -> dict:
    reset = reset or datetime.now(timezone.utc) + timedelta(minutes=30)
    return {"X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Used": str(limit - remaining),
            "X-RateLimit-Reset": str(int(reset.timestamp())),
            "X-RateLimit-Resource": resource}


class FakeApi:
    """`on(method, path, answer)`: `answer` is a response, a
    `(status, json, headers)` tuple, or a callable taking the request."""

    def __init__(self):
        self.routes: dict[tuple[str, str], object] = {}
        self.requests: list[httpx2.Request] = []
        self.tokens_made = 0

    def on(self, method: str, path: str, answer) -> None:
        self.routes[(method, path)] = answer

    def installation_tokens(self, installation_id: int, *, lifetime_min=60,
                            headers: Optional[Callable[[], dict]] = None) -> None:
        def make(request):
            self.tokens_made += 1
            expires = clock.now() + timedelta(minutes=lifetime_min)
            return 201, {"token": f"ghs_test_{installation_id}_{self.tokens_made}",
                         "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")}, {}
        self.on("POST", f"/app/installations/{installation_id}/access_tokens", make)

    def calls(self, method: str, path: str) -> list[httpx2.Request]:
        return [r for r in self.requests
                if r.method == method and r.url.path == path]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.routes.get((request.method, request.url.path))
        if answer is None:
            return httpx2.Response(404, json={"message": "Not Found"})
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, httpx2.Response):
            return answer
        status, body, headers = answer
        return httpx2.Response(status, json=body, headers=headers)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self)
