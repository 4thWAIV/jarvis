"""Who is allowed to reach JARVIS's HTTP and WebSocket surface.

JARVIS spawns `claude --dangerously-skip-permissions` on request and reads
every conversation on the machine. Until this module existed, anything that
could open a TCP connection could do both: `POST /api/runs` was remote code
execution, and `/ws/voice` accepted a handshake from any web page the user
happened to be visiting and let it speak as them.

There are exactly two legitimate callers, and they prove themselves in
different ways:

**The browser.** It has no secret and must not need one — the user opens
Chrome, clicks once, and talks. But it is same-origin (Vite proxies `/api`
and `/ws` from :5173 to the API port, and the built frontend is served off
the API port itself), so every state-changing request and every WebSocket
handshake it makes carries an `Origin` header the browser sets and no page
can forge. That header is what admits it. A page on `http://evil.example`
— or on `http://localhost:3000`, which is just as much a stranger — sends
its own origin and is refused.

**A local non-browser client**: the brain's MCP child, a debugging script.
It sends no `Origin` at all, but it can read the tool token out of a 0600
file in the data directory, which only this user can open. That token is
what admits it.

**An agent the user has onboarded.** It signs each request with its own
key (agent_keys.py: `Authorization: JARVIS-Signature ...`), and is admitted
only when the signature checks for a key Tim onboarded (agent_auth.py) and
the agent's rights cover the request (agent_rights.allows). JARVIS holds no
secret of the agent's: only its public key.

One route takes no credential at all: `POST /api/agent-keys`, a new agent
submitting its public key (it has nothing else yet). It only ever records a
pending submission, which nothing trusts until the agent's own transcript
proves it and Tim switches the agent on.

So: a request is authorized if its `Origin` is one JARVIS actually serves
from, if it carries the tool token, or if an onboarded agent signed it
within its rights. A WebSocket with no `Origin` is not a
browser; it is refused unless it has the token, because "no Origin" is
exactly what the LAN exploit looks like, and refusing it outright would
break the local clients that legitimately have no origin to send.

What this does NOT do, and cannot: an `Origin` header is only unforgeable
when a browser sets it. Anything speaking raw HTTP can send whatever origin
it likes. Against a non-browser attacker the defence is the token and the
loopback bind (`server.DEFAULT_BIND_HOST`), not this header.

Reads (`GET`, `HEAD`) are deliberately not gated on `Origin`. A same-origin
`GET` from fetch carries no `Origin` header at all, so gating them would
break the dashboard the moment it asked for `/api/runs`, and the browser has
no token to offer instead. What keeps a hostile page from *reading* those
responses is that JARVIS sends no CORS headers at all any more; what keeps a
LAN client from reading them is the loopback bind.

One thing does gate every request including the reads: `host_allowed`. DNS
rebinding is the way around "no CORS" — point evil.example at 127.0.0.1 and
the page and the response share an origin, so no CORS is needed. The `Host`
header is the only evidence of it, and a rebinding attack must name a domain
it controls, which has a dot in it.

Framing is the *other* way around the Origin check, and it forges nothing.
A hostile page iframes `http://localhost:8340/dashboard`, makes it
invisible, lays bait over the top, and harvests one click. The click lands
on JARVIS's own button, so the request it makes is made by JARVIS's own
page and carries the one `Origin` the guard exists to admit. Every response
therefore says it will not be framed — see `SECURITY_HEADERS`.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import secrets
import sys
from typing import NamedTuple, Optional, Sequence
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

from jarvis import env_names
from jarvis import agent_keys
from jarvis import agent_rights
from jarvis import data_paths
from jarvis.bundle_readers import html as bundle_html

log = logging.getLogger("jarvis.auth")

# The methods that can change something. A GET cannot be gated (see above),
# so anything with a side effect must not be one.
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Every spelling of "this machine" a browser can put in an Origin.
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")

# Vite's dev server. It takes the next free port when 5173 is busy, and the
# user must not have to discover that a second `npm run dev` broke JARVIS —
# so the window is a handful of ports wide, not one. Deliberately not "any
# loopback port": a page on http://localhost:3000 is somebody else's dev
# server and is exactly as much a stranger as evil.example.
#
# Measured, not assumed: with the shipped vite.config.ts the browser's own
# origin is what arrives here. Vite forwards `Origin` verbatim on the POST
# and on the WebSocket upgrade (and sends none on a same-origin GET, which
# is why GETs are not gated).
DEV_SERVER_PORTS = tuple(range(5173, 5181))

DEFAULT_API_PORT = 8340

# Sent on EVERY response JARVIS writes — HTML, JSON, static asset, 404, and
# the guard's own 403s. Not per-route: a header applied per route is a header
# somebody forgets on the route added next month.
#
#   frame-ancestors / X-Frame-Options
#       The clickjacking fix, and the reason this list exists. Both
#       spellings because they are not interchangeable: `X-Frame-Options` is
#       what a browser reads when it has no CSP support to speak of, and
#       `frame-ancestors` is what supersedes it everywhere else — and it is
#       the one that also covers `<object>`, `<embed>` and `<frame>`, so a
#       JSON response cannot be framed either.
#
#   nosniff
#       JARVIS answers with JSON that contains attacker-influenced text
#       (a prompt, a file path, an LLM's own words). Without this a browser
#       is free to decide a response "looks like" HTML and run it.
#
#   Referrer-Policy
#       The dashboard's URLs carry run ids and project paths. `no-referrer`
#       rather than `strict-origin-when-cross-origin`: nothing here has any
#       reason to tell an outside site it was visited from, so the strictest
#       value costs nothing.
#
# Deliberately NOT a full CSP. Every script on both pages is an external
# `<script type="module" src=...>` and every style an external stylesheet
# (verified in the source and the built output), so `script-src 'self'`
# would hold today — but it would only ever apply to the pages served off
# this port (in development they come from Vite, which sends none of this),
# and it would fail closed and silently the first time somebody inlined a
# script. `frame-ancestors` is the directive doing security work here.
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)

_SECURITY_HEADER_NAMES = frozenset(name for name, _ in SECURITY_HEADERS)

# A page work package's own files (packages_api.py) are the one thing
# framed, and only by JARVIS's own page (`frame-ancestors 'self'`). They are
# a teammate's code served from JARVIS's own origin, so every one of them
# also carries `sandbox allow-scripts`: the document gets an opaque origin
# whether it is opened in the page's sandboxed frame or straight in a tab,
# and so can never read JARVIS's routes or pass its origin check.
PACKAGE_PAGE_PREFIX = "/api/packages/"
PACKAGE_PAGE_MARK = "/files/"
PACKAGE_PAGE_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"content-security-policy", b"frame-ancestors 'self'; sandbox allow-scripts"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
)


def is_package_page(path: str) -> bool:
    """`/api/packages/<id>/files/...`: a page package's own file."""
    if not path.startswith(PACKAGE_PAGE_PREFIX):
        return False
    package, _, rest = path[len(PACKAGE_PAGE_PREFIX):].partition("/")
    return bool(package) and ("/" + rest).startswith(PACKAGE_PAGE_MARK)


# A static HTML preview of a file a teammate sent (bundle_api.py's html
# route): framed only by JARVIS's own page, and sandboxed with no
# permissions at all, so it gets an opaque origin and runs no script
# whether it is opened in the page's `sandbox=""` frame or straight in a
# tab. Nothing outside the bundle loads: its own images, styles and fonts
# come from the same route, and every other address is refused.
BUNDLE_PREVIEW_PREFIX = "/api/team/messages/"
BUNDLE_PREVIEW_MARK = "/html/"
# The headers themselves are the html reader's (one definition).
BUNDLE_PREVIEW_HEADERS = bundle_html.PREVIEW_HEADERS


def is_bundle_preview(path: str) -> bool:
    """`/api/team/messages/<m>/attachments/<a>/bundle/members/<id>/html/...`:
    one file of a static HTML preview."""
    if not path.startswith(BUNDLE_PREVIEW_PREFIX):
        return False
    parts = path[len(BUNDLE_PREVIEW_PREFIX):].split("/")
    return (len(parts) >= 8 and [parts[1], parts[3], parts[4]] == ["attachments", "bundle",
                                                                   "members"]
            and "/" + parts[6] + "/" == BUNDLE_PREVIEW_MARK
            and all(parts[i] for i in (0, 2, 5)))


def _headers_for(path: str) -> tuple[tuple[bytes, bytes], ...]:
    if is_package_page(path):
        return PACKAGE_PAGE_HEADERS
    if is_bundle_preview(path):
        return BUNDLE_PREVIEW_HEADERS
    return SECURITY_HEADERS


def apply_security_headers(raw_headers, path: str = "") -> list[tuple[bytes, bytes]]:
    """Our values, replacing rather than joining any that are already there.

    Appending would produce `X-Frame-Options: SAMEORIGIN, DENY`, which is
    two conflicting policies and which several browsers resolve by ignoring
    the header entirely. These are the security headers; ours win. A page
    package's file gets PACKAGE_PAGE_HEADERS instead, and a bundle's static
    preview BUNDLE_PREVIEW_HEADERS.
    """
    kept = [(name, value) for name, value in (raw_headers or ())
            if name.lower() not in _SECURITY_HEADER_NAMES]
    kept.extend(_headers_for(path))
    return kept


# ---------------------------------------------------------------------------
# Where this process is actually listening
# ---------------------------------------------------------------------------
#
# Three things need to know: the origin allowlist, the Host allowlist, and
# the URL the brain's MCP child dials. All three read JARVIS_PORT /
# JARVIS_BIND_HOST / JARVIS_SCHEME, and until now only `server.main()` ever
# wrote them. So `python -m jarvis --port 9000` worked and
#
#     uvicorn jarvis.server:app --port 9000
#
# did not: nothing set the variables, the allowlist was still built for
# 8340, and the operator's own browser at http://localhost:9000 was refused
# by JARVIS's own guard. `uvicorn jarvis.server:app` on uvicorn's default port 8000
# had the same problem, and so did the `--host 0.0.0.0` warning, which was
# printed from `__main__` and therefore never seen by the one launch path
# that most needed it.
#
# The app cannot ask uvicorn where it bound: uvicorn runs the ASGI lifespan
# *before* it creates its sockets (`Server.startup` calls
# `lifespan.startup()` first), so at the moment this is needed there is no
# socket to interrogate. What is left is what the process was launched with:
# the environment, then the command line, then the launcher's own documented
# defaults — and, when even that is not enough, saying so out loud instead
# of guessing.

# Uvicorn's own CLI defaults, which are not JARVIS's.
UVICORN_DEFAULT_HOST = "127.0.0.1"
UVICORN_DEFAULT_PORT = 8000

# JARVIS's, per `server.main()`'s argparse defaults.
JARVIS_DEFAULT_HOST = "127.0.0.1"
JARVIS_DEFAULT_PORT = DEFAULT_API_PORT

# Every spelling of "only this machine" that can be *bound* to. Wider than
# LOOPBACK_HOSTS above, which is about what a browser puts in an Origin:
# 127.0.0.0/8 is all loopback, and an operator may well bind 127.0.0.2.
_LOOPBACK_NAMES = frozenset({"localhost"})

# Flags that name a listening socket this cannot reason about as an address.
_OPAQUE_BIND_FLAGS = ("--uds", "--fd")


class Bind(NamedTuple):
    """Where the server is listening, and how confident we are about it.

    `source` is part of the value on purpose. "unknown" is a real answer and
    it must be able to travel: adopting a guessed bind would build an origin
    allowlist for a port nothing is listening on and lock the operator out
    of their own dashboard without a word.
    """

    host: str
    port: int
    scheme: str
    source: str


def is_loopback(host: Optional[str]) -> bool:
    """Does binding here mean "only this machine can reach it"?"""
    if not host:
        return False
    name = host.strip().strip("[]").lower()
    if name in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _flag(argv: Sequence[str], name: str) -> Optional[str]:
    """`--name value` or `--name=value`; the last occurrence wins, as click's
    own parsing does."""
    found = None
    for i, arg in enumerate(argv):
        if arg == name and i + 1 < len(argv):
            found = argv[i + 1]
        elif arg.startswith(f"{name}="):
            found = arg[len(name) + 1:]
    return found


def detect_bind(argv: Sequence[str] | None = None,
                environ=None) -> Bind:
    """The address this process is listening on, as well as it can be known.

    The environment first — `server.main()` records its parsed arguments
    there, and an operator behind a launcher this cannot read can set the
    same variables by hand. Then the command line, which covers both
    `python -m jarvis --host ...` and `uvicorn jarvis.server:app --host ...`
    because both spell it the same way. Then the defaults of whichever
    launcher this looks like.
    """
    argv = list(sys.argv if argv is None else argv)
    lookup = env_names.read if environ is None else (lambda name: environ.get(name) or "")

    launcher = (argv[0] if argv else "").rsplit("/", 1)[-1].lower()
    uvicorn_cli = launcher.startswith("uvicorn")
    default_host = UVICORN_DEFAULT_HOST if uvicorn_cli else JARVIS_DEFAULT_HOST
    default_port = UVICORN_DEFAULT_PORT if uvicorn_cli else JARVIS_DEFAULT_PORT

    env_host = lookup("JARVIS_BIND_HOST").strip()
    env_port = lookup("JARVIS_PORT").strip()
    env_scheme = lookup("JARVIS_SCHEME").strip()

    argv_host = _flag(argv, "--host")
    argv_port = _flag(argv, "--port")
    ssl_flagged = any(a == f or a.startswith(f"{f}=") for a in argv
                      for f in ("--ssl-keyfile", "--ssl-certfile", "--ssl"))

    host = env_host or argv_host or default_host
    scheme = env_scheme or ("https" if ssl_flagged else "http")

    port = default_port
    # First that parses wins, in the same order as the host: environment,
    # then command line, then the launcher's default.
    for candidate in (env_port, argv_port):
        if not candidate:
            continue
        try:
            port = int(candidate)
            break
        except (TypeError, ValueError):
            log.warning("ignoring a port that is not a number: %r", candidate)

    if env_host or env_port:
        source = "environment"
    elif any(a == f or a.startswith(f"{f}=") for a in argv
             for f in _OPAQUE_BIND_FLAGS):
        # A unix socket or an inherited fd. Not an address, and pretending
        # otherwise would build the wrong allowlist in silence.
        source = "unknown"
    elif argv_host or argv_port:
        source = "command line"
    elif uvicorn_cli:
        source = "uvicorn default"
    else:
        source = "default"

    return Bind(host, port, scheme, source)


def adopt_bind(bind: Bind) -> None:
    """Publish a detected bind so the allowlists and the MCP URL see it.

    `setdefault`, never overwrite: `server.main()` writes these before
    uvicorn even starts and it is the one launcher that knows for certain.
    A bind whose source is "unknown" is not published at all — the existing
    defaults are a better guess than a wrong certainty.
    """
    if bind.source == "unknown":
        return
    env_names.publish("JARVIS_BIND_HOST", bind.host, only_if_unset=True)
    env_names.publish("JARVIS_PORT", str(bind.port), only_if_unset=True)
    env_names.publish("JARVIS_SCHEME", bind.scheme, only_if_unset=True)


def exposure_warning(bind: Bind) -> list[str]:
    """What to tell the operator, or [] when there is nothing to tell.

    Everything on this surface acts with the user's full authority:
    `/api/runs` spawns `claude --dangerously-skip-permissions`,
    `/api/sessions` reads every conversation on the machine. The Origin
    check makes those safe from a hostile *page*, but an Origin header is
    only unforgeable when a browser sets it — anything speaking raw HTTP can
    claim to be the dashboard. The tool token is the answer for a local
    client; there is no answer for a LAN client except not being on the LAN.
    """
    if bind.source == "unknown":
        return [
            "! JARVIS could not work out what address it is listening on",
            "  from how it was launched, so its own origin and Host checks",
            "  are using defaults that may be wrong — the browser may be",
            "  refused. Start it with python -m jarvis, which serves the",
            "  address and port chosen in Settings, Server.",
        ]
    if is_loopback(bind.host):
        return []
    return [
        f"! Bound to {bind.host}, not loopback. Anything that can",
        "  reach this port can read every conversation on this",
        "  machine; only the tool token stands in front of the",
        "  endpoints that act. Bind 127.0.0.1 unless you mean it —",
        "  and if you do, add the address you will open the page at",
        "  to Settings, Server, Allowed origins, or the browser will",
        "  be refused too.",
    ]


def api_port() -> int:
    """The port this server is actually bound to, per main()."""
    try:
        return int(env_names.read("JARVIS_PORT") or DEFAULT_API_PORT)
    except ValueError:
        return DEFAULT_API_PORT


def _extra_origins() -> list[str]:
    """Settings, Server: the extra origins he named (`allowed_origins`)."""
    from jarvis import settings_service
    return list(settings_service.value("allowed_origins"))


def allowed_origins() -> frozenset[str]:
    """The origins JARVIS serves its own pages from — and nothing else.

    Recomputed per call rather than cached: the port is only known once
    main() has parsed its arguments, and the test suite moves it.
    """
    ports = {api_port(), *DEV_SERVER_PORTS}
    origins = {
        f"{scheme}://{host}:{port}"
        for scheme in ("http", "https")
        for host in LOOPBACK_HOSTS
        for port in ports
    }
    origins.update(_extra_origins())
    return frozenset(origins)


def origin_allowed(origin: Optional[str]) -> bool:
    """Exact match only.

    Never a prefix or suffix test: `http://localhost:5173.evil.example` and
    `http://localhost:51730` both start with an allowed origin, and `null`
    (what a sandboxed iframe or a file:// page sends) is not this machine.
    """
    if not origin:
        return False
    return origin in allowed_origins()


def allowed_hosts() -> frozenset[str]:
    """Host names an operator has said this server answers to.

    The bind host counts: `python -m jarvis --host jarvis.example.com` is
    the operator saying that name IS this server, and the brain's own MCP
    child dials whatever main() was given. Every other dotted name has to be
    named in Settings, Server, Allowed origins.
    """
    hosts = set()
    bind = env_names.read("JARVIS_BIND_HOST").strip().strip("[]").lower()
    if bind:
        hosts.add(bind)
    for origin in _extra_origins():
        try:
            name = urlsplit(origin).hostname
        except ValueError:
            continue
        if name:
            hosts.add(name.lower())
    return frozenset(hosts)


def host_allowed(host_header: Optional[str]) -> bool:
    """Refuse a `Host` that names a domain. This is the rebinding check.

    The reads — /api/sessions, /api/specs/doc — cannot be gated on Origin,
    because a same-origin GET from fetch does not send one. What stops a
    hostile page reading them is that JARVIS answers with no CORS headers.
    DNS rebinding goes around that: evil.example resolves to 127.0.0.1, the
    browser sends `Host: evil.example`, and the page and the response now
    share an origin, so no CORS is needed at all.

    The Host header is the only evidence that this happened, and it is
    enough. A rebinding attack has to name a domain it controls in public
    DNS, and a public domain has a dot in it. An address literal is not a
    name and has nothing to rebind; a single-label host (`localhost`, a
    machine name, `testserver`) cannot be a public domain. Anything dotted
    has to be declared in Settings' Allowed origins — which an operator
    reaching JARVIS at a .local or tailscale name has already had to set for
    the Origin check anyway.
    """
    if not host_header:
        return True                    # HTTP/1.0, and some local clients
    try:
        hostname = urlsplit(f"//{host_header}").hostname or ""
    except ValueError:
        return False
    if not hostname:
        return False
    hostname = hostname.lower()
    if hostname in allowed_hosts():
        return True
    try:
        ipaddress.ip_address(hostname.strip("[]"))
        return True
    except ValueError:
        pass
    return "." not in hostname


def bearer(header_value: Optional[str]) -> Optional[str]:
    """The token out of an `Authorization: Bearer <token>` header."""
    if not header_value or len(header_value) < 8:
        return None
    if header_value[:7].lower() != "bearer ":
        return None
    return header_value[7:].strip() or None


def token_matches(supplied: Optional[str]) -> bool:
    """Constant-time compare against the per-install tool token.

    The token file is only touched when a caller actually offered one, so
    the common path — a browser with a good origin — does no disk I/O.
    """
    if not supplied:
        return False
    try:
        expected = data_paths.ensure_tool_token()
    except Exception as e:                                   # pragma: no cover
        log.error(f"could not read the tool token: {e}")
        return False
    try:
        return secrets.compare_digest(supplied.encode("utf-8", "ignore"),
                                      expected.encode("utf-8"))
    except (TypeError, ValueError):                          # pragma: no cover
        return False


# How a request got past the gate, kept in its ASGI scope under ADMITTED:
# a page JARVIS serves, the tool token, or an onboarded agent's signature
# (whose principal is kept under PRINCIPAL).
ADMITTED = "jarvis.admitted"
BY_ORIGIN, BY_TOKEN, BY_AGENT_KEY = "origin", "token", "agent_key"
# An old access key, accepted only while the cut-over guard waits
# (legacy_access.py); its label is kept under LEGACY_LABEL.
BY_ACCESS_KEY = "access_key"
LEGACY_LABEL = "jarvis.access_key_label"
PRINCIPAL = "jarvis.principal"
# The fingerprint of the key a signed request checked for, onboarded or not.
SIGNED_KEY = "jarvis.signed_key"
# The one route open with no credential: a new agent submitting its key.
SUBMIT_PATH = "/api/agent-keys"
# The one state-changing route a key JARVIS holds but has not onboarded may
# reach: a message to Tim, which holds what it sends, a package it carries
# included (server._unrecognised_key).
HOLDING_PATH = "/api/messages"
# The most of a signed request's body the gate reads to check its digest: a
# message carrying the largest package (messaging_wire.FILE_MAX_BYTES, 25
# MB) in base64, with room for its words.
SIGNED_BODY_MAX = 34 * 1024 * 1024
# Told of a state-changing request refused because its key is not an
# onboarded agent's (agent_auth.Checked, method, path, query, body), off
# the event loop, so the server can hold it and tell Tim. Never allowed to
# fail the refusal.
on_unrecognised = None


# Told (no arguments, on the event loop, never allowed to fail the request)
# when a page JARVIS serves reaches it: a WebSocket or a state-changing
# request admitted by its Origin and carrying no Authorization, so never the
# tool token or an agent's key. What confirms a start setup on trial
# (start_settings, server._page_reached).
on_page_reached = None


def _note_page(scope: dict) -> None:
    hook = on_page_reached
    if hook is None or scope.get(ADMITTED) != BY_ORIGIN or _header(scope, b"authorization"):
        return
    try:
        hook()
    except Exception:                                       # pragma: no cover
        log.warning("the page's arrival was not noted", exc_info=True)


def admission(origin: Optional[str], authorization: Optional[str]) -> Optional[str]:
    """How an unsigned request is admitted (BY_ORIGIN, BY_TOKEN), or None.
    A signed one is judged by `_signed`, an old access key by
    `scope_authorized`."""
    if origin_allowed(origin):
        return BY_ORIGIN
    if token_matches(bearer(authorization)):
        return BY_TOKEN
    return None


def request_authorized(origin: Optional[str], authorization: Optional[str]) -> bool:
    return admission(origin, authorization) is not None


def admitted_by_agent(scope: dict) -> bool:
    """The request came in on an agent's own key (or, while the cut-over
    guard waits, an old access key): what it may reach is its rights'
    routes, and never a person's yes."""
    return scope.get(ADMITTED) in (BY_AGENT_KEY, BY_ACCESS_KEY)


def access_key_label(scope: dict) -> Optional[str]:
    """The label of the old access key the request came in on, or None."""
    return scope.get(LEGACY_LABEL) if scope.get(ADMITTED) == BY_ACCESS_KEY else None


def _header(scope: dict, name: bytes) -> Optional[str]:
    for key, value in scope.get("headers") or ():
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def scope_authorized(scope: dict) -> bool:
    """Whether the request may pass; how it was admitted is written into
    the scope (ADMITTED) for the routes that care. A signed request was
    judged by the gate already (`_signed`), and is not judged again."""
    if scope.get(ADMITTED) == BY_AGENT_KEY:
        return True
    scope[ADMITTED] = admission(_header(scope, b"origin"), _header(scope, b"authorization"))
    if scope[ADMITTED] is None:
        from jarvis import legacy_access
        label = legacy_access.admit(
            bearer(_header(scope, b"authorization")),
            agent_rights.WEBSOCKET if scope.get("type") == "websocket"
            else scope.get("method", "").upper(), scope.get("path", ""))
        if label is not None:
            scope[ADMITTED], scope[LEGACY_LABEL] = BY_ACCESS_KEY, label
    return scope[ADMITTED] is not None



def principal(scope: dict) -> Optional[str]:
    """The onboarded agent (or work-item key) a signed request came in as,
    or None when it came in another way."""
    return scope.get(PRINCIPAL) if scope.get(ADMITTED) == BY_AGENT_KEY else None


async def _whole_body(receive):
    """(the body, a receive that gives it again) or (None, receive) when it
    is over SIGNED_BODY_MAX."""
    chunks, size, more = [], 0, True
    while more:
        message = await receive()
        if message.get("type") != "http.request":
            return b"".join(chunks), receive
        chunk = message.get("body") or b""
        size += len(chunk)
        if size > SIGNED_BODY_MAX:
            return None, receive
        chunks.append(chunk)
        more = bool(message.get("more_body"))
    body, given = b"".join(chunks), False

    async def replay():
        nonlocal given
        if not given:
            given = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()
    return body, replay


async def _signed(scope: dict, receive):
    """Judge a signed request: (receive to pass on, None) when it may go on,
    or (receive, (status, why)) when it is refused. Writes ADMITTED,
    PRINCIPAL and SIGNED_KEY into the scope."""
    from jarvis import agent_auth
    websocket = scope.get("type") == "websocket"
    method = "GET" if websocket else scope.get("method", "").upper()
    body = b""
    if not websocket:
        body, receive = await _whole_body(receive)
        if body is None:
            return receive, (413, "That signed request is larger than JARVIS reads.")
    path = scope.get("path", "")
    query = (scope.get("query_string") or b"").decode("latin-1")
    checked = await asyncio.to_thread(agent_auth.check, _header(scope, b"authorization"),
                                      method, path, query, _header(scope, b"host") or "", body)
    if checked.unavailable:
        return receive, (503, checked.refused)  # the keys not read yet: never "not held"
    scope[SIGNED_KEY] = checked.key.fingerprint if checked.key else None
    judged = agent_rights.WEBSOCKET if websocket else method
    changes = websocket or method in MUTATING_METHODS
    if checked.principal:
        scope[ADMITTED], scope[PRINCIPAL] = BY_AGENT_KEY, checked.principal
        if not changes or await asyncio.to_thread(agent_rights.allows, checked.principal,
                                                  judged, path, query):
            return receive, None
        return receive, (403, "Refused: this agent's rights do not cover that request.")
    if not changes and checked.key is not None:
        return receive, None            # a read, by a key JARVIS holds: the route judges it
    if checked.key is not None and method == "POST" and path == HOLDING_PATH:
        # A message from a key JARVIS holds but has not onboarded goes on to
        # the message route, which holds it (and any package it carries, by
        # that package's own signature) and tells Tim.
        return receive, None
    if changes and on_unrecognised is not None:
        try:
            await asyncio.to_thread(on_unrecognised, checked, method, path, query, body)
        except Exception:
            log.warning("an unrecognised key's request was not recorded", exc_info=True)
    return receive, (403, f"Refused: {checked.refused}")


class OriginGuard:
    """One gate in front of everything, rather than a check per route.

    A raw ASGI middleware and not `@app.middleware("http")` on purpose:
    BaseHTTPMiddleware passes WebSocket scopes straight through, and the
    WebSockets are where the worst of it was. Sitting above the router also
    means a route added later is covered the day it is written, instead of
    the day somebody remembers.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        # Wrapped before anything else so the refusals written below carry
        # the headers too — they never reach the router, so a middleware
        # further in could not have added them.
        if kind == "http":
            send = self._with_security_headers(send, scope.get("path") or "")
        # The Host check covers every method, reads included: it is the only
        # evidence of a DNS rebind, which is how a page makes a loopback GET
        # same-origin and so needs no CORS from us at all.
        if kind in ("http", "websocket") and not host_allowed(
                _header(scope, b"host")):
            self._log_refusal(scope, f"{kind} (host)")
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await JSONResponse(
                    status_code=403,
                    content={"error": "Refused: that Host is not one JARVIS "
                                      "answers to."})(scope, receive, send)
            return
        if kind in ("http", "websocket") and agent_keys.is_signed(
                _header(scope, b"authorization")):
            # While the records open or move, the records gate's answer
            # (503, the reason) comes before the signature is checked: the
            # keys are records, so until they are open no key is "not held".
            from jarvis import records_move
            moving = records_move.held(scope)
            if moving is not None:
                await records_move.answer(moving, scope, receive, send)
                return
            receive, refused = await _signed(scope, receive)
            if refused is not None:
                self._log_refusal(scope, f"{kind} (signature)")
                if kind == "websocket":
                    await send({"type": "websocket.close",
                                "code": 1013 if refused[0] == 503 else 1008})
                else:
                    await JSONResponse(status_code=refused[0],
                                       content={"error": refused[1]})(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        if kind == "http" and scope.get("method", "").upper() == "POST" and \
                scope.get("path") == SUBMIT_PATH:
            # A new agent's key: recorded as pending, trusted for nothing.
            await self.app(scope, receive, send)
            return
        if kind == "websocket":
            if not scope_authorized(scope):
                self._log_refusal(scope, "websocket")
                # Closing before `accept` is how ASGI says "no": uvicorn
                # turns it into an HTTP 403 and the socket never opens.
                await send({"type": "websocket.close", "code": 1008})
                return
            _note_page(scope)
        elif kind == "http" and scope.get("method", "").upper() in MUTATING_METHODS:
            if not scope_authorized(scope):
                self._log_refusal(scope, scope.get("method", "?"))
                response = JSONResponse(
                    status_code=403,
                    content={"error": "Refused: this request did not come "
                                      "from a page JARVIS serves, and "
                                      "carried no tool token or agent's "
                                      "signature that covers it."})
                await response(scope, receive, send)
                return
            _note_page(scope)
        await self.app(scope, receive, send)

    @staticmethod
    def _with_security_headers(send, path: str = ""):
        """Add SECURITY_HEADERS (PACKAGE_PAGE_HEADERS for a page package's
        file, BUNDLE_PREVIEW_HEADERS for a bundle's static preview) to the
        response start message.

        A raw ASGI wrapper rather than a `BaseHTTPMiddleware` on top,
        because BaseHTTPMiddleware would buffer every streamed response
        (`/ws` aside, the run event feed and static files both stream) and
        because this guard already has to be raw ASGI to see WebSockets.

        Only `http.response.start` is touched; body chunks and the
        WebSocket message types pass through untouched.
        """
        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                message = dict(message)
                message["headers"] = apply_security_headers(
                    message.get("headers"), path)
            await send(message)

        return send_wrapper

    @staticmethod
    def _log_refusal(scope: dict, what: str) -> None:
        log.warning("refused %s %s from origin %r",
                    what, scope.get("path", "?"),
                    _header(scope, b"origin") or "<none>")
