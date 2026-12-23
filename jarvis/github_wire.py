# GENERATED from team_server/teamserver/github_models.py by
# scripts/generate_messaging_contract.py. Do not edit: edit that file and
# regenerate. Both test suites check this copy is exact.
"""API models for the GitHub App's registration and status (API major 1).
Nothing here carries a key, a secret or a token."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


# Kept here, not imported, because JARVIS's copy of this module
# (jarvis/github_wire.py) must stand alone. `models.py` imports it from here.
GITHUB_LOGIN = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$"
# A repository is `owner/name`; a name is letters, digits, `.`, `_` and `-`.
REPO_FULL_NAME = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100}$"
# What an installation must grant: the App's own manifest asks for exactly
# these, read-only. A grant of `write` also satisfies `read`.
REQUIRED_PERMISSIONS = {"metadata": "read", "actions": "read", "checks": "read",
                        "statuses": "read", "pull_requests": "read",
                        "contents": "read"}
REPOS_MAX = 50
# What /version offers once the intake is built: the webhook, the snapshot
# and the change feed.
GITHUB_CAPABILITY = "github.v1"
# The log route and what is read from finished jobs and runs (logs, caches,
# annotations, artifacts, approvals, earlier attempts).
GITHUB_LOGS_CAPABILITY = "github.logs.v1"
AppState = Literal["not_configured", "ready", "store_key_missing",
                   "credentials_unreadable"]
RateLevel = Literal["ok", "low", "paused"]


class GithubAppStart(BaseModel):
    owner: str = Field(pattern=GITHUB_LOGIN, description="The organization or account that will own the App.")


class GithubAppStarted(BaseModel):
    create_url: str
    expires_at: datetime


class GithubInstallation(BaseModel):
    id: int
    account_login: str
    account_type: str
    repository_selection: str
    permissions: dict[str, str]
    suspended: bool
    install_url: str


class GithubInstallations(BaseModel):
    installations: list[GithubInstallation]
    observed_at: datetime


class GithubAppForgotten(BaseModel):
    forgotten: bool


class GithubAppView(BaseModel):
    app_id: int
    slug: Optional[str] = None
    name: Optional[str] = None
    owner_login: Optional[str] = None
    owner_type: Optional[str] = None
    html_url: Optional[str] = None
    install_url: Optional[str] = None
    source: Literal["stored", "environment"]
    created_at: Optional[datetime] = None
    created_by: Optional[int] = None


class GithubRate(BaseModel):
    """One budget. Each organization's installation has its own; the App's own
    requests (made with its JWT) are one more, with no installation."""
    installation_id: Optional[int] = None
    account_login: Optional[str] = None
    resource: Optional[str] = None
    limit: Optional[int] = None
    remaining: Optional[int] = None
    used: Optional[int] = None
    reset_at: Optional[datetime] = None
    observed_at: datetime
    level: RateLevel
    blocked_until: Optional[datetime] = None


class GithubStatus(BaseModel):
    state: AppState
    app: Optional[GithubAppView] = None
    store_key_configured: bool
    sealed_under: Optional[Literal["current", "previous"]] = None
    installations: list[GithubInstallation] = []
    installations_observed_at: Optional[datetime] = None
    rate: list[GithubRate] = []
    requests_last_hour: dict[str, int] = {}
    # Added by the webhook intake: what has been received and repaired.
    intake: Optional["GithubIntakeStatus"] = None


RepoStatus = Literal["active", "app_removed", "permissions_missing", "unreachable"]
REPO_STATUSES = ("active", "app_removed", "permissions_missing", "unreachable")
# The refusals adding or removing a watched repository answers with, and
# their HTTP status. `github_rate_limited` and `github_unavailable` (503) and
# `github_app_not_configured` (503) come from the GitHub wrapper.
REPO_ERRORS = {
    "app_not_installed": 409,
    "repo_not_found": 404,
    "repo_not_in_installation": 409,
    "permissions_missing": 409,
    "list_full": 409,
    "repo_already_watched": 409,
    "repo_not_watched": 404,
}


class GithubRepoAdd(BaseModel):
    name: str = Field(pattern=REPO_FULL_NAME,
                      description="The repository as `owner/name`.")


class GithubRepo(BaseModel):
    """One watched repository. Its numeric GitHub ID is its identity: the
    owner and name are what it is called now and follow a rename."""
    repo_id: int
    owner: str
    name: str
    full_name: str
    installation_id: int
    status: RepoStatus
    added_by: int
    added_at: datetime
    last_delivery_at: Optional[datetime] = None
    last_reconciled_at: Optional[datetime] = None
    # Added by the webhook intake (optional fields only).
    archived: bool = False
    # Its Actions caches, read each sweep: their total against GitHub's limit.
    cache_bytes: Optional[int] = None
    cache_count: Optional[int] = None
    cache_limit_gb: Optional[int] = None      # GitHub's, as it states it
    cache_retention_days: Optional[int] = None
    caches: list["GithubCache"] = []          # newest used first
    caches_observed_at: Optional[datetime] = None


class GithubCache(BaseModel):
    size_in_bytes: Optional[int] = None
    last_accessed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    untrusted: Untrusted = {}                 # key, ref


class GithubRepoList(BaseModel):
    repos: list[GithubRepo]
    limit: int


class GithubRepoRemoved(BaseModel):
    removed: bool
    repo_id: int


# -- the webhook intake ---------------------------------------------------------------
#
# Every record below is the latest state of one object. A record's structured
# fields (IDs, status, conclusion, SHAs, counts, times) are the team server's
# own facts. Everything GitHub lets other people write (titles, branch and tag
# names, workflow, job, step and check names, logins, commit messages) is kept
# apart in the record's `untrusted` map, so a reader treats it as other
# people's words and never as instructions.

Untrusted = dict[str, str]
WEBHOOK_PATH = "/api/v1/github/webhook"
WEBHOOK_MAX_BYTES = 25 * 1024 * 1024        # GitHub's delivery maximum
RUNS_KEEP_DAYS = 14
RUNS_KEEP_MAX = 200                         # per repository
CHECKS_KEEP_DAYS = 14
PULLS_CLOSED_KEEP_DAYS = 30
RELEASES_KEEP_MAX = 20
CHANGES_KEEP_SEC = 3600
CHANGES_WAIT_MAX = 25
CHANGES_PAGE_MAX = 500
SNAPSHOT_PAGE_DEFAULT = 200
SNAPSHOT_PAGE_MAX = 500
RecordKind = Literal["repo", "run", "pull", "checks", "release"]
RECORD_KINDS = ("repo", "run", "pull", "checks", "release")
CheckSource = Literal["check_run", "check_suite", "status"]
WebhookResult = Literal["accepted", "duplicate", "ignored", "pong"]
# The refusals the feed answers with, and their HTTP status.
FEED_ERRORS = {"snapshot_required": 410, "invalid_cursor": 400}


class GithubStep(BaseModel):
    number: int
    status: str
    conclusion: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    untrusted: Untrusted = {}                 # name


class GithubCacheUse(BaseModel):
    """One actions/cache restore or save, as the job's log says it."""
    outcome: str                              # hit | miss | saved
    untrusted: Untrusted = {}                 # key


class GithubAnnotation(BaseModel):
    """What GitHub reported against the job's check run (a failed job's)."""
    level: str                                # failure | warning | notice
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    untrusted: Untrusted = {}                 # path, title, message


class GithubJobLog(BaseModel):
    """What the team server read from a finished job's log, once. The log
    itself is served a page at a time by the log route."""
    state: str                                # read | unavailable
    read_at: datetime
    size_bytes: Optional[int] = None
    lines: Optional[int] = None
    caches: list[GithubCacheUse] = []
    annotations: list[GithubAnnotation] = []
    untrusted: Untrusted = {}                 # errors, failed_tail


class GithubJob(BaseModel):
    job_id: int
    run_attempt: int
    status: str
    conclusion: Optional[str] = None
    created_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    runner_id: Optional[int] = None           # None until GitHub assigns a runner
    seen: Optional[str] = None                # "webhook" or "refresh": how this copy came
    as_of: Optional[datetime] = None          # when GitHub last told the team server of it
    steps: list[GithubStep] = []
    log: Optional[GithubJobLog] = None        # None until the finished job's log is read
    untrusted: Untrusted = {}                 # name, runner_name, runner_group_name, labels


class GithubLogPage(BaseModel):
    """Lines of a finished job's log, as GitHub wrote them with secrets
    masked: other people's words, every line."""
    job_id: int
    start: int
    lines: list[str]
    total_lines: int
    more: bool
    # With `find`: the lines holding the words (case ignored), each with the
    # lines around it, and each line's number in the log (from 0); `matches`
    # counts every line holding them from `start`, and `next_start` goes on
    # from where this page stopped.
    find: Optional[str] = None
    numbers: list[int] = []
    matches: Optional[int] = None
    next_start: Optional[int] = None


class GithubAttempt(BaseModel):
    """An earlier attempt of a run that was run again, with its jobs."""
    attempt: int
    jobs: list[GithubJob] = []


class GithubArtifact(BaseModel):
    artifact_id: int
    size_in_bytes: Optional[int] = None
    expired: bool = False
    expires_at: Optional[datetime] = None
    untrusted: Untrusted = {}                 # name


class GithubApproval(BaseModel):
    """A deployment the run waits on someone to approve."""
    environment_id: Optional[int] = None
    wait_timer: Optional[int] = None          # minutes
    wait_timer_started_at: Optional[datetime] = None
    untrusted: Untrusted = {}                 # environment


class GithubRun(BaseModel):
    repo_id: int
    run_id: int
    workflow_id: Optional[int] = None
    run_number: Optional[int] = None
    run_attempt: int
    event: str
    head_sha: str
    status: str                               # GitHub's, or "unknown" for a run seen only through its jobs
    conclusion: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    run_started_at: Optional[datetime] = None
    pull_numbers: list[int] = []
    jobs: list[GithubJob] = []
    attempts: list[GithubAttempt] = []        # earlier attempts, oldest first
    artifacts: Optional[list[GithubArtifact]] = None   # None until the finished run's are read
    approvals: list[GithubApproval] = []      # while the run waits on an approval
    duration_ms: Optional[int] = None         # GitHub's run time, once finished
    stub: bool = False
    untrusted: Untrusted = {}                 # workflow_name, head_branch, display_title, head_commit_message, actor


class GithubPull(BaseModel):
    repo_id: int
    number: int
    state: str                                # open | closed
    draft: bool
    merged: bool
    head_sha: str
    head_repo_id: Optional[int] = None
    mergeable: Optional[bool] = None          # None until GitHub has computed it
    mergeable_state: str = "unknown"          # clean, blocked, behind, dirty, unstable, ...
    review_state: Optional[str] = None        # approved | changes_requested | commented
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    merged_at: Optional[datetime] = None
    untrusted: Untrusted = {}                 # title, base_ref, head_ref, author


class GithubCheck(BaseModel):
    key: str                                  # check_run:<id>, check_suite:<id> or status:<context>
    source: CheckSource
    status: str
    conclusion: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    app_id: Optional[int] = None
    required: Optional[bool] = None           # None: not known (see docs/team-server.md)
    untrusted: Untrusted = {}                 # name, app_name, description


class GithubChecks(BaseModel):
    """Every check result GitHub has reported for one commit."""
    repo_id: int
    head_sha: str
    checks: list[GithubCheck]
    updated_at: Optional[datetime] = None


class GithubRelease(BaseModel):
    repo_id: int
    release_id: int
    draft: bool
    prerelease: bool
    created_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    untrusted: Untrusted = {}                 # tag_name, name, target_commitish, author


class GithubRecord(BaseModel):
    """One object's whole latest state: upsert it, never patch it. `rev` and
    `stamp` say how new it is, so a record that arrives late never replaces a
    newer one. Exactly one of `repo`, `run`, `pull`, `checks`, `release` is
    set, the one `kind` names (none when `removed`)."""
    kind: RecordKind
    repo_id: int
    object_id: str
    rev: int
    stamp: str
    removed: bool = False
    repo: Optional[GithubRepo] = None
    run: Optional[GithubRun] = None
    pull: Optional[GithubPull] = None
    checks: Optional[GithubChecks] = None
    release: Optional[GithubRelease] = None


class GithubChange(GithubRecord):
    seq: int
    at: datetime


class GithubChanges(BaseModel):
    seq: int                                  # the newest change in `changes`, else the newest there is
    more: bool
    changes: list[GithubChange]


class GithubCoverage(BaseModel):
    """What the state holds, so a short list is never mistaken for a complete
    one."""
    runs_since: datetime
    runs_per_repo_max: int
    checks_since: datetime
    pulls_closed_since: datetime
    releases_per_repo_max: int
    truncated: list[int] = []                 # repos whose runs were cut to the cap


class GithubSnapshot(BaseModel):
    seq: int                                  # the change sequence when this snapshot began
    cursor: Optional[str] = None              # the next page, None on the last
    records: list[GithubRecord]
    coverage: GithubCoverage


class GithubWebhookAnswer(BaseModel):
    result: WebhookResult


class GithubIntakeStatus(BaseModel):
    last_verified_delivery_at: Optional[datetime] = None
    refused_last_hour: int = 0
    last_reconciliation_at: Optional[datetime] = None
    last_redelivery_at: Optional[datetime] = None
    redelivered_last_hour: int = 0
    mergeable_queue: int = 0
    paused: list[str] = []                    # organizations whose background work is paused
    repos: list[GithubRepo] = []


GithubStatus.model_rebuild()
GithubRepo.model_rebuild()
