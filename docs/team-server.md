# Team server — operator runbook

The team server (`team_server/`) is a small FastAPI service, deployed on its own, that gives one team GitHub sign-in, administrator-managed membership and a way to connect JARVIS to it. It is separate from JARVIS: its own dependencies (`team_server/requirements.txt`), its own image (`team_server/Dockerfile`) and its own tests. JARVIS keeps working, voice and agents included, when the team server is down or was never set up.

The first release has sign-in and sign-out, the team's creation on the first administrator's sign-in, members (add, suspend, re-enable, promote, demote, remove before first sign-in), device pairing for JARVIS, connection status, version and health, and the team's network: every paired JARVIS backend, its presence and load, and the server's own health. Messages between members (below) are always on; `/version` lists exactly what it offers (`network`, `messaging.v1`, `messaging.bundles.v1` and `messaging.bundles.cites.v1` among its capabilities).

## Configuration

Set in the hosting environment (Railway variables). Never put values in files or the repository.

| Name | Required | Meaning |
|---|---|---|
| `PORT` | yes | Port to listen on (`0.0.0.0:$PORT`). |
| `PUBLIC_BASE_URL` | yes | The server's public https origin, no path. The GitHub OAuth App's homepage must equal it and its callback must equal it plus `/auth/github/callback`. |
| `MONGODB_URI` | yes | MongoDB connection string for a user restricted to one database. |
| `MONGODB_DATABASE` | yes | That database's name. |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | yes | The GitHub OAuth App (identity only; no scopes are requested). |
| `TEAM_NAME` | for bootstrap | The team's name, used once, when the team is created. |
| `INITIAL_ADMIN_GITHUB_ID` | for bootstrap | Numeric GitHub user ID of the first administrator. Remove it after the team exists. |
| `GITHUB_APP_STORE_KEY` | to create the GitHub App | 32 random bytes, base64url. Seals the App's private key and webhook secret in the database (see "The GitHub App"). Never stored in the database. |
| `GITHUB_APP_STORE_KEY_PREVIOUS` | during a rotation | The key that sealed the App before; removed once rotation is done. |
| `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_APP_WEBHOOK_SECRET` | no | An operator's override of the stored App: all three or none. Used instead of the stored App. |
| `GITHUB_APP_WEBHOOK_SECRET_PREVIOUS` | no | The webhook secret before a rotation of the override; accepted alongside the current one. |
| `TEAM_SERVER_DEV_INSECURE` | never in hosting | `1` allows a plain-http loopback `PUBLIC_BASE_URL` for local development. |
| `TEST_SESSION_KEY_SHA256` | staging only | SHA-256 hex digest of the staging test key; turns on the test sign-in (below). Set anywhere but staging, the server refuses to start with `config_invalid`. |
| `RAILWAY_ENVIRONMENT_NAME` | set by Railway | The Railway environment's name. The test sign-in exists only when it is `staging`. |
| `TEAM_SERVER_FILE_MAX_BYTES`, `TEAM_SERVER_PACKAGE_MAX_BYTES`, `TEAM_SERVER_STAGING_QUOTA_BYTES`, `TEAM_SERVER_STAGING_EXPIRY_SEC`, `TEAM_SERVER_UPLOAD_STREAMS_MAX`, `TEAM_SERVER_UPLOAD_IDLE_TIMEOUT_SEC` | no | File limits, each only ever lower than its default: 25 MiB per file, 100 MiB per message, 200 MiB of unsent staged files per member, staged files kept 24 h, 2 uploads at once per member, an upload idle for 60 s is ended. A value above the default, zero or not a whole number is `config_invalid`, by name. |

Missing or malformed values are reported by name in the log and `/health/ready` answers 503 `config_invalid`; values are never printed.

## Health and the running commit

- `GET /health/live` — the process is up.
- `GET /health/ready` — 200 when configuration is valid, MongoDB answers within the time limit and indexes exist. `reason: awaiting_bootstrap` means no team yet but bootstrap is configured. 503 reasons: `config_invalid`, `database_unavailable`, `recovery_required` (no team data and no bootstrap configured: restore or configure a fresh installation).
- `GET /version` — service version, the Git commit the image was built from, API major version, the stable server ID and capabilities.

Railway's health check only gates a rollout; it does not watch the service afterwards. The `team-server-health` workflow (`.github/workflows/team-server-health.yml`) asks staging and production `/health/ready` every 15 minutes, three tries each; a failed run is the alert, which GitHub emails to whoever last changed that schedule. Scheduled runs happen only once the workflow is on the default branch; run it by hand from the Actions tab to check it.

## The GitHub App

The team server reads CI and pull request state through one GitHub App, owned by the 4thWAIV organization and installed on each organization whose repositories are watched. It is read-only: Metadata, Actions, Checks, Commit statuses, Pull requests and Contents, with no write and no Administration permission. This section covers its credentials and rate limits; the design is `docs/planning/github-intake/design.md`.

### Creating it

An administrator creates the App once per environment, through GitHub's app manifest flow, so nobody copies a key or secret.

1. The operator sets `GITHUB_APP_STORE_KEY` in the environment's variables. Make it with `python3 -c 'import os,base64; print(base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode())'` and enter it in Railway without printing it elsewhere.
2. An administrator calls `POST /api/v1/github/app/manifest` with `{"owner": "4thWAIV"}` (Settings, Team does this once it has the control) and opens the `create_url` it returns in a browser. The page is valid for ten minutes and needs no sign-in; its address is its credential.
3. The page has one button, which posts the manifest to GitHub for the owning organization. GitHub shows its own filled-in page. The administrator, who must own that organization, presses Create.
4. GitHub redirects to `/github-app/created`; the team server exchanges the code for the App's ID, private key and webhook secret and stores them sealed. The page then links to GitHub's install page.
5. An owner of each of Nuevco, 4thWAIV and denice-aios opens `https://github.com/apps/<slug>/installations/new` and installs the App on it. The App is created installable on any account (`public: true`) and is listed nowhere; only its link installs it.

`GET /api/v1/github/status` (any signed-in member) says whether the App is `ready`, `not_configured`, `store_key_missing` or `credentials_unreadable`, lists the installations it has seen by organization, and gives each installation's rate limit and the App's own, with the requests made in the last hour by purpose. `GET /api/v1/github/app/installations` (administrator) reads the installations from GitHub now. `DELETE /api/v1/github/app` (administrator) forgets the stored App on the team server only; it does not delete the App on GitHub.

### Watched repositories

The list of repositories the team server watches is the `github_repos` collection, one document per repository keyed by its numeric GitHub ID (a rename keeps it). At most 50 repositories.

- `GET /api/v1/github/repos` (any signed-in member) lists them with each one's status, installation, who added it and when.
- `POST /api/v1/github/repos` (administrator) adds `{"name": "owner/name"}`. The team server asks the App, not the administrator's GitHub account: it finds the installation covering the repository, checks the installation lists it and checks it grants every permission the App asks for. Refusals: `app_not_installed` (409; names the organization still needing the App and gives its install link in `organization` and `install_url`), `repo_not_in_installation` (409, the installation is limited to selected repositories and this is not one), `repo_not_found` (404, the App is installed on every repository of the organization and GitHub has no such repository), `permissions_missing` (409, names them, the owner has not accepted the App's update), `list_full`, `repo_already_watched` (409), and `github_rate_limited` or `github_unavailable` (503).
- `DELETE /api/v1/github/repos/{repo_id}` (administrator) removes one; `repo_not_watched` (404) when it is not on the list.

Each add and remove writes an audit entry (`github_repo_added`, `github_repo_removed`). An add then backfills the repository (see "Reconciliation"); a failed backfill never fails the add. A remove deletes the repository's state and tells every JARVIS (`repo` record, `removed`). JARVIS reads no new environment name, and Settings, Team has the controls: an administrator's Create GitHub App, an Install link for each organization, and the watched list's Add and Remove.

Deliveries GitHub sent to `/api/v1/github/webhook` before the route existed were answered 404 and recorded as failed; the redelivery in "Reconciliation" recovers those GitHub still keeps (three days).

### The webhook

`POST /api/v1/github/webhook` takes GitHub's deliveries. It has no session: the signature is the credential. In order: `X-Hub-Signature-256` must be `sha256=` and 64 lower-case hex digits; the HMAC-SHA256 of the exact raw bytes under the webhook secret (or `GITHUB_APP_WEBHOOK_SECRET_PREVIOUS` during a rotation) must match, compared in constant time before any JSON is read; `X-GitHub-Hook-Installation-Target-ID` must be this App's ID. A failure answers 401 `not_accepted` with no detail, logs the delivery ID only and counts in the status (`intake.refused_last_hour`). With no App set up the route answers 404. The body limit for this route is GitHub's 25 MiB; every other route keeps 16 KiB.

After the checks: `ping` answers 200 `pong`; a delivery whose `X-GitHub-Delivery` was already reduced answers 200 `duplicate` and changes nothing; an event whose `repository.id` is not on the list answers 202 `ignored` and writes nothing; anything else is reduced and answers 200 `accepted`. A delivery is remembered (`github_deliveries`, seven days) only after it was reduced, so GitHub's redelivery of one that failed is processed. Delivery payloads are never stored, only the reduced state, and the reduction is written before the answer. Follow-up fetches (a pull request's mergeable state) go to a queue, never inline.

What each event feeds:

| Event | Reduced into |
|---|---|
| `workflow_run` | the run: workflow, event, head SHA, branch, attempt, status, conclusion, times, pull request numbers |
| `workflow_job` | the job and its steps, inside its run (a job that arrives first makes a `stub` run, which the run's own delivery replaces) |
| `check_run`, `check_suite`, `status` | the commit's check results, one list per head SHA |
| `pull_request`, `pull_request_review` | the pull request: state, draft, merged, base and head, head SHA, mergeable state, review state |
| `push` | queues a mergeable refetch for each open pull request on that branch |
| `release` | the release (deleted removes it) |
| `repository` | rename, transfer, archive, delete (`unreachable`) |
| `installation`, `installation_repositories` | the repository's status: `app_removed`, `permissions_missing`, or `active` again (which also clears its backfill so it is read in full) |

Deliveries arrive out of order, so each object is applied by its own stamp. A run is replaced only by a later `run_attempt`, or the same attempt and a later `updated_at`; a new attempt drops the old attempt's jobs. A job is replaced only by one with a later status (queued, waiting, in progress, completed), or the same status and a later `completed_at`. A pull request is replaced only by one not older, and what was known of its mergeability and reviews is kept while its head and base are the same. A check result is replaced by a later `updated_at`. `mergeable` and `mergeable_state` in a payload are never believed: they are stored `null` and `unknown` and the pull request is queued.

Required checks: the App has no Administration permission (decision `required-checks-permission`), so a pull request is judged from every check result for its head SHA plus `mergeable_state`. Every check carries `required: null` (not known). Whether a ruleset's required checks are readable with the base permissions has not been confirmed live and nothing here relies on it.

Free text anyone can write (titles, branch and tag names, workflow, job, step and check names, logins, commit messages) is stored as data and served only in each record's `untrusted` map, cut to 2,000 characters; every other field is the team server's own fact (IDs, status, conclusion, SHAs, counts, times). A reader must treat the `untrusted` map as other people's words.

### What a JARVIS reads

Both routes need a paired JARVIS's device session (a browser session or an administrator's page cannot use them: 403 `device_required`). The server offers the capability `github.v1` in `/version`; a JARVIS that does not see it uses none of this.

- `GET /api/v1/github/snapshot?repo=&cursor=&limit=` is the state of the watched repositories (or the one `repo` names, by ID or `owner/name`), a page at a time: `repo` records first, then `run`, `pull`, `checks` and `release`. The change sequence is read once before the first page and carried in the cursor. Every page says what the state covers (`coverage`: the run and check windows, the caps, and the repositories whose runs were cut to the cap), so a short list is never mistaken for a complete one.
- `GET /api/v1/github/changes?since=<seq>&wait=<s>&limit=` returns the changes after `since`, at once when there are some and otherwise after holding up to 25 seconds, then empty with the same sequence. Each change carries the whole latest document of one object (upsert, never a patch), its `stamp` and `rev` (a record that arrives behind a newer one for the same object is dropped by `rev`), and `removed` when the object is gone. The log keeps one hour. A `since` older than that, or beyond the newest, answers 410 `snapshot_required` and the JARVIS loads the snapshot again. The wait is an in-process event with a two-second read as a fallback, which assumes one replica, as the rate limiter and the upload limit already do.

Retention, with every answer saying what it covers: runs 14 days and at most 200 a repository; check results 14 days (the head of an open pull request is kept); pull requests open, and closed within 30 days; the 20 newest releases. A pass prunes hourly and tells JARVIS of each removed object.

### Reconciliation

A worker (`github_reconcile.py`) runs under a lease (`github_worker`) so one replica acts at a time; it starts with the server and passes every 30 seconds. It uses only the App, never a person's GitHub account, and each request counts against its installation's own budget (see "Rate limits").

1. Redelivery, at start and every five minutes: the App's recent deliveries (`GET /app/hook/deliveries`, three pages at most) are read and GitHub is asked to deliver again (`POST /app/hook/deliveries/{id}/attempts`) any that never got a 2xx, within the three days GitHub keeps them, skipping one already reduced here. A delivery is asked for at most three times, ten minutes apart, 50 a pass. The redelivery comes back through the webhook route, so it passes the same checks. `intake.redelivered_last_hour` counts them.
2. Sweep, every ten minutes for each active repository: conditional requests (`If-None-Match`) for the newest 30 runs and the open pull requests. A 304 changes nothing; a change is reduced exactly as a webhook would be, and a changed run has its jobs read again. A pull request open here but missing from GitHub's open list is fetched on its own. A run not complete and not updated for an hour, and a run known only by a job, is fetched on its own (at most once every ten minutes); a run GitHub no longer has is dropped.
3. Backfill, when a repository is added, comes back from `app_removed`, or has not been reconciled for longer than GitHub keeps deliveries: the newest 30 runs, the jobs of the 10 newest (and of every run not complete), the open pull requests, the check runs and statuses of 10 pull request heads and the 20 newest releases, in at most 40 requests. Under budget pressure it stops early and the next pass finishes it.
4. The mergeable queue, drained every pass: each pull request that waits is fetched; while GitHub answers `null` the wait grows 10, 20, 40, 80, 160 then 300 seconds, and after eight tries it is dropped and the state stays `unknown`. An entry for a pull request that is gone, or a repository no longer active, is dropped.

`GET /api/v1/github/status` adds `intake`: the last verified delivery, deliveries refused and redelivered in the last hour, the last reconciliation and redelivery, the mergeable queue's length, the organizations whose background work is paused, and each repository's status with its last delivery and last reconciliation (the age of its last successful sweep).

### Where the credentials are

In the database, in the one document `github_app`, each of the private key and webhook secret sealed with AES-256-GCM under `GITHUB_APP_STORE_KEY` (a random nonce each, the field and App ID as associated data). A database backup alone cannot open them. The client ID and client secret GitHub returns are not stored. Neither the key, the secret nor a token is logged or returned by any route.

If `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` (the PEM; `\n` is accepted for newlines) and `GITHUB_APP_WEBHOOK_SECRET` are all set they are used instead of a stored App, and the manifest flow and `DELETE` are refused (`app_from_environment`). Setting some but not all, a key that is not a readable RSA private key, a secret under 32 characters or a store key that is not 32 bytes of base64url is `config_invalid`, naming the variable and never its value.

### Rotating the store key

1. Make a new key (command above).
2. Set `GITHUB_APP_STORE_KEY` to the new key and `GITHUB_APP_STORE_KEY_PREVIOUS` to the old one. Redeploy. At start the server opens the App under the previous key and seals it again under the new one.
3. Check `GET /api/v1/github/status` reads `ready` and `sealed_under: current`.
4. Remove `GITHUB_APP_STORE_KEY_PREVIOUS`.

If the key is lost the status reads `credentials_unreadable` (or `store_key_missing` with no key set). Set a key, call `DELETE /api/v1/github/app`, and create the App again; installations must be redone, because a new App has a new ID.

### Rotating the App's own private key or webhook secret

On GitHub, in the App's settings, generate a new private key and delete the old one afterwards, or change the webhook secret. For a stored App, `DELETE /api/v1/github/app` and create it again is the supported way; with the override, change the variables (`GITHUB_APP_WEBHOOK_SECRET_PREVIOUS` keeps the old secret accepted until the redeploy is done).

### Rate limits

Each installation has its own limit (at least 5,000 requests an hour); the App's own JWT calls have another. The status shows each, with the organization's name. Below 20 percent remaining an installation reads `low` (JARVIS's Diagnostics degrades on it); below 5 percent it reads `paused`, and background work for it (sweep, backfill, mergeable refetch) is refused until its reset time, which the status shows in `intake.paused` and the next passes skip without a request, while an administrator's or on-demand request goes on. A low budget in one organization pauses nothing for the others. A limit GitHub reports (`Retry-After`, or an exhausted budget) is waited out before any further request, and a route that hit it answers 503 `github_rate_limited` with `Retry-After`. Conditional requests answered 304 cost no primary budget; the ETags are kept in memory.

## The network

Every paired JARVIS sends `POST /api/v1/network/nodes/self` every five seconds with its device session, and the answer is the whole team's network snapshot, so one request carries both directions. The update holds the node's ID, device name and version, the machine's CPU and memory, each brain's account as a keyed reference with its quota windows, and the last human activity as a sequence number, an age and a source. It holds no prompts, transcripts, commands, paths, credentials or account emails, and every field is bounded (a value out of range is 422).

- A node belongs to the member whose session first published it; nobody else can publish under its ID (403), and a member has at most 16 nodes.
- An update from an older boot of the node, or one whose sequence is not above the last stored, is refused with 409. A repeated activity sequence never moves the human time.
- Presence is worked out when the snapshot is built: online within 15 s of the last update, delayed up to 45 s, then offline. A suspended or departed member's nodes are not in the snapshot.
- A node that has sent nothing for 30 days is removed.
- The snapshot also carries the server's own health: a database ping every five seconds, the last node write that succeeded, the last database error by class name only, uptime, CPU and memory, and a short history. When the database cannot be reached the route answers 503 with that health.
- The team's account key (random, 256 bits) is made the first time a paired JARVIS asks for its status and is kept on the team record. It is given only to device sessions, in `GET /api/v1/status`, and is never logged. JARVIS keys its brain account references with it, so one subscription on two machines counts once.

## Messages

Messaging is always on; there is no switch and no variable for it. A `team_settings` document left from the switch there used to be is not read, and `TEAM_SERVER_MESSAGING` is ignored.

A paired JARVIS sends its owner's approved messages to members (`POST /api/v1/messages`), and each JARVIS reads what its owner may see with a resumable scan (`/api/v1/messages/sync`). Only device sessions use these routes. The server checks the sender's session, that the sending node is the sender's (a node is bound to the member who first used it, for good), that the recipient is an active member, that a reply's parent and any linked message are ones both of them can see, the content digest, and that an idempotency key is not reused for a different message. It does not see or check the owner's approval: each JARVIS is trusted to send only what its owner approved.

- An accepted message is immutable and never deleted in this release; a message nobody may see is answered exactly like one that does not exist (`message_not_found`), administrators included.
- The send body may be up to 128 KiB, counted as it is read; other JSON routes keep the 16 KiB limit.
- Receipts (received, read) and each owner's work state on a conversation are their own records. Which of an owner's JARVIS announces an arrival is a 30-second lease per message; a node that dies mid-announcement is taken over when it lapses, so an arrival may be said twice, never lost.

Files go up before the message that names them: each upload is streamed (from byte 0 on every attempt, counted as it arrives whatever `Content-Length` says), verified by size and SHA-256, and pinned to its message when the message is accepted. Downloads go only through an accepted message the viewer may see, as `application/octet-stream` with an `attachment` disposition and a sandboxing CSP.

A recovery worker runs every 60 s under one fenced 120 s lease, so only one replica acts at a time: a pin older than an hour whose message was accepted is marked published; one with no accepted message is released; expired staged files are deleted with their bytes; upload attempts nobody chose are swept after an hour. Nothing an accepted message names is ever deleted. The upload concurrency limit is held in the process, which is right for the one replica `railway.json` runs.

## Staging test sign-in

Staging has a test sign-in so a workflow can pair test backends with no GitHub login and no Approve click. Production can never have it.

- `POST /api/v1/test/device-sessions` with `Authorization: Bearer <test key>` and the body `{"member": "test-a" | "test-b", "device_name": "..."}` returns an ordinary device session, which JARVIS stores in the Keychain exactly as after a pairing.
- `test-a` and `test-b` are ordinary members (never administrators) with GitHub IDs -1 and -2, which no real account has. They are added on first use. Their sessions renew while used, like anyone's (12 hours idle, 30 days at most), and end with **End sessions** or `revoke-all-sessions` like anyone's.
- The route exists only when `RAILWAY_ENVIRONMENT_NAME` is `staging` and `TEST_SESSION_KEY_SHA256` is set. A wrong or missing key gets the same 404 as a route that does not exist. The route is not in `openapi.json`, and every use is written to the audit history before the session is issued.
- The key is 256 random bits. It is kept only in the Keychain of the Mac that runs the tests (service "JARVIS team server staging test key", account "staging"); Railway holds only its SHA-256 digest.

**Rotating the key.** Make a new key straight into the Keychain (through `security -i` on stdin, so it is never printed or on a command line), then print only its digest:

```sh
python3 -c 'import secrets; print("add-generic-password -U -s \"JARVIS team server staging test key\" -a staging -w " + secrets.token_urlsafe(32))' \
  | security -i
security find-generic-password -s "JARVIS team server staging test key" -a staging -w \
  | tr -d '\n' | shasum -a 256 | cut -d' ' -f1
```

Set the printed digest as `TEST_SESSION_KEY_SHA256` in the staging environment only (Railway redeploys). The old key gets 404 from then on. Sessions it issued earlier stay valid while used (up to 30 days); end them with **End sessions** for `test-a` and `test-b` if the old key may have leaked.

**Removing the test sign-in.** Delete `TEST_SESSION_KEY_SHA256` from staging (Railway redeploys; the route is then gone and answers 404), end the test members' sessions, and delete the key from the Keychain:

```sh
security delete-generic-password -s "JARVIS team server staging test key" -a staging
```

The test members stay in the roster as ordinary members; suspend them from Settings → Team → Manage members if wanted (a member who has signed in cannot be removed). Their offline nodes are removed after 30 days.

## Deploying

A merge to main that changes `team_server/` deploys staging, then production, automatically once the team server tests pass. The merge is the release decision. The `deploy-staging` and `deploy-production` jobs of `.github/workflows/team-server.yml` do it, one environment at a time:

1. Read the environment's `/version`. When the commit it reports is known and `team_server/` is the same there as in this commit, the environment is already current and is skipped. An unknown or unreadable commit deploys.
2. Skip when main has moved on since this run's commit: the newer run deploys.
3. Package this commit with `team_server/package.sh` (so `/version` names it) and upload it with `railway up --ci` to the `team-server` service in that environment.
4. Wait, up to 10 minutes, for `/health/ready` to answer 200 and `/version` to report this commit; otherwise the job fails.

Production runs only after staging passed or was skipped. Main runs are never cancelled, and each environment's deploys run one at a time. Each job's summary gives the environment, the commit and the `/version` commit it saw.

**Re-running a deploy.** Actions → team-server → Run workflow (on main). It always checks, whatever changed, so it catches up an environment after a failed deploy.

**Emergency path only.** By hand, from a clean commit:

```sh
bash team_server/package.sh /absolute/empty/dir
bash <path-to>/team-server-deploy.sh staging /absolute/empty/dir
```

`package.sh` refuses when `team_server/` has uncommitted changes. The deploy wrapper uploads only that directory to the Railway service; Railway builds the Dockerfile, waits for `/health/ready` and then switches traffic. The next automatic deploy replaces whatever this put there.

### One-time setup

The deploy jobs use GitHub environments `staging` and `production` (deployment branch: main only), each with the secret `RAILWAY_TOKEN`, a Railway project token for that environment:

1. In Railway, open the project → Settings → Tokens and create a token for the `staging` environment, and another for `production`.
2. Store each one in its GitHub environment, entering the value at the prompt:

```sh
gh secret set RAILWAY_TOKEN --env staging --repo 4thWAIV/jarvis
gh secret set RAILWAY_TOKEN --env production --repo 4thWAIV/jarvis
```

### Rollback

Railway keeps earlier deployments. To go back: in the Railway dashboard, open the `team-server` service in the environment, choose the previous successful deployment and use **Redeploy**; or package and deploy the previous commit as above. Check `/version` shows the intended commit and `/health/ready` is 200. The data model is versioned (`schema_version: 1`); a rollback across a schema change needs that release's notes. A rollback by redeploying an older deployment is overwritten by the next merge to main that changes `team_server/`.

## First administrator (bootstrap)

1. With `TEAM_NAME` and `INITIAL_ADMIN_GITHUB_ID` set, the configured person opens the server's address and chooses **Sign in with GitHub**.
2. The server creates the team with that person as its administrator, once. Anyone else signing in before then is refused, and two simultaneous first sign-ins still make one team.
3. Remove `INITIAL_ADMIN_GITHUB_ID` from the environment afterwards. Changing it later never adds an administrator: the team record is what counts.

## Members

Administrators manage members from JARVIS (Settings → Team → Manage members): look up a GitHub username, confirm the account and role, and add it. The person can then sign in. There is no open registration and no invitation link; the server address is not a secret and grants nothing by itself.

The lookup (`/api/v1/team/members/resolve`, and adding someone not yet on the roster) asks GitHub's public API as the OAuth App, with `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` as HTTP Basic credentials: 5,000 requests an hour for the app instead of 60 an hour shared by everyone on Railway's outbound IP. When GitHub limits it (403 or 429 with no allowance left, or a `Retry-After`), the route answers 503 `github_rate_limited` with a `Retry-After` header and a message giving the UTC time to try again, which JARVIS shows beside **Look up**; any other failure is 503 `github_unavailable`. Every GitHub answer but 200 or 404, from a lookup or from sign-in's `/user`, is logged in one line: `github lookup answered 403: limit= remaining= used= resource= reset=<UTC> retry_after= request_id= message='…'` (GitHub's own message, cut to 200 characters). It never carries the login looked up or any credential. Successful calls log the allowance left at debug level. `recover-admin` has no credentials and looks up unauthenticated.

Suspending someone ends all their sessions at once; re-enabling them does not revive those sessions. The team always keeps at least one active administrator; a change that would leave none is refused. At most 100 members.

## Sessions

A session renews while it is used: every request moves its expiry to 12 hours from now (the node update every five seconds counts), and the stored expiry is written at most every five minutes. It ends after 12 hours unused, or 30 days after it was issued however much it is used; people sign in again after that. Every answer that carries `session_expires_at` shows the moved time. JARVIS keeps its session in the macOS Keychain. Signing out (or Disconnect in JARVIS) ends the session on the server. Revoking the app's access on GitHub does **not** end an existing team-server session; suspend the member or use **End sessions** to do that immediately.

## Rotating secrets

- **GitHub client secret**: generate a new secret on the OAuth App, set `GITHUB_CLIENT_SECRET` in the environment (Railway redeploys), confirm a sign-in works, then delete the old secret on GitHub. Existing sessions are unaffected.
- **MongoDB password**: change the restricted user's password in Atlas, update `MONGODB_URI`, confirm `/health/ready` is 200.
- **Staging test key**: see "Staging test sign-in" above.
- **Ending every session** (suspected leak): run `revoke-all-sessions` below.

## Recovery

Run with the database credentials in the environment (`MONGODB_URI`, `MONGODB_DATABASE`), from a machine with the service's dependencies (for example `pip install -r team_server/requirements.txt` in a virtual environment, then `cd team_server`). These commands are never reachable over HTTP.

```sh
python -m teamserver.recover status
python -m teamserver.recover recover-admin --github-id 863470 --confirm-login tistocks --reason "lost access"
python -m teamserver.recover revoke-all-sessions --reason "restored backup"
```

`recover-admin` looks the numeric ID up on GitHub and refuses unless its current login is the one named; it makes that person an active administrator, ends their earlier sessions and records the action. It does not reopen first-sign-in bootstrap.

### Restoring a backup

Never restore over the shared cluster. Restore into an isolated target (a separate cluster, or a local MongoDB), check the team with `status`, then:

1. Point the service at the restored data (or copy the restored database back by the agreed procedure).
2. Run `revoke-all-sessions` **before** anyone reconnects, so no session from the backup's time is honoured.
3. Check `/health/ready` and that the administrator can sign in.

## What is stored

One MongoDB database: `installation` (server ID), `team` (the team and its roster, one document), `sessions` (SHA-256 of each session credential, never the credential), `oauth_states` and `device_authorizations` (short-lived, one-use), `audit` (administrative history, kept 90 days), `network_nodes` (each JARVIS backend's current record, removed 30 days after its last update) and `network_meta` (the snapshot's revision). With the GitHub intake: `github_app` (the App, credentials sealed), `github_repos`, `github_runs` (jobs and steps inside), `github_pulls`, `github_checks`, `github_releases`, `github_changes` (kept one hour), `github_meta`, `github_deliveries` and `github_redeliveries` (seven days), `github_mergeable` and `github_worker` (the lease). No webhook payload is kept. With messaging: `messages` (accepted messages, immutable), `message_receipts`, `message_work`, `message_announcements`, `messaging_nodes` (node bindings), `message_sync` (scan continuations by digest, expiring), `attachment_staging`, `attachment_attempts`, `attachment_recovery` and the GridFS bucket `attachment_bytes`. Messaging logs carry ids, revisions and codes only, never a message's words, file names or bytes. The team record also holds the network account key. No GitHub tokens are kept. Logs record method, path and status only, never query strings, codes or tokens.
