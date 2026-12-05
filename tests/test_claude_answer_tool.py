"""A long-lived Claude role answers each turn through its answer tool, and a
one-shot Claude call whose schema needs a retry gets it.

Found on every package run's log since 2026-11-23: on Codex a turn's form is
enforced (outputSchema); on Claude a long-lived turn had it only as text in
the message and Claude often answered in prose (Tim's reader six times, the
author once, the structure owner once with no message). Measured on `claude`
2.1.333: a server's tools are listed once per process (a changed schema file
is not seen on the next turn; a list_changed notification re-lists, but too
late for the turn that follows it), so the tool's schema is open and its
server checks the call against the turn's form (schema_check.py); and
`--json-schema` is a StructuredOutput tool whose refused call is sent back
for another turn, three turns for one refusal, so a cap of two failed a page
that needed it (package-a64901a9b0a6's mark step).
"""
import asyncio
import dataclasses
import json
import stat
import sys
import textwrap

import pytest

from jarvis import (brain, brain_provider, claude_provider, model_tiers, role_mcp, roles,
                    schema_check, sessions)

FORM = {"type": "object", "properties": {"message": {"type": "string"}, "n": {"type": "integer"}},
        "required": ["message", "n"], "additionalProperties": False}
ANSWER = roles.tool_name(roles.ANSWER_TOOL)
# A long-lived role released to no tool of its own (Tim's reader before it
# read the evidence through the tagged tools, 2026-12-02).
LOCKED = dataclasses.replace(roles.role("tims_reader"), release=roles.LOCKDOWN)
TAGGED = {roles.tool_name(t) for t in roles.EVIDENCE_TOOLS}


def _config(tmp_path, role, **kw):
    role = role if isinstance(role, roles.Role) else roles.role(role)
    launch = roles.Launch(role=role, mcp_config=tmp_path / "mcp.json",
                          reads=(tmp_path / "evidence",), **kw)
    return brain.BrainConfig(home=tmp_path, provider="anthropic", model="opus", effort="high",
                             role=launch)


# ── the command ───────────────────────────────────────────────────────────

def test_a_long_lived_claude_role_is_released_to_its_tools_and_the_answer_tool(tmp_path):
    reader = claude_provider.role_command(
        "claude", _config(tmp_path, "tims_reader", session_id="u", answer_form=tmp_path / "f"), "R")
    assert reader[reader.index("--tools") + 1] == "", "still no built-in tool"
    assert "--mcp-config" in reader
    allowed = reader[reader.index("--allowedTools") + 1:reader.index("--model")]
    assert set(allowed) == TAGGED | {ANSWER}, \
        "Tim's reader has the tagged evidence tools and the answer tool, no other"
    locked = claude_provider.role_command(
        "claude", _config(tmp_path, LOCKED, session_id="u", answer_form=tmp_path / "f"), "R")
    assert locked[locked.index("--allowedTools") + 1:locked.index("--model")] == [ANSWER]
    editor = claude_provider.role_command(
        "claude", _config(tmp_path, "editor", session_id="u", answer_form=tmp_path / "f"), "R")
    allowed = editor[editor.index("--allowedTools") + 1:editor.index("--model")]
    assert set(allowed) == {roles.tool_name(t) for t in roles.role("editor").tools} | {ANSWER}


def test_a_role_with_no_answer_form_gets_no_answer_tool(tmp_path):
    cmd = claude_provider.role_command("claude", _config(tmp_path, "editor", session_id="u"), "R")
    assert ANSWER not in cmd
    reader = claude_provider.role_command("claude", _config(tmp_path, LOCKED), "R")
    assert "--allowedTools" not in reader and "--mcp-config" not in reader


def test_a_one_shot_has_room_for_its_schema_s_retry(tmp_path):
    cmd = claude_provider.role_command(
        "claude", _config(tmp_path, "marking", answer_format={"type": "object"}), "R")
    assert int(cmd[cmd.index("--max-turns") + 1]) == claude_provider.ONE_SHOT_MAX_TURNS >= 6


# ── the tool server ───────────────────────────────────────────────────────

@pytest.fixture
def server(tmp_path, monkeypatch):
    path = tmp_path / "form.json"
    monkeypatch.setattr(role_mcp, "ROLE", "tims_reader")
    monkeypatch.setattr(role_mcp, "ANSWER_FORM", path)
    return path


def test_the_server_offers_the_answer_tool_only_where_it_has_a_form_file(server, monkeypatch):
    assert [s["name"] for s in role_mcp.tool_specs("tims_reader")] == [
        roles.ANSWER_TOOL, *roles.EVIDENCE_TOOLS]
    monkeypatch.setattr(role_mcp, "ANSWER_FORM", None)
    assert [s["name"] for s in role_mcp.tool_specs("tims_reader")] == list(
        roles.EVIDENCE_TOOLS), "a Codex role has no answer tool"


def test_the_server_checks_a_call_against_the_turn_s_form(server):
    server.write_text(json.dumps(FORM))
    ok, text, _ = role_mcp.call(roles.ANSWER_TOOL, {"message": "hi"})
    assert not ok and "required key 'n'" in text
    ok, text, _ = role_mcp.call(roles.ANSWER_TOOL, {"message": "hi", "n": "3"})
    assert not ok and "/n: must be integer" in text
    ok, text, _ = role_mcp.call(roles.ANSWER_TOOL, {"message": "hi", "n": 3})
    assert ok and "Recorded" in text
    server.write_text(json.dumps({"type": "object"}))
    assert role_mcp.call(roles.ANSWER_TOOL, {"anything": 1})[0]


def test_the_server_s_entry_names_the_form_file(tmp_path):
    entry = role_mcp.entry("tims_reader", answer_form=tmp_path / "f.json")
    assert entry["args"][entry["args"].index("--answer-form") + 1] == str(tmp_path / "f.json")
    assert "--answer-form" not in role_mcp.entry("tims_reader")["args"]


def test_the_checker_reads_the_keywords_the_forms_use():
    form = {"type": "object", "required": ["a"], "additionalProperties": False, "properties": {
        "a": {"type": "array", "minItems": 1, "items": {"type": "string", "enum": ["x", "y"]}},
        "b": {"type": ["string", "null"]}, "c": {"type": "number", "minimum": 0, "maximum": 1}}}
    assert schema_check.problems({"a": ["x"], "b": None, "c": 0.5}, form) == []
    found = schema_check.problems({"a": ["z"], "c": 2, "d": 1}, form)
    assert len(found) == 3
    assert schema_check.problems({"a": []}, form) == ["/a: needs at least 1 item(s)"]


# ── the turn through a stand-in claude ────────────────────────────────────

def _fake_claude(tmp_path, turn_body: str):
    """A `claude` that speaks stream-json and, for each turn on stdin, runs
    `turn_body` (which may call `emit`, `text`, `tool_use` and `result`)."""
    script = tmp_path / "claude"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        def emit(o):
            sys.stdout.write(json.dumps(o) + "\\n"); sys.stdout.flush()
        def text(t):
            emit({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": t}}]}}}})
        def tool_use(i, inp):
            emit({{"type": "assistant", "message": {{"content": [
                {{"type": "tool_use", "id": i, "name": {ANSWER!r}, "input": inp}}]}}}})
        def tool_result(i, error=False):
            emit({{"type": "user", "message": {{"content": [
                {{"type": "tool_result", "tool_use_id": i, "is_error": error, "content": "x"}}]}}}})
        def result(r, subtype="success"):
            emit({{"type": "result", "subtype": subtype, "is_error": subtype != "success",
                  "result": r, "usage": {{"input_tokens": 1, "output_tokens": 1}}}})
        emit({{"type": "system", "subtype": "init", "session_id": "s", "model": "m",
              "mcp_servers": [], "tools": []}})
        argv = sys.argv
        for line in sys.stdin:
            {textwrap.indent(textwrap.dedent(turn_body), "            ").lstrip()}
        """))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


async def _turn(tmp_path, body, form=FORM):
    script = _fake_claude(tmp_path, body)
    form_file = tmp_path / "role" / "form.json"
    config = _config(tmp_path, "tims_reader", session_id="u", answer_form=form_file)
    config.claude_path = str(script)
    ended = []
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def on_event(_c, event):
        if isinstance(event, brain_provider.TurnEnded):
            ended.append(event)
            done.set_result(None)

    async def on_exit(_c, _code):
        pass
    session = claude_provider.ClaudeSession(config, on_event, on_exit)
    await session.open("R")
    await session.send("Sign off.", answer_format=form)
    await asyncio.wait_for(done, 10)
    written = json.loads(form_file.read_text())
    await session.close()
    return ended[0], written


@pytest.mark.asyncio
async def test_a_turn_answered_through_the_tool_ends_with_its_input(tmp_path):
    ended, written = await _turn(tmp_path, '''
        tool_use("t1", {"message": "ok", "n": 3}); tool_result("t1"); text("Done."); result("Done.")
    ''')
    assert written == FORM, "the server was given this turn's form"
    assert json.loads(ended.reply) == {"message": "ok", "n": 3} and ended.error is None


@pytest.mark.asyncio
async def test_a_turn_that_writes_prose_first_still_ends_with_the_tool_s_answer(tmp_path):
    ended, _ = await _turn(tmp_path, '''
        text("Here is my long summary of everything I found."); tool_use("t1", {"message": "ok", "n": 1})
        tool_result("t1"); text("Answer given."); result("Answer given.")
    ''')
    assert json.loads(ended.reply) == {"message": "ok", "n": 1}


@pytest.mark.asyncio
async def test_a_call_the_server_refused_is_not_the_answer_the_next_one_is(tmp_path):
    ended, _ = await _turn(tmp_path, '''
        tool_use("t1", {"message": "ok"}); tool_result("t1", True)
        tool_use("t2", {"message": "ok", "n": 2}); tool_result("t2"); result("fine")
    ''')
    assert json.loads(ended.reply) == {"message": "ok", "n": 2}


@pytest.mark.asyncio
async def test_a_turn_with_no_accepted_call_ends_with_its_words_for_correction(tmp_path):
    ended, _ = await _turn(tmp_path, '''
        text("prose only"); result("prose only")
    ''')
    assert ended.reply == "prose only"


@pytest.mark.asyncio
async def test_an_accepted_answer_stands_if_the_turn_then_runs_out_of_turns(tmp_path):
    ended, _ = await _turn(tmp_path, '''
        tool_use("t1", {"message": "ok", "n": 3}); tool_result("t1"); result(None, "error_max_turns")
    ''')
    assert ended.error is None and json.loads(ended.reply)["n"] == 3


# ── the session ───────────────────────────────────────────────────────────

class _Brain:
    def __init__(self, replies):
        self.replies, self.sent, self.opened, self.configs = list(replies), [], 0, []
        outer = self

        class Session:
            def __init__(self, config, on_event, on_exit):
                self.on_event = on_event
                outer.configs.append(config)

            async def open(self, instructions):
                outer.opened += 1

            async def send(self, text, answer_format=None):
                outer.sent.append(text)
                reply = outer.replies.pop(0)
                if isinstance(reply, Exception):
                    self.on_event(self, brain_provider.TurnEnded(0, 0, error=str(reply)))
                else:
                    self.on_event(self, brain_provider.TurnEnded(0, 0, reply=reply))

            async def close(self, timeout=5):
                pass
        self.Session = Session

    def session(self, config, on_event, on_exit):
        return self.Session(config, on_event, on_exit)


def _chat(monkeypatch, tmp_path, role, replies, engine="claude", **kw):
    fake = _Brain(replies)
    monkeypatch.setattr(brain_provider, "provider", lambda name=None: fake)
    pick = model_tiers.Pick(engine, "opus", 3, "fixed", ["opus"])
    return fake, sessions.BrainChatSession(role, "R", tmp_path, pick=pick, **kw)


def test_the_session_launches_a_long_lived_claude_role_with_the_answer_tool(monkeypatch, tmp_path):
    fake, chat = _chat(monkeypatch, tmp_path, "tims_reader", [])
    asyncio.run(chat.open())
    launch = fake.configs[0].role
    assert launch.answer_form == tmp_path / ".jarvis-role" / "tims_reader-form.json"
    body = json.loads(launch.mcp_config.read_text())["mcpServers"][roles.SERVER_NAME]
    assert body["args"][body["args"].index("--answer-form") + 1] == str(launch.answer_form)


def test_codex_and_one_shot_roles_get_no_answer_tool(monkeypatch, tmp_path):
    fake, chat = _chat(monkeypatch, tmp_path, "tims_reader", [], engine="codex",
                       role_spec=LOCKED)
    asyncio.run(chat.open())
    assert fake.configs[0].role.answer_form is None and fake.configs[0].role.mcp_config is None
    fake, chat = _chat(monkeypatch, tmp_path, "tims_reader", [], engine="codex")
    asyncio.run(chat.open())
    assert fake.configs[0].role.answer_form is None, "its tagged tools' server, no answer tool"
    fake, chat = _chat(monkeypatch, tmp_path, "marking", [])
    asyncio.run(chat.open())
    assert fake.configs[0].role.answer_form is None


def test_the_message_tells_the_turn_to_answer_by_the_tool():
    assert "`answer` tool" in sessions.FORM_RULE
    assert sessions.FORM_RULE in sessions.with_form("Sign off.", FORM)


@pytest.mark.asyncio
async def test_a_one_shot_that_runs_out_of_turns_is_asked_again_not_failed(monkeypatch, tmp_path):
    fake, chat = _chat(monkeypatch, tmp_path, "marking", [
        sessions.SessionFailed("claude reported error_max_turns"), '{"message": "ok", "n": 1}'],
        answer_format=FORM)
    reply = await chat.once("page", 5)
    assert reply.answer == {"message": "ok", "n": 1}
    assert fake.opened == 2 and len(fake.sent) == 2, "a new process, the same page"
    assert fake.sent[0] == fake.sent[1]


@pytest.mark.asyncio
async def test_a_one_shot_that_keeps_running_out_of_turns_fails_naming_the_cause(monkeypatch, tmp_path):
    fake, chat = _chat(monkeypatch, tmp_path, "marking", [
        sessions.SessionFailed("claude reported error_max_turns")] * 5, answer_format=FORM)
    with pytest.raises(sessions.SessionFailed, match="error_max_turns"):
        await chat.once("page", 5)
    assert len(fake.sent) == 1 + sessions.FORM_CORRECTIONS
