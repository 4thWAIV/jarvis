"""The acceptance of the GitHub intake (issue #194, design "Staging and
production"): an onboarded agent, signing with its own key, waits for a CI
run through `ci_wait` while a fake team server pushes the run through
queued, in progress and completed, and reads its conclusion and its jobs —
and nothing asked GitHub: there is no GitHub client in the test, `gh` and
every subprocess are forbidden, and the agent's call made no request to the
team server either (it waited on JARVIS's copy). Also: the right, the
untrusted wall, the repository scope and the page's routes."""
from __future__ import annotations

import asyncio
import json
import re
import subprocess

import httpx
import pytest

from jarvis import agent_mcp, agent_rights, codex_provider, github_read, github_state, session_skill
from tests import github_fixtures as g
from tests.fixtures.waiting import until_async
from tests.test_brain_page_parity import _Brain, wired  # noqa: F401

TOOLS = ("github_repos", "ci_runs", "ci_run", "ci_wait", "pull_request_status")


@pytest.fixture
def feed(wired, monkeypatch):
    """The server's own feed and state on a fake team server, nothing else."""
    fake = g.FakeFeed([g.repo_record(), g.pull(), g.checks([("test", "success")])])
    monkeypatch.setattr(github_state.feed, "transport", fake)
    monkeypatch.setattr(github_state.feed, "_signed_in", lambda: True)
    monkeypatch.setattr(github_state.feed, "_generation", lambda: 1)
    github_state.state.clear()
    github_state.feed._caps = None
    yield fake
    github_state.state.clear()


def _no_github(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError(f"something was run: {a[:1]}")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    from jarvis import self_update
    monkeypatch.setattr(self_update, "ci_lookup", forbidden)


def _agent(w):
    from tests.agent_key_fixtures import onboarded_auth
    return onboarded_auth(("work", "research"), "sess-ci")


async def _ask(w, auth, tool, **arguments):
    transport = httpx.ASGITransport(app=w.server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8340",
                                 auth=auth) as client:
        r = await client.post(agent_rights.AGENT_TOOL_PATH,
                              json={"tool": tool, "arguments": arguments}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()


def _facts(reply: dict) -> dict:
    assert reply["ok"], reply
    return json.loads(reply["text"].split("\n")[1])


async def _all_facts(w, auth, tool: str, reply: dict, **arguments) -> dict:
    """The facts of every page of a reply, joined (later pages read at once)."""
    assert reply["ok"], reply
    head, piece = reply["text"].split("\n")[:2]
    total = int(re.search(r"page 1 of (\d+)", head).group(1))
    for n in range(2, total + 1):
        more = await _ask(w, auth, tool, page=n, **arguments)
        piece += more["text"].split("\n")[1]
    return json.loads(piece)


@pytest.mark.asyncio
async def test_an_agent_waits_for_a_run_and_reads_its_conclusion_with_no_github_call(
        wired, feed, monkeypatch):
    auth = _agent(wired)
    wired.server.brain_instance = _Brain()
    await github_state.feed.follow_once()
    assert await until_async(lambda: github_state.state.loaded)
    _no_github(monkeypatch)
    team_calls_before = len(wired.team.calls)

    feed.push(g.run(100, "queued", None, jobs=[]))
    waiting = asyncio.create_task(_ask(wired, auth, "ci_wait", repo="Nuevco/denice", sha=g.SHA,
                                       timeout_sec=20))
    await asyncio.sleep(0.3)
    assert not waiting.done(), "queued: it holds"
    feed.push(g.run(100, "in_progress", None, rev=2, jobs=[g.job(1, None, "in_progress")]))
    await asyncio.sleep(0.3)
    assert not waiting.done(), "in progress: it holds"
    feed.push(g.run(100, "completed", "failure", rev=3,
                    jobs=[g.job(1, "failure", failed_step=True), g.job(2, "success", name="lint")]))
    reply = await asyncio.wait_for(waiting, 10)

    facts = await _all_facts(wired, auth, "ci_wait", reply, repo="Nuevco/denice", sha=g.SHA)
    assert facts["status"] == "settled" and facts["runs"][0]["conclusion"] == "failure"
    jobs = {j["job_id"]: j for j in facts["runs"][0]["job_list"]}
    assert jobs[1]["conclusion"] == "failure" and jobs[1]["failed_steps"] == [2]
    assert jobs[2]["conclusion"] == "success"
    assert facts["stale"] is False
    # GitHub's words are walled, never above the block.
    head, _, block = reply["text"].partition("<session-output")
    assert "approves" not in head and "approves" in block and 'untrusted="true"' in block
    # Nothing asked GitHub, and the wait asked the team server for nothing.
    assert wired.team.calls[team_calls_before:] == [], "the wait is on JARVIS's copy"
    assert set(feed.calls) <= {"capabilities", "snapshot", "changes", "status"}
    await github_state.feed.stop()


@pytest.mark.asyncio
async def test_the_agent_reads_a_pull_request_and_the_watched_scope(wired, feed, monkeypatch):
    auth = _agent(wired)
    wired.server.brain_instance = _Brain()
    await github_state.feed.follow_once()
    assert await until_async(lambda: github_state.state.loaded)
    _no_github(monkeypatch)
    pr = _facts(await _ask(wired, auth, "pull_request_status", repo="Nuevco/denice", number=5))
    assert pr["checks_state"] == "green" and pr["mergeable_state"] == "clean"
    refused = await _ask(wired, auth, "ci_runs", repo="other/repo")
    assert _facts(refused)["status"] == "not_watched"
    assert "Nuevco/denice" in refused["text"], "the refusal names the list"
    assert (await _ask(wired, auth, "github_repos"))["ok"], "the watched list is readable too"
    await github_state.feed.stop()


@pytest.mark.asyncio
async def test_signed_out_the_tools_say_so_and_ci_wait_does_not_hold(wired, monkeypatch):
    auth = _agent(wired)
    wired.server.brain_instance = _Brain()
    github_state.state.clear()
    monkeypatch.setattr(github_state.feed, "offered", False)
    started = asyncio.get_event_loop().time()
    reply = await _ask(wired, auth, "ci_wait", repo="Nuevco/denice", sha=g.SHA)
    assert _facts(reply)["status"] == "unavailable"
    assert asyncio.get_event_loop().time() - started < 5


def test_the_right_names_the_reads_and_the_brain_has_them_too(wired):
    assert set(TOOLS) <= set(agent_rights.TOOLS["research"])
    assert set(TOOLS) <= set(wired.server.TOOL_HANDLERS)
    assert not set(TOOLS) & wired.server.ACTING_TOOLS
    specs = {s["name"] for s in agent_mcp.research_specs()}
    assert set(TOOLS) <= specs


def test_a_long_wait_is_held_to_what_each_runtime_allows():
    from jarvis import jarvis_mcp
    assert github_read.AGENT_WAIT_MAX_SEC == 300
    assert jarvis_mcp.TIMEOUT_FOR["ci_wait"] > github_read.AGENT_WAIT_MAX_SEC, \
        "the agent's MCP call outlives the longest wait"
    assert agent_mcp.CODEX_TOOL_TIMEOUT_SEC > jarvis_mcp.TIMEOUT_FOR["ci_wait"]
    assert github_read.BRAIN_WAIT_MAX_SEC < jarvis_mcp.TIMEOUT_SEC, "the brain never holds a turn"
    block = session_skill._codex_block()
    assert f"tool_timeout_sec = {agent_mcp.CODEX_TOOL_TIMEOUT_SEC}" in block
    assert "tool_timeout_sec" not in "\n".join(codex_provider.mcp_server_toml("x", {"command": "y"}))


def test_the_skill_teaches_the_tools_in_place_of_gh():
    from pathlib import Path
    skill = (Path(session_skill.__file__).parent / "session_skills" / "talk-to-jarvis"
             / "SKILL.md").read_text()
    assert "## CI and pull requests" in skill
    for tool in ("ci_wait", "ci_run", "ci_runs", "pull_request_status", "gh run watch",
                 "not_watched"):
        assert tool in skill


def test_the_pages_routes_read_the_same_copy(wired, feed):
    state = github_state.state
    state.replace_with([g.repo_record(), g.run(100)], 3, g.coverage())
    state.reached()
    github_state.feed.offered = True
    got = wired.client.get("/api/github/state").json()
    assert got["loaded"] and got["records"] == 2 and got["stale"] is False
    runs = wired.client.get("/api/github/runs", params={"repo": "Nuevco/denice"}).json()
    assert runs["status"] == "ok" and runs["runs"][0]["run_id"] == 100
    assert g.HOSTILE in runs["untrusted"]["run 100 head_commit_message"]
    one = wired.client.get("/api/github/runs/100", params={"repo": "Nuevco/denice"}).json()
    assert one["runs"][0]["conclusion"] == "success"
    assert wired.client.get("/api/github/pulls/9", params={"repo": "Nuevco/denice"}
                            ).json()["status"] == "no_pull"
