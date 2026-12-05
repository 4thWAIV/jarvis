#!/usr/bin/env python3
"""One role's tools: a stdio MCP server a role session runs (roles.py).

Built on the brain's own server (jarvis_mcp.py) and offering only the
role's tools (`roles.Role.tools`), never a sending command. A GitHub lookup
of retrieval's (`role_lookups.py`) runs here, one fixed `gh` call, and so
do a file tool (`role_files.py`), read only inside the folders given with
`--read` (the run folder first), a tagged evidence tool
(`evidence_tiers.py`, over `--evidence` within the role's `--share`; a
labelled file a file tool reads comes back tagged), the sending session's
transcript (`sender_transcript.py`, over the same `--evidence`), and the
author's batch search
(`role_search.py`, several searches at once on the engine); every
other call goes over JARVIS's own tool channel (`POST /internal/tool`, the tool token: the
role acts as JARVIS) naming the role, and the server answers it only for a
tool that role has, as a call that is not his turn: no acting tool, no
taint on the brain's turn (server.internal_tool). With `--log`, every call
is appended to the run's search log as it is answered (research_log.py:
workflow.yaml research log_searches).

    python -m jarvis.role_mcp --role <role> [--log <run folder>/research-log.jsonl]
                              [--read <folder> ...] [--show <name> ...]
                              [--evidence <folder>] [--share <state> ...]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import (evidence_tiers, jarvis_mcp, research_log, role_files,  # noqa: E402
                    role_lookups, role_search, roles, schema_check, sender_transcript)

ROLE = ""
LOG: Path | None = None
# The tagged evidence tools (evidence_tiers.py), over the package's evidence
# (`--evidence`) and the role's share of what Tim knows (`--share`).
EVIDENCE = evidence_tiers.Tools()
FILES = role_files.Files([], evidence=EVIDENCE)
# The sending session's whole transcript in the same evidence, by turn.
TRANSCRIPT = sender_transcript.Transcript()
# The file the session writes each turn's form to, for a long-lived Claude
# role that answers through ANSWER_TOOL (None: this server has no answer
# tool, as for a Codex role).
ANSWER_FORM: Path | None = None

ANSWER_SPEC = {
    "name": roles.ANSWER_TOOL,
    "description": ("Give your answer to this turn. Call it once, with the answer itself as "
                    "the input, in the form the message gave. It is checked against that "
                    "form; if it is refused, call it again with the problems put right. "
                    "After it is accepted, end your turn without more words."),
    "inputSchema": {"type": "object", "additionalProperties": True},
}


def answered(arguments: dict) -> tuple[bool, str]:
    """The answer tool's call checked against this turn's form (the file the
    session wrote before it sent the turn): accepted, or the problems."""
    try:
        form = json.loads(ANSWER_FORM.read_text(encoding="utf-8")) if ANSWER_FORM else {}
    except (OSError, ValueError):
        form = {}
    found = schema_check.problems(arguments, form) if isinstance(form, dict) else []
    if found:
        return False, ("Not accepted: it does not match the form given. "
                       + "; ".join(found[:20]) + ". Call this tool again with these put right.")
    return True, "Recorded. End your turn now; write nothing more."


def tool_specs(role: str) -> list[dict]:
    """The brain's own specs of exactly this role's tools."""
    wanted = set(roles.role(role).tools)
    return ([ANSWER_SPEC] if ANSWER_FORM is not None else []) + ([s for s in jarvis_mcp.TOOL_SPECS if s["name"] in wanted]
            + [l.spec for name, l in role_lookups.LOOKUPS.items() if name in wanted]
            + [s for s in role_files.SPECS if s["name"] in wanted]
            + [s for s in role_search.SPECS if s["name"] in wanted]
            + [s for s in evidence_tiers.SPECS if s["name"] in wanted]
            + [s for s in sender_transcript.SPECS if s["name"] in wanted])


def _answer(tool: str, arguments: dict) -> tuple[bool, str, dict | None]:
    if tool == roles.ANSWER_TOOL and ANSWER_FORM is not None:
        ok, text = answered(arguments)
        return ok, text, None
    if not roles.allows(ROLE, tool):
        return False, f"The {ROLE} role has no tool called {tool!r}.", None
    if tool in role_lookups.LOOKUPS:
        ok, text = role_lookups.call(tool, arguments)
        return ok, text, None
    if tool in role_files.NAMES:
        ok, text = role_files.call(FILES, tool, arguments)
        return ok, text, None
    if tool in role_search.NAMES:
        ok, text = role_search.call(arguments)
        return ok, text, None
    if tool in evidence_tiers.NAMES:
        ok, text = evidence_tiers.call(EVIDENCE, tool, arguments)
        return ok, text, None
    if tool in sender_transcript.NAMES:
        ok, text = sender_transcript.call(TRANSCRIPT, tool, arguments)
        return ok, text, None
    return jarvis_mcp._forward(tool, arguments, role=ROLE)


def call(tool: str, arguments: dict) -> tuple[bool, str, dict | None]:
    began = time.monotonic()
    ok, text, image = _answer(tool, arguments)
    if LOG is not None:
        research_log.record(LOG, ROLE, tool, arguments, ok, text, seconds=time.monotonic() - began)
    return ok, text, image


def handle(msg: dict) -> dict | None:
    return jarvis_mcp.handle(msg, tools=tool_specs(ROLE), call=call,
                             server_name=roles.SERVER_NAME)


def server_url() -> str:
    """JARVIS's address a role's calls go to: the one it recorded, else this
    process's own (the server itself)."""
    from jarvis import server_address
    running = server_address.running()
    return running.url if running else server_address.own().url


def replay(role: str, tool: str, arguments: dict) -> tuple[bool, str]:
    """One call a role made, made again now in this process as its server
    made it (a GitHub lookup here, any other tool over JARVIS's tool
    channel naming the role): (ok, its answer). For a call kept as a
    unit's input, whose answer now says whether the unit's output stands
    (package_gather's retrieval lookups)."""
    from jarvis import data_paths
    if not roles.allows(role, tool):
        return False, f"The {role} role has no tool called {tool!r}."
    if tool in role_lookups.LOOKUPS:
        return role_lookups.call(tool, arguments)
    try:
        token = data_paths.tool_token_path().read_text().strip()
    except OSError:
        token = ""
    ok, text, _ = jarvis_mcp._forward(tool, arguments, role=role,
                                      endpoint=f"{server_url()}/internal/tool", token=token)
    return ok, text


def entry(role: str, log: Path | None = None, folders: tuple[Path, ...] = (),
          shown: tuple[str, ...] | None = None, answer_form: Path | None = None, *,
          evidence: Path | None = None, share: tuple[str, ...] | None = None) -> dict:
    """This server for one role, as an MCP configuration names it: the
    brain's own server's way in (its URL and token file), this role, the
    run's search log it appends to (`log`), the folders its file tools
    read (`folders`, the run folder first) and the names it sees in the run
    folder (`shown`; None, everything there), and the file a turn's form is
    written to when the role answers through its answer tool
    (`answer_form`), and the package's evidence its tagged tools read
    (`evidence`) with the role's share of it (`share`; None, all of it).
    The server's address is the
    one it recorded, else this process's own (the server itself)."""
    from jarvis import data_paths
    url = server_url()
    return {"command": sys.executable,
            "args": ["-P", "-m", "jarvis.role_mcp", "--role", role,
                     *(["--log", str(log)] if log is not None else []),
                     *(["--answer-form", str(answer_form)] if answer_form is not None else []),
                     *[arg for folder in folders for arg in ("--read", str(folder))],
                     *(["--evidence", str(evidence)] if evidence is not None else []),
                     *[arg for state in share or () for arg in ("--share", state)],
                     *([arg for name in shown for arg in ("--show", name)] or ["--show-none"]
                       if shown is not None else [])],
            "env": {"PYTHONPATH": str(data_paths.PACKAGE_DIR.parent),
                    "JARVIS_TOOL_URL": f"{url}/internal/tool",
                    "JARVIS_TOOL_TOKEN_FILE": str(data_paths.tool_token_path())}}


def main(argv: list[str] | None = None) -> None:
    global ROLE, LOG, ANSWER_FORM
    parser = argparse.ArgumentParser(prog="python -m jarvis.role_mcp")
    parser.add_argument("--role", required=True, choices=sorted(roles.ROLES))
    parser.add_argument("--log", type=Path)
    parser.add_argument("--read", type=Path, action="append", default=[])
    parser.add_argument("--show", action="append", default=None)
    parser.add_argument("--show-none", action="store_true")
    parser.add_argument("--answer-form", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--share", action="append", default=None)
    args = parser.parse_args(argv)
    ROLE, LOG, ANSWER_FORM = args.role, args.log, args.answer_form
    shown = () if args.show_none else (tuple(args.show) if args.show is not None else None)
    tagged = evidence_tiers.Tools(args.evidence, tuple(args.share) if args.share else None)
    EVIDENCE.folder, EVIDENCE.states = tagged.folder, tagged.states
    TRANSCRIPT.folder, TRANSCRIPT.states = tagged.folder, tagged.states
    files = role_files.Files(args.read, shown)
    FILES.folders, FILES.shown = files.folders, files.shown
    jarvis_mcp.main(handle)


if __name__ == "__main__":
    main()
