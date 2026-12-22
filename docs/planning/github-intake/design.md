# GitHub event intake — design

Status: the six open decisions are decided (see "Decisions"), and the App is created through GitHub's app manifest flow. Pieces `app-credentials`, `watched-repositories`, `webhook-intake`, `reconciliation`, `jarvis-github-state`, `settings-watched-repositories` and `agent-reads-and-wait` are built; later pieces are design only. It answers issue #194 (GitHub event intake) and is written against the code on `main` at the time of writing.

## Purpose and acceptance

Agents that push a branch need to know whether CI passed. Today they run `gh run watch`, `gh run view` and `gh pr checks`, and every call spends the user's GitHub request budget.

This design moves that work to the team server (`team_server/`). GitHub sends webhooks to the team server. The team server verifies them, keeps the latest state of each watched repository, and uses a GitHub App for what webhooks do not carry. Each JARVIS receives that state from the team server. Agents ask their own JARVIS through the signed route and MCP server they already use.

Acceptance, from the issue: an agent waits for a CI run and reads its jobs and conclusion with zero calls on the user's GitHub account, and nothing polls GitHub or runs `gh run watch`.

## Decided before this note

- Webhooks go to the team server, which is already public, signs people in with GitHub and has administrators. There is no tunnel and no separate relay.
- The team server verifies every delivery with `X-Hub-Signature-256`, keeps the latest state per watched repository (runs, jobs and steps, pull requests with head SHA, mergeable state and required-check results, releases) and authenticates as a GitHub App for the rest: job logs, artifacts, reconciliation after missed deliveries, using conditional requests.
- An administrator defines the watched repositories. A repository is added and removed, and has the App installed on it. JARVIS shows and changes the list in Settings, Team, for administrators only, with brain tools to read and change it. Agents can query only repositories on the list.
- Each JARVIS gets the state from the team server. Agents never call GitHub.

## The flow end to end

```
GitHub ──webhook──▶ team server ──change feed (long poll)──▶ JARVIS ──signed agent tool──▶ agent
                       │  ▲                                    │
                       │  └── App API (logs, artifacts,        └── Settings, Team: the list
                       ▼      reconciliation, mergeable)
                    MongoDB: watched repos, latest state, change log
```

0. Once, an administrator creates the GitHub App from Settings, Team (see "Creating the App") and installs it on the organization.
1. An administrator adds `owner/name` in Settings, Team. JARVIS sends the add to the team server. The team server checks that the App is installed on that repository with the permissions it needs, stores the repository on the list, and backfills its recent state with a bounded number of App requests.
2. GitHub posts each event to `POST /api/v1/github/webhook`. The team server checks the signature on the raw bytes, drops duplicates by delivery ID, ignores repositories not on the list, reduces the event into the latest state of one run, job, pull request, check or release, and appends one record to a change log.
3. Each JARVIS that is signed in to a team server offering `github.v1` loads a snapshot once and then holds a long poll on the change log. A change reaches every JARVIS within one round trip, with no five-second delay.
4. JARVIS keeps the state in memory, rebuilt from the snapshot at start. Settings, the brain and agents read that copy. An agent's wait is a wait on that copy.
5. An agent calls a tool such as `ci_wait` through `POST /api/agent-tool`, signed with its own key. JARVIS answers from its copy, walls GitHub's free text as other people's words, and records the call with the agent's principal as it does for every agent tool.

What is new on each side:

| Place | New |
|---|---|
| Team server routes | App registration: `POST /api/v1/github/app/manifest` (administrator), the browser pages `GET /github-app/create/{state}`, `GET /github-app/created` and `GET /github-app/installed`, `GET /api/v1/github/app/installations` and `DELETE /api/v1/github/app` (administrator); `POST /api/v1/github/webhook` (signature, no session); `GET /api/v1/github/repos`; `PUT` and `DELETE /api/v1/github/repos/{owner}/{repo}` (administrator); `GET /api/v1/github/status`; `GET /api/v1/github/snapshot`; `GET /api/v1/github/changes`; on demand `GET /api/v1/github/repos/{owner}/{repo}/jobs/{job_id}/log` and `.../runs/{run_id}/artifacts` |
| Team server code | `github_app.py` (App JWT, installation tokens, one request wrapper that records rate-limit headers and uses ETags), `github_app_store.py` (encrypted storage of the App's credentials), `github_manifest.py` (the manifest and the registration flow), `github_repos.py`, `github_intake.py` (verify and reduce), `github_changes.py` (change log and long poll), `github_reconcile.py` |
| Team server collections | `github_app` (the one registered App, credentials encrypted), `github_app_states` (registration states, TTL 10 minutes), `github_repos`, `github_runs` (jobs and steps embedded), `github_pulls`, `github_checks`, `github_releases`, `github_deliveries` (delivery ID, TTL 7 days), `github_changes` (sequence, TTL 1 hour), `github_logs` (failed-job log cache, 7 days). Rate-limit records are held in memory and refilled by the next request. |
| Models and contract | `team_server/teamserver/github_models.py`, copied with a generated header into `jarvis/github_wire.py` and generated into `frontend/src/githubContract.ts`; `openapi.json` regenerated; `/version` gains the capability `github.v1` |
| JARVIS | `github_state.py` (cache and feed loop, started and stopped by the team connection as `MessagingRuntime.follow_once` is), `github_api.py` (`/api/github/*` for the page), agent tools in `agent_rights.TOOLS`, brain tools, a Diagnostics check |
| Agent right | The reading tools join the `research` right. See "What agents can see". |
| Brain tools | `github_repos` (read), `change_github_repo` (acting), `ci_runs`, `ci_run`, `ci_wait`, `ci_job_log`, `pull_request_status`, `releases` |
| Page | Settings, Team: a "Watched repositories" list for administrators |

The existing node exchange (`POST /api/v1/network/nodes/self`, every five seconds) is not changed. It returns the whole network snapshot to every node on every call, so it would carry GitHub state on every cycle and add up to five seconds of delay. The change log is a separate route on the same device session.

## Team server

### Webhook endpoint

- The route sits outside the session dependencies. Its only credential is the signature. The body limit for this route is raised to GitHub's delivery maximum of 25 MiB; every other route keeps its current limit.
- Order of checks: the `X-Hub-Signature-256` header is present and well formed; the HMAC-SHA256 of the raw body under the webhook secret matches (`hmac.compare_digest`, on bytes, before any JSON parsing); `X-GitHub-Hook-Installation-Target-ID` equals the App's ID. A failure answers 401 with no detail and logs the delivery ID only.
- `ping` answers 200. `installation` and `installation_repositories` update the status of listed repositories (see "Installing the App"). All other events whose `repository.id` is not on the list answer 202 and write nothing.
- The reduction is written before the answer, in one pass over a few Mongo writes, well inside GitHub's 10-second limit. Follow-up fetches (mergeable state, a missing job) go to a queue the reconciliation worker drains, never inline.
- Delivery payloads are not stored. Only reduced state is kept.
- Events are applied by object stamp, because deliveries arrive out of order. A run is replaced only by a delivery with a later `updated_at` or `run_attempt`. A job is replaced only by one with a later status, or the same status and a later `completed_at`. The stored stamp is returned in every change record.

### Events and what they feed

| Event | Feeds |
|---|---|
| `workflow_run` | the run: workflow name, event, head SHA and branch, attempt, status, conclusion, times, pull request numbers |
| `workflow_job` | the job and its steps (name, number, status, conclusion, times) inside the run |
| `check_run`, `check_suite`, `status` | the check results for a commit, which are what a pull request's required checks are judged from |
| `pull_request`, `pull_request_review` | the pull request: number, state, draft, base and head refs, head SHA, merged, review state |
| `push` | a push to a base branch marks the open pull requests on it for a mergeable refetch |
| `release` | releases |
| `repository` | rename, transfer, archive, delete |
| `installation`, `installation_repositories` | whether the App is still on each repository |

`mergeable` and `mergeable_state` are not reliable in a pull request payload (GitHub computes them after the event). The reducer stores them as unknown and queues a conditional `GET /repos/{owner}/{repo}/pulls/{number}`, repeated with a short backoff until GitHub answers with a value.

Required-check results follow decision `required-checks-permission`: the App has no Administration permission, so for a pull request the team server reports every check's result for the head SHA plus `mergeable_state` (`clean`, `blocked`, `behind`, and so on). Where a repository uses rulesets and they are readable with the base permissions (to be confirmed live in piece `watched-repositories`), the required checks are marked as such.

### Retention

The state is bounded and every answer says what it covers (`since`, `truncated`), so a short list is never mistaken for a complete one. Defaults, to be measured in piece `webhook-intake`: runs for 14 days and at most 200 per repository; checks for the head SHAs of open pull requests and the latest 30 commits per branch, 14 days; pull requests open plus closed within 30 days; the 20 newest releases.

## The GitHub App

One App per environment: staging and production each have their own, because an App has one webhook URL. Each is created through its own team server, so each has its own credentials.

**Permissions, all read-only.**

| Permission | Why |
|---|---|
| Metadata: read | required by GitHub; repository identity, rulesets |
| Actions: read | runs, jobs, steps, logs, artifacts |
| Checks: read | check runs and suites for required checks |
| Commit statuses: read | status contexts for required checks |
| Pull requests: read | pull requests, reviews, mergeable state |
| Contents: read | releases and the `push` event |

The App has no write permission and no Administration permission. It cannot re-run, cancel, comment or merge. Those are outside this design.

**Subscribed events.** `workflow_run`, `workflow_job`, `check_run`, `check_suite`, `status`, `pull_request`, `pull_request_review`, `push`, `release`, `repository`. `ping`, `installation` and `installation_repositories` are delivered automatically and are not listed in the manifest.

### Creating the App

The App is created through GitHub's app manifest flow, so nobody copies a key or secret by hand. The App is owned by the 4thWAIV organization (decision `app-owner`) and is installed on every organization whose repositories are watched: Nuevco, 4thWAIV and denice-aios (see "Installations"). Steps:

1. An administrator presses "Create GitHub App" in Settings, Team; the owning organization is 4thWAIV. JARVIS calls `POST /api/v1/github/app/manifest` (the body names the owning organization, which Settings fills in as 4thWAIV) and opens the returned address, `<PUBLIC_BASE_URL>/github-app/create/<state>`, in the browser. The call is refused while an App is already registered (`app_exists`), while the operator override below is in use (`app_from_environment`), and when no store key is configured (`store_key_missing`).
2. That page needs no session; the state, 256 random bits kept as a SHA-256 digest with the administrator's ID and the owning organization, valid ten minutes, is its credential. It serves a form with one button, "Continue to GitHub", that posts the manifest and the state to `https://github.com/organizations/4thWAIV/settings/apps/new?state=<state>`. The page needs no script, and its Content-Security-Policy allows form posts to GitHub only.
3. The manifest holds the App's name (the team's name, with the environment in staging, at most 34 characters), its home page (the team server's public address), the webhook address (`<PUBLIC_BASE_URL>/api/v1/github/webhook`, active), `redirect_url` (`<PUBLIC_BASE_URL>/github-app/created`), `setup_url` (`<PUBLIC_BASE_URL>/github-app/installed`), `public: true` (the App is installable on any account, not only its owner's; it is listed nowhere, and is installable only through its link), the read-only permissions and the events above. GitHub shows its own page, filled in; the administrator can change the name and presses Create.
4. GitHub redirects the browser to `/github-app/created?code=...&state=...`. The team server consumes the state once (a second use, an expired or unknown state is refused), exchanges the code with `POST /app-manifests/{code}/conversions` (no credential; the code is single use and lasts an hour), and receives the App's ID, slug, owner, private key and webhook secret. It stores the ID, slug, name, owner, key and webhook secret (the client ID and client secret in the answer are not stored: nothing uses the App's user sign-in), writes an audit entry and shows a page with a link to GitHub's install page for the App.
5. An administrator who owns each organization installs the App on it at `https://github.com/apps/<slug>/installations/new`, linked from Settings, Team, and chooses all repositories or selected ones. This is done once for each of Nuevco, 4thWAIV and denice-aios. GitHub returns to `/github-app/installed`, which only says it is done. The team server finds installations through `GET /app/installations`, never from that redirect.
6. The administrator adds watched repositories as described below.

Until the webhook route exists (piece `webhook-intake`) deliveries to the webhook address are refused with 404, which GitHub records as failed deliveries; they are recovered by redelivery once the route exists.

`DELETE /api/v1/github/app` (administrator) forgets the stored App's credentials on the team server. It does not delete the App on GitHub. It exists so an App whose credentials can no longer be read (a lost store key) can be created again.

### Where the credentials are kept

The team server cannot set its own hosting environment, and an API token that could would give the service control of its own hosting, so the credentials go in its database, encrypted, in the one document `github_app`.

- **Encryption.** Each secret (the private key, the webhook secret) is sealed with AES-256-GCM from the `cryptography` package the server already uses: a random 96-bit nonce per value, the field name and App ID as associated data, so a value cannot be moved to another field or App. The stored form is `{kid, nonce, ciphertext}`.
- **The key.** `GITHUB_APP_STORE_KEY`: 32 random bytes, base64url, held in the hosting environment like the other secrets and never in the database, a file or the repository. `kid` is the first eight hex digits of the key's SHA-256, so the server knows which key sealed a value. A database dump or backup alone cannot be read; it needs the environment's key too.
- **Rotation.** Make a new key. Set `GITHUB_APP_STORE_KEY` to it and `GITHUB_APP_STORE_KEY_PREVIOUS` to the old one, and redeploy. At start the server opens a value sealed under the previous key and seals it again under the current one; `GET /api/v1/github/status` reports `store_key: current` once nothing is left under the old one. Then remove `GITHUB_APP_STORE_KEY_PREVIOUS`. Losing the key leaves the credentials unreadable (status `credentials_unreadable`); the recovery is `DELETE /api/v1/github/app` and creating the App again.
- **Why this and not another way.** A secret manager or key-management service is not part of the hosting setup, and adding one for two values is more to operate than a key beside the others in the environment. Storing the values in plain text in the database would expose them to anyone with a backup. Keeping the App's own secrets in the environment by hand is the previous design, kept as an override.
- **Operator override.** `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` (the PEM; literal `\n` is accepted) and `GITHUB_APP_WEBHOOK_SECRET`, with `GITHUB_APP_WEBHOOK_SECRET_PREVIOUS` accepted during a rotation, are all optional. When all three are set they are used instead of the stored App and the manifest flow is refused. When some but not all are set, or a value is malformed (the ID is not a number, the key is not a readable RSA private key, a secret is under 32 characters, a store key is not 32 bytes of base64url), the server names the variables in `config_invalid` as it does for the OAuth values and never prints a value.
- **Neither set.** With no stored App and no override the feature is off: `GET /api/v1/github/status` says `not_configured`, and the rest of the server is unaffected.

The private key signs a nine-minute JWT used only to find installations and mint installation tokens; installation tokens last an hour, live in memory and are refreshed before expiry. No token or key is ever sent to a JARVIS, logged, or put in an error body.

These names are hosting configuration for the operator, like the existing team server secrets. The choices a person makes about this feature, creating the App and the list of watched repositories, are Settings controls (see below), and JARVIS reads no new environment name.

### Installations

One App, one webhook address. Each organization installs the App separately, and GitHub gives each installation its own ID. Deliveries from every installation arrive at the same webhook address and carry their installation ID. The team server:

- finds installations through `GET /app/installations` (App JWT) and keeps them by account: installation ID, account login and type, whether it covers all repositories or selected ones, the permissions granted, and whether it is suspended;
- mints an installation token for each installation and keeps it in memory until shortly before it expires; a request for a repository always uses the installation that covers that repository's owner;
- keeps the rate limit of each installation apart, because each organization installation has its own budget. The status route and the budget alert show them one by one, each named by its organization. A low budget in one organization does not pause the others;
- ignores a delivery from an installation that has no watched repository, and a delivery for a repository that is not on the list.

Because the App is public, anyone with its link can install it on their own account. That gives them nothing: only repositories an administrator has added are accepted, and an installation the team does not use is never asked for a token.

### Installing the App on a repository

When an administrator adds `owner/name`:

1. The name is `owner/name` (for example `Nuevco/denice`), validated by shape, and the list is capped (default 50 repositories).
2. `GET /repos/{owner}/{repo}/installation`, signed with the App JWT, finds the installation that covers the repository. 404 is refused as `app_not_installed`; the message names the organization that still needs the App installed and gives its install link, so the administrator knows what to install and where.
3. An installation token is minted and `GET /installation/repositories` must list the repository (an installation limited to selected repositories may not). Otherwise `repo_not_in_installation`.
4. The installation's granted permissions are compared with the set above. A shortfall (the App's permissions were raised and the owner has not accepted the update) is refused as `permissions_missing`, naming the permissions.
5. The repository is stored by its numeric GitHub ID, with its current owner and name, the installation ID of its organization, who added it and when. The ID survives a rename.
6. A backfill reads the recent runs, open pull requests and latest releases, in a bounded number of requests, so state exists before the first webhook.

An administrator can therefore watch only repositories in an organization where an owner has already installed the App. The App's installations are the outer limit of the list.

If the App is later uninstalled, suspended, or the repository is removed from the installation, the `installation` events set the repository's status to `app_removed` or `permissions_missing`. Its state stays, flagged, and agents asking about it receive `repo_unavailable` with the reason, not stale data presented as live. Removing a repository from the list deletes its state and sends a `repo_removed` change to every JARVIS.

### Rate limit and its visibility

Installation tokens have at least 5,000 requests an hour per installation, and each organization's installation has its own. The wrapper that makes every App request records `x-ratelimit-limit`, `x-ratelimit-remaining`, `x-ratelimit-reset` and `x-ratelimit-resource` per installation (and for the App's own JWT calls), and counts requests by purpose (backfill, reconcile, mergeable, log, artifact, add check). Conditional requests that return 304 do not count against the primary limit, and the wrapper stores an ETag for every list it polls.

`GET /api/v1/github/status` returns: the remaining budget and reset time per installation, each with its organization, the request counts by purpose in the last hour, the time of the last verified delivery and last reconciliation, the number of refused deliveries (bad signature) in the last hour, and each repository's status. The budget alert:

- Below 20 percent remaining in any installation, JARVIS's Diagnostics reads degraded naming the organization and the numbers, and a silent attention item (`github_intake`) is recorded for the administrators' JARVIS.
- Below 5 percent, background work (sweeps, mergeable refetches) for that installation's repositories pauses until its reset; administrator actions and on-demand log reads continue while any budget remains. When GitHub answers with a limit, the route returns 503 `github_rate_limited` with `Retry-After`, as the member lookup does.
- A 403 or 429 with a secondary-limit message honours `Retry-After` before any further request.

Webhook receipt costs no budget. The steady-state cost is a few conditional requests per repository every ten minutes plus on-demand reads.

## Reconciliation

Webhooks can be missed: during a deploy, an outage, or a restart.

1. **Redelivery.** At team server start and every five minutes, the server lists the App's recent deliveries (`GET /app/hook/deliveries`, App JWT) and asks GitHub to redeliver any that did not get a 2xx (`POST /app/hook/deliveries/{id}/attempts`). GitHub keeps deliveries for three days, so this recovers exact events for short outages. Redelivered events pass the same signature and duplicate checks.
2. **Sweep.** Every ten minutes, per active repository, the server makes conditional requests for the newest runs and the open pull requests. A 304 changes nothing. A change is reduced exactly as a webhook would be. A run that has been non-terminal for more than an hour is refetched on its own.
3. **Start and gaps.** After an outage longer than the redelivery window, or on a repository newly back from `app_removed`, a full backfill runs for that repository.
4. **Mergeable queue.** Drained continuously by the same worker, with backoff.

The worker runs under the fenced lease the attachment recovery worker already uses, so one replica acts at a time. Each reconciliation writes its own change records, so JARVIS learns of repairs through the same feed. Status reports the age of the last successful sweep per repository.

## Delivery to each JARVIS

`GET /api/v1/github/snapshot?repo=&cursor=` returns the state for the listed repositories a page at a time with the current change sequence. `GET /api/v1/github/changes?since=<seq>&wait=25` answers immediately when there are newer changes, and otherwise holds up to 25 seconds, then returns an empty page with the same sequence. Each change record carries the whole latest document of one object (upsert, not a diff), its stamp, and its repository, so a missed or reordered record is repaired by the next one for the same object. A repository removal is a record too. A cursor older than the change log's retention answers 410 `snapshot_required` and JARVIS reloads the snapshot.

The wait is an in-process event set by the webhook handler, with a two-second read of the newest sequence as a fallback. This assumes one replica, as the rate limiter and the upload limit already do (`railway.json`). The route is on the device session: a device and an administrator or member session over the page cannot use it, and a suspended member's sessions end as they do now.

JARVIS holds the state in memory and refills it from the snapshot at start. The team server is authoritative, so no JARVIS record is kept. If the feed is unreachable for 60 seconds, every answer carries `stale` and the feed's age; a wait returns `stale` rather than holding.

Older JARVIS builds ignore the capability and the routes, as they do for `messaging.bundles.v1`. Wire changes after this add optional fields only. `/version` names `github.v1`; JARVIS fails closed (no feature) when the server does not offer it or JARVIS is signed out.

## Agents waiting without polling GitHub

**Recommendation: a wait on JARVIS.** `ci_wait` is an agent tool that returns when the thing waited for settles, holding the call open on JARVIS's local copy. It makes no request to GitHub and none to the team server.

Parameters: `repo`; either `run_id` or `sha` (with optional `workflow` names and `expect`, a count); `timeout_sec`, at most 300 (default 300).

Settled means: for a run, `status` is `completed`. For a commit, at least one run exists for the SHA (or each named workflow, or `expect` runs), and no run for the SHA is `queued`, `in_progress` or `waiting`. A push is followed by a short interval before its run exists, so if no run appears within 60 seconds (`appear_sec`, a parameter) the answer is `no_run`, not a hang.

The answer is one of: `settled` with each run's workflow, conclusion, and each job's conclusion and failed steps; `timeout` with the current state, which the agent calls again with the same arguments; `no_run`; `stale`; `not_watched`; `repo_unavailable`. Re-calling is free, so an agent that gets `timeout` simply calls again.

Operational details for the build: `agent_mcp` needs its own timeout entry for `ci_wait` (the way `jarvis_mcp.TIMEOUT_FOR` has one for `knowledge_search`), a few seconds over `timeout_sec`; and the Codex entry written by `codex_provider.mcp_server_toml` needs a tool timeout above 300 seconds, because Codex's per-server tool timeout defaults to 60 seconds (to be confirmed on the installed version in piece `agent-reads-and-wait`). The wait is cancelled when the agent's request goes away, as `server._until_caller_leaves` does for searches. The brain gets the same tool with a short cap so it never holds a turn; when it is not settled it says what is running and the user can ask again.

**The alternative, a notification through the one-channel messages,** sends the session a queued message when its run settles. It is not recommended as the main route. An agent waiting on CI is almost always in the middle of a turn, and JARVIS sends one message per turn to a session that is between turns (`server._message_must_wait`), so the message would arrive after the agent had already given up and gone on. It suits an agent that ends its turn on purpose and wants to be woken. See decision `completion-notification`.

## What agents can see

- Agents reach the data only through `POST /api/agent-tool`, signed with the agent's own key. No new REST route is given to an agent, and the tool token, a page and a work-item key remain refused there.
- The reading tools are added to the `research` right (`agent_rights.TOOLS["research"]`): `github_repos`, `ci_runs`, `ci_run`, `ci_wait`, `ci_job_log`, `pull_request_status`, `releases`. All are reads, so `test_brain_page_parity` and the rule that no right's tools include an acting tool still hold. This avoids a migration of the existing `agent-rights.json` in each data folder, which is made once from the shipped file and not updated afterwards. A new right of its own would let rights be withheld separately and would need that migration; this is the one place the design chooses simplicity, and it is easy to split later.
- Scope is checked on JARVIS before any state is read: a repository not on the list answers `not_watched` and names the list. The state itself exists only for listed repositories, since the team server deletes a removed repository's state. A listed repository's state is visible to every agent with the right on any member's JARVIS (decision `who-can-read`).
- Every answer states its freshness (`as_of`, feed age) and its coverage (retention window, `truncated`).
- Agents get no GitHub credentials and no write operation.

### Untrusted text

Branch names, pull request titles and bodies, commit messages, workflow, job and step names, actor logins and log text can be written by anyone who can push or open a pull request. JARVIS treats all of it as other people's words: the answer's structured fields (IDs, status, conclusion, SHA, counts, times) are JARVIS's own facts, and every free-text field and every log line goes inside the untrusted block the brain's other readers of foreign text use (`server._wrap_untrusted`), for agents and brain alike, with the existing size caps. Logs are paged, never returned whole. A brain turn that has read this text is tainted for acting tools the same way a turn that read a message is.

## Settings, Team

Administrators only; other members do not see the section. The list is team data held by the team server beside the member roster, so it follows how the roster is handled: it is not a row of `settings_specs.py`, and it has a Settings control, a brain tool to read it and one to change it.

- **Page.** A "Watched repositories" list in `TeamSection.tsx`: each row shows `owner/name`, status (`active`, `app_removed`, `permissions_missing`, `unreachable`), time of the last delivery and last reconciliation, and a Remove that asks once. Above it, an input for `owner/name` and Add. A refusal appears beside Add in words, from the team server's code (`app_not_installed` with the organization and its install link, `repo_not_in_installation`, `permissions_missing`, `repo_not_found`, `list_full`, `github_rate_limited`). Non-administrators who can read the list (decision `who-can-read`) see it without the controls. A short line shows the budget when it is below the warning level. Above the list, the installations by organization (Nuevco, 4thWAIV, denice-aios, and any other) each with its repositories covered and its budget; an organization with watched repositories or named by an administrator that has no installation shows the install link.
- **Routes.** JARVIS's `/api/github/repos` (GET, PUT, DELETE) call the team server through `team_api.team_call`, the way the member calls do, and return its refusals as they are.
- **Brain.** `github_repos` reads the list with status and budget; the acting `change_github_repo` (`add`, `remove`) calls the same function as the route. Both are in `ALLOWED_TOOLS` and in `test_brain_page_parity`. Names of repositories come back in an untrusted block.
- **Catalogs.** Every word is in both the English and the Spanish catalog, with controls registered as pointer targets and ids in the UI contract.
- **Environment.** No new environment name in JARVIS; `tests/test_env_registry.py` is unchanged. `CLAUDE.md`'s Settings list gains a Team entry for the watched repositories.

## Diagnostics

The team server row gains a `github` check (degraded, never worse, as the row is today): degraded when the budget is under the warning level, the last verified delivery or last sweep is stale, deliveries are being refused, or a listed repository is not `active`. The detail gives the numbers. A silent `github_intake` attention item is recorded once on entering degraded and resolved when it clears. The feed's own state (connected, age, sequence) is a second check. A JARVIS that is signed out or on a server without `github.v1` shows the check as idle.

## Staging and production

- Each environment has its own App, webhook URL (`<PUBLIC_BASE_URL>/api/v1/github/webhook`), secret, key and database, so a delivery to one can never be applied to the other, and neither environment's list affects the other's.
- Staging watches a sandbox repository where a workflow can be triggered on demand, installed by an owner. The staging test sign-in's members are never administrators, so the list in staging is changed by a real administrator, once; the repository-list logic itself is covered by the team server test suite against a real MongoDB and a fake GitHub.
- Tests never touch GitHub: `github_app.py` sits behind a protocol like `GitHub` in `github.py`, with a fake that serves canned installation, repository and deliveries answers, counts requests, and returns rate-limit headers. Webhook fixtures are real deliveries captured from the sandbox repository (redelivered from the App's delivery list), re-signed with a test secret.
- The acceptance check runs a fake feed into a JARVIS test instance, has a signed agent call `ci_wait` while the fake pushes a run through queued, in progress and completed, and asserts the fake GitHub counted zero requests.
- The deploy workflow and the `/health/ready` contract are unchanged; the feature does not affect readiness.

## What this replaces

- **talk-to-jarvis skill.** A section "CI and pull requests" tells agents to use `ci_wait`, `ci_runs`, `ci_run`, `ci_job_log` and `pull_request_status`, and never `gh run watch`, `gh run view`, `gh pr checks` or polling in a shell loop. For a repository not on the list the answer is `not_watched`; the agent sends the user a message on its Work item asking for an administrator to add it, and does not fall back to `gh`. Agents learn it by reinstalling the skill (`python -m jarvis.session_skill install`); preflight's `session_skill` check reports a stale copy.
- **`gh` use inside JARVIS** is not changed by this issue. Package evidence readers (`evidence_readers.py`, `role_lookups.py`) and `self_update.ci_lookup` also spend GitHub requests from the user's machine. A final optional piece moves reads of watched repositories to the intake.
- **Diagnostics** gains the checks above. Nothing is removed.
- The skill is the only lever on agents' shell habits; JARVIS cannot see an agent's own `gh` calls.

## Build in pieces

Each piece is one PR, each based on the one before. Each ships its tests and its documentation changes (`docs/team-server.md`, `CLAUDE.md`, `docs/whats-new.md` where user-facing).

1. **`app-credentials`** (built with this note, team server only). The manifest flow (`POST /api/v1/github/app/manifest`, the create, created and installed pages, `GET /api/v1/github/app/installations`, `DELETE /api/v1/github/app`); the code exchange; encrypted storage with the store key and its rotation; the optional environment override; validation naming variables; `github_app.py` (JWT, installation tokens, the request wrapper with ETags and in-memory rate-limit records and the budget thresholds); `GET /api/v1/github/status`; runbook entries including rotation. No capability yet.
2. **`watched-repositories`.** `github_repos`, the add check against the App, list, remove, audit entries, `github_models.py`, `openapi.json`, and the generator extended to produce `jarvis/github_wire.py` and `frontend/src/githubContract.ts` (the existing generator and `--check` cover them).
3. **`webhook-intake`.** The webhook route, signature and duplicate checks, reducers, collections, the change log, snapshot and changes routes, backfill on add, and the `github.v1` capability.
4. **`reconciliation`.** Redelivery, sweeps, the mergeable queue, stuck-run refetch, the budget thresholds and `github_rate_limited`.
5. **`jarvis-github-state`.** The JARVIS client, feed loop and in-memory state, `/api/github/*` routes, the Diagnostics checks and the attention item.
6. **`settings-watched-repositories`.** The Team section's Create GitHub App button, install link and list, both catalogs, UI contract ids, `github_repos` and `change_github_repo`, `CLAUDE.md` Settings entry.
7. **`agent-reads-and-wait`.** The agent and brain reading tools, `ci_wait` with the timeouts for both agent runtimes, the untrusted wrapping, the `research` right's tool list, the skill section, the acceptance test.
8. **`logs-and-artifacts`.** On-demand job logs with paging and the failed-job cache from decision `log-storage`; the artifact list and, when an agent need is shown (decision `artifact-bytes`), download of artifacts up to 25 MiB.
9. **`own-reads-through-intake`** (optional). Package evidence and `self_update.ci_lookup` read watched repositories from the intake.

Pieces 1 to 4 are team server only and deploy without any JARVIS change. Pieces 5 to 7 give the acceptance behaviour.

## Prerequisites outside the code

- An organization owner, signed in on GitHub, presses Create on GitHub's filled-in page and installs the App, once per environment. Nobody handles a key or secret.
- The operator sets `GITHUB_APP_STORE_KEY` in each environment's hosting variables before the first creation.
- Before piece `watched-repositories` is merged, two API facts are checked live against a test repository: whether rulesets' required checks are readable with Metadata alone, and the Codex tool timeout (needed by `agent-reads-and-wait`).

## Decisions

All six were put to the owner and approved as recommended.

- **`app-owner`: the organization.** The App survives a person leaving and organization owners control installation. The manifest is posted to the organization's settings page.
- **`required-checks-permission`: omit Administration read for now.** The App has no Administration permission. Agents get every check's result and `mergeable_state`. The permission is added later only if `blocked` proves too coarse for agents.
- **`who-can-read`: every member's JARVIS.** The CI state of every watched repository reaches every member's JARVIS and their agents.
- **`log-storage`: cache failed-job logs only.** Seven days, at most 10 MiB each; other logs are passed through and not stored.
  Amended by Tim on 2026-12-08 (issue #221): every finished job's log is read once (for its cache hits and misses, errors and failed steps), and the kept logs are evicted least recently used while their total is over the cap or the database's drive is short of space; seven days unused at most, the last 10 MiB of each.
- **`artifact-bytes`: list, and download only when an agent need is shown.** Listing is in this issue. Download of artifacts up to 25 MiB is built only when an agent need is shown.
- **`completion-notification`: not now.** No watch registration and no completion message; the wait is the one route.
