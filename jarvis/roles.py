"""
roles.py — each role of a package's making: its effort, its engines.json
entry (whose brain and level Settings choose, engine_choice.py), how long
it lives, and what it is released to.

Every value here is the design's (sessions.yaml effort_v1
and launch_v1, participants.md, workflow.yaml swarm tools and
tim_knowledge), approved by Tim on 2026-11-18 and 2026-11-19. A role is
launched the way the main brains are (no more setup than theirs, his word
2026-11-19): on JARVIS's own settings on both brains, locked down and
released to exactly its `Release` (his word, 2026-11-20), its own tool
server holding only its tools, never a sending command (message,
work_report, package_start), and no role a shell.

Imported by the role's tool server (role_mcp.py, a child process), so it
imports nothing heavier than agent_rights.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from jarvis import agent_rights, role_lookups

ONE_SHOT = "one_shot"           # one item in, one answer out, nothing kept
LONG_LIVED = "long_lived"       # keeps its session and is resumed with it

# The research tools: the research right's (agent_rights.TOOLS), the
# brain's own past conversations among them (workflow.yaml research
# tools_to_add_to_research_right).
RESEARCH_TOOLS: tuple[str, ...] = tuple(agent_rights.TOOLS["research"])

# The package's evidence search (workflow.yaml gather scoped_search).
EVIDENCE_SEARCH: tuple[str, ...] = ("knowledge_search",)

# What retrieval may search to find what a reference names: JARVIS's read
# tools for Work items, packages, messages, workflows and runs (sessions.yaml
# RetrievalSession chat_role).
RETRIEVAL_TOOLS: tuple[str, ...] = (
    "work_status", "work_detail", "package_inbox", "list_packages", "messages_to_him",
    "workflow_status", "run_status")

# A role that reads files reads them with these, on its own tool server
# (role_files.py: read only, inside its run folder and the folders its run
# gives it), the same on both brains: on Claude in place of the built-in
# Read, Grep and Glob, on Codex in place of its shell (Tim, 2026-11-20:
# roles get only the MCP tools they need, written by us, never exec or a
# shell, never exclusive to one brain).
FILE_READ_TOOLS: tuple[str, ...] = ("list_package_files", "read_package_file", "search_package_files")

# Every swarm participant reads the package's evidence through one tagged
# interface (construction-drafts.md "The author's material in tiers,
# ordered by source", Tim 2026-12-02; evidence_tiers.py): the map, the items
# by tier, file, question or label in source order, a search and what is
# around an item, each item with its tier, labels, scores and state, on its
# own tool server, read only, within its share of what Tim knows.
EVIDENCE_TOOLS: tuple[str, ...] = ("evidence_overview", "evidence_items", "evidence_search",
                                   "evidence_around")

# The sending session's whole transcript (sender_transcript.py, the owner's
# design of 2026-12-03): found in by words, turn number or time, and read
# turns N to M a page at a time, on its own tool server, read only; the
# transcript is never marked whole, so this is how the author and the swarm
# read past what the gather step's presearch found in it.
TRANSCRIPT_TOOLS: tuple[str, ...] = ("find_in_sender_transcript", "read_sender_transcript")

# And GitHub, read only, for pull requests, CI runs, commits, issues and
# branches: each a fixed `gh` lookup on its own tool server, never a shell
# (Tim, 2026-11-20; role_lookups.py).
RETRIEVAL_LOOKUPS: tuple[str, ...] = role_lookups.NAMES

# The author's batch search: several searches at once, each hit short, on
# its own tool server (role_search.py; construction-drafts.md "The author
# works from a prioritized working set and calls back for more", Tim
# 2026-11-21). Spelled here, since role_search imports the engine's search.
BATCH_SEARCH: tuple[str, ...] = ("search_at_once",)


@dataclass(frozen=True)
class Release:
    """What a role is released to from the lockdown, the one definition
    both brains read (Tim, 2026-11-20: every role on either brain starts
    locked down, no tools, and is released for its run to exactly what it
    needs). Every role is available on both brains. Claude reads it in
    `claude_provider.role_command`, Codex in `codex_provider.role_release`.
    The folders it reads are its run's (`Launch.reads`, beside its own run
    folder), read with its file tools (`FILE_READ_TOOLS`)."""
    builtins: tuple[str, ...] = ()  # the brain's own tools, by Claude's --tools names
    tools: tuple[str, ...] = ()     # its tools, on its own tool server
    writes: bool = False            # writes in its run folder (its prep and script)

    @property
    def reads_files(self) -> bool:
        """It has the file tools (`FILE_READ_TOOLS`) on its tool server."""
        return any(t in FILE_READ_TOOLS for t in self.tools)


LOCKDOWN = Release()                # what every role starts from

# The built-in tools a writer writes its run folder's files with, on Claude
# (on Codex, its file-editing tool). No role reads a file with a built-in
# tool, and no role has a shell, on either brain (Tim, 2026-11-20).
WRITE_TOOLS = ("Write", "Edit")


@dataclass(frozen=True)
class Role:
    name: str
    effort: str                     # effort_v1
    # Its engines.json entry (engine_choice.KINDS): its brain and its level,
    # whose Default replaced role_tiers_v1 (Tim 2026-12-03).
    kind: str
    lifetime: str                   # ONE_SHOT or LONG_LIVED
    release: Release = LOCKDOWN     # what it is released to for its run

    @property
    def tools(self) -> tuple[str, ...]:
        return self.release.tools


ROLES: dict[str, Role] = {r.name: r for r in (
    # The swarm, cooperative (construction-drafts.md "Cooperative swarm", Tim
    # 2026-11-21): the author, the editor and three owners. The owners take
    # the judges' effort, Tim's reader the Theory of Mind reader's.
    Role("author", "high", "package_author", LONG_LIVED,
         Release(builtins=WRITE_TOOLS,
                 tools=RESEARCH_TOOLS + FILE_READ_TOOLS + BATCH_SEARCH + EVIDENCE_TOOLS
                 + TRANSCRIPT_TOOLS,
                 writes=True)),
    Role("editor", "medium", "editor", LONG_LIVED,
         Release(tools=EVIDENCE_SEARCH + FILE_READ_TOOLS + EVIDENCE_TOOLS + TRANSCRIPT_TOOLS)),
    # Given only what Tim knows and had access to (the cares judge's and the
    # reader's, Tim 2026-11-20), and reading only that share through the
    # tagged evidence tools (Tim 2026-12-02): no other tool.
    Role("tims_reader", "high", "tims_reader", LONG_LIVED,
         Release(tools=EVIDENCE_TOOLS)),
    Role("context_owner", "medium", "owners", LONG_LIVED,
         Release(tools=RESEARCH_TOOLS + FILE_READ_TOOLS + EVIDENCE_TOOLS + TRANSCRIPT_TOOLS)),
    Role("structure_owner", "medium", "owners", LONG_LIVED,
         Release(tools=RESEARCH_TOOLS + FILE_READ_TOOLS + EVIDENCE_TOOLS + TRANSCRIPT_TOOLS)),
    # The reading steps (participants.md sections 1 to 4).
    Role("retrieval", "low", "retrieval", ONE_SHOT,
         Release(tools=RETRIEVAL_TOOLS + RETRIEVAL_LOOKUPS)),
    Role("marking", "low", "marking", ONE_SHOT),
    Role("classification", "low", "classification", ONE_SHOT),
    Role("extraction", "low", "extraction", ONE_SHOT),
    # Work item research's summaries (sessions.yaml SummarizationSession,
    # effort_v1; Tim 2026-11-20): one call, no tools.
    Role("summarization", "low", "summarization", ONE_SHOT),
)}


@dataclass(frozen=True)
class Launch:
    """How one role session is started, beside its model and effort
    (BrainConfig): the brain's transport reads it (claude_provider,
    codex_provider)."""
    role: Role
    mcp_config: Optional[Path] = None       # its own tool server, when it has tools
    reads: tuple[Path, ...] = ()            # folders it may read beside its own
    answer_format: Optional[dict] = None    # a one-shot's schema
    session_id: Optional[str] = None        # a new long-lived Claude session's id
    # A long-lived Claude role answers by calling ANSWER_TOOL on its own tool
    # server; this is the file the turn's form is written to for that server
    # to check the call against (None: no answer tool, as on Codex).
    answer_form: Optional[Path] = None


OWNERS = ("tims_reader", "context_owner", "structure_owner")


def role(name: str) -> Role:
    found = ROLES.get(name)
    if found is None:
        raise KeyError(f"no role called {name!r}; the roles are {', '.join(ROLES)}")
    return found


# The one tool a long-lived Claude role answers a turn through: its input is
# the answer, checked against the turn's form before it is accepted
# (role_mcp.py). Claude lists a server's tools once, so the tool's schema is
# open and the form of each turn is checked by the server; every role a
# Claude session has gets it and no other new tool.
ANSWER_TOOL = "answer"

# The name a role's tool server goes by, apart from the brain's own
# "jarvis" (which a Codex role switches off in JARVIS's Codex home).
SERVER_NAME = "jarvis_role"


def tool_name(tool: str) -> str:
    """A role tool as Claude Code and the brain's checks spell it."""
    return f"mcp__{SERVER_NAME}__{tool}"


def allows(name: Optional[str], tool: str) -> bool:
    """A role's tool server may call this tool for it."""
    found = ROLES.get(name or "")
    return found is not None and tool in found.release.tools
