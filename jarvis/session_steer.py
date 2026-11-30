"""Post a message into a running Claude Code session.

The wire format is one JSON line on the session's inbox Unix socket. It carries
PEER authority, not the user's: the session receives it as a new turn (or
queues it between tool calls if busy), but it cannot dismiss a permission
prompt or a modal dialog. On this machine those are the two `waitingFor`
reasons that actually occur, so the caller must check before promising a fix.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from jarvis import env_names

SENT = "sent"          # the bytes left over the socket — NOT that the target
                        # session accepted or even received them; no reply is
                        # ever read back to confirm that
NOT_LIVE = "not_live"
REFUSED = "refused"
FAILED = "failed"


def failed(reason: str) -> str:
    """`failed` with the reason the channel gave, as it is recorded in a
    message's `failure`: "failed: <reason>". Callers still compare against
    the plain outcomes; `outcome_code` reads one back."""
    reason = " ".join((reason or "").split())[:300]
    return f"{FAILED}: {reason}" if reason else FAILED


def outcome_code(outcome: str | None) -> str | None:
    """The outcome without any reason `failed` carries."""
    return outcome.split(":", 1)[0] if outcome else outcome

# The first line of every message JARVIS sends into a session, whichever
# provider runs it. Without it the session saw only "another Claude session",
# answered by messaging whichever session it guessed, and once recorded an
# approval as coming from a session that had never written to it. The answer
# belongs in its own transcript, where JARVIS reads it.
STEER_SIGNATURE = (
    "[From JARVIS, relaying the current user. Answer by ending your turn with your "
    "full reply; JARVIS reads it from your transcript and tells the user. "
    "Do not send your answer to another session.]\n\n")

LEGACY_STEER_SIGNATURES = (
    "[From JARVIS, Tim's voice assistant, relaying Tim. Answer by ending your "
    "turn with your full reply; JARVIS reads it from your transcript and "
    "tells Tim. Do not send your answer to another session.]\n\n",
)
STEER_SIGNATURES = (STEER_SIGNATURE, *LEGACY_STEER_SIGNATURES)


def message_body(text: str) -> str:
    """Return the user's words for matching the message in a transcript."""
    for signature in STEER_SIGNATURES:
        if text.startswith(signature):
            return text[len(signature):].strip()
    return text.strip()


# Claude Code's inbox takes a message's place in its own queue from this
# field (its inbox handler reads `priority`, defaulting to "next": taken in
# between two tool calls of the turn under way). "now" preempts that turn:
# the session stops what it is doing and takes the message at once. Read
# from Claude Code 2.1.309's inbox handler.
INTERRUPT_PRIORITY = "now"

# On Windows, Claude Code's inbox (its `messagingSocketPath`) is a local named
# pipe, \\.\pipe\LOCAL\cc-msg-<hex>, not a Unix socket file. Asking whether
# one exists opens it: os.stat connects as a client and takes one of the
# pipe's instances, and fails with WinError 231 ("All pipe instances are
# busy") when they are all taken (measured: a busy pipe made the whole Claude
# roster unreadable for that poll). So a pipe is recognised by its spelling
# alone and never probed while the roster is read: whether the session is
# alive is the roster's process check. Only a send opens it
# (`_post_to_pipe`), waiting its turn for a free instance with
# WaitNamedPipeW rather than failing at once on a busy one.
PIPE_BUSY = "Claude Code's inbox pipe stayed busy"

# Win32 error codes the pipe client meets.
_ERROR_FILE_NOT_FOUND = 2
_ERROR_SEM_TIMEOUT = 121
_ERROR_PIPE_BUSY = 231


def is_windows_pipe(path: str | None) -> bool:
    """Whether `path` names a local Windows named pipe (\\\\.\\pipe\\... or
    //./pipe/...), by its spelling alone: nothing is opened or checked."""
    if not path:
        return False
    return path.replace("/", "\\").lower().startswith("\\\\.\\pipe\\")


def inbox_available(socket_path: str | None) -> bool:
    """Whether there is an inbox to deliver to at `socket_path`: a Unix socket
    file that exists, or a Windows named pipe, taken by its spelling alone
    (see above; never opened here)."""
    if not socket_path:
        return False
    if is_windows_pipe(socket_path):
        return os.name == "nt"
    return Path(socket_path).exists()


def _post_to_pipe(pipe_path: str, payload: bytes, timeout: float) -> str:
    """Write `payload` to a Windows named pipe as one client: `sent`,
    `not_live` (no such pipe: the session has gone) or `failed` with why.
    A busy pipe is waited for up to `timeout` (WaitNamedPipeW), never
    retried in a loop."""
    import ctypes
    path = pipe_path.replace("/", "\\")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    wait = kernel32.WaitNamedPipeW
    wait.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    wait.restype = ctypes.c_int
    deadline_ms = max(1, int(timeout * 1000))
    for _ in range(2):   # a free instance can be taken between wait and open
        if not wait(path, deadline_ms):
            err = ctypes.get_last_error()
            if err == _ERROR_FILE_NOT_FOUND:
                return NOT_LIVE
            if err == _ERROR_SEM_TIMEOUT:
                return failed(PIPE_BUSY)
            return failed(f"the inbox pipe could not be reached: WinError {err}")
        try:
            with open(path, "wb", buffering=0) as pipe:
                pipe.write(payload)
            return SENT
        except FileNotFoundError:
            return NOT_LIVE
        except OSError as e:
            if getattr(e, "winerror", None) == _ERROR_PIPE_BUSY:
                continue
            return failed(f"the inbox pipe did not take the message: {e}")
    return failed(PIPE_BUSY)


def post_to_session(socket_path: str | None, prompt: str,
                    timeout: float = 5.0, interrupt: bool = False) -> str:
    """Deliver one prompt. Returns `sent`, `not_live`, `refused`, or `failed`.

    A missing socket file and a stale one left by a dead process are both
    `not_live`: from the user's point of view there is nothing to talk to.
    A Windows named pipe gets the same lines through `_post_to_pipe`.
    """
    if not prompt or not prompt.strip():
        return REFUSED
    if not inbox_available(socket_path):
        return NOT_LIVE

    lines = []
    # What is actually known about this token, recorded so nobody "fixes" it
    # into something it cannot be: it is optional on macOS (the target may
    # require none at all); we can only ever send OUR OWN — there is no way
    # to look up another process's; tokens observably differ between
    # sessions (3 distinct values seen across 7 live sessions on one
    # machine, and a server started from a plain terminal has none). If the
    # target validates a token and ours does not match — or it has none and
    # we send one — the send below can fail silently from our side: a
    # successful `sendall` proves the bytes left this process, not that the
    # target accepted them. See the SENT docstring above and the wording at
    # the call site in server.py's `_perform_staged_steers`.
    token = env_names.read("CLAUDE_CODE_MESSAGING_TOKEN")
    if token:
        lines.append(json.dumps({"type": "auth", "token": token}))
    line = {"type": "user", "message": {"role": "user", "content": prompt.strip()}}
    if interrupt:
        line["priority"] = INTERRUPT_PRIORITY
    lines.append(json.dumps(line))
    payload = ("\n".join(lines) + "\n").encode()

    if is_windows_pipe(socket_path):
        return _post_to_pipe(socket_path, payload, timeout)

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(socket_path)
    except (ConnectionRefusedError, FileNotFoundError):
        return NOT_LIVE           # a stale .sock from a process that has gone
    except OSError as e:
        return failed(f"the inbox socket refused the connection: {e}")
    try:
        sock.sendall(payload)
    except OSError as e:
        return failed(f"the inbox socket did not take the message: {e}")
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return SENT
