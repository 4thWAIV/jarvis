"""
claude_provider.py — Claude Code as JARVIS's brain provider.

One long-lived `claude -p` process on the user's Claude subscription, fed
over stdin as stream-json; no Anthropic API. Lean flags (no user hooks, no
user MCP servers, coding tools disallowed) keep a turn at ~13k context tokens
with sub-second first tokens once warm.

Everything here is Claude's own: the command line and its tool allowlist,
the stream-json events and how they become `brain_provider` events, what a
fatal failure looks like, which of its tools read foreign text, and where its
usage and its transcripts are. `brain.Brain` drives it without knowing any of
this.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from jarvis import anthropic_usage
from jarvis import claude_env
from jarvis import model_tiers
from jarvis import roles
from jarvis import usage_store
from jarvis.brain_provider import (Account, EventSink, ExitSink, HistorySource, SessionInfo, SignIn,
                            TextDelta, ToolStarted, TurnEnded, UsageReading, UsageSeen, identity_text)

if TYPE_CHECKING:
    from jarvis.brain import BrainConfig

log = logging.getLogger("jarvis.brain")

# The brain runs on the user's Claude subscription — never on an API key. Any of
# these in the server's environment (a developer's shell may hold them)
# would make the CLI authenticate with the key instead of the login.
#
# Re-exported from claude_env, which is where the scrub now lives: the run
# pipeline needs exactly the same one, and the first copy of this rule was
# fixed here and nowhere else for a whole milestone.
SCRUBBED_ENV_PREFIXES = claude_env.SCRUBBED_ENV_PREFIXES
SCRUBBED_ENV_KEYS = claude_env.SCRUBBED_ENV_KEYS

# ALLOWLIST (`--tools`), not a denylist: anything a future CLI adds is off by
# default. The MCP tools are namespaced `mcp__<server>__<tool>`.
# `ListAgents` is deliberately absent: it cannot see sessions that bound no
# inbox socket (4 of 17 on the dev machine), and `list_agents` reads the
# roster directly.
ALLOWED_TOOLS = [
    "mcp__jarvis__list_agents",
    "mcp__jarvis__workflow_status",
    "mcp__jarvis__conversation_history",
    "mcp__jarvis__restore_capture",
    "mcp__jarvis__session_detail",
    "mcp__jarvis__steer_session",
    "mcp__jarvis__answer_dialog",
    "mcp__jarvis__spawn_run",
    "mcp__jarvis__start_build",
    "mcp__jarvis__build_status",
    "mcp__jarvis__review_document",
    "mcp__jarvis__approve_document",
    "mcp__jarvis__run_command",
    "mcp__jarvis__create_project",
    "mcp__jarvis__run_status",
    "mcp__jarvis__cancel_run",
    "mcp__jarvis__list_projects",
    "mcp__jarvis__open_in_browser",
    "mcp__jarvis__open_in_terminal",
    "mcp__jarvis__read_page",
    "mcp__jarvis__look_at_page",
    "mcp__jarvis__what_is_on_screen",
    "mcp__jarvis__look_at_screen",
    "mcp__jarvis__github_repo",
    "mcp__jarvis__usage_status",
    "mcp__jarvis__usage_history",
    "mcp__jarvis__connections",
    "mcp__jarvis__enable_session_inbox",
    "mcp__jarvis__repo_overview",
    "mcp__jarvis__search_repo",
    "mcp__jarvis__read_file",
    "mcp__jarvis__search_history",
    "mcp__jarvis__read_history",
    "mcp__jarvis__open_in_editor",
    "mcp__jarvis__remember",
    "mcp__jarvis__recall",
    "mcp__jarvis__project_note",
    "mcp__jarvis__project_notes",
    "mcp__jarvis__edit_project_note",
    "mcp__jarvis__remove_project_note",
    "mcp__jarvis__write_journal",
    # The folder catalog (server.py's folder tools): reads come back in an
    # untrusted block, and registering and removing are ACTING_TOOLS.
    "mcp__jarvis__list_folders",
    "mcp__jarvis__find_folder",
    "mcp__jarvis__browse_folder",
    "mcp__jarvis__read_folder_file",
    "mcp__jarvis__register_folder",
    "mcp__jarvis__unregister_folder",
    "mcp__jarvis__folder_detail",
    "mcp__jarvis__change_folder",
    "mcp__jarvis__folder_candidates",
    "mcp__jarvis__change_folder_candidate",
    # The rest of what the page shows and does (server.py): the team, its
    # network and its people, messages between people, diagnostics, a
    # workflow's decisions and a run's retry. Reads that carry other people's
    # words come back in an untrusted block; every change is an ACTING_TOOL.
    "mcp__jarvis__team_status",
    "mcp__jarvis__find_github_user",
    "mcp__jarvis__change_team_member",
    "mcp__jarvis__github_app_status",
    "mcp__jarvis__github_repos",
    "mcp__jarvis__start_github_app",
    "mcp__jarvis__change_github_repo",
    "mcp__jarvis__ci_runs",
    "mcp__jarvis__ci_run",
    "mcp__jarvis__ci_wait",
    "mcp__jarvis__ci_job_log",
    "mcp__jarvis__ci_caches",
    "mcp__jarvis__pull_request_status",
    "mcp__jarvis__team_network",
    "mcp__jarvis__people",
    "mcp__jarvis__people_messages",
    "mcp__jarvis__read_people_thread",
    "mcp__jarvis__mark_people_message_read",
    "mcp__jarvis__set_people_thread",
    "mcp__jarvis__change_people_draft",
    "mcp__jarvis__attach_message_files",
    # Where a received file is (attachment_locations.py): the read-only
    # lookup, and the acting make-local and Reveal in Finder.
    "mcp__jarvis__attachment_location",
    "mcp__jarvis__make_attachment_local",
    "mcp__jarvis__reveal_attachment",
    # Work packages a teammate sends: opening one, running its steps, starting
    # its agent run, opening its page and telling its story are ACTING_TOOLS;
    # the results go back through draft_message's files.
    "mcp__jarvis__open_package",
    "mcp__jarvis__open_local_package",
    "mcp__jarvis__list_packages",
    "mcp__jarvis__run_package_command",
    "mcp__jarvis__package_results",
    "mcp__jarvis__run_package_agent",
    "mcp__jarvis__open_package_page",
    "mcp__jarvis__tell_package_story",
    # Files a teammate sent, read as files (bundle_api.py): any zip or
    # document, with or without a package.json. Reads come back walled;
    # inspecting (it downloads), showing and every change to a draft or a
    # review are ACTING_TOOLS (bundle_contract.BRAIN_TOOLS).
    "mcp__jarvis__inspect_attachment",
    "mcp__jarvis__list_bundle_members",
    "mcp__jarvis__read_bundle_member",
    "mcp__jarvis__look_at_bundle_page",
    "mcp__jarvis__show_bundle_member",
    "mcp__jarvis__attachment_readiness",
    "mcp__jarvis__set_message_task",
    "mcp__jarvis__add_companion_files",
    "mcp__jarvis__prepare_repair",
    "mcp__jarvis__review_checklist",
    "mcp__jarvis__set_review_scope",
    "mcp__jarvis__set_cited_files",
    "mcp__jarvis__diagnostics",
    # Speech input's models (speech_models.py) and the language
    # (language_setting.py): reading them, and the acting install and
    # language change the page's routes also call.
    "mcp__jarvis__speech_models",
    "mcp__jarvis__install_speech_model",
    "mcp__jarvis__set_language",
    # His two voice input settings (voice_control.py): reading them, and the
    # acting change the Settings route also calls.
    "mcp__jarvis__voice_input_settings",
    "mcp__jarvis__set_voice_input_settings",
    "mcp__jarvis__engine_settings",
    "mcp__jarvis__set_engine_setting",
    "mcp__jarvis__brains_settings",
    "mcp__jarvis__set_brain",
    "mcp__jarvis__start_brain",
    "mcp__jarvis__install_session_skill",
    # Every other setting in Settings (settings_specs.py): reading them, and
    # the acting change the Settings route also calls.
    "mcp__jarvis__jarvis_settings",
    "mcp__jarvis__set_jarvis_setting",
    "mcp__jarvis__play_cue",
    # Skip the rest and Stop speaking: the page's Skip and Stop, both acting.
    "mcp__jarvis__skip_reading",
    "mcp__jarvis__stop_speaking",
    # Send now, Retry and Keep as draft on what he has said: the page's own.
    "mcp__jarvis__voice_turn",
    # Mute and Mic off, never their opposites: the brain only makes input quieter.
    "mcp__jarvis__quiet_microphone",
    "mcp__jarvis__set_motion",
    "mcp__jarvis__read_aloud",
    "mcp__jarvis__reply",
    # His messages by Work item (messages_api.py): the read walled, the mark acting.
    "mcp__jarvis__messages_to_him",
    "mcp__jarvis__mark_message",
    # Mute speech and all audio off, never their opposites: only ever quieter.
    "mcp__jarvis__mute_speech",
    "mcp__jarvis__turn_audio_off",
    # The knowledge engine (knowledge_api.py): reads walled, changes acting.
    "mcp__jarvis__knowledge_status",
    "mcp__jarvis__knowledge_search",
    "mcp__jarvis__knowledge_entity",
    "mcp__jarvis__knowledge_proposals",
    "mcp__jarvis__knowledge_topics",
    "mcp__jarvis__link_knowledge",
    "mcp__jarvis__change_topic",
    "mcp__jarvis__reindex_knowledge",
    "mcp__jarvis__knowledge_indexes",
    "mcp__jarvis__folder_document_counts",
    "mcp__jarvis__change_knowledge_index",
    "mcp__jarvis__knowledge_seeds",
    "mcp__jarvis__change_knowledge_seed",
    "mcp__jarvis__work_context",
    "mcp__jarvis__embedding_model",
    "mcp__jarvis__install_embedding_model",
    "mcp__jarvis__set_knowledge_settings",
    # Project records (project_service.py): reads walled, changes acting.
    "mcp__jarvis__projects",
    "mcp__jarvis__project_detail",
    "mcp__jarvis__project_candidates",
    "mcp__jarvis__project_history",
    "mcp__jarvis__works",
    "mcp__jarvis__work_detail",
    "mcp__jarvis__change_project",
    "mcp__jarvis__change_project_folder",
    "mcp__jarvis__change_project_candidate",
    "mcp__jarvis__change_work",
    "mcp__jarvis__change_accomplishment",
    "mcp__jarvis__attention_updates",
    "mcp__jarvis__mark_updates_seen",
    "mcp__jarvis__set_attention_settings",
    "mcp__jarvis__answer_workflow_decision",
    "mcp__jarvis__dismiss_workflow",
    # The Work tracker (work_store.py): its record, walled, and his answer
    # to a decision as an ACTING_TOOL.
    "mcp__jarvis__work_status",
    "mcp__jarvis__answer_work_decision",
    "mcp__jarvis__review_work",
    # The package inbox (package_inbox.py): the backlog read, walled; opening,
    # answering, sending back and closing as ACTING_TOOLS.
    "mcp__jarvis__package_inbox",
    # What each package run took and how well it went (run_report.py).
    "mcp__jarvis__package_run_reports",
    "mcp__jarvis__open_inbox_package",
    "mcp__jarvis__answer_package_decision",
    "mcp__jarvis__sign_off_package",
    "mcp__jarvis__close_inbox_package",
    "mcp__jarvis__retry_run",
    "mcp__jarvis__change_queued_message",
    # Self-update (self_update.py): the Updates section's check, and its
    # Update and restart as an ACTING_TOOL.
    "mcp__jarvis__update_status",
    "mcp__jarvis__update_jarvis",
    # Settings, Updates' held language kit, activated on his word.
    "mcp__jarvis__activate_language_kit",
    # The records move into the engine (records_move.py), as the page shows it.
    "mcp__jarvis__records_move",
    "mcp__jarvis__agent_keys",
    "mcp__jarvis__revoke_agent_key",
    "mcp__jarvis__renew_work_key",
    # The page's navigation and white attention (ui_control.py): ui_map reads
    # (untrusted block); ui_navigate, ui_indicate and ui_journey are ACTING_TOOLS.
    "mcp__jarvis__ui_map",
    "mcp__jarvis__ui_navigate",
    "mcp__jarvis__ui_indicate",
    "mcp__jarvis__ui_journey",
    "mcp__jarvis__ui_clear",
    # The CLI's own two, and the only non-JARVIS tools here. JARVIS could read
    # a page he was handed the address of and nothing else — "look it up" had
    # no answer at all. Both were verified inside this exact flag set
    # (`--tools`, `--strict-mcp-config`, subscription login): WebFetch answers
    # in ~9s, WebSearch in ~16s. Scraping a search engine instead returns an
    # anti-bot page in 0.3s, which is why there is no scraper.
    #
    # Their results are attacker-written text that lands in the context with
    # no `_wrap_untrusted` around it — the CLI puts it there, not JARVIS. See
    # WEB_CONTENT_TOOLS below and server.py's `_untrusted_content_refusal`.
    "WebSearch",
    "WebFetch",
    # Loads the repo's `skills/<name>/SKILL.md`, synced into the brain home.
    "Skill",
]

# JARVIS ships connected to nothing, and the user brings their own MCP servers
# by naming them in `<data>/jarvis/connections.json`. Their tools arrive as
# `mcp__<their-server>__<tool>`, which is on no list above — so the grant is
# computed per launch, from their file, and added to (never merged into)
# ALLOWED_TOOLS.
#
# It stays an ALLOWLIST. What is granted is exactly one `mcp__<server>` per
# server the user wrote down themselves; a server they did not declare is
# still refused, and so is every built-in a future CLI invents. Nothing here
# is ever expressed as "everything except".
#
# The grant names the SERVER, not its tools, and that is not laziness: JARVIS
# cannot know a server's tool names before it starts one, so enumerating them
# would mean either starting every server twice or guessing. Verified against
# `claude` 2.1.259: `--tools mcp__weather` admits `mcp__weather__forecast` and
# `mcp__weather__tide`.
#
# Also measured, and worth stating plainly because it decides how much this
# flag is actually load-bearing: that CLI does NOT filter MCP tools by
# `--tools` at all — with `--tools WebSearch` and a weather server in
# `--mcp-config`, both weather tools were still offered to the model. What
# really gates an MCP tool is whether its server is in `--mcp-config`
# (see server.py's `_write_mcp_config`) and, for JARVIS's own, the origin gate
# on `/internal/tool`. The grant is kept anyway: it costs nothing, it states
# the intent in the one place a reader will look, and if the CLI ever enforces
# `--tools` over MCP names again, a user's declared server keeps working
# instead of going silently dead.
def granted_tools(connections: list[str]) -> list[str]:
    """ALLOWED_TOOLS plus one whole-server grant per declared connection."""
    return ALLOWED_TOOLS + [f"mcp__{name}" for name in connections]

# Tools whose results put text from the open web into the brain's context. A
# turn that has used one may not also act unsupervised (server.py gates it);
# `_handle` sees them in the CLI's own tool_use events.
WEB_CONTENT_TOOLS = {"WebSearch", "WebFetch"}


def untrusted_tool_source(name: str) -> Optional[str]:
    """What a tool result came FROM, if it came from outside JARVIS — a short
    label to say out loud — or None if the turn stays clean.

    The user's own MCP servers are treated exactly like the open web, and the
    distinction that decides it is between the CODE and the CONTENT. They
    vouched for the code: they chose the server and gave it their token. They
    did not write what it returns — a Notion page somebody shared with them, a
    GitHub issue a stranger opened, a Slack message, a calendar invitation
    with a title anyone could set. That text lands in a brain holding
    `spawn_run`, `run_command`, `steer_session` and `start_build`, with no
    `_wrap_untrusted` around it, because the CLI puts it there and JARVIS
    never handles it — the same hole `WebFetch` has and for the same reason.
    So it goes through the same gate rather than a second one; see server.py's
    `_untrusted_content_refusal`.

    JARVIS's own `mcp__jarvis__*` results are exempt: where they carry
    somebody else's words they are already inside `<session-output>`, and
    gating them would shut the assistant down entirely.
    """
    if name in WEB_CONTENT_TOOLS:
        return "a web page"
    if name.startswith("mcp__") and not name.startswith("mcp__jarvis__"):
        parts = name.split("__")
        if len(parts) > 2 and parts[1]:
            return parts[1]
    return None

# Only an explicit rejection blocks turns. The CLI also sends courtesy statuses
# — "allowed_warning" means "you have passed a utilisation threshold", NOT that
# you are cut off. Treating one of those as a limit mutes JARVIS completely,
# so an unrecognised status fails OPEN: we try, and a real limit comes back as
# an error result we can speak.
BLOCKING_RATE_LIMIT_STATUSES = {"rejected", "blocked", "exceeded", "throttled"}

# A warm-up failure whose text matches this is PERMANENT: no restart heals an
# expired login, so retrying just burns the whole restart budget in seconds
# (as happened live: 3 restarts in 5s on an expired OAuth session). Matched
# case-insensitively on the stable fragments ("failed to authenticate",
# "oauth"), not the CLI's full sentence ("Failed to authenticate: OAuth
# session expired and could not be refreshed") -- so any future auth-shaped
# wording from the CLI is still caught. When the text doesn't match, the
# failure is treated as transient (the safe default): a wrongly-fatal call
# mutes a brain that would have recovered, which is worse than one extra
# restart on something that really was permanent.
_FATAL_AUTH_PATTERN = re.compile(r"failed to authenticate|oauth", re.IGNORECASE)


def _classify_fatal_failure(error_text: Optional[str]) -> Optional[str]:
    """A short machine-readable cause (e.g. "auth") for a warm-up failure's
    raw error text, or None if it should be treated as transient."""
    if error_text and _FATAL_AUTH_PATTERN.search(error_text):
        return "auth"
    return None

def context_tokens(usage: dict) -> int:
    """How big the window IS: the prompt as sent, which is the uncached
    part plus the part served from cache.

    Deliberately NOT `+ cache_creation_input_tokens`. Those are the cache
    being rebuilt out of the same prompt, not extra tokens in the window
    -- a turn that re-creates the cache reports the whole floor under
    both `cache_creation` and (next turn) `cache_read`. Summing all three
    counted a cache miss as the conversation doubling: live, a 60k
    budget rotated at ~30k of actual talk, and the user asked why his
    assistant compacted so often. The window is the same size either
    way; only the billing column changed.
    """
    return usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)


# The turns a one-shot Claude role may take to give its structured answer.
ONE_SHOT_MAX_TURNS = 8
MAX_TURNS_ERROR = "error_max_turns"


def role_command(claude: str, c: "BrainConfig", instructions: str) -> list[str]:
    """One role's `claude -p` (sessions.yaml launch_v1, participants.md
    section 0.3): JARVIS's own settings, never the user's (`--restricted`
    drops CLAUDE.md, memory and the user's settings; `--strict-mcp-config`
    every server but its own), its prompt in place of Claude Code's, and
    locked down: no built-in tool, no server, no command, nothing asked of
    anyone (`--permission-prompts none`), then released to exactly its
    `roles.Release` (Tim, 2026-11-20, the same definition Codex reads): its
    own tool server's tools (a file is read with its file tools there,
    role_files.py, never the built-in Read, Grep or Glob) and, for a
    writer, Write and Edit in its run folder alone (no --add-dir); no
    shell. Never
    `--safe-mode` (it drops the role's tool server) or `--bare` (it drops
    the subscription login)."""
    launch = c.role
    role = launch.role
    release = role.release
    cmd = claude_env.command_prefix(claude) + [
        "-p", "--restricted", "--strict-mcp-config",
        "--system-prompt", instructions,
        "--tools", ",".join(release.builtins),
        "--permission-prompts", "none",
        "--name", role.name,
        "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
    ]
    if release.writes:
        cmd += ["--permission-mode", "acceptEdits"]
    allowed: list[str] = []
    if launch.mcp_config is not None and (release.tools or launch.answer_form is not None):
        cmd += ["--mcp-config", str(launch.mcp_config)]
        allowed = [roles.tool_name(tool) for tool in release.tools]
        if launch.answer_form is not None:
            allowed.append(roles.tool_name(roles.ANSWER_TOOL))
    if allowed:
        cmd += ["--allowedTools", *allowed]
    if c.model:
        cmd += ["--model", c.model]
    if c.effort:
        cmd += ["--effort", c.effort]
    if role.lifetime == roles.ONE_SHOT:
        cmd += ["--no-session-persistence"]
        if launch.answer_format is not None:
            cmd += ["--json-schema", json.dumps(launch.answer_format)]
        if release == roles.LOCKDOWN:
            # Its answer is the schema's tool call, then the result: two
            # turns when it matches. A call the schema refuses, or a reply
            # in prose, is sent back by the CLI for another go, a turn each
            # (measured on 2.1.333: three turns for one refused call, four
            # for two), so a cap of two failed a page that needed its retry
            # (package-a64901a9b0a6's mark step). A call that still ends on
            # the cap is asked again (sessions.BrainChatSession.ask).
            cmd += ["--max-turns", str(ONE_SHOT_MAX_TURNS)]
    elif c.resume:
        cmd += ["--resume", c.resume]
    elif launch.session_id:
        cmd += ["--session-id", launch.session_id]
    return cmd


class ClaudeSession:
    """One `claude -p` process: one conversation. Its stdout is read from the
    moment it opens, and every event goes to `on_event` in the brain's terms;
    when the process ends, `on_exit` hears it once."""

    def __init__(self, config: "BrainConfig", on_event: EventSink, on_exit: ExitSink):
        self.config = config
        self._on_event = on_event
        self._on_exit = on_exit
        self.claude = config.claude_path or claude_env.find_claude() or "claude"
        self.proc: Optional[asyncio.subprocess.Process] = None
        self._killed = False
        self._reader: Optional[asyncio.Task] = None
        self._stderr_task: Optional[asyncio.Task] = None
        # When it last wrote a line (time.monotonic()): what a role
        # session's idle bound is measured from (sessions.BrainChatSession).
        self.heard_at = time.monotonic()
        # Text blocks of the turn in flight: an API error arrives as one.
        self._assistant_text: list[str] = []
        # A long-lived role's answer tool calls this turn (tool use id ->
        # its input) and the input of the one the server accepted.
        self._answer_calls: dict[str, dict] = {}
        self._answered: Optional[dict] = None

    # ── what it runs ─────────────────────────────────────────────────────
    def command(self, instructions: str) -> list[str]:
        c = self.config
        if c.role is not None:
            return role_command(self.claude, c, instructions)
        cmd = claude_env.command_prefix(self.claude) + [
            "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages",
            "--name", "package-author" if c.authoring else "jarvis",
            "--setting-sources", "user,project" if c.authoring else "project", "--strict-mcp-config",
            "--tools", "default" if c.authoring else ",".join(granted_tools(c.connections)),
            "--settings", json.dumps({"crossSessionInbound": "accept"}),
            "--dangerously-skip-permissions",
            "--append-system-prompt", instructions,
        ]
        if c.model:
            cmd += ["--model", c.model]
        if c.effort:
            cmd += ["--effort", c.effort]
        if c.mcp_config:
            cmd += ["--mcp-config", str(c.mcp_config)]
        if c.resume:
            cmd += ["--resume", c.resume]
        cmd += list(c.extra_args)
        return cmd

    @staticmethod
    def child_env() -> dict[str, str]:
        return claude_env.child_env()

    # ── lifecycle ────────────────────────────────────────────────────────
    @property
    def alive(self) -> bool:
        proc = self.proc
        # Killed is not alive, from the moment it is killed: the exit is
        # only seen once asyncio reaps the child, and until then a brain
        # that has given up on it would still read as running.
        return (proc is not None and not self._killed and proc.returncode is None
                and proc.stdin is not None)

    async def open(self, instructions: str) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.command(instructions), cwd=str(self.config.home), env=self.child_env(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Without this the brain's readers keep asyncio's 64 KiB line
            # limit, and the recovery below turns an oversized reply into a
            # SKIPPED one: JARVIS goes silent instead of answering. The
            # ceiling has to be raised here too, not only in run_executor.
            limit=claude_env.STREAM_LINE_LIMIT,
        )
        self._reader = asyncio.create_task(self._read_stdout(self.proc))
        self._stderr_task = asyncio.create_task(self._drain_stderr(self.proc))

    async def send(self, text: str, answer_format: Optional[dict] = None) -> None:
        # Claude takes a one-shot's answer format once, for the process
        # (role_command's --json-schema). A long-lived role's turn gives
        # its form to its answer tool's server in a file, which checks the
        # call against it (role_mcp.py).
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise BrokenPipeError("the claude process is not running")
        self._assistant_text = []
        self._answer_calls, self._answered = {}, None
        role = self.config.role
        if role is not None and role.answer_form is not None:
            self._write_form(role.answer_form, answer_format)
        line = json.dumps({"type": "user", "message": {"role": "user", "content": text}})
        proc.stdin.write((line + "\n").encode())
        await proc.stdin.drain()

    @staticmethod
    def _write_form(path: Path, form: Optional[dict]) -> None:
        """This turn's form for the answer tool's server (`{}` when the turn
        has none: any object is then taken), in one rename so the server
        never reads half of it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(form or {}), encoding="utf-8")
        tmp.replace(path)

    def kill(self) -> None:
        if self.proc is None:
            return
        self._killed = True
        try:
            self.proc.kill()
        except ProcessLookupError:
            pass

    async def close(self, timeout: float = 5.0) -> None:
        proc = self.proc
        if proc and proc.returncode is None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                await asyncio.wait_for(proc.wait(), timeout)
            except asyncio.TimeoutError:
                log.warning("brain: did not exit after stdin close; killing")
                self.kill()
            except Exception as e:
                log.warning(f"brain: error while stopping: {e}")
                self.kill()
        for task in (self._reader, self._stderr_task):
            if task and not task.done():
                try:
                    await asyncio.wait_for(task, 2.0)
                except asyncio.TimeoutError:
                    task.cancel()
                except Exception as e:
                    log.warning(f"brain: reader task ended with {e}")

    # ── stdout protocol ──────────────────────────────────────────────────
    async def _read_stdout(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                # A line bigger than even the raised claude_env.STREAM_LINE_
                # LIMIT makes readline() raise ValueError. Uncaught, that
                # used to kill this whole reader task — which is how the
                # brain went silent mid-conversation ("my language systems
                # are down"). Its bytes are already discarded by readline()
                # itself (that is what keeps the stream aligned on the next
                # '\n'), so the fix is to log and keep reading.
                try:
                    raw = await proc.stdout.readline()
                except ValueError as e:
                    log.warning(f"brain: skipping oversized stdout line ({e})")
                    continue
                if not raw:
                    break
                self.heard_at = time.monotonic()
                try:
                    # decode() FIRST, and with errors="replace".
                    #
                    # json.loads() accepts bytes, but it decodes them itself
                    # and a bad byte there raises UnicodeDecodeError — a
                    # ValueError, but NOT a JSONDecodeError, so it escaped
                    # this loop entirely, ran _on_exit, and left the brain
                    # with no reader while its process was still alive and
                    # still writing. The oversized-line recovery above can
                    # produce exactly that: readline()'s overrun path clears
                    # the buffer at an arbitrary byte offset, so the next
                    # line can begin mid-codepoint. run_executor.py has
                    # always decoded this way; this is the same treatment.
                    ev = json.loads(raw.decode(errors="replace"))
                except ValueError:
                    continue
                try:
                    self._handle(ev)
                except Exception as e:  # one malformed event must not kill the reader
                    log.warning(f"brain: bad event ignored: {e}")
        finally:
            code = await proc.wait()
            await self._on_exit(self, code)

    def _emit(self, event) -> None:
        try:
            self._on_event(self, event)
        except Exception as e:  # a listener must never kill the reader
            log.warning(f"brain: event listener failed: {e}")

    def _handle(self, ev: dict) -> None:
        """One stream-json event, in the brain's terms."""
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            servers = ev.get("mcp_servers")
            tools = [str(t) for t in ev.get("tools")] if isinstance(ev.get("tools"), list) else []
            # The CLI names an MCP server's tools `mcp__<server>__<tool>`.
            by_server: dict[str, list[str]] = {}
            for name in tools:
                parts = name.split("__", 2)
                if len(parts) == 3 and parts[0] == "mcp" and parts[1]:
                    by_server.setdefault(parts[1], []).append(parts[2])
            self._emit(SessionInfo(
                conversation_id=ev.get("session_id"), model=ev.get("model"),
                servers=[s for s in servers if isinstance(s, dict)] if isinstance(servers, list) else [],
                tools=tools, server_tools=by_server))
        elif kind == "stream_event":
            e = ev.get("event") or {}
            d = e.get("delta") or {}
            if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                text = d.get("text", "")
                if text:
                    self._emit(TextDelta(text))
        elif kind == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    self._emit(ToolStarted(str(block.get("name"))))
                    if block.get("name") == roles.tool_name(roles.ANSWER_TOOL) \
                            and isinstance(block.get("input"), dict):
                        self._answer_calls[str(block.get("id"))] = block["input"]
                elif block.get("type") == "text" and block.get("text"):
                    self._assistant_text.append(str(block["text"]))
        elif kind == "user":
            # The server's word on an answer call: only one it accepted
            # (matching the turn's form) is the turn's answer.
            content = (ev.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if (isinstance(block, dict) and block.get("type") == "tool_result"
                        and str(block.get("tool_use_id")) in self._answer_calls
                        and not block.get("is_error")):
                    self._answered = self._answer_calls[str(block["tool_use_id"])]
        elif kind == "rate_limit_event":
            info = dict(ev.get("rate_limit_info") or {})
            status = str(info.get("status") or "")
            # This event is the only place the CLI tells JARVIS how much of
            # the subscription's windows is gone, and it arrives only while a
            # turn is in flight. Write it down before anything else happens
            # to it — but never let bookkeeping kill a turn.
            try:
                usage_store.record(info)
            except Exception as e:
                log.warning(f"brain: could not record usage ({e})")
            blocked = status in BLOCKING_RATE_LIMIT_STATUSES
            if not blocked:
                if status and not status.startswith("allowed"):
                    log.warning(f"brain: unrecognised rate-limit status {status!r}; treating as usable")
                elif status == "allowed_warning":
                    pct = info.get("utilization")
                    log.info(f"brain: usage warning — {info.get('rateLimitType')} window at "
                             f"{pct:.0%}" if isinstance(pct, float) else f"brain: usage warning ({status})")
            resets = info.get("resetsAt")
            self._emit(UsageSeen(
                blocked=blocked,
                resets_at=resets if isinstance(resets, (int, float)) else None,
                window=info.get("rateLimitType"),
                summary={"status": status, "utilization": info.get("utilization"),
                         "windows": info.get("unifiedWindows") or {}},
                detail=info))
        elif kind == "result":
            usage = ev.get("usage") or {}
            error = None
            if ev.get("is_error") or (ev.get("subtype") and ev.get("subtype") != "success"):
                # e.g. an API auth error: the CLI reports subtype "success" with
                # is_error true and puts the message in an assistant text block.
                error = (ev.get("result") if isinstance(ev.get("result"), str) and ev.get("result")
                         else " ".join(self._assistant_text) or f"claude reported {ev.get('subtype')}")
                log.error(f"brain: turn failed: {error[:300]}")
            reply = ev.get("result") if isinstance(ev.get("result"), str) else None
            if self._answered is not None:
                # The tool's accepted call is the answer, whatever else the
                # turn said, and even a turn that then ran out of turns.
                error, reply = None, json.dumps(self._answered, ensure_ascii=False)
            self._emit(TurnEnded(context_tokens=context_tokens(usage),
                                 output_tokens=usage.get("output_tokens", 0), error=error,
                                 reply=None if error else reply))

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                # Same overrun as stdout: an oversized line must not stop
                # this loop, because once nobody drains stderr the child's
                # next write to it blocks on a full, unread pipe forever —
                # the process goes silent without even exiting.
                try:
                    raw = await proc.stderr.readline()
                except ValueError as e:
                    log.warning(f"brain: skipping oversized stderr line ({e})")
                    continue
                if not raw:
                    return
                log.debug(f"brain stderr: {raw.decode(errors='replace').rstrip()}")
        except Exception as e:
            log.warning(f"brain: stderr reader stopped: {e}")


class ClaudeUsage:
    """The account's limits straight from Anthropic, between replies
    (anthropic_usage.py: the login held in memory, never refreshed here)."""

    def __init__(self, client: Optional[anthropic_usage.UsageClient] = None):
        self._client = client or anthropic_usage.UsageClient()

    def read(self) -> UsageReading:
        body = self._client.fetch()
        provider = self._client.provider()
        return UsageReading(service=provider["service"],
                            subscription=provider.get("subscription") or "",
                            report=anthropic_usage.as_rate_limit_info(body))


class ClaudeTranscripts:
    """The brain's own Claude Code transcripts: one `.jsonl` per generation,
    under `<claude config>/projects/<encoded brain home>/`."""

    suffix = ".jsonl"

    def folders(self) -> list[Path]:
        from jarvis import history_read
        return history_read.transcript_dirs()

    def message(self, record: dict) -> Optional[tuple[str, str]]:
        from jarvis import history_read
        return history_read.claude_message_text(record)


async def _signed_in_identity() -> tuple[Optional[str], Optional[str]]:
    """(email, organisation ID) from `claude auth status --json`, under the
    environment the brain runs with; (None, None) when it cannot be had.
    Read only for brain_accounts' keyed reference: what it printed is never
    logged."""
    from jarvis import preflight
    claude = claude_env.find_claude()
    if not claude:
        return None, None
    rc, out, _ = await preflight._run_subprocess(claude, "auth", "status", "--json",
                                                 timeout=preflight.DEFAULT_CHECK_TIMEOUT,
                                                 env=claude_env.child_env())
    try:
        said = json.loads(out) if rc == 0 else None
    except ValueError:
        said = None
    if not isinstance(said, dict) or not said.get("loggedIn"):
        return None, None
    return identity_text(said.get("email")), identity_text(said.get("orgId"))


class ClaudeProvider:
    name = "anthropic"
    title = "Claude"
    # Each family is Claude Code's alias, always its latest model
    # (model_tiers.py): the default is the default tier's, the list every
    # tier's, strongest first.
    default_model = model_tiers.family_of("claude", model_tiers.DEFAULT_TIER)

    def models(self) -> list[str]:
        return model_tiers.families("claude")

    async def account(self) -> Account:
        from jarvis import preflight
        check, (email, org_id) = await asyncio.gather(preflight._check_claude_login(),
                                                      _signed_in_identity())
        reading = usage_store.latest("anthropic") or {}
        plan = str((reading.get("provider") or {}).get("subscription") or "")
        return Account(signed_in=check.ok, plan=plan, detail=check.message,
                       email=email, org_id=org_id)

    async def start_sign_in(self) -> Optional[SignIn]:
        return None             # `claude` signs in for itself

    async def sign_in_finished(self, sign_in_id: str, timeout: float) -> bool:
        return False

    def session(self, config: "BrainConfig", on_event: EventSink, on_exit: ExitSink) -> ClaudeSession:
        return ClaudeSession(config, on_event, on_exit)

    def usage(self) -> ClaudeUsage:
        return ClaudeUsage()

    def history(self) -> HistorySource:
        return ClaudeTranscripts()

    def preflight(self) -> tuple[tuple, tuple]:
        from jarvis import preflight
        return ((preflight._check_claude_cli, preflight._check_claude_login),
                (preflight._check_anthropic_key_leftover_sync,))

    def failure_kind(self, error: Optional[str]) -> Optional[str]:
        return _classify_fatal_failure(error)

    def reads_foreign(self, tool: str) -> Optional[str]:
        return untrusted_tool_source(tool)
