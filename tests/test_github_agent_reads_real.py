"""What an agent receives when it reads a failed CI run through JARVIS, the
way it calls the tools (signed, through `/api/agent-tool`): a run shaped
like a real Denice CI run (46 jobs, two failed, an 873-line log of long
lines with its error far down). It must get the failed jobs, their failed
step and error lines in one call, a log page whole and line by line in a
few calls, and the error's lines by `find` in one. Earlier every log line
was cut to a hundred characters and every answer to 1,500, so an agent read
nothing it could use and went to `gh` instead."""
from __future__ import annotations

import re

import pytest

from jarvis import github_api, github_state
from tests import github_fixtures as g
from tests.fixtures.waiting import until_async
from tests.test_brain_page_parity import _Brain, wired  # noqa: F401
from tests.test_github_agent_reads import _agent, _ask, _no_github, feed  # noqa: F401
from jarvis import github_wire as wire

FAILED_JOB = 157797261024
GATE_JOB = 157815794756
ERROR = ("2026-12-22T15:57:41.1234567Z ##[error]No CEF ELF found under payload/ "
         "(looked in payload/linux-x64/cef and payload/linux-x64/lib after the fixture restore)")
LOG = [f"2026-12-22T15:52:{i % 60:02d}.{i:07d}Z step {i // 40} output line {i} "
       + "x" * 90 for i in range(873)]
LOG[700] = ERROR


def _run_like_1657():
    passed = [g.job(1000 + i, "success", name=f"job {i}") for i in range(44)]
    failed = g.job(FAILED_JOB, "failure", failed_step=True, name="gpu-linux / linux")
    failed = failed.model_copy(update={"log": wire.GithubJobLog(
        state="read", read_at=g.NOW, lines=873, size_bytes=87335,
        caches=[wire.GithubCacheUse(outcome="miss", untrusted={"key": "linux-gpu-debs"})],
        annotations=[wire.GithubAnnotation(level="failure", start_line=166, end_line=166,
                                           untrusted={"message": "No CEF ELF found under payload/"})],
        untrusted={"errors": ERROR, "failed_tail": "\n".join(LOG[690:701])})})
    gate = g.job(GATE_JOB, "failure", failed_step=True, name="gate")
    return g.run(51094888603, "completed", "failure", jobs=passed + [failed, gate])


async def _serve_log(path: str):
    """The team server's log route, as its contract says."""
    job = int(re.search(r"/jobs/(\d+)/log", path).group(1))
    start = int(re.search(r"start=(\d+)", path).group(1))
    count = int(re.search(r"count=(\d+)", path).group(1))
    find = re.search(r"find=([^&]+)", path)
    if job != FAILED_JOB:
        return 404, {"error": {"code": "job_not_found"}}
    if find:
        from urllib.parse import unquote
        want = unquote(find.group(1)).casefold()
        hits = [i for i, line in enumerate(LOG) if i >= start and want in line.casefold()]
        numbers = sorted({n for i in hits for n in range(max(0, i - 5), min(len(LOG), i + 6))})
        return 200, {"job_id": job, "start": start, "total_lines": len(LOG), "find": want,
                     "matches": len(hits), "numbers": numbers,
                     "lines": [LOG[n] for n in numbers], "more": False, "next_start": None}
    return 200, {"job_id": job, "start": start, "lines": LOG[start:start + count],
                 "total_lines": len(LOG), "more": start + count < len(LOG)}


async def _calls(w, auth, tool, **arguments) -> tuple[str, int]:
    """Every page of one answer, joined, and how many calls that took."""
    reply = await _ask(w, auth, tool, **arguments)
    assert reply["ok"], reply
    text = reply["text"]
    total = int(re.search(r"page 1 of (\d+)", text).group(1))
    for n in range(2, total + 1):
        text += (await _ask(w, auth, tool, page=n, **arguments))["text"]
    return text, total


@pytest.mark.asyncio
async def test_an_agent_reads_why_a_real_shaped_run_failed_in_a_few_calls(
        wired, feed, monkeypatch):
    auth = _agent(wired)
    wired.server.brain_instance = _Brain()
    feed.caps = [wire.GITHUB_CAPABILITY, wire.GITHUB_LOGS_CAPABILITY]
    feed.push(_run_like_1657())
    await github_state.feed.follow_once()
    assert await until_async(lambda: github_state.state.loaded)
    assert await until_async(lambda: github_state.feed.logs_offered())
    _no_github(monkeypatch)
    monkeypatch.setattr(github_api, "_team_server_get", _serve_log)

    # What went wrong, in one call: both failed jobs in full, their failed
    # step, the error and the log's tail; the 44 that passed on one line each.
    text, calls = await _calls(wired, auth, "ci_run", repo="Nuevco/denice", run_id=51094888603)
    assert calls == 1, f"one call, not {calls}"
    assert "gpu-linux / linux" in text and "gate" in text
    assert ERROR in text, "the error line whole"
    assert '"failed_steps":[2]' in text
    assert "linux-gpu-debs" in text, "the cache miss's key"

    # A page of the log, every line whole and in order, in a few calls.
    text, calls = await _calls(wired, auth, "ci_job_log", repo="Nuevco/denice",
                               job_id=FAILED_JOB, start=0, count=200)
    assert calls <= 3, f"{calls} calls for 200 lines"
    for line in LOG[:200]:
        assert f"\n{line}\n" in text

    # Straight to the error.
    text, calls = await _calls(wired, auth, "ci_job_log", repo="Nuevco/denice",
                               job_id=FAILED_JOB, find="No CEF ELF")
    assert calls == 1
    assert f"700: {ERROR}" in text and f"695: {LOG[695]}" in text and f"705: {LOG[705]}" in text
    await github_state.feed.stop()


@pytest.mark.asyncio
async def test_the_brain_keeps_its_small_pages(wired, feed, monkeypatch):
    """The voice brain's answers stay at 1,500 characters a page."""
    wired.server.brain_instance = _Brain()
    feed.caps = [wire.GITHUB_CAPABILITY, wire.GITHUB_LOGS_CAPABILITY]
    feed.push(_run_like_1657())
    await github_state.feed.follow_once()
    assert await until_async(lambda: github_state.state.loaded)
    text = await wired.server.tool_ci_run({"repo": "Nuevco/denice", "run_id": 51094888603})
    assert len(text) <= wired.server.TOOL_RESULT_CAP
    await github_state.feed.stop()
