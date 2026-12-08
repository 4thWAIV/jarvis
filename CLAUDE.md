# JARVIS — Voice AI Assistant

## Overview
JARVIS is a voice-first macOS workspace for conversation, coding agents and workflows. Its React interface centres on Conversation, with agent threads, workflow details and voice diagnostics opening alongside it. Claude and Codex are available as conversational brain providers. The project direction is in `docs/roadmap.md`; current user-facing changes are in `docs/whats-new.md`. Keep planned successor engines distinct from implemented prototype functionality.

## Settings only
Every choice a person makes is a Settings control. No one ever leaves the
dashboard for any reason: nothing a person sets is read from the
environment, and no step asks anyone to edit `.env`. A setting is one of
`settings_specs.py`'s list, read through `settings_service.value` and
changed only through `server._change_setting` (the page's routes and the
brain's `set_jarvis_setting` alike); it is a record
(`/settings/<area>.settings`), a Keychain item (a secret) or the start file
only Settings writes (`start_settings.py`, the few chosen before the records
are open), each with a brain tool to read it and one to change it. The
environment carries only WIRING, PLATFORM and TEST names, every one listed
in `env_names.py`, the one reader; a new environment read, or a setting
with no Settings control, brain tool or words in both catalogs, fails
`tests/test_env_registry.py`. The list of settings is "Settings" below.

## Quick Start
Read `jarvis/skills/jarvis-setup/SKILL.md` first — it carries setup and debugging
facts (Chrome for the voice page, the per-port permission trap, subscription vs. API
key, what an expired login sounds like, Accessibility) that were only learned
by hitting them live, and this walkthrough assumes them.

When a user clones this repo and starts Claude Code, help them (every setting is chosen in Settings; there is no `.env` to edit).
**Step 0: run the installer** — `./install.sh` on macOS, `powershell -ExecutionPolicy Bypass -File .\install.ps1`
on Windows (README "Install"; `--check` / `-Check` only reports). It does steps 1 (the
Claude Code install, not the login) and 3 to 6 and 11 below, with `jarvis.install_check` (the
stamps, what is already done, preflight) as its one shared Python half, and leaves
the person-only steps (Claude login, Fish key, Accessibility, Chrome's microphone)
to the person. The numbered list is the manual way and the explanation:
1. Install Claude Code (`npm install -g @anthropic-ai/claude-code`, 2.1.224 or
   newer) and log in with `claude` — JARVIS's brain runs on your Claude
   subscription, not on an API key
2. Get a Fish Audio API key from fish.audio (required — there is no fallback
   voice); first-time setup opens Settings, Voice for it once the page loads
3. Make the virtual environment and install Python dependencies:
   `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
4. Install the Playwright browser: .venv/bin/python -m playwright install chromium
   (`read_page` / `look_at_page` need it)
4a. Install the current local Kroko speech model:
   `.venv/bin/python scripts/setup_speech_input.py` (English; `--language es`
   adds the Spanish model, `--language all` both)
4b. Install the knowledge engine's embedding model (vector search, about
   135 MB): `.venv/bin/python scripts/setup_embedding_model.py`
5. Install frontend dependencies: cd frontend && npm install
6. Generate the SSL certs (see below):
   `openssl req -x509 -newkey rsa:2048 -keyout key.pem -out cert.pem -days 365 -nodes -subj '/CN=localhost'`
7. Run the backend: .venv/bin/python -m jarvis (it listens where Settings,
   Server says: 127.0.0.1:8340 until changed there)
8. Run the frontend: cd frontend && npm run dev
9. Open Chrome (the voice page is only tested in Chrome) to http://localhost:5173
10. Click to enable audio, speak to JARVIS
11. Teach your own Claude Code and Codex sessions to reach you through
    JARVIS: `.venv/bin/python -m jarvis.session_skill install`

**The Vite proxy and JARVIS must agree on the scheme.** JARVIS serves HTTPS
only when `cert.pem` and `key.pem` are both in its configuration directory
(the repository root in a checkout) and Settings, Server has HTTPS on.
`frontend/vite.config.ts` reads the same start file (its port and HTTPS,
trusted only when its signature checks) and whether the certs are there, so
both sides follow Settings. Measured before that, when Vite hard-coded
`https://localhost:8340`: with a plain-HTTP backend the Vite dev server
itself answers 200 while every proxied `/api` request returns **500**, which
presents as "the UI is up but nothing works" rather than as an error.

## Architecture
- **Backend**: FastAPI + Python, packaged under `jarvis/`; `python -m jarvis` starts the service. Python module names below refer to files in that package. A checkout keeps configuration and data at the repository root; an installed copy uses `~/Library/Application Support/JARVIS`.
- **Frontend**: React + TypeScript + Vite. Conversation and detailed agent, workflow and diagnostic views occupy the centre; the team server's health and brain usage are on the left, the microphone control, Stop and the voice health dot at the lower right of the Conversation's message input (on every other centre view the one microphone control and health dot sit in the centre area's lower-right corner, `MicControl.tsx` `MicCorner`, contract view `main.corner`); Folders, Agents, Inbox (the tab that was the Queue, id still `queue`), Work, Network and Diagnostics are on the right, as six labelled tabs in two rows. The Three.js orb is one control within that workspace.
- **Communication**: REST and WebSockets. Recognition receives binary PCM; voice output uses JSON with base64 MP3 chunks.
- **AI**: conversational sessions use `brain_provider.py`, with Claude Code and Codex implementations. Development runs use their own Claude execution path.
- **TTS**: Fish Audio with JARVIS voice model
- **System**: AppleScript for Terminal and Chrome integration
- **Runs**: every agent JARVIS starts, on Claude Code or on Codex, goes
  through one recorded pipeline — `run_store.py` (a document per run, its
  output a file) + `run_executor.py` (and its engines, see "The Run
  Pipeline"), surfaced at `/api/runs`, `/ws/runs`; the React workspace is
  the focus of user-interface development
- **Records**: every record JARVIS keeps (runs, messages, Work, workflows,
  packages, agents and keys, attention, folders, projects, language
  documents, usage, settings) is a document in the knowledge engine, reached
  only through `records.py` (`get`, `scan`, `count`, `history`, and
  `atomic(fn)`: a unit whose every read is a condition of its write, run
  again when one fails, `unit.after` for what is announced once it landed);
  SQLite is retired. A record's events are its versions (`events` on each,
  tagged with who acted and the kind of change). The first start after the
  move copies `data/jarvis.db` into the engine once and proves it both ways
  (`records_cutover.py`), leaving the file untouched. A move stopped part
  way (during the copy or either check) never blocks a start: without the
  cut-over's record it is erased (`knowledge_move.clear`: every item
  written since its manifest began, under the paths a move writes, deleted
  and then forgotten with every version, `EngineUDS.forget`, the owner's
  `/v1/items/forget` for deleted items only; the files it wrote; the
  manifest last) and the file copied again in full, whatever was written
  to it in between; a different finished (`copied`) move, or `/sqlite/`
  items with no manifest, is still refused. The server serves during the
  move (`records_move.py`): `lifespan` starts the engine and, when
  `records_cutover.needed`, runs the move in a daemon thread of its own and
  starts everything that needs the records (`server._start_on_records`)
  once it is done; meanwhile `records_move.Gate` answers every `/api`,
  `/ws` and `/internal` route but `/api/health`, `/api/records/move` and
  the language setting 503 (a socket closed 1013) with the reason (an
  agent's signed request too: `web_auth.OriginGuard` asks
  `records_move.held` before it checks the signature and answers with the
  gate's `records_move.answer`, since its key is a record not read yet),
  and the page covers the workspace with `RecordsMove.tsx` (loading again once moved): the step
  (`records_cutover.STEPS`), the time left by the plan
  (`records_cutover.plan`: rows times `STEP_SEC_PER_ROW`, measured) and
  that stopping is safe; a failed move or start leaves the server up
  saying why, with the cause (`records_move.MOVE`, `ENGINE`: the engine
did not come up, or `START`: what needs the records failed to start, with
or without a move) and Try again on the page: `POST /api/restart` is the one
route the gate lets through while it has failed, from the page's own
`Origin` with no Authorization (`records_move.RETRY`), and the page waits
for a new server (`status()`'s `boot`, this process's id) before it loads
again. The plan refuses too little free disk first
  (`NotEnoughSpace`, `space_needed`). Every call the move makes has its
  own deadline (`knowledge_move.MOVE_DEADLINE_SEC`, 300 s), never the
  record deadline, and each copy write names the version it expects, so a
  write that times out or loses its connection is looked for and tried
  again only when not there (`_land`, at most `MOVE_ATTEMPTS`), never
  doubling a version, before the move fails with the reason. An engine
  still opening when `start_knowledge_engine`'s first wait
  (`knowledge_client.READY_WAIT_SEC`, 60 s) ends is slow, not failed: the
  engine and its supervisor keep running, the gate is `records_move.OPENING`
  (`kind` `open`: 503 `records_opening`, the page's "JARVIS is opening its
  records" with how long so far, no Try again, and the brain's
  `records_move` the same), `_open_records_then_start` waits on
  (`KnowledgeRuntime.wait_open`) and the moment it answers starts the move
  check and everything that needs the records (`_open_records`). It is
  `ENGINE` failed only when the engine exited more than
  `knowledge_client.OPENING_EXITS_MAX` times while opening or had not
  answered within `OPEN_BOUND_SEC` (10 minutes) of its start; Diagnostics'
  knowledge row reads an engine still opening as degraded
  (`knowledgeOpening`), never down. The checks
  read the records back in the file's own shape (`knowledge_move.Shape`: its
  tables and columns; a mapping whose tables changed over JARVIS's versions
  takes `shape` in `rows()`), so an older jarvis.db is proven against
  itself; as a safety net, verify drops a column the file lacks only while
  every cell of it is NULL, and export skips a table the file lacks only
  while it is empty. The brain's
  `records_move` reads the same status, and after the move the cut-over's record;
  `python -m jarvis.knowledge export-sqlite --out <file>` writes the records
  back to SQLite. Tests get a throwaway in-process engine each
  (`conftest._records_in_a_throwaway_engine`).
- **Internal tool channel**: the brain reaches JARVIS's tools (session
  listing, steering, etc.) via a stdio MCP child that forwards
  `tools/call` to `POST /internal/tool` over loopback HTTP, bearing the
  token from `data_paths.ensure_tool_token()`.
- **The web boundary** (`web_auth.py`): one ASGI gate above the router.
  Every WebSocket handshake and every state-changing request must carry
  either an `Origin` JARVIS serves from (localhost/127.0.0.1/[::1] on the
  API port or Vite's) or that same tool token. The browser needs no setup —
  it is same-origin through Vite's proxy, so it sends the `Origin` itself.
  There is no CORS: same-origin needs none, and sending none is what stops
  a hostile page reading the GETs that cannot be gated (a same-origin GET
  carries no `Origin` to check). The `Host` header IS checked on every
  request including reads, because DNS rebinding is the way around "no
  CORS". The address is Settings, Server (`host`, `127.0.0.1` by default);
  `0.0.0.0` still works and warns, and then needs Settings' Allowed origins
  (`allowed_origins`).
  An onboarded agent signs each request with its own key instead (see
  "Agent keys"): admitted as `BY_AGENT_KEY` only within its rights
  (`agent_rights.py`: `captures`, `agents`, `runs`, `workflows`, `work`,
  `packages`, `watch`, `research`), never the voice socket, settings or
  `/internal/tool`; `research` reaches the brain's reading tools through
  `POST /api/agent-tool` alone (see "Agent tools"). Access keys, which agents carried before
  (`access_keys.py` is gone), are accepted only while the cut-over guard
  waits (`legacy_access.py`): until none in `access-keys.json` has been
  used for seven days (counted per day and label in the
  `/settings/legacy-admissions.settings` document,
  watched for at least seven days), each still opens its categories'
  routes as `BY_ACCESS_KEY`, recorded as `key:<label>`; the first look
  that finds the guard satisfied records the cut-over
  (`/settings/agent-keys.settings`), for good. `agent_keys` and `GET /api/agent-keys`
  say where it stands. The one route open with
  no credential is `POST /api/agent-keys`, a new agent's key submission,
  which only records a pending key; a key JARVIS holds but has not
  onboarded may reach `POST /api/messages` alone, to be held.

## Product direction

`docs/roadmap.md` is the shared product roadmap; keep priorities and status distinctions there rather than duplicating them in implementation notes. The new React workspace is the primary user interface. Denice and its successor engine stages are future product work, not implemented backends to describe as available today.

## Agent keys
Each agent makes its own Ed25519 key pair with the Mac's `ssh-keygen`
(`agent_keys.py`, every call through the one seam `RUNNER`; tests fake it,
`ssh_keygen`-marked tests run the real one): the private half is a 0600
file in `<its config home>/jarvis/agent-keys/<session id>/` and never
leaves it, never the Keychain or `ssh-agent`, no passphrase. JARVIS keeps
only public keys (`agent_key_store.py` over `agent_record.py`'s documents:
an agent's keys, rights, author proofs (kept from before) and steers are its one `agent`
document, `/agents/<session id>.agent`, with its list row as `agent` and
each key change one version's `events`; a work-item key is
`/keys/work/<fingerprint>.workkey`; the held things and error package are
`/keys/holds/<subject>.hold`; every read comes from the in-memory
`agent_record.CACHE`, refreshed by every write, so the gate never waits on
the engine). `python -m
jarvis.agent_key init` makes it and `submit` posts it to `POST
/api/agent-keys`, signed by itself (`jarvis-key-submit@v1`); a key is
`pending` until its claimed session's own transcript (never a subagent's,
`session_message_sender.called`: an assistant tool call naming
`jarvis.agent_key`, `submit`, the session and the fingerprint) proves it,
looked for at once and every `AGENT_KEYS_POLL_SEC` for
`PROOF_WINDOW_SEC` (10 minutes), else dropped; at most `PENDING_MAX` (50)
pending. Proven, it is `waiting`: a silent attention item (`agent_key`)
and "New key" on the agent's box. Switching the agent on is Tim's act of
onboarding it (his answer, Q1): `server._set_agent_active`, shared by the
page's switch and the brain's `set_agent_active`, onboards the waiting key,
recorded with the time and `page` or `voice`, revokes the session's older
key, and adopts an access-key label naming exactly that agent
(`_adopted_label`), so its earlier decisions stay its own
(`reporters.aliases`). Onboarding copies no rights onto the agent: an
onboarded agent's rights come from ONE plain file, read on every check
(`agent_rights.current`, cached and read again whenever the file changes):
the data folder's `agent-rights.json`, made from the shipped
`jarvis/agent_rights.json` when missing, holding `standard` (the rights
every onboarded agent has: `work`, `workflows`, `packages`, `watch`, his
answer, Q2, `research`, the one package system's, and `runs`, so agents
start agents, Tim 2026-12-06; a data folder file still at an earlier
shipped standard, `agent_rights.SHIPPED_BEFORE`, takes the shipped one,
its exceptions kept) and `agents`, the
exceptions by session id or name, each `add` and `remove`
(`agent_rights.granted`, what `allows`, `tools_of`, the agent's thread and
`agent_keys` read). A file that cannot be read or names no right is logged
and the shipped default used. Rights stored on an agent before (when
onboarding copied them) count only where they differ from what it copied
then (`LEGACY_STANDARD`), as exceptions; nothing moves them. A work-item
key's rights stay its own document's grants. A plain file with no Settings control, by his decision (2026-11-18).
An active agent whose key waits shows its switch
off, so switching it on accepts it. Signed requests (`Authorization:
JARVIS-Signature key=, created=, nonce=, body=, sig=` over
`jarvis-request@v1`, method, path, query, Host, created, nonce and body
digest) are checked by `agent_auth.check` from the gate
(`web_auth._signed`): within `FRESH_SEC` (60 s), a nonce not seen in 120 s,
the whole body (at most 34 MB, a 25 MB package in base64) matching its digest before the route runs,
the key onboarded and live, then `agent_rights.allows`. Keys that cannot
be read yet (`agent_key_store.get` raising) are 503 `agent_auth.KEYS_LOADING`
(`Checked.unavailable`), never "not held" and never held for Tim; while the
records open or move the records gate answers first (see "Records"). A signed read by a
key JARVIS holds goes on (`agent_key status` reads `GET
/api/agent-keys/mine`). The principal (`agent:<session id>`) is
`web_auth.principal`, recorded by `reporters.recorded` and shown by its one
name; old `key:<label>` records stay readable. `work_report.py` and
`workflow_report.py` sign with `--as <session id>` (or
`JARVIS_AGENT_SESSION`), else a work-item key in the folder or above. The agent's thread
shows its key, when and how it was onboarded, its rights and Revoke
(`POST /api/agent-keys/<fingerprint>/revoke`, the brain's acting
`revoke_agent_key`); `agent_keys` reads them all. Keys of agents dropped from the list are
revoked. `agent-keys` and `work-key` are sensitive names to every folder
reader.
Everything an agent sends is signed: a package carries
`agent-signature.json` (`package_signature.py`, `jarvis-package@v1`: the
SHA-256 of every other file, the key, its session, `statements` such as
`DECISION_CHECKED`, an optional `work_key` grant), made by `make_package`, which delivers nothing without the
session's key (`agent_keys.signer_for`); a message is its signed
request (`POST /api/messages`). A signature counts only for a key JARVIS
holds as onboarded, never one the file names.
Anything signed by a key that is not an onboarded agent's (unknown,
pending, waiting, revoked, or a held key's signature that does not check),
and after the cut-over anything unsigned, goes to ONE function,
`server._unrecognised_key` (Tim's answer, Q3): held (the subject's `hold`
document; a package's zip kept in `data_paths.held_dir()`, a message's
words in the hold, a report refused), the Work item it is for put in Error
(`work_store.ERROR`, raised and cleared only by JARVIS, `JARVIS_KINDS`,
red on the page), and an error package made for Tim (`key_error_package.py`,
from JARVIS, delivered unshown to his inbox, one per subject `key:<fp>` or
`session:<id>`, made again as holds are added) saying which session and key
tried, what it tried to send and when, and offering his two acts: switch
the agent on (only while its key waits) or refuse and revoke the key. The
page's buttons save `results/act.json` through the frame's bridge, and
`_key_error_act` does it as his click (only for an error package JARVIS
made, the hold's `error`); by voice they are `set_agent_active` and
`revoke_agent_key`. Onboarding releases the holds (`_release_held`: the
package received again, the message recorded as sent, `_record_message`), refusing drops them
(`_refuse_held`); either way the error package closes and the Work item
leaves Error. A request signed by a fingerprint JARVIS holds no key for is
only refused: it proves nothing about anyone.
A work-item key (`workkey:<fingerprint>`, `agent_key_store.add_work_key`)
is made by `make_package --work <id>` for an agent package (its private
half at `.jarvis/work-key` in the zip, made 0600 when unpacked, its grant
in the signature) or `python -m jarvis.agent_key grant --work <id> --into
<folder>` (`POST /api/agent-keys/work-keys`), both through
`server._issue_work_key`: issued by an onboarded agent holding `work` on
that open item, with `agent_rights.WORK_KEY_RIGHTS` scoped `work:<id>`
(reports on that item, its answers, packages for it; never `POST
/api/work`). It reports for its issuer, lives while the item is open and
not in History (`agent_auth`), is revoked when the item closes and on the
look after it leaves, and ends after `WORK_KEY_LIFE_SEC` (30 days) unless
its issuer renews it (`agent_key renew`) or Tim does: the item's Overview
lists its keys with Renew and Revoke (`work_api.work_keys_json`), his Renew
the same renew route from the page and the brain's acting
`renew_work_key`, all through `server._renew_work_key`
(`agent_key_store.renew_work_key`, which takes the issuer or `page` /
`voice`). Within `server.WORK_KEY_WARN_SEC` (3 days) of its end a live key
is a silent `work_key` attention item (`expiring`, the date and its item),
recorded once per expiry and resolved once it is renewed, revoked or ended
(`_attend_work_key_ending`, `_work_key_settled`). The design and its progress
are `docs/planning/agent-keys/design.md`.

## Clearing the conversation
JARVIS never clears, rotates or replaces its conversation without the user's
yes. Clearing takes two turns: the whole utterance must be exactly
`start fresh` (lowercased, punctuation stripped, optional leading "jarvis";
no substring matching), which only makes JARVIS ask "Clear the whole
conversation, sir? Say yes to confirm."; only an unambiguous yes in the very
next utterance (`_rotation_answer`) clears. Anything else, or a timeout,
cancels and says nothing was cleared. Context rotation likewise waits for a
yes to its own question. Every clear or rotation is logged with its trigger
and the exact utterance. The one involuntary replacement is the crash/stall
restart in `brain.py`, which is recovery, not a decision, and is logged.
In Spanish the one clear command is exactly `empezar de cero`, under the
same rules.

## Spoken words
Every matcher of what the user said against fixed words splits and folds it
with `spoken_words.py`: the yes and no to clearing and compaction
(`server._rotation_answer`, `ROTATION_YES_MAX_WORDS` still 4) and the same
yes to a read-back (`server._approve_on_his_yes`), the clear
command, the cancel and replay words and echo rejection (`speech._tokens`),
agent and people names (`agent_directory.spoken_key`, folded, and `_words`) and memory search and slugs
(`jarvis_memory`). Its splitter keeps accented letters ("sí" is a word, not
"s") and `fold` takes accents off before comparing; on ASCII text both give
exactly what the old `[a-z0-9]` splitters gave. Each language's word lists
are one `Vocabulary` there, English and Latin American Spanish (yes: sí, si,
claro, adelante, hazlo, dale, "de acuerdo"; no: no, espera, luego, después,
nunca, negativo, todavía; cancel: espera, espérate, cancela, alto, detente,
never "para"; replay: repite, otra vez). Which list counts is
`spoken_words.active_language()`, the one place the language is decided;
only `language_setting` sets it (see "The language setting"). Every test
starts in English (`conftest._english_until_a_test_chooses`) and switches
with the `spanish` fixture.

## Sending on his yes
A capture (a message to a session, or the review of a message to a person)
is sent only once he has approved exactly its text for exactly its
recipient, and the brain's tool call alone never approves it
(`transmission.accepted`, checked by `server._capture_to_send` for
`steer_session` and `send_message`). The recipient is an identity, not a
spoken name (`transmission.recipient`): the agent's session id, settled when
`capture` is given `to` (`capture["to_session"]`), or the person's GitHub id
from the reviewed revision (`capture["human"]`). A capture addressed to no
one is neither read back nor accepted (`server._unaddressed`). Every
read-back names who it is for, as the agent directory names it now
(`server._recipient_name`, spaces and all): a session's opens with "To chitauri." (a
`lead` chunk, heard as part of the reading, which the page does not light on
the box; `captureLead` on its frame), and a person's text already opens "To
<name>." (`messaging_ports.human_readback`). The brain reads a capture back
only once it holds all of his instructions, accurately and completely, and it is
reasonably sure he has nothing more to add: it keeps updating the same capture as
he goes on, asks a short question when unsure, and then reads it back without
asking whether he wants it read back.
Approved means one of two things. Either it was heard in full since its text
or its recipient last changed (`read_capture` or the box's Read, played and
not skipped or cut short; or Accept on screen), recording the recipient it
named (`read_to`), and then the very next thing he said, spoken or typed,
was a plain yes by the clear command's rule (`_rotation_answer`) or an
explicit instruction to send (`server._send_instruction`: "send it", "send it
to chitauri", "envíalo", at most `SEND_ANSWER_MAX_WORDS`, no word of refusal
or delay; the phrases are each `Vocabulary`'s `send_phrases`), on its way
to the brain as his own turn: every utterance closes the read-backs waiting
for an answer (`server._take_read_back_answers`) and only that yes approves
them (`server._approve_on_his_yes`), which tells the brain in a note. "Send
it to <name>" approves a capture only when <name> resolves to exactly its
recipient (`server._names_recipient`: the agent directory for a session,
`message_approvals.github_ids_called` for a person); for any other it
approves nothing and the note says why. A yes in the words that started the
turn that read it back is no answer to it, and a yes taken by another
question (clearing, compaction) approves nothing. Or he pressed Send on its
box (`transmission.approve`). `steer_session` to any session other than the
capture's recipient is refused, telling the brain to address it there and
read it back naming the new recipient. Any change of its text or of its
recipient, a new read-back, and a send of it that did not go (cancelled in
the window, failed) each clear the approval, so it is read back and approved
again. The refusal tells the brain to ask and wait for his yes, or to read it
back again.

## Messages to sessions
Every message JARVIS sends a session (`steer_session`) is one `message`
document (`message_records.py`, `/agents/<session id>/messages/m<id>.message`,
through `run_store.py`'s message functions), written when it is staged and
BEFORE it is sent, then written again at each step, each step a version; its
conversation items (the TO_AGENT, the agent's ANSWER) are in the same
document; its status is `run_store.MessageStatus`
(`staged`, `queued`, `cancelled`, `sent`, `delivered`, `working`, `answered`,
`failed`). Messages go one per turn: one to a session that is mid-turn, or
that has an earlier message queued or still open, is `queued` on record
instead of sent (`server._message_must_wait`), and the session watcher sends
each session's oldest queued message once it is between turns and has
answered the one before (`SessionWatcher.send_queued`). Sent mid-turn, Claude
Code would fold it into the turn under way and its one answer would become
the reply to both. JARVIS's own words to an agent, never a capture of his (a
package run's Error, told to the agent that asked for it,
`server._tell_agent`; see "Package requests"), are written `queued` and
go the same way. Queued messages survive a restart. A queued message has
his Cancel and Send now on the agent's thread (`AgentThread.tsx`, through
`RecordItem`'s `queuedActs`; `POST /api/agent-messages/{id}/queued`) and the
brain's acting `change_queued_message`, both `server._change_queued_message`
over `SessionWatcher.change_queued` (the same lock as `send_queued`): Cancel
records it `cancelled`; Send now sends it ahead of what it waits behind (an
earlier message still open or queued), but only while its session is between
turns, else it stays queued and the refusal says why. `sent` only means the provider took it (bytes on the inbox socket,
or `codex queue` exiting 0). The session watcher (`SessionWatcher`, given the
store as `messages`) follows every open message on every poll through its
session's provider: `track(session, message) -> Tracking` finds it in the
transcript by the text after the signature (`session_steer.STEER_SIGNATURE`)
and its staged time, and reports when it arrived, when the turn that took it
began and ended, and that turn's final answer, which is stored as `reply`.
Not seen within `session_watch.DELIVERY_TIMEOUT_SEC` (60s) it becomes
`undelivered` (an attention item, see "Attention"), but it is still
looked for: arriving late (behind a permission prompt he then approves) it is
delivered and answered as usual. Anything unresolved
`session_watch.MESSAGE_WATCH_SEC` (a day) after it was sent is failed, so the
watcher only ever looks for a bounded set; settled messages are never read
again. Each step that wants him (undelivered, answered, and a send that
failed) moves the message's one attention item to its next revision;
queued, sent and delivered are only progress, kept in the record and the
agent's thread, and resolve the item instead (`server._MESSAGE_PROGRESS`),
since what it last said (not picked up) is no longer so. Nothing is spoken
of any step.
The record is written before each
event, and the open messages are read from the store each poll, so a restart
follows on from where it stopped. The brain reads the record with
`list_messages` and a stored answer with `read_message_reply`;
`read_session_reply` still reads whatever a session said last. Keystrokes
(`answer_dialog`), Terminal commands and refused attempts that never formed a
message (no session, no capture) stay in the agent document's `steers`.

## One channel
`docs/planning/one-channel/design.md` is the plan: every message to and from
Tim in one record. Phase 1 is in: `conversation_log` keeps each item's
counterpart (`Counterpart`: agent, person, workflow, work, package; its
ref), and each message to him the proof that admitted it (`PROOFS`) and its
source row. A message to or from a counterpart and its items are one
`message` document; what Tim and JARVIS said is one `turn` each
(`/conversation/<date>/<id>.turn`); threads, the conversation and recall are
queries over both (`message_records.py`). `conversation_log.inbound` is the one way
a message to him is recorded and refuses one without proof (`Unproven`);
`outbound`, `thread_of` and `threads` are its other half. An agent's answer
(proof `watcher`) and a session message (its own proof) go through it
(`server._record_inbound`). Phase 2: every other channel does too, each
as a `message_in` item whose `source_kind` is a `conversation_log.Source`:
a proven needs-board rewrite in its writer's thread (until round 3; source
`<project>:<mtime>`), a workflow's (until round 3) and a Work item's
decision in its thread (`_record_work_decision`: proof `access_key` only
when its reporter is a key, `_reported_proof`; source `<id>:<key>`), a package once its sender is proven, at arrival or on
re-proof (`_record_package`, counterpart the inbox row), and a person's
message (`_attend_arrival`, proof `team_server`, ref their GitHub id; the
body is on `Arrival.text` for this record only, never the attention
item). `message_in` items are kept out of `page` and `thread` (the
Conversation view, an agent's thread and the brain's recall) until the
page's one list (phase 4) decides where they show.
Phase 3: one Read and one Reply for every message to him, on the page
and for the brain. An update that is a message (`conversation_log.UPDATES`:
each source's attention kind and event) names it as `message` in
`/api/attention` and `attention_updates` (`conversation_log.message_for`,
`server._update_message`; a keyed source's newest message, by the index of
migration 3). Read and Reply are on each message where the page shows it
(`MessageCard.tsx`, round 2 below); Updates no longer lists messages one
by one. Read (`POST
/api/messages/{id}/read`) is a turn of his, never words spoken past the
brain (`docs/planning/brain-reads/design.md`): "Read me message 42." on
record as his typed request with the id (`detail` `via` read, `message`),
through `server._take_his_turn`, the one way in for every turn of his (the
voice socket's too: clear and rotation answers, the read-backs waiting for
his answer, which a Read closes and never approves, and `_handle_utterance`);
409 with no voice, and a brain that is down shows the failed reply. The brain
answers with `read_aloud`, which speaks nothing: it gives the brain that
whole message only, walled (from, its Work item, its words, the package it
carries; a session's message is marked read), to tell him in its reply who
it is from and what it is about and sum it all up (what it says, what it
asks of him, any package), never recited. His Read and a spoken request
("read me the message from Planning") are the same request and reach the
same tool and function.
A message too long for one tool result comes a page at a time (`page`; its
JSON split by `_paged(..., exact=True)`, each page walled on its own under
`TOOL_RESULT_CAP`, so the pages join back exactly): while pages remain the
brain is told to call it again with the message's id and the next page and
say nothing yet, and only the last page tells it to sum it up; a later page is
pinned by that id and never moves the message he is on. The message is
read, and its update seen, only from the last page's call, once that reply
is heard in full (`_message_read_to_him`, `_turn_reads`, `_seen_once_heard`;
the reply waited for up to `READ_ALOUD_TIMEOUT`), so a reading cut off part
way leaves it unread. Reply (`POST
.../reply`, the brain's `reply`) goes to the proven sender
(`_reply_capture`): a capture to the agent (a subagent's through its
parent, "To Planning, for Feynman."), to a package's proven sending
session, or to the one listed agent a decision's access key names, read
back and sent only on his yes; a person's message is a draft in their
thread, reviewed with `request_message_review` (`_person_reply`). The old
per-kind Read and Reply routes and tools are gone. A decision keeps its own Answer.
Messages by Work item (`docs/planning/one-channel/messages-by-work-item.md`,
one PR in three rounds; round 1 is in): every message to him is one thing on
the same record, `conversation_log` migration 4: from (`sender`, the proven
sender as a principal, `agent:<session>`, `person:<id>`, `key:<label>`,
`workkey:<fp>`, and `sender_name`), about (`about`, its Work item or none),
says (`text`), carries (`carries`, a package inbox row) and state (`state`,
`MessageState`: new, read, answered, done; `mark` is its only writer and only
moves it forward). `inbound` writes every message new; items from before
have no state and are no message. Every channel writes them: a session
message, a proven board rewrite, a workflow's and a Work item's decision
(`about` its item; a reporter that signed with an agent's key or a work-item
key is proof `agent_signature`, `_reported_proof`), a package (`about` its
`--work` item, `carries` itself), an agent's answer (`about` what his
message was about) and a person's message. An agent sends one with `POST
/api/messages?work=<id>` (`messages_api.py`, `server._send_message`; the
`work` right, so a work-item key only about its own item; the command is
`python -m jarvis.message --work <id> "<text>" [--package <zip>] [--as
<session id>]`): `{"says", "package"?}` (base64 zip, received through
`_receive_inbox_package` with `carried`, so the message is the package's one
message). A message is never refused for asking something without a
package; one with no `work` from an agent
with a piece not done on an open item is refused naming the item(s)
(`work_store.open_items_of`) unless it says it is about none (`general=1`,
`--general` on `jarvis.message` and `make_package`, his Inbox; never with
`work`); a page or the tool token is refused (403). A
message with no package is an attention item (`message`, `arrived`). The
reads are `GET /api/messages/work` (each item with messages: new, total,
first new), `/work/{id}` (its conversation, oldest first, his replies in it)
and `/general` (no item, newest first, no person's), and `POST
/api/messages/{id}/mark` (`read` or `done`, `server._mark_message`); the
brain's `messages_to_him` (walled) and acting `mark_message` call the same
functions. The brain gets a list as one line a message (`messages_api.brief`:
id, local and when, sender, Work item id and title or the Inbox, state, the
package it carries, its first line; `counts` heads "What's new?"), never
every message whole: 166 new messages whole were 222 pages and ran its turn
out of time (Tim 2026-12-06); `read_aloud` gives one whole. `mark_message`
also marks several by `ids` or every new one in his Inbox or on a Work item
(`all_new`), each through `_mark_message`. A message read him in full marks it read; his reply (`_reply_capture`
keeps `reply_to` and `about` on the capture, and the TO_AGENT item) marks it
answered once it goes (`_reply_went`, on `sent`); his answer to a Work
decision marks it answered, and withdrawn or signed off done
(`_decision_messages_settled`); a package closed marks its messages done
(`_inbox_closed`).
Round 2 shows them on the page (the design's "What he will see" 2-4). Every
message is one `MessageCard.tsx` (who, its proven sender by its one name, a
subagent as "name (parent)", or "You"; when; NEW; what it says, as text; the
package it carries as a card with where it stands and Open, the inbox's one
Open, his click only; Read, Reply and Mark read, by its id), read by
`frontend/src/messagesToHim.ts` (`inboxMessages`: `/api/messages/work` and
`/general`, whose `new` counts every new one, `conversation_log.new_general`;
`readConversation`, `markMessage`, `messageAct`). A Work item opens on its
Messages tab, its first (`WorkMessages.tsx`; `work.tab.select` and
`work.open` take `messages`, and the Decisions tab is gone): the
conversation oldest first, his replies in it; under a message carrying a
package, what he chose in it ("You chose: ..."), read from the package's own
record (the item's `packages`); a Work decision asked the old way answered
where its message is (by its `source`, `<item>:<key>`, on every message's
JSON) with the same card and call as before, and one asked before it had a
message above the conversation. The tab counts its new messages and open
decisions ("Messages (3)"); the banner and a decision need open it. A Work
row counts its new messages beside its state (`messageCount`) and its update
line is its first new message's first line. The right panel's Queue tab is
the Inbox (`InboxMessages.tsx` above people's threads, signed in or not):
each Work item with new messages as one line opening its Messages tab
(`inboxWork`), then the messages with no item that are not done
(`inboxMessage`), then his open packages (`InboxPackages.tsx`, `inboxPackage`:
every package not closed, newest first, from `GET /api/packages/inbox`
through `packageInbox.ts` `openPackages`: title, sender, Work item,
questions unanswered and where it stands, with Open, his click, through
`_open_inbox_package`; the brain's `package_inbox` reads the same rows).
Updates waiting
(`UpdatesNotice.tsx`) lists only JARVIS's own facts: an update that is a
message is counted in one line, "3 new messages" (agents' new messages and
people's waiting unread), whose Open is `right.tab.select` to the Inbox; the
Inbox tab is lit while any is new. Every message recorded or moved, and
anything on a Work item's thread, is an `inbox` hint on /ws/sessions
(`server.INBOX_HINT`, from `_hint_conversation`), and a message an `agents`
hint: an agent's box counts its new messages (`needs`,
`conversation_log.new_by_agent`, `server._new_by_agent`).
Round 3 moved agents over. `/api/messages` is the one route an agent
reaches him by: `make_package` posts there (`decision_package.deliver`: JSON
`says`, the package's kind and title (`--says` is gone: no sender text
reaches him around the package), and the zip in base64;
`work`, `project`, `workflow`, `source` in the query, `messages_api.Links`),
and `POST /api/packages/inbox` refuses an agent's signed request
(`SEND_AS_MESSAGE`), kept as JARVIS's own path. It is the one route a key
held but not onboarded reaches (`web_auth.HOLDING_PATH`): a package it
carries is held by its signature, a message's words in the hold
(`_hold_message`), recorded on onboarding by `_record_message`, the one
writer of an agent's message (the route, a released hold, a workflow's
blocker). A decision is only a package: `work_report.py decision` and
`withdraw` print `message.ASK_WITH_A_PACKAGE` and exit 2, and the Work and
workflow event routes refuse `decision_needed` (and `decision_withdrawn`)
from any reporter in the same words; JARVIS's own (a package's
`approve-package-` vote) are recorded in-process. By voice, "What's new?" is
`messages_to_him` with `new` (`messages_api.whats_new`: each Work item with
new messages in the Inbox's order, its new ones oldest first, then the
general ones newest first), which puts him on the first; the message he is
on (`server._message_on`, also set by Read, Reply and opening by message, on
the page or by voice) is what `read_aloud` ("read it", `next` for "next"),
`open_inbox_package` ("open it": the package it carries, a page package's
story told at once through `_package_story`, waiting at each question) and
`reply` act on when no message is named.
A message he names by its time is the one meant, never a wrong one: every
tool and route that takes a message finds it through one function,
`messages_api.resolve` (a `MessageSpec`; the server's `_message_meant` for
the tools, `_message_to_him` for a route's id). `read_aloud`, `reply`,
`mark_message` and `open_inbox_package` take `message` (its id) or `at` (his
local time, the Mac's zone, as he said or typed it: "15:42", "3:42", "3:42
pm", "3:42 p.m.", "15:42 h", "today"/"yesterday" or "hoy"/"ayer" before it,
"2026-11-12 15:42"; `parse_time`) with `from`, `work` and `new`. A time is
matched to the minute against each message's recorded time; one with no day
looks back a day (`BARE_TIME_WINDOW_SEC`, so the same minute yesterday is
never today's), and "3:42" with no am or pm is 3:42 and 15:42 both, but a
zero-padded hour ("09:05") or a dated time is the 24-hour clock JARVIS
writes. A Work item is named by id or title (`_work_ids`; a title shared by
several items looks in all of them), with no time in its whole thread. An
id given with a description is used only when the message fits it
(`_id_as_described`); otherwise both come back to ask which. Exactly
one match is the message; several come back (at most `CANDIDATES_MAX`) to
ask him which, by time and sender, walled; none says so and names the
nearest by minute, both when two are as near. Every message's JSON, and
each one given to ask which, carries `local` ("2026-11-12 15:42"), the form
the brain passes back as `at`, and `when` ("today 15:42"), words for him
only, since "today" means another day after midnight. No message is ever
found through the brain's memory notes.

## Reports land once
Every report an agent sends through the reporters' one client
(`workflow_report.report`: work_report.py's, workflow_report.py's and
message.py's) carries an idempotency key of its own, `?report=` on its
route (`REPORT_QUERY`, in the query so it is signed with the request).
`report_keys.once` wraps every reporting route (`POST /api/work`,
`/api/work/{id}/events`, `/api/workflows`, `/api/workflows/{id}/events`,
`/api/messages`): it claims the key as its caller's before the write (one
`report` document a key, `/reports/<principal>/<key>.report`, `pending`
with this run's `BOOT`) and keeps the route's answer with it once the write
is done (`done`, its status and body). A key is never freed: a route that
raises (its write may have landed before a later step failed) leaves it
`unknown`, and an answer that cannot be kept is logged and still goes back,
since the write landed. The caller is `report_keys.owner`: the reporter the
gate proved (`reporters.recorded`), else `held:<fingerprint>` for a key
JARVIS holds but has not onboarded; a request with neither is refused a
key (403). A repeated key writes nothing: it is answered with the original
answer (`X-JARVIS-Report: repeated`), refused 409 while the first is still
being written, and `unknown` when its write raised or an earlier run of the
server claimed it and never finished. `GET /api/reports/<key>` says what
is on record for one of the caller's own keys (`agent_rights.OWN_REPORTS`, in every grant that may
report, whatever its scope). A report the client does not hear back from
within its timeout is unknown, not failed (`TimedOut`): it asks that route
and reports the answer it finds, waits while it is pending
(`REPORT_WAIT_SEC`), or sends the report once more with the same key, and
says the key when it still cannot tell. Keys are kept `KEEP_SEC` (seven
days) and pruned at server start (`report_keys.prune`).

## Messages from sessions
An agent reaches Tim one way: a signed message, `python -m jarvis.message
--work <id> "<text>" [--package <zip>] --as <session id>` (`POST
/api/messages`, see "One channel"), on the Work item it is about, else his
Inbox. Every decision is a package with its background, made and sent with
`make_package --work <id>`, which posts it as a message carrying it; a bare
question is refused. Session message files (`data/messages/`), needs
boards (`data/needs/`), their watchers, `.sig` files and `agent_key sign`
are gone (one channel, round 3); what came by them stays on record
(run_store's `session_messages` rows, read aloud as before, and the
conversation record's items, read by `messages_to_him`, `read_aloud` and
`conversation_history`). The brain's `session_messages`,
`read_session_message` and `session_needs` are gone with them.
Every message to Tim can be replied to: an agent's message or answer and a
package's (Reply, `reply`, a capture to its proven sender); a session
needing him (`capture` with `to`, then `steer_session`); a person's message
(the Queue's reply, `draft_message`); a package (its answers go back on
sign-off, `sign_off_package`). The rest of Updates (runs, workflow news,
follow-ups, stalled work, the digest) is JARVIS's own facts.
Sessions learn the route from the talk-to-jarvis skill
(`session_skills/talk-to-jarvis/SKILL.md`, outside `skills/` because that
folder is copied into the brain's own home), which teaches the one command,
every decision as a package and no folder.
`python -m jarvis.session_skill install` renders it with this install's
commands and paths (`{{message}}`, `{{make_package}}`, `{{agent_key}}`,
the reporters) into every Claude Code config root and the user's Codex home;
every JARVIS start (an update restarts too) brings it and the agent MCP
server current wherever they are missing or out of date
(`server._keep_session_skill_current`, Tim 2026-12-06: no person installs
them), and preflight's `session_skill` check reports only what that could
not do.

## Agent tools
An agent reaches JARVIS through MCP tools as well as its commands
(`agent_mcp.py`, a stdio server built on `jarvis_mcp.py`'s JSON-RPC, no new
dependency). `session_skill.install` puts it in every home as the
user-scope server `jarvis` (`agent_mcp.entry()`: this install's Python,
checkout and certificate): a Claude Code root's `.claude.json`
(`~/.claude.json` for `~/.claude`) under `mcpServers`, the Codex home's
`config.toml` between two marker lines (`codex_provider.mcp_server_toml`);
the rest of either file is kept, one it cannot read is left alone, and
`status()` (preflight's `session_skill` check, Diagnostics' Install skill)
covers them too. Every call is signed with the agent's own key, never the
tool token, as the session in `JARVIS_AGENT_SESSION`, else
`CLAUDE_CODE_SESSION_ID` (Claude Code's own), else the call's `as_session`
(a Codex session gives it). The brain's reading tools an agent's rights name
(`agent_rights.TOOLS`; the `research` right: `conversation_history`,
`messages_to_him`, `recall`, `package_inbox`, `list_packages`,
`package_results`, `work_status`, `work_detail`, `work_context`,
`workflow_status`, `run_status`, `knowledge_search`, `knowledge_status`,
`search_repo`, `repo_overview`, `project_notes`, `project_history`,
`list_folders`, `browse_folder`, `read_folder_file`, `list_agents`,
`read_message_reply`, `read_session_reply`, and the brain's own past
conversations, `search_history` and `read_history`; none an acting tool) go to `POST
/api/agent-tool` (`server.api_agent_tool`): an onboarded agent's signature
only (the tool token, a page and a work-item key are refused 403), a tool
its grants for every target name (`agent_rights.allows_tool`), answered by
the brain's own handler through `_dispatch_tool`, capped and walled as for
the brain, with the agent as `server._tool_caller`: an agent's call never
runs an acting tool and touches nothing of his turn (`_for_him`: no taint on
the brain's turn, no message he is on, no update waiting to be seen, no
"that session"), and is logged with its principal. The agent commands are
tools calling the command's own `main` with the same command line
(`agent_mcp.COMMANDS`: `send_message` is `jarvis.message`; `work_start`,
`work_update`, `work_piece`, `work_end_wait`, `work_close`, `work_answer`,
`work_answers` are `work_report.py`'s; `workflow_start`, `workflow_event`,
`workflow_answer` `workflow_report.py`'s; `retrieve_attachment`;
`language_document`), so each lands through its own route and right; the
package tools (`package_start`, `package_status`, `package_answer`, `package_amend`, `package_rerun`) are the
sender's signed calls in `package_request.py` (see "Package requests"), and
`start_run` starts an agent through `POST /api/runs`, signed with the
`runs` right. `agent_key` stays a command. The talk-to-jarvis skill
teaches the tools beside the commands.

## The workflow monitor
A long workflow (a phased build, a run of several agents) reports every
step to one durable record, `workflow_store.py`: one document per
workflow, `/workflows/<id>.workflow` (records), holding its status, its
phases and tasks and its open waits, decisions and blockers, its events
the document's versions, each event and the state it brings one write, by
`record`, the only writer. Going quiet
(running, with no event for `SILENT_AFTER_SEC`; a workflow that has said it
is waiting is waiting, not quiet) is worked out when it is read, never
stored. Sessions report with `workflow_report.py --as <session id>`, signed
with their own key holding the `workflows` right (the talk-to-jarvis skill
teaches them);
`POST /api/workflows` and `/api/workflows/{id}/events` take the reports, the
page reads `GET /api/workflows*`, and a `workflows` hint on `/ws/sessions`
says when to read again. Who reports is the route's to record, never the
report's (`reporters.py`): the signing key's principal,
`agent:<session id>`, kept by `reporters.recorded` on the workflow and
every event (`reporter`; an old `key:<label>` record stays readable), and
the page and brain show it by name (`reporter_name`, `reporters.shown`).
An `agent_attached` session must be the key's own agent's session
(`server._attach_refused`); any other is refused. A workflow is started for
one Work item (`start --work <id>`, `workflows.work`, refused unless open),
and what needs him is a message there (his Inbox with none), never on the
Workflows view, which keeps phases and progress: a reporter's
`decision_needed` is refused (a decision is a package, `make_package
--workflow <id> --work <item>`, whose answers come back as the workflow's
decisions on sign-off), and a `blocker_raised` stays its state and is also a
message from its reporter about its item (`server._workflow_message`, an
agent key's report only); one from any other reporter (the tool token, an
access key during the cut-over) proves no sender, so it is the workflow's
attention item (`blocker_raised`, `_attend_unproven_blocker`), resolved by
its `blocker_cleared`. A new phase, a finish and going quiet are each an
attention item on the workflow's one item. The brain answers anything
about a workflow from `workflow_status`; a decision asked before round 3 is
still answered on the Workflows view or by voice: the page's answer and
Dismiss routes and the brain's acting `answer_workflow_decision` and
`dismiss_workflow` share `_answer_workflow_decision` and `_dismiss_workflow`,
which record each as done "on the page" or "by voice".
Nothing waits on him once he has answered (`wait_links.py`). A
`wait_started` names what will answer it with `--until` (`detail.until`,
kept as `detail.link`): `decision:<key>` (one of the workflow's own, asked
first), `work:<item>:<key>`, `workflow:<id>:<key>`, `package:<id>` (until it
closes: he signs it off or sets it aside, or its sender withdraws it) or
`package:<id>:<decision>`; anything else stays words. A package closed with
a decision unanswered (signed off on his Done anyway, set aside, withdrawn)
ends a wait on that decision too, recorded `closed_unanswered`, never as his
answer (`wait_links.CLOSED_UNANSWERED`, `Answer.at_link`; the close's
answer is `package_inbox.closing_answer`, which the sweep's
`_package_answer` uses as well), his approval of a design included. His answer by any route (the workflow's or a Work item's
decision, page or voice; a package decision through its decide.py,
`_inbox_recount`; his finishing with a package, signed off or set aside)
ends every wait linked to it in the same
write as the answer (`wait_links.settle`, staged in the answer's own
`records.atomic` unit across the Work, workflow and package documents; a
package's, recorded by its own script, in a unit of its own, `settle_now`): a `wait_ended` recorded as his (`by: user`, `how`,
`answered_at`), the workflow's state settled again. Only the server's answer
routes record `by: user`; a reporter's `by` is dropped. A wait linked to an
answer already given ends at once, and `wait_links.sweep` ends any left open
at server start and on every read of either record (but a writer's own
return and the worker inventory's read of the active workflows, which the
Work view's tick sweeps for), first carrying one on a
package its sender replaced to the newer version (`wait_links.replaced_package`,
the server's `_package_replaced`); at start `package_inbox.settle_closed`
first closes the votes of packages already set aside or replaced. A
reporter's own `wait_ended` ends only a wait that reporter opened
(`workflow_store._opener`), never JARVIS's or another's. A wait with no link
open over `wait_links.UNLINKED_AFTER_SEC` (a day) reads as `unlinked`, shown
"waiting, no link to an answer" on its card. The package inbox's own wait is
linked to its package.

## The Work tracker
The right panel's Work tab (the tab that was Workflows, id still
`workflows`) lists each piece of work in progress: its title, its state
(`planned`, `ready`, `working`, `verifying`, `waiting_on_tim`, `blocked`,
`done`; `verifying` is between working and done, "Ready for review") and one useful update, an open
decision's question first (Planning's Work view at 52a1837, bare minimum).
Items are listed under their group (`work_store.grouped`, the API's
`groups`): the optional `area` an item is given (`start --area`, `update
--area`, an empty one clears it), else its source folder (the folder, or
the folder a zip is in), headed by its last name. An item blocked or waiting
on Tim, or with a piece that is (`blocked_pieces`, `waiting_pieces`, at read
time), has a red or amber edge and dot in its row (`work.itemMark`,
`WorkMarkDot`); a piece carries the same mark in the detail. Each piece keeps its latest note (the summary of the last report
about it; migration 2 fills it from the log), an optional `worker` label
(the reporting agent's own words for who did it, e.g. a coordinator's
subagent, shown quoted and italic beside the JARVIS-verified owner, never in
its place, and walled for the brain), the pieces it comes after (`--after
key[,key]`: pieces of the same item, never itself or a circle; `waits_for`
the ones not done) and its evidence (`--evidence`, repeatable, added to
what it has: a commit, an absolute path or an http(s) URL, told apart by
shape and never opened, each recording its reporter as `by`); `--drop-evidence`
(repeatable) removes one, only by the reporter that reported it (for
evidence from before, the piece's latest reporter), as a report on the
record (`evidence_dropped`, `work_store._drop_evidence`). The detail lists the pieces in dependency order,
numbered, a URL as a link and a commit or path with Copy.
The detail is tabbed (`work.tab.select`; `work.open` takes a `tab`):
Messages (first: the item's conversation, its decisions answered there; see
"One channel"), Overview (update, source, area, who), Blocking (`blockers`, worked out at read time in
`work_store.BLOCKER_KINDS` order: his decisions, the item blocked, blocked
pieces, pieces waiting on him, pieces waiting on others), Pieces and
Reports. While a decision is open a "Decision needed" banner above every
tab opens Messages, the Messages tab is counted, and the list row counts
the decisions beside its state; the row's third line is the first blocker
that is not a decision, with how many more. No reporter asks or withdraws
a decision any more (round 3: a decision is a package sent with `--work`,
a message on the item; the route refuses `decision_needed` and
`decision_withdrawn`, `message.ASK_WITH_A_PACKAGE`): the decision record
stays the answers' store, for JARVIS's own (`approve-package-<inbox id>`), the
ones asked before, which he still answers, and a package's answers. A
decision asked before may name a page package (`detail.package`); its
card's "Open the package" posts to `/api/packages/<id>/page`, the same
`_open_package_page` as the brain's `open_package_page`, on his click. A
decision is answered by Tim alone. The route records the asker of every
report as its signing key's principal (`work_api.asker`,
`reporters.recorded`; `answers` also accepts an access-key label the agent
was onboarded under, `reporters.aliases`), never what the report says
(each event's `reporter` and each piece's latest, the piece's `reporter`, shown as "reported by <name>" on pieces and events). A
withdrawn decision (from before) is no longer open or counted, and is kept
beside the answered ones (`answered`, `where` = `withdrawn`). An item closed
(`work_report.py close`, kind `closed`, `closed_at`; nothing more is
reported to it and it is never deleted) or done for `DONE_LINGER_SEC` (five
minutes) moves to History: `GET /api/work`'s `history`, newest first, under
the list's History toggle (`work.showHistory`), each still opening in full;
`work_status` with `history` lists them and finds one by id or title.
The record is authoritative: a state is never taken from a report's
words. A piece that waits on him or is blocked is held (`work_store.HELD`)
and is reported so only naming what holds it, `--until` (repeatable; kept
as a JSON list): wait_links links (its own `decision:<key>` must be one of
the item's open decisions; `work:`, `workflow:`, `package:` as a workflow
wait's) or, for a blocker only, words. No report moves a held piece on
(`work_store._move`, refused naming what holds it, "report work that can
go on meanwhile as a piece of its own"): only his answer to every link, by
any route, in the same transaction (`work_store.end_waits`, also on a
decision's sign-off or its asker withdrawing it), which moves it to its
`--then` (`ready` by default: nothing holds it, its agent has yet to pick
it up), recorded as `wait_ended` with by, how and when; a blocker in words
is cleared by its reporter's `--cleared`; and the reporter that put a piece
(or an item with no pieces) on hold may end that wait itself (kind
`wait_ended`, `work_report.py end-wait`, checked against `held_by`), never
one another reporter, JARVIS or he placed. A hold on a package its sender
replaced holds on the newer version (`work_store.carry_waits`). The sweep
releases holds already answered. An item with pieces is never reported held (it is the piece that
waits), and its state is worked out from them (`work_store._computed`):
a piece may name one of a session's subagents, `agent:<session
id>/sub:<agent id>` (the agentId the Agent tool gave its dispatcher, which
names its `subagents/agent-<id>.jsonl`; `work_store.subagent_of`), and its
own files are live evidence: the server's `_subagent_now` (the sessions
snapshot's `read_subagents` state and its last tool or line, through
`work_store.look_up_live_with`) makes the piece, and so its item, read
`working` (it glows) while it is working by the one definition (see
"Agent activity"),
with its name and what it is doing now (`live`); finished or stale, the
piece reads activity_unknown and says so. It is read from its own file by
id (`session_watch.read_subagent`), never from the snapshot's capped list
alone. Finished or quiet with background work it started still running
(`session_watch.background_waiting`: a tool result that begins "Command
running in background with ID:" or "Monitor started (task", with no task
notification carrying a `<status>` for that id after it nor "Successfully
stopped task:", a monitor counting at most `MONITOR_MAX_SEC`), it is
"waiting on its own background work". The item rolls this up
(`work_store._item_live`): a subagent working on a piece makes the item
Working, one waiting on its background work keeps the item moving (never
Stalled) and reads "Waiting on <name>'s background work"; either way the
item's `live` line is that subagent's, on its row and in its header. A
piece on a session (`agent:<session id>`) reads Working the same way, while
that session's turn is open. Any other working report is a
claim, never telemetry, so it is never shown as Working: it reads `activity_unknown` ("Not working now",
`work_store.public_state`, with `ACTIVITY_REASON`; no activity drawn), on a
piece and on an item alike. An item reads activity_unknown while a piece
claims work and has reported within `QUIET_AFTER_SEC` (`_moving`), else
ready or planned while a piece can be picked up, else waiting on him while
a decision or piece waits on him, else activity_unknown (a claim gone
silent: the stalled flag builds on exactly this), blocked, or ready for
review (only once he can approve it), in that order. Every item that
needs him names each act and its place, the first first (`needs_you`,
`work_api.needs_of`: his decisions on the Messages tab, a package sent for
it opened from the item, his review in its header, a piece waiting on
something else); the page shows them at the top of the item with a way to
each and the first in its row ("You: …"), and `work_status` says the same
words (`work_api.need_words`). One that needs nothing of him and that
nobody moves (no claim heard from and no report within `QUIET_AFTER_SEC`;
never done, ready for review or blocked) is `stalled` ("Stalled: nobody is
working on this", its own colour, a silent `work_stalled` attention item
from the quiet watch, resolved once it moves); a piece claimed working with
no report for `STALLED_PIECE_AFTER_SEC` (a day) shows Stalled too. Open decisions still show
(banner, Decisions) and count as `also_waiting` ("2 decision(s) also wait
on you"). An item with no pieces follows the piece rules itself. Done is
his alone to give: no reporter key can report done (`_NOT_YOURS`) or any of
his kinds (`work_store.HIS_KINDS`); `verifying` reads "Ready for review".
His review is `work_api.review`, from the item's header on the page (`POST
/api/work/{id}/review`, `Review` in `WorkDetail.tsx`: Approve, Not done
yet, Add work) and the brain's acting `review_work` alike: `approved`
(only once the item is ready for review, as docs/work-states.md says;
refused while a decision is open or a piece is held or still working, and
offered on the page only while `approvable` says the same: an open
question of a package sent for the item counts against it, except the
item's own review question; the item and
every piece done, `approved_at`; nothing a reporter sends moves it after),
`review_returned` (his note kept as `review_note` and shown, the item and
every verifying or done piece back to working) and `work_added` (a new
`ready` piece in his words, on whoever last worked the item); the note and
the added work are written for the item's agents to
`answers_dir()/<project>/<item>-review-<time>.md`. A review package (a package sent
with `--work <item>` asking the well-known question `approve-item`, options
`approve`, `not-done`, `add-work`) is his review: his answer to it, through
its decide.py by voice or the Work tab, is `work_api.review_from_package`,
called from `server._inbox_recount`, which records it through the same
`work_api.review` (once per answer: `source` on the event,
`work_store.reviewed`), with `where` "package". Every act of his in a
review package shows on the item at once (`package_review`: "Approved by
you in the package, 16:33" on its Overview, Decisions tab and list row): an
answer that cannot be applied (Approve while a piece still works) is noted
with why, shown in his own terms, never the agent's refusal
(`review_noted`, `not_applied`, `work_store.said_to_tim`), and an item he
has approved done never shows "without a verdict" (`_shown_review`), and signing the package off with
no answer notes "Review closed without a verdict" (`no_verdict`,
`work_api.signed_off_review`, from `_sign_off_package`), Approve, Not done
yet and Add work still beside it. Answers already on record are applied at
server start (`work_api.apply_package_reviews`, once each; never from a
package he set aside or that was replaced). Migration 5 links each
held piece or item that named nothing to its item's one open decision, or,
with none open, to the one he answered since it was held (released by the
sweep), leaves any other unlinked (flagged), and moves every open item and
piece reported done without his approval to verifying, "Not approved by
Tim". After his latest answer with no report since (`reported_at`, set by
reporter kinds only) and no piece working, `follow_up` says "Answered —
waiting for <asker> to start" (the asker's access-key label), and after
`FOLLOW_UP_AFTER_SEC` (30 minutes) Blocking lists `no_follow_up`
("answered, no follow-up") and the server's quiet watch records a silent
`work_follow_up` attention item naming the asker (`_attend_unfollowed`),
resolved by the next report. Blocking also lists `item_waiting` (an item
with no pieces reported waiting on something other than its own
decisions), what holds each held piece, and a held piece or item that
names nothing (only from before) over a day as `unlinked`, "waiting, no
link to an answer". Every answer of his is written for its asker to
`data_paths.answers_dir()/<project>/<item>-<key>.md`
(`work_api.write_answer`; the project is the source folder's last name;
outbound only, nothing watches it), and `work_report.py answers --since
<time>` (`GET /api/work/answers`, in the `work` key category) lists every
answer to the calling key's own decisions. A status briefing is built from
these records, never from an agent's memory: `python -m jarvis.status_briefing
--work <id> [--work <id> ...] --out <folder> [--since <time>]`
(`status_briefing.py`, through `work_store.get`, `work_api.needs_of`,
`need_words`, `is_stalled`, `WhoNames` and `work_store.events`, as
`work_status` reads them) writes `handoff.json` (a make_package handoff in the one form,
`package_request`'s, all but the sender's own `sender_answers`: one
question, `approve-status`, with the options approve and reject; the
evidence file first, then each item, then every piece of evidence the facts
carry, typed, a commit a `label`) and `status-evidence.json`, and nothing
else: per item, what needs him first (his acts, every held piece and what
holds it, stalled pieces, the item stalled or answered with no follow-up,
each with who and since when; or one line that nothing needs him), then
pieces reported working with their latest note, then what finished since
`--since` (24 hours by default) from the log, every fact with its piece's
evidence; items needing him first. The session adds its own
`sender_answers` and then asks for it with `make_package --start --handoff`. `--check` writes nothing and lists pieces with no
note, and pieces past planned or ready with no evidence (exit 1 when any).
The Workflows view stays below the list, under its
own heading. The record is `work_store.py`: one document per item,
`/work/<id>/<id>.work` (records), the first thing in the item's own folder
`/work/<id>/` (`work_store.folder_of`), its pieces and decisions inline and
its events the document's versions (`records.history(path,
fields=["events"])`; `latest` reads only the newest versions); every
change and its event one write, by `create` and `record`, the only
writers. Items were at `/work/<id>.work` before; `work_folders.py` moves
each into its folder at every start, before anything reads one
(`server._start_on_records`; nothing to move once done): the engine has no
move, and a transaction has one writer and writes a path once, so
`records.move` copies every version in order (who wrote it, its change and
summary, a delete as a delete; read whole however many, a page of history
at a time, `records.versions`) to the new path, checks the count of
versions and the newest data, then deletes the old path (its versions
kept) with any derived links carried; a move stopped part way is taken up
where it stopped, an engine snapshot is taken first
(`records_cutover.take_snapshot`), and `python -m jarvis.work_folders
check|forward|back` says where every item is or moves them (back, with
JARVIS stopped and the code from before): it opens its own data folder's
engine in its own process (`records.opened_at`), never one an address file
names, and is refused while an engine runs there. Project works at `/work/works/`
are not Work items and never move. An item wraps a
ZIP work package or a folder on this Mac, checked by a stat and never
opened or run; each piece names exactly who is on it (`agent:<session id>`
shown by its one name from the agent directory, `run:<id>`,
`workflow:<id>` or `tim`), and a reported who must be a record JARVIS has.
An open decision reads as waiting on Tim only while nothing else can go on
(see above), and a working or verifying item
silent for `QUIET_AFTER_SEC` as "no recent update", both at read time. Agents report
with `work_report.py --as <session id>`, signed with their own key holding
the `work` right, or with a work-item key (see "Agent keys") (the
talk-to-jarvis skill teaches it); `work_api.py` holds `/api/work*`. The
view is held (`work_view.py`, `server.work_held`): built at startup, each
item worked out again only when it changes (a write, `work_store.on_changed`,
which only hands the item's id to the view's own thread, `start` and
`drain`, so a report's write never waits on the view; its live owners, its
clock thresholds (`work_store.next_change`) and its source on the
one-second `tick`, never on a request; its packages, projects or agents'
names), and each change is one `work_item`,
`work_item_history` or `work_item_removed` frame on `/ws/sessions`, after
the write, with the view's revision. The view's lock is never held while
anything is read or composed: each composition is made outside it and
swapped in (`_commit`) only when its stamp (the record's revision, then the
order it began in) is newer than the one held, so an older composition
never overwrites a newer one. A project or an agent's name changing hands
the items it touches to the view to be read again (`projects_changed`,
`names_changed`), so the new one beats any composition under way, and the
projects a composition begun before a project changed are never kept for
the next (`_projects_gen`). Items written while the view is built stay
handed over and are worked out once it is (`drain` waits for `load`). A
writer returns its item as written, with no
sweep (`work_store._written`; the tick sweeps every `SWEEP_EVERY_SEC`), and
the route answers with the view's JSON once it has caught up, else that
item worked out with what the view holds (`WorkView.shown`). Every report
carries an idempotency key and lands at most once (`report_keys.py`, see
"Reports land once"). `/api/work` returns the held view and
reads nothing, and composes nothing (a read of one item composes that item
only when its clock threshold has passed); a test seeds 300 packages and 50
open items and fails a write or a read that takes a second or more while
the tick works (`tests/test_work_latency.py`); the page (`work.ts` `applyWorkFrame`) replaces one item by
id and reads the list in full only on a reconnect or a revision gap (a
`work` hint now only re-reads the open item's events, packages and keys); a
decision, blocked and done are attention items, each resolved once it is no
longer so (no decision open, no longer blocked or done:
`server._work_news_stale`). A decision's key is asked once: an answered key
is refused, so `work_report.py answer` reads the answer to that question. A
row's pill is always the state, and a quiet item says so as its update. A
read names the agents on its pieces from one directory read
(`work_api.WhoNames`, `agent_directory.names_by_session`), and the latest
events are `work_store.latest`. A row opens the item in the
centre (`WorkDetail.tsx`, the `work` detail slot, `work.open` /
`work.close`) and the list stays in view. His answer is
`work_api.answer_decision`, from the page and the brain's acting
`answer_work_decision` alike; `work_status` reads the record, walled (with everything above):
the list by group with each item's blocked and waiting pieces, and an item's
pieces in order with their notes, worker labels, what they wait for and
their evidence. The page changes nothing but his answers, his review and
his acts, so the only other acting tool is `review_work`. His acts on work
nobody else can unstick are `work_api.act` (`work_store.HIS_ACTS`, in
`HIS_KINDS`, recorded as his with `where` page or voice, never a
reporter's): `release_hold` (`hold_released`: a held piece, or an item with
no pieces, goes to its `--then`, ready by default, whatever holds it),
`close` (`closed_by_him`: to History for good, its work-item keys revoked
and its news resolved, as a reporter's close) and `reassign` (`reassigned`:
a piece not done onto another agent the agent directory knows, ready for it,
a held piece staying held). The page's are Release hold, Reassign piece and
Close item (asked once) beside the review in the item's header
(`WorkDetail.tsx` `HisActs`, `POST /api/work/{id}/act`); the brain's are
`review_work`'s `release_hold`, `close` and `reassign` (with `piece` and
`to`, an agent's name resolved by `agent_directory.find`). Each is written
for the item's agents to `answers_dir()/<project>/<item>-act-<revision>.md`.
A hold that names nothing open over a day is a silent `work_unlinked`
attention item naming the piece and who holds it (`server._attend_unlinked`,
from the quiet watch), resolved once none is left; a stalled item's
`work_stalled` item names who was on it (`stalled_on`) when JARVIS can.
Each Work row and piece, and each phase and task of a workflow's detail,
shows its live activity from the record (`nodeActivity.tsx`): working (a
working or verifying piece or item, a running workflow item, whose
read-time `quiet_at` is still ahead: `work_store.quiet_at` from its latest
note or update, `QUIET_AFTER_SEC`; a workflow item's from its latest event,
`heard_at`, `SILENT_AFTER_SEC`) has a glow travelling along its edge; past
`quiet_at` it is paused, dimmed and still and marked "Paused"; blocked is
still red, waiting on him still amber (a running workflow item while its
workflow needs him), done still with a check. Each report that arrives
while a view shows a node, read after a `work` or `workflows` hint, flashes
it once (`useArrivalFlash`, against when that view began to show); a
piece's "waits for" line flows while a piece it waits for is working. The
page's one timer is for the soonest `quiet_at` ahead, so nothing redraws
while nothing works. Reduced motion and Steady (`data-motion="steady"` on
the document, which no setting sets yet) keep the looks and drop the
motion and the flash.

## The team server
`team_server/` is a separate service, not part of the JARVIS package: its own
pinned `requirements.txt`, `Dockerfile`, tests (`team_server/tests`, against a
real MongoDB) and API contract (`team_server/openapi.json`, checked by its
tests). It gives one team GitHub sign-in, administrator-managed membership,
device pairing, status, version and health, and holds the team's network
inventory and each node's presence (see "The Network view"), and messages
between members (see "Messages between people"), which are always on: its
`/version` always offers `messaging.v1` and there is no switch (a
`team_settings` document left from the old switch is not read). Operating
it is `docs/team-server.md`. JARVIS's side is
`team_client.py` (the connection, its 30-second status poll and the
Keychain store, through `security` with the secret on stdin) and
`team_api.py` (`/api/team*`, the Settings Team section's routes). The
member routes and the brain's team tools call the same functions
(`team_api.members_call`, `resolve_call`, `change_call`, `revoke_call`):
`team_status` reads the status and, for an administrator, the roster;
`find_github_user` is Look up; the acting `change_team_member` is Add and
each member's buttons. The session credential lives only in the Keychain; the saved connection
(`data_paths.team_connection_path()`) holds the URL, the pinned server ID and
non-secret status. Nothing on a voice or agent path waits for the team
server. Tests never touch the Keychain (`conftest._never_touch_the_real_keychain`).
Staging alone has a test sign-in (`team_server/teamserver/staging_sessions.py`,
`POST /api/v1/test/device-sessions`): with the test key as bearer it gives an
ordinary device session to the synthetic member `test-a` or `test-b`
(GitHub IDs -1 and -2, never an administrator), so a workflow can pair test
backends with no GitHub login and no Approve click. The route exists only when
`RAILWAY_ENVIRONMENT_NAME` is `staging` and `TEST_SESSION_KEY_SHA256` is set;
the server refuses to start with that digest anywhere else, a wrong or missing
key gets the same 404 as no route, and it is not in `openapi.json`. The key
itself is only in this Mac's Keychain; rotating or removing it is in
`docs/team-server.md`.

The team server also holds the credentials of one GitHub App, for reading CI
and pull request state (design `docs/planning/github-intake/design.md`;
credentials, watched repositories, the webhook intake with its snapshot and
change feed (`github.v1`), and reconciliation are built on the team server;
JARVIS's side is not yet). An administrator creates it through GitHub's app
manifest flow (`github_manifest.py`, `POST /api/v1/github/app/manifest`);
it is owned by the 4thWAIV organization, created installable on any
account (`public: true`, listed nowhere) and installed separately on each
organization watched, each installation with its own token and its own rate
limit, kept apart in the status (`github_app.py`). Its private key and
webhook secret are sealed with AES-256-GCM in the `github_app` document
under `GITHUB_APP_STORE_KEY` (`github_app_store.py`), never logged or
returned; `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` and
`GITHUB_APP_WEBHOOK_SECRET` are an operator's override. Runbook:
`docs/team-server.md`, "The GitHub App". JARVIS's only use of it so far is
Settings, Team (see "The GitHub App in Settings").

### GitHub state and CI reads
Pieces 5 and 7 of the intake (design `docs/planning/github-intake/design.md`).
`github_state.py` holds JARVIS's copy of the team server's GitHub state in
memory only (`GithubState`, one record per object, replaced only by a record
not older, `rev`; a removal is a record) and `GithubFeed` follows the team
connection like `MessagingRuntime.follow_once`: while signed in to a team
server whose `/version` offers `github.v1` (`team_client.server_capabilities`)
it loads `GET /api/v1/github/snapshot` and then holds `GET
/api/v1/github/changes?since=&wait=25` (`team_client.call`'s `timeout`);
410 `snapshot_required` loads the snapshot again; signed out or paired
elsewhere forgets it. The feed unreached for `STALE_AFTER_SEC` (60 s) makes
every answer `stale`. GitHub sends no event when a step moves, so the
team server reads every run not complete again each 30-second pass
(`github_reconcile.keep_current`: its job list with its ETag, one write a
run, `github_store.apply_jobs`; a run whose jobs are all done read itself),
and each job carries GitHub's own fields (created, started, completed,
`runner_id`, its runner's name and group and the labels it asked for) and
how current it is: `seen` (webhook or refresh) and `as_of`, when GitHub last
said so; a copy is replaced only by one newer by status, time, step
progress, then `as_of` (`github_reduce.job_is_newer`). `ci_run` gives them
all, with the run's number and the run's and each job's link (in the
untrusted part), and each step's times (issue #221). What GitHub keeps
about finished work is read once by the team server too
(`github_details.py`, each pass, purpose `details`, paused with the rest of
the background work): each finished job's log (redacted, its last 10 MiB
kept in GridFS, evicted least recently used while the kept logs pass
`LOG_CACHE_MAX_BYTES` or the database's drive has less than
`FS_FREE_FLOOR` free, and after 7 days unused; Tim 2026-12-08, amending
decision `log-storage`), and on the job (`log`) its actions/cache hits,
misses and saves with their keys, its error lines, each failed step's last
lines and a failed job's annotations; a finished run's artifacts and run
time; a waiting run's approvals; earlier attempts' jobs (`attempts`); each
sweep the repository's caches, their total and GitHub's limit and retention
(on the repo record). `ci_run` gives them; `ci_job_log` reads a finished
job's log a page at a time from the team server (`GET
/api/v1/github/repos/{repo_id}/jobs/{job_id}/log`, capability
`github.logs.v1`, read from GitHub again when evicted; a running job is
`job_running`); `ci_caches` gives the caches; the page's
`/api/github/jobs/{id}/log` and `/api/github/caches` call the same. The team server's intake status is read every minute
(`github_state.trouble`: a budget under the warning level, refused
deliveries, a sweep older than 30 minutes, a repository not active).
`github_read.py` is the one set of reads (the page's `/api/github/*` in
`github_api.py`, the brain's tools and the agents' tools `ci_runs`, `ci_run`,
`ci_wait`, `pull_request_status`, with `github_repos`, all in the `research`
right): an `Answer` is `facts`, JARVIS's own (every word through `_word` or
`_sha`), and `untrusted`, everything people wrote on GitHub, which `render`
puts inside `_wrap_untrusted`, a page at a time under `TOOL_RESULT_CAP`. A
repository not on the list answers `not_watched` naming it; none of it makes
a request to GitHub or the team server. `ci_wait` waits on the copy
(`GithubState.wait_change`): `settled`, `timeout` (call again, free),
`no_run` after `appear_sec` (60), `stale`, `not_watched`, `repo_unavailable`,
`unavailable`; an agent's holds up to 300 s (`AGENT_WAIT_MAX_SEC`, MCP
timeout `TIMEOUT_FOR["ci_wait"]` 310 s, Codex `tool_timeout_sec`
`agent_mcp.CODEX_TOOL_TIMEOUT_SEC` 330 s in the installed config block), the
brain's 15 s. Diagnostics' team server row has a `github_feed` and a
`github` check (degraded at worst); entering degraded is one silent
`github_intake` attention item. The talk-to-jarvis skill's "CI and pull
requests" section tells agents to use these and never `gh`. The acceptance
test is `tests/test_github_agent_reads.py`.

### The GitHub App in Settings
For administrators only (`GithubPanel.tsx`, under the members, `githubApp.ts`
the page's calls), pulled forward from piece 6 of the design. Not a row of
`settings_specs.py`: it is team data held by the team server, so it follows
how the roster is handled, with a control, a brain tool to read it and
tools to change it. `team_api.py` holds the calls (`github_status_call`,
`github_start_call`, `github_repos_call`, `github_add_repo_call`,
`github_remove_repo_call`, each `team_call` over the signed-in connection,
the session staying in the Keychain, never returned or logged) and
`/api/team/github` (the App's state, with `organizations`: Nuevco, 4thWAIV
and denice-aios, then any other account it is installed on, each with the
installation the team server saw and its install link,
`https://github.com/apps/<slug>/installations/new`, only ever built from a
valid slug), `/api/team/github/app` (POST: `{"owner": "4thWAIV"}` to the team
server's manifest route, answering `create_url`), and
`/api/team/github/repos` (GET, POST, DELETE `/{repo_id}`), the team server's
answers and refusals as they are. The page words the state (`ready`,
`not_configured`, `store_key_missing`: the operator must set
`GITHUB_APP_STORE_KEY` on the team server, `credentials_unreadable`) and each
refusal by its code (`app_not_installed` with its organization and install
link, `repo_not_in_installation`, `repo_not_found`, `permissions_missing`,
`list_full`, `repo_already_watched`, `github_rate_limited`, ...), in both
catalogs (`left.team.github.*`); Create GitHub App opens the returned
address in a new tab on his click alone; Remove asks once. The brain reads
with `github_app_status` and `github_repos` and acts with `start_github_app`
(gives the link, opens nothing) and `change_github_repo` (`add`, `remove`),
all in `claude_provider.ALLOWED_TOOLS`, the changes in `ACTING_TOOLS`,
names in an untrusted block; targets are `settingsItem` keys `githubApp*`,
`githubInstall*`, `githubRepo*` and `githubRepo` rows by repository id.

## Messages between people
There is no switch: messages between people work whenever this JARVIS is
signed in to a team server that offers `messaging.v1`
(`messaging_ports.availability` fails closed: not signed in, then a server
that does not offer it). The runtime follows the team connection
(`MessagingRuntime.follow_once`, every `FOLLOW_EVERY_SEC`): it starts its
loops once signed in to such a server and stops them once signed out.
Signed out, Settings, Team says in one line that signing in turns messaging
on. The old `human_switch` row is kept and nothing reads it. A JARVIS
trusts the capabilities it read for `CAPABILITIES_TTL_SEC` (30 s). A message to a
person goes the agents' way (`transmission.py`): drafted (the page or the
brain's `draft_message`), reviewed on a capture of its own whose text is
the read-back (`message_approvals.Reviews`), accepted with Send or with
his yes after the read-back (`send_message`; see "Sending on his yes"), staged and offered the cancel window; the
hand-over is the owner's approval (`MessageApprovals.approve`). Nothing
reaches the team server's send route except through `GuardedTransport`,
which releases only the stored approved envelope of a send already on
record as `submitting`; an edit after review makes a new revision that
must be reviewed again. A send the delivery loop holds for the owner (no
retry time: `not_approved`, `snapshot_missing`, a refusal, files that never
went) is `failed`, never left `approved` (which `_due` never tries again):
the Queue shows its reason and Retry, and every move to `failed`
(`Delivery._transition`, `on_failed`) records the `human_send` attention
item (`failed`, the failure as a fact, who it was for as other people's
words; `MessagingRuntime._send_failed`). `messaging_runtime.py` builds the one store
(`messaging_store.py`: one `message` document per message from draft to
accepted and read, `/people/<github id>/messages/<id>@<server>.message`,
each step a version; a `thread` document per thread, its work state,
waiting command and review checklist; the sync position a `settings`
document, written only where a delivery pass stops and only when it moved
(`store_page_changes(keep_position=)`), so a rescan writes nothing), file snapshots (`messaging_files.py`), guard,
delivery loop (`messaging_client.py`), transfer presentation
(`transfer_presentation.py`, the `human_transfer` frame) and arrival
announcer (`arrival_announcer.py`: each arrival an attention item, its
presentation lease claimed only while he is engaged here) at startup,
and mounts `/api/team/messages*` (`messaging_api.py`). The team server's
side is `team_server/teamserver/messaging.py` and `attachments.py`; the
page's is the Queue tab (`QueuePanel.tsx`, `QueueItemView.tsx`,
`queue.ts`, `queueStore.ts`). The wire contract is
`team_server/teamserver/messaging_models.py`, copied (with a generated
header) into `jarvis/messaging_wire.py`, and its types generated into
`frontend/src/messagingContract.ts`, by
`scripts/generate_messaging_contract.py` (`--check` lists stale copies).
`tests/test_messaging_integration.py` runs the end-to-end scenarios
against a real local team server and needs TEAM_SERVER_TEST_MONGODB_URI.
The brain reads and moves the Queue through the same `LocalMessaging` the
routes use: `people` (the recipients read, which also fills the roster
`draft_message` names people from), `people_messages` (the snapshot, or its
history), `read_people_thread` (one item; no read receipt), and the acting
`mark_people_message_read` (`read`), `set_people_thread` (the work
command) and `change_people_draft` (discard, cancel, retry). A refusal is worded by `messaging_api.Refused.shown`; names,
subjects and bodies come back in an untrusted block.

## Received file locations
Where a file a person sent is on this Mac has one answer,
`attachment_locations.py`: `AttachmentLocations` over the messaging-files
service (its record and its downloads folder), by message and attachment
id for the owner signed in, never by name. `lookup` reads only; its
`AttachmentLocation` has `local_path` only for a file here whose size and
SHA-256 are the manifest's now, and otherwise its state (`remote_only`,
`downloading`, `missing`, `changed`, `moved`, `failed`) with `intended_path`,
which is never a saved file. `ensure_local` fetches through the existing
downloader and verifies again, on the owner's word; nothing is unpacked,
opened or run. The file's one `file` document
(`/people/<github id>/files/<id>@<server>.file`, written through
`messaging_files.change_file`) keeps its snapshot and download states, where
it was verified (`location`: how a changed downloads folder reads as
`moved`) and, when a work package was unpacked from it, the zip's hash, the
folder and the members its manifest names; its `leases` keep a file an agent
holds (a run while active, a message to a session while open) from
`FileSnapshots.cleanup`.
`GET`/`POST /api/team/messages/{m}/files/{a}/location`, the brain's
`attachment_location` and the acting `make_attachment_local` and
`reveal_attachment` give the same JSON (name and path in the untrusted
block); the Queue shows a downloaded file's path with Copy and Reveal
(`QueueFileLocation.tsx`, `attachmentLocation.ts`). Handing files to an agent
(`spawn_run`'s and `steer_session`'s `attachments`, and a package's agent,
given the zip it came from) goes through `handoff`: the verified path where
that agent can read it (a run with permissions skipped, or a path inside its
folder), else a verified copy in its folder under `.jarvis-attachments/<id>/`
with where it came from, else nothing is started or sent and the reason is
said; an agent on another node gets only the message and attachment ids.

## Work packages
A teammate sends runnable work as a zip with `package.json` at its root,
attached to an ordinary message between people (format:
`docs/work-packages.md`). Every received zip is read through one module,
`bundle_archive.py` (`open_archive`, `list_members`, `read_member`,
`extract`): every entry checked before anything is written (absolute, drive
or network paths, backslashes, `..`, links, devices, encrypted entries, two
entries landing at one path by case or Unicode form, a file where a folder
is needed), entry, depth, per-file, total and compression-ratio budgets
counted on what is actually decompressed, macOS metadata (`__MACOSX`,
`.DS_Store`) set aside, the one wrapper folder found, and extraction into a
private staging folder renamed into place whole. It never runs anything,
clears the quarantine mark or keeps execute bits unless asked
(`keep_modes`). `work_packages.recognise` finds `package.json` at the
zip's root or in its one wrapper folder, every path it names relative to
that folder; several candidates, a malformed one or another project's (an
npm `package.json` has none of the JARVIS fields) say why it is not a
package. `work_packages.py` unpacks it into
`data_paths.packages_dir()/<name>-<version>-<id>/` (the wrapper's contents),
and removes the quarantine mark. Opening the same bytes again, from any
attachment, gives the package already there: `packages_dir()/.records/`
holds each package's SHA-256 and attachment ids (`Package.sources`, which
the Queue's Open page matches on), and a folder from before the record is
adopted by its name.
There is no other sandbox: the team is trusted. The brain's `open_package`
and `run_package_command` are ACTING_TOOLS, so the person's yes in that turn
is the gate. The page's Open package (on a received zip in the Queue, `POST
/api/packages/received`) is his own click, and unpacks through the same
`_open_received_package` as `open_package`; a page package then opens at
once, and its file has Open page from then on. A package zip that is a
file on this Mac opens the same way through `_open_local_package`: the
acting `open_local_package` (a path) and the Folders view's Open package on
a .zip's preview (`POST /api/packages/local`). The path is read by
`draft_files.Source` (the folder catalog's ordinary-file rule, no link
followed, a received file's size limit), copied privately and unpacked by
`work_packages.unpack_held` exactly as a received zip (recorded under
`local<sha>` in place of an attachment id), and a page package is shown at
once when he asked. A package reaches his screen only on his own act: his
click on a page JARVIS serves (`packages_api.his_click`: admitted by its
`Origin`, `web_auth.BY_ORIGIN`) or a brain tool on a turn he drove (the
ACTING_TOOLS). A caller on the tool token or an agent's key may unpack a
package but never show it: `POST /api/packages/local` unpacks and answers
`packages_api.NOT_HIS_ACT` as its `problem` (`_open_local_package(path,
show)`), and `POST /api/packages/<id>/page` and a story told (`POST
/api/packages/<id>/story`, any action but stop) are refused with 403.
The page package shown is held by the server (`_package_shown`) and
sent to every page that connects, so a reload keeps it; its × (`DELETE
/api/packages/<id>/page`) forgets it. `run_package_command` runs one shell step in the folder with a
10-minute timeout, or in a Terminal window through `actions.open_terminal`.
`list_packages` and `package_results` read what is there: `list_packages`
pages every package here, newest first, and with `name` keeps those that
fit best the words he called one by (`work_packages.matching`: a word counts
for less the more packages have it, and twice in an id or name). Every tool
that takes a package (`work_packages.find`) takes its id, its name and
version ("denice-pulses-1.0.1"), its name (the highest version), or his
words, which open the one package they fit or name each one they fit. Results go back
through `draft_message`'s `files`, which attaches each file with the page's
own snapshot step (`FileSnapshots.add_to_draft`), so review and approval are
unchanged. A package runs one of three ways, package.json's `runs`
(`work_packages.MODES`): `conversation` (the default, as above: the brain
follows its `skill`), `agent` and `page`. An agent package's `brief` is
carried out by one run through `RunExecutor` in its folder, started by the
acting `run_package_agent` and recorded in the run's `package_id` (a run
written before it reads None; one active run per package, and a
retry keeps it); `_on_run_event` hands its end to `_attend_package_run`, an
attention item; the brain calls `package_results` and `draft_message` once
he agrees. The presentation first: in `PackageView.tsx` the icon border
(`PackageBorder.tsx`: the story's controls, chapters, More, Done, Take
over, Close, and Questions while the package asks its own) is the only
bar, with under it nothing but, for an architecture package, one row of links
(`.package-tools`: its source, checker evidence and explanation); the
package's own page takes the rest of the view, its whole width. There is
no side column: nothing goes beside or above the page, and with nothing
open nothing covers it; `tests/test_voice_page_package_layout.py` holds
the frame to the view's width below the border, and every question
reachable through its card, at the checker's sizes and a laptop's. For a
deck the border is its one navigation: the shared deck
(`examples/packages/decision-deck/`) lays every slide out to the frame's
own width and height (`deck.css`'s deck unit `--u`, one 880th of the
width or 640th of the height, the smaller; each slide's words at the
largest size at which it fits, 13 to 64 px, deck.js `fitSlide`), never
a canvas scaled into part of it, and in JARVIS's frame (`html.hosted`)
draws no strip, Previous, Next or status of its own; it says each slide
it shows, however it got there (`slide.shown` {opener: "#go-N"}), and the
border moves through the deck's own slides (`describe`'s `pages`,
`package_inbox.deck_pages` over the shared deck's `pages`: every slide,
question and the vote its own, numbered as the deck numbers them, a
question marked in Chapters; `packages.ts` `navigation`, the story's
slides for a page that is no deck) and counts itself on the one it shows;
its Previous, Next and Chapters, while no story is told, post
`slide.open` {opener} for the story helper to click, only to a page that
has reported a slide, and Tell starts at the story slide holding it
(`storySlideOf`). The tally is on each question's slide and the
answers slide; a save is said in the view's status line; a refused answer
(Reject without his words) on its own slide. Opened outside JARVIS the
deck keeps its own bars. The presentation uses the whole display: a page package takes over
the page as it opens (`package.open` runs `uiNavigation.takeOverShown`,
effect `layout.taken-over`; Restore layout and the rest of "Takeover mode"
as before; taken over, the left column folds to the orb alone in the
gutter, `data-takeover="package"` on the root moving `--panel-edge` out to
the ray lane, and the takeover bar holds Team server and the running
brain's usage, `TakeoverBar.tsx` `LeftColumnInBar`), and while it has, the
border (`PackageView.tsx` `useFadingBar`, the border's `data-faded`) fades
back to 35 percent after `BAR_FADES_AFTER_MS` without the pointer, every
control still in place and taking his click, and returns when the pointer
reaches it or keyboard focus enters it; reduced motion and
`data-motion="steady"` keep it shown. One focus layer
(`PackageFocus.tsx`) serves a question, the explanation and a narrated
beat: given a rect in the frame's coordinates, a dim level (`DIM`) and
content, it keeps the part lit and ringed, dims the rest, and presents a
card beside it joined by a line (centred over a light dim, 25 percent,
when there is no part). Where a part is comes only from the frame's helper
(`story.focus` {key, rect} through the bridge; the page asks for a
question's part with `focus.show` {key, targets}), never from the frame's
DOM. Every question is asked in a card: one opens when the story waits on
it, or when he presses the border's Questions icon (the first he has not
answered); its part is the waiting slide's targets (`Story.outline`'s
`focus`: its beats' targets, else its own element), dimmed to 55 percent
around it; its card (`QuestionItem` over one `usePackageQuestions`, so
every answer goes through the inbox's one answer route) has the question,
why him, the evidence, the options with the recommended one marked, his
words and what is recorded, and "Question N of M" with Back and Next
through the sequence (his approval of a design first, then the story's
other questions that apply; Next after the last closes; the standard vote
is asked at Done, and in this card only while a story built before still
waits on it, `VoteControls`). An answer leaves the card on
its question with what is recorded. An architecture package's Read the
explanation opens it as a wider card centred over the whole view,
scrolling within it. A told beat (its cue carries `say`) lights its
targets, dims the rest to 35 percent and shows JARVIS's words with Pause
(the reading skipped: the slide not heard in full, the story pauses there)
and Stop; paused, with Continue (told again from that slide). Escape (or
the card's ×) closes the card open, and keyboard focus goes back where it
was. `tests/test_voice_page_focus.py` holds each mode. A
page package's
`entry` opens in the centre area (`PackageView.tsx`) in an iframe
`sandbox="allow-scripts"`, never `allow-same-origin`: its files
(`packages_api.py`, `GET /api/packages/<id>/files/<path>`, read by
`work_packages.page_file` through `folder_readers` with no link followed)
are served from JARVIS's own origin, so web_auth gives exactly those paths
`frame-ancestors 'self'; sandbox allow-scripts` and `SAMEORIGIN`
(`PACKAGE_PAGE_HEADERS`) in place of DENY. The frame asks the page by
postMessage (`packageBridge.ts`): `save` writes `results/<name>`
(`work_packages.save_result`, plain names, 20 MB, through `POST
/api/packages/<id>/results`), and `listen` streams the page's own
microphone frames (`voiceInput.listenToMicrophone`), because Chrome refuses
`getUserMedia` to a frame without an origin even with `allow="microphone"`.
The acting `open_package_page` and the page's Open page (on the package's
file in the Queue, `POST /api/packages/<id>/page`) share
`_open_package_page`, which sends every page a `package_page` frame on the
voice socket; unpacking one sends a `packages` hint on `/ws/sessions`. A
page package may name a `story` (`package_story.py`, checked on unpack):
slides of beats, each the words JARVIS says and the selectors it rings.
The page's Tell the story, Continue and Stop (`POST /api/packages/<id>/story`)
and the acting `tell_package_story` (tell, resume, stop, status) share
`_package_story` and `story_teller.StoryTeller`, which opens the page and
speaks the slides through `SpeechScheduler.narrate`, one NORMAL reply each.
A story may name its `answers` file and slides that `wait` for one question
(`asks_when` for a child question): such a slide is told, then the story is
WAITING, as running state the server knows (which question), until the
answers file has a new answer (a Choose saved through the bridge, or
`scripts/decide.py`), and goes on once `conversation_floor` is idle; an
answered question is passed over unless told from its own slide; `resume`
goes on from where a running story is paused or waiting
(`StoryTeller._kept`: that beat told again, or its question waited on
again), else the first with no answer. His speaking over a slide PAUSES it
(on a waiting slide it waits), never ends it, so Stop always finds it. Stop
ends it told, paused or waiting, and keeps its place for Return (`Ended.place`, on the stack below): the page's Stop, the tool, `_stop_speaking`
(hush), a whole utterance of `Vocabulary.stop_words` (checked after
`user_final`, before the brain hears it) and closing its page; a second
stop says it is already stopped (`StoryTeller.ended`), never "no story".
Ask and Return (the approved Restore place choice): a place
(`package_place.Place`) is the story's slide and beat (the first beat not
all played, `story_teller._cut_beat`, from the scheduler's own outcomes),
what it was doing, whether its words were sounding, and the frame's view
(`package_place.View`: the deck slide's opener, each scrolled part, the part
he clicked or selected with its words and his selection, keyboard focus),
which the helper reports as `place` and the page keeps on the server
(`POST /api/packages/<id>/view`, `StoryTeller.seen`), and its revision
(`revision_of`: the zip's SHA-256 or an architecture revision). Ask (the
border's Ask, `POST .../story` `{"action": "ask", "view"}`, his click, and
the brain's `tell_package_story` action `ask`) keeps it on a stack
(`StoryTeller.asks`, at most `MAX_ASKS`, a `package_asks` frame) and pauses
words that were sounding; his speaking over a slide and a Stop keep their
place too.
The brain gets the part walled (`server._place_said`; action `place` says
where he is, kept nowhere). Return (the border's Return with its count, the
action `return`) pops the last: refused and set aside when its package is
gone, `superseded` (`server._package_superseded`) or not its revision;
otherwise the page is opened, a `package_return` frame has the frame bring
the view back first (`place.restore`: `package_place.revealed`, the slide,
scrolling, selection, focus; `place.restored`), and only then a place whose
words were sounding is told again from its beat; a paused, waiting or
stopped story stays so (`_settle_at`).
Each chunk carries its beat as `cue` on its `audio` frame (the way
`capture` rides); the page sets `packages.storyCue` when that chunk STARTS
playing and clears it when the beat's last chunk is played or the voice
stops, and the bridge posts `story.cue` / `story.clear` to the frame, whose
helper (`jarvis/package_story.js`, one copy, served at
`/api/packages/story.js`) rings the targets and runs the beat's `show` and
`click` actions. `package_story` frames on the voice socket say a story's
state. The beats are spoken as the sender's narration and never reach the
brain; the tool gives back only the slides' titles, walled. The brain is
told which slides were read him (by number, through `_note_spoken`) when the
story waits for an answer, pauses or ends (`StoryTeller._told`). The
examples are `examples/packages/spanish-speech-test/` (conversation),
`text-stats-agent/` (agent), `mic-check-page/` (page) and `story-deck/`
(a page with a story). Every package an agent sends Tim is made with
one command, `python -m jarvis.make_package <presentation.yaml | folder>`
(`make_package.py`), and `docs/making-a-package.md` is the only place
that says how: a deck (a decision package, or a presentation when it has
no decisions) is one `presentation.yaml` (presentation/1,
`presentation_schema.py`, read by `presentation_source.read_source`;
`content.json` decks are refused, `JSON_DECK_RETIRED`): the author writes
words, structure, pictures by path, narration and decisions and names one
of JARVIS's layouts for each slide and a slot for each object, never a
theme, rectangle, size or style (`presentation_source.NO_LAYOUT`).
Besides text, pictures, vectors, bars and tables, the author fills JARVIS's
own parts with words, which JARVIS draws (salvaged from PR 172, Tim
2026-11-22, construction-drafts.md "Visuals, the salvage, and sizing";
`presentation_schema.COMPONENTS`): `callout` (a label above what it says),
`figures` (one to four key numbers) and `steps` (one to eight numbered
steps), each item a target; and draws tables and charts from data: a
deck's `datasets` are records frozen in its source, a table's or a
`chart`'s `data` a view of one (where, sort, limit), worked out in one
place (`presentation_data.py`: a data table into rows of words in the
deck's language; a bar, line or scatter chart into its ticks, labels and
points as shares of the plot that presentation.js only places; every bar,
point and named cell a target). And diagrams (deck/0.1's families,
construction-drafts.md "deck/0.1 families: diagrams, shapes, groups,
connectors"): a `diagram` of one kind (`presentation_schema.DIAGRAM_KINDS`:
flow, cycle, hierarchy, timeline, the words the script's visual forms
use), its `nodes` (words, a `shape` and `tone` chosen from JARVIS's lists,
a timeline's `when`), `links` (connectors, `from`, `to`, words, a style)
and `groups` (a flow's lanes, a timeline's phases), each kind's rules
checked (`diagram_layout.structure`: a tree, a ring, lanes, phases) and an
authored position, size, colour or font refused
(`presentation_source.DIAGRAM_DRAWN`); JARVIS lays it out by program
(`diagram_layout.py`, pure, the one layout the proof checks and the page
draws: a layered flow with square connectors and links back or skipping a
rank routed round the outside, a tidy tree, a ring on an ellipse, an axis
with alternating sides; across a wide slot, down a tall one) where its slot
holds least for its words across the frame range (`room`), every node,
label, group and connector point a share of its slot that presentation.js
places, its words at the deck size never grown by the slide's fit; every
node, connector and group a target (`node`, `connector` "A to B: words",
`group`). Left for later, with reasons, in the same entry: themes and
masters, builds and motion, media, connectors between separate slide
objects, nested groups of any objects. The author turns dry text into these
(the system never waits for the evidence to supply a picture): a sequence
as steps, numbers as a chart or key figures from the evidence's figures, a
comparison as a comparison or table, a warning or finding as a callout, a
process, loop, structure or schedule as a diagram, never long paragraphs (`make_package --example visuals`,
`make_package.VISUALS_EXAMPLE`). Sizing is the language's, never a browser
measurement of a package: each layout slot's capacity is worked out by
program from layout-spec.json at the smallest frame (662 x 489) with every
word at its floor, for every object type (`deck_capacity.py`: a character
taken as `capacity.char_em`, 0.6 of its size; text by its paragraphs, a
table by its rows, the components by their parts, a chart by its legend,
labels and least plot, a diagram by its layout: ranks, nodes side by side,
leaves, levels, nodes round a ring or along an axis over what its slot
holds, `diagram_layout.holds`, worked out from the spec, or a node's words
over `label_lines_max`), and `presentation_source` refuses as the source
is read (never a built deck arriving) a slot over its capacity, naming the
slot, the lines needed and held and how much over, a title over its place,
and a slide of only prose over one paragraph
(`capacity.prose_paragraph_lines` lines of its widest text slot), and a
decision's slide and the answers slide over theirs
(`deck_capacity.decision_problems`, `answers_problems`: the shared deck's
own layout read from deck.css at 662 x 489, every word at its floor, the
slide's fit at `scale_min`, in the tight spacing the deck falls back to;
naming the field, its lines and how much over); each
object's capacity is in the layout data, and a diagram's every node,
connector and group with its place, and `presentation_proof.prove_diagrams`
holds every word of it in its place at every frame. The release check
(`tests/test_presentation_corpus.py`) builds and proves every shipped and
fixture deck (the diagram deck, `tests/deck_fixtures.diagram_deck`, among
them) and proves it again from its built bytes.
`presentation.compile_deck` lays it out onto the shared deck
(`new_deck.py`, `decision_package.py` checking it as before) in JARVIS's
named layouts from one spec (`presentation_assets/layout-spec.json`,
`layout_spec.py`, which generates the deck's CSS; `--check` fails when they
differ), its words in a designed system font stack (`presentation.css`:
the system's interface font, no font shipped or served), each slide's
words drawn at the largest size at which the slide fits its frame
(deck.js `fitSlide`: in the page, a binary search on the slide's scale,
`--fit`, and its title's, within layout-spec.json's `fit`, each style
clamped between the 13 px floor and its ceiling, body 48 px, headings
64 px; a slide with pictures in its flow kept at scale 1 for them; a slide
not fitting at the floor drawn `tight`, else `data-fit="cut"`; run again on
every resize; every style declared again on `.slide` and
`.presentation-title` so the slide's own scale sizes it), and proves
without a browser (`presentation_proof.py`) that every picture is real and
readable from its bytes at every frame from 662 x 489 to 1600 x 900
(`picture_proof.py`: PNG, GIF, JPEG, WebP and SVG walked whole, drawn size
and label floor; `--fill-assets` writes each asset's size and hash), that
the story points only at what is drawn and that the renderer files are
JARVIS's own; the proof goes in the package (`.jarvis/layout-proof.json`,
`presentation-proof/2`, with the language it was built in). What the
slides say and in what order is the author's: no rule shapes the first
slide, and JARVIS draws no slide of its own before the author's or before
a decision; what stays checked is every slot within its capacity and no
slide of only prose over one paragraph, at least two options a decision, every picture readable where drawn (an
SVG's size read from its width and height, else its viewBox) and a story of
about fifteen minutes at most (`decision_package.story_problems`). An architecture package's opening is its
document's, its explanation opening with the purpose and conclusion; a
hand-made package's folder (only `purpose` given; read back through
`work_packages.recognise`) is not policed: nothing refuses a hand-made
page, which stays usable as a tool, labelled "Layout not checked", and
docs/making-a-package.md and the talk-to-jarvis skill steer agents to send
a request for anything Tim reads or decides (workflow.yaml deliver
`only_way_in`, Tim 2026-11-20). A deck for Tim is a
briefing, and only the package workflow makes one, from a request (see
"Package requests"; workflow.yaml deliver `only_way_in`): the old fresh
author (`make_package --handoff` without `--start`) writes a hand-made
folder (a working tool's page, an agent's brief, a conversation's skill)
or an architecture document's explanation, and a deck it writes is refused
(`package_author.BRIEFING_BY_REQUEST`). make_package puts no package through a browser on its way to
Tim: it builds the author's source once (no screenshot review),
signs it with the session's key and delivers it unshown to his package
inbox. Every unpack
(`server._decision_problem`) refuses a deck (`deck-data.js` and
`scripts/decide.py`, the shared deck's, `decision_stamp.MARKS`) not signed
by an onboarded agent's key, and makes a carried proof again from the
zip's own bytes (`presentation_proof.reprove`), opening none that does not
prove; a deck from before, with no proof, is admitted on its signer's old
statement that it passed the end-to-end check
(`package_signature.DECISION_CHECKED`). What only a browser shows is held
in CI on fixture decks, never in a package's path (no package is drawn in
a browser, Tim's decision of 18 November; `tests/deck_measure.py` is CI's
measure of fixture decks): the page tests' isolated
JARVIS (`tests/isolated_jarvis.py`, `tests/isolated_jarvis_server.py`,
seeded with the agent's key, `JARVIS_DECISION_CHECK_SERVER`) proves voting
by click and by decide.py, the story waiting at every question, Stop within
1 s from the page and the tool, resume, and the border's Chapters, Next,
Previous and count over every slide (`test_voice_page_decision_package.py`),
and `test_voice_page_layout_model.py` draws a hard fixture deck (long
words, a table, two pictures, four columns, the components, two charts and
a table from data, a flow beside words, pictured options, Spanish;
`tests/deck_fixtures.hard_deck`) and the diagram deck across the frame
range and holds every picture's drawn size to the proof's model within
0.5 px, every object the capacity model lets through to its slot, nothing
cut off, every chart keeping its least plot, and every diagram's nodes and
groups where its layout put them within 0.5 px, no word cut off. A page JARVIS did not lay out (a hand-made page, an
architecture package's) says "Layout not checked" in its border
(`Package.layout_checked`, `describe`'s `layout_checked`; `list_packages`
says the same).
`python -m jarvis.decision_package` is the command's old name.
The sender's handoff is the one form a package request takes (see
"Package requests"), read and checked by the same code
(`package_author.read_handoff` over `package_request.read` and `check`).
The fresh author writes its package in its first turn. The old briefing
pipeline (its editors and judges, their wording and pass mark) is gone,
replaced by the cooperative swarm (see "Package requests"), and so is the
transcript-reading author proof: by construction the sender cannot write
a briefing, since it only asks (workflow.yaml deliver, decided "proof that
a fresh author wrote it"). A signature made with an author claim before
still checks, and an agent's documents keep the `author_proofs` they
recorded, which nothing reads.
## Package requests
The package system's new way in (`.agents` design, workflow.yaml steps
`request` and `record_and_start`; the steps that make the package come
after it): the sending agent asks and writes nothing of the package.
`make_package --start --handoff <file> --session <id>` and the agent MCP
server's `package_start` send the handoff signed with the session's own key
(`package_request.start`, `POST /api/packages/requests`, the `packages`
right, at most once by `report_keys`); `--status` / `package_status` and
`--answer` / `package_answer` are `GET /api/packages/requests/<job>` and
`POST .../answer`, the asking agent's alone (`package_jobs_api.py`). The
handoff (`package_request.check`, the one reader, run as JARVIS takes it)
is `sender_answers` (the two questions every sender answers,
`package_request.QUESTIONS`, Tim's wording word for word: `plainly` and
`why_now`), `questions` (one or several, each `id`, `text` and the
sender's `options`; questions and decisions are one list), `evidence`
(typed entries of the 14 types, `evidence_types.FIELDS`: a `file` checked
to be there and its SHA-256 and size recorded as it is taken; `label` the
one type a model resolves; the situation is one of them), optional
`purpose` and `recommendation`, `work` (one Work item id or a list: the
items the package is about, kept as a list of ids on the request as the
gather step's material, never where the package goes) and `approval` as
before. The package's Work item is `--work` alone; `--general`, or no
`--work`, is none (his Inbox);
everything from the sender is kept labelled as the sender's
(`from_the_sender`, `options_from_the_sender`). `conclusion`, `audience`
and any structure are refused, `question`, `decisions` and `situation` say
where they went, and a bad request is refused at once, every problem
listed (400 `problems`), nothing recorded; beside the handoff only what
record_and_start checks (not both `--work` and `--general`, the engine)
and that the `--work` item, the Work items the handoff's `work` is about
and the `--workflow` named exist (`server._missing_links`, each one missing
named in the one refusal; a closed item is not refused, its run's Error is
told by message). Taken
(`server._accept_package_request`), JARVIS records who asked from the signature
(`requested_by`, `agent:<session id>`), makes the package id and its first
run id and records the job, one job one run, with its run
(`package_jobs.accept`): `/work/<id>/packages/<package id>/runs/<run
id>/run.job`, or `/packages/<package id>/runs/<run id>/run.job` with no
Work item, the run's files at `data/work/<id>/packages/...` or
`data/package/<package id>/runs/...` (`package_jobs.folder_of`), JARVIS's
own record. It runs the job itself, in a process of its own
(`python -m jarvis.package_jobs run <job>`, `SPAWN`, in the run's folder):
the steps `package_jobs.STEPS` (gather, mark, research, swarm, deck,
deliver), each the program `PRODUCERS` names; a step not built yet is an
Error, never a silent stop. A step may ask the sender (`package_jobs.ask`,
`waiting_on_sender`, at most `MAX_ROUNDS`, five rounds of questions,
`question_rounds`), told to it once in a message to its session (each
question by its id and how to answer, `server._package_questions_to_sender`
from the same look, `to_tell_sender`); its answers queue the run again. A swarm that fails
sends the sender its findings the same way (`package_jobs.failed_swarm`, a
round of kind `findings`, never one of the five): the server's look tells
it once (`server._package_swarm_failed`, `to_tell_sender`,
`told_sender`): JARVIS's message to its session with each finding to
answer by its id, and the findings on the Work item as JARVIS's message
there (proof `jarvis`, source `package_failed`; for no Work item in his
Inbox), with one update (`package_job`, `failed`); its answer takes the SAME
run on (`_answer_package_job`, `package_jobs.carry_on`: below), from the
stage that failed; no answer within 2 hours is Error as any.
The owner's rules govern a run's life: only what failed is run again,
never throw away what worked, and whatever can be corrected in place is
corrected, never restarted. So the sender's answers to findings, its
words at its check (`check=change`) and its corrections (below) do not
end the run and start another: `carry_on` adds them to THIS job's `inputs`
(`revisions`, `findings`; only the swarm's and the deck's keys read them,
never gather's, mark's or research's), takes the steps they affect off
`done` (`affected_step`: the deck for a `deck` stage's findings, the
swarm, whose stages are reused up to the one they change, for anything
else and for a revision), counts `resumed`, queues the job and the server
starts its process again (`package_jobs.start`); gather, mark and research
are carried forward (`run()` skips what is `done`; `run_report.carried`
writes them as `resumes` in timing.json, and the steps run now are
further `resumed` entries with their units reused or computed, so the
record says what was reused and what redone, each round on the same run:
`rounds`). The deck step's own transient state of the pass before is
dropped when the run has gone on (`package_deck.deck`, `deck_resumed`),
as a new run's would be. A package's next run (`server._new_package_run`,
`package_jobs.new_run`) is only for what is after the run: an Error or
`--rerun`, and Tim's Reject of a delivered package; it keeps the package
id and names the run before it (`after`). Every run goes through one mechanism, the step cache
(`step_cache.py`, construction-drafts.md "Step cache keyed by inputs", Tim
2026-11-22: the standard design, make and Bazel): every unit of a step is
`step_cache.Unit` (kind, name, inputs), its key the SHA-256 of its inputs
in canonical JSON, its output (files and a value) kept with its seconds and
who made it in the package's own cache (`step_cache.root`: `<package
folder>/.step-cache/<kind>/<key>`, beside its `evidence/` and `runs/`;
never indexed, `knowledge_content.run_bookkeeping`), and reused
(`step_cache.reuse`, restored into the run's folder) when kept. The cache
is one package's (Tim, 2026-11-22: reusing work across two different
packages has no value, they are two different problems): every run of
the same package (findings answered, an Error run again, the sender's
change or correction, his Reject) reuses whatever its changes did not touch, and a new
package always starts fresh, whatever its handoff; the shared
`<data>/package-cache` of before is removed at start.
Model answers are not deterministic, so a key is of the inputs, never the
output, and a unit that reads another names that unit's output digest
(`Entry.digest`); only finished work is kept (a stage that failed or waits
on the sender keeps nothing until it finishes). Every key covers the tool
as well as the material, each step on its own (Tim, 2026-11-23): the
source of the modules that shape that step's output and no others
(`step_cache.own_code`, by SHA-256, never what they import and never a
hand-raised version; the deck build alone keeps `step_cache.code`'s
closure, being code), and for a model step each role's approved prompt,
tier, effort and release (`step_cache.role_tool(keyed=True)`,
`roles_tool`), never the engine or model that ran it: that is recorded
with the output, so another model for a later run reuses what finished.
the labels whole (`step_cache.labels_key`), the
concerns and, where meaning groups what is put together (mark's pages,
the swarm's asks and what is left), the embedding model
(`step_cache.embedding_key`). A model a session's sweep found refused is
kept in the package's cache (`refused.json`: `sessions.BrainChatSession.
_refused` -> `run_report.refused` -> `step_cache.note_refused`) and passed
over by every later pick of the package (`model_tiers.pick`'s `refused`,
from `package_mark.pick_args` and `step_cache.role_tool` alike), so a key
names the model the sweep ends on. The units: `gather` reads everything
at the package's first run, since its inputs are live (the files, each
reference, the Work item, the PRs and CI runs recorded against it, the
sending session's transcript, Tim's record); its key is the hash of what
was read (`package_gather.unit_of`), noted computed and never kept; its
one model call is `gather-lookups` (`package_gather.lookups_unit`: the
labels, the retrieval role and code, and everything the program read
before it; kept under it the lookups retrieval made, logged by its tool
server to `gather-lookups.jsonl`) and `gather-labels` (`labels_unit`: that
key and what those lookups find, made again now through
`role_mcp.replay`, `found_digest`), whose typed entries are always
fetched again; `mark-file`, one a gathered file
(`package_mark.unit_of`: its bytes, row type, knowledge state, the
questions, `tool_of` (the reading roles, the labels, the code) and, for
prose, Tim's material; only files whose key is not kept are marked,
together, each one's time its share of the batch); `research`
(`package_swarm.research_unit`: the request, the evidence as gathered,
`package_mark.marks_digest`, the author's role, model and the code: the
run's own inputs, so within the package its research is reused unless
the sender's answers, his words at the check, Tim's Reject, the code, a
prompt or the model change, never for what the program's searches or the
Work item's research folder find now); the swarm's
stages `swarm-outline`, `swarm-fill`, `swarm-passes` and one
`swarm-revision` a revision, each keyed by the output of the unit before
it, the answers to an earlier run's findings on it and `package_swarm.
tool_of` (every participant's role, prompt and model, the concerns, the
labels, the embedding model, the code) (`stage_unit`, `findings_for`), what each
did in this folder in swarm.json's `units`, a stage waiting on the sender
its `pending`; a stage restored from another run starts every participant,
on either brain, in a new session given the whole conversation
(`_fresh_sessions`), so no session carries what was said after the stage
and no two runs resume one thread; `deck-header`, `deck-source` (one a
slide: the deck slide, its decision and the pictures and references it
names, keyed by its script slide, `package_deck.writing_tool` (the
author's role, the format, the code) and the sender's answers to a deck
that never built, findings filed under `package_deck.WRITE_LABEL` and said
to the author before it writes, `package_deck.Plan`), `deck-build` (the
source, its files, the script, `pipeline_digest`: the Python that lays
out, sizes, builds and proves a deck, `PIPELINE_CODE`, the shared
deck's files and the presentation assets, and the build language,
`make_package.built_language`), `deck-review` (one a slide: its part, its
layout data, script slide,
`review_tool` and the findings answered on it), `deck-script` (one a
script slide the deck step changed or split, the slides it became after
the script stage, their outline slides and their marks, keyed by the slide
the swarm passed, the writing and review tools,
the findings and the revisions, `package_deck.script_change_unit`), `deck` (the slides'
review keys, the source and the build's key, since the review's record
carries the build's verdict) and `deliver` (the deck, the briefing, the
message, who asked, the fingerprint of JARVIS's signing key,
`package_deliver.signer_fingerprint`, and its code; the check is asked
every run). A kept deck source that no
longer builds is given up (`Plan.release`): the author writes it all and
what it writes replaces the kept entries (`step_cache.computed(...,
replace=True)`, outcome `replaced`), so no later run restores the broken
parts. Each unit, reused or computed, is in the run's `timing.json`
(`run_report.unit`: kind, name, key, `reused`, `computed` or `replaced`,
seconds, `made_by`; each step's and the totals' `cache`), and one computed
with its key already kept is `recomputed`, never expected
(`tests/test_step_cache.py` fails on any). A new run carries the run
before's `inputs` (`package_jobs.inputs_after`: `revisions`, each
`{run, by, words}`, and `findings`, each `{run, stage, questions,
answers}`, the stage from `failed_swarm`'s `stage`) and adds its own (a new
run for an Error rerun and Tim's Reject; the same run's for the sender's
answers, change and corrections, `carry_on`): an
Error rerun or `--rerun` adds none and reuses everything up to the step
that stopped; a findings answer recomputes only the failed stage onward; a
change at the check, the sender's correction once the run is past the swarm,
or Tim's Reject (`by` `sender` or `tim`, from
`server._answer_package_job`, `package_jobs.absorbed` and
`_rejected_starts_new_run`; a correction also has `amend`) is one more
stage after the passed script: the words said into the conversation, the
author revises the script naming in `changed` the slides it changes
(`revision_note`), every slide not named is put back exactly
(`_put_back`), only the changed slides are marked and re-checked
(`flow["slides"]`, `revision_given`), and only their deck source, fit and
review are done again with the build and the delivery; the job's
`revision` says the slides changed, kept, named and put back,
`research_redone` and its `searches`, and the deck's `slides_reviewed`.
What the gather step did not make (the sender's answers, his Reject words
in `jarvis/tim-rejected.md`) is never material for mark, research or the
swarm (`package_evidence.gathered_rows`): it reaches the run as what it is
(his Reject words as the revision, in the `swarm-revision` key), and a
later package's gather reads them into `jarvis/tim.md` (Part 1: the Work
item's package runs, or with no Work item every earlier package the same
session asked with the same handoff, `package_jobs.rejections_of_request`).
Each cache entry's `used` file is touched when it is reused; entries
unused for 30 days (`step_cache.PRUNE_AFTER_SEC`) are removed from every
package's cache (`step_cache.caches`) at server start
(`server._prune_step_cache`, `step_cache.prune`). The sender
asks for its package again, without new answers, after a run that ended in
Error or failed (`make_package --rerun <job> --session <id>`, the agent
tool `package_rerun`, `POST /api/packages/requests/<job>/rerun`, the
`packages` right): `package_jobs.rerun` checks it is its own, refused while
a later run of the package is still going (a run waiting on its findings
ends `failed`, unanswered), and `server._rerun_package_job` starts the next
run resumed.
The sender calls off a job no longer wanted (`make_package --cancel <job>
--session <id>`, the agent tool `package_cancel`, `POST
/api/packages/requests/<job>/cancel`, the `packages` right, its own job
only; Tim 2026-12-02): `package_jobs.cancel` takes one queued, running or
waiting on its sender, records it `cancelled` (`CANCELLED`, in `ENDED`),
which nothing writes after (`_change` leaves it), stops its process group
(SIGTERM) and `server._cancel_package_job` starts the next queued run;
never Error, nothing told to Tim, and the same request asked again is a
new package (`asked_before`). A job that has ended is refused naming its
state.
The sender corrects its running job (`make_package --amend <job> --text
"<correction>" --session <id>`, the agent tool `package_amend`, `POST
/api/packages/requests/<job>/amend`, the `packages` right, its own job only,
at most once per report key, `report_keys.once`): `package_jobs.amend`
numbers and keeps it on the job (`amendments`, `taken`) and writes it into
the package's evidence for the record (`package_evidence.
add_sender_correction`, `sender-answers/<n>.md`, written after gather so
`gathered_rows` leaves it out and no input of gather, mark or research
changes). Only a going job (`queued`, `running`) takes one: any other is
refused (409) naming its state, and one at its deliver step says to
answer its check instead. While the swarm works, `package_swarm.
_take_amendments`, called by `BrainSwarmSession.before_turn` before every
turn, says each correction into the conversation as the sender's (a
`correction` element, word for word, `words_said`), so the next turn of
every participant acts on it, and records it taken (`said`). Past the swarm
(the deck step is running) or not reached by a turn, the run's process
takes it after the step that finishes (`package_jobs.absorbed`, called by
`run()`): it becomes a revision stage of the same run (`amend` in its
inputs, `taken` `revision`), the swarm onward done again from what was
kept, then the deck for the slides it changes: the script stage for a
script fact, the deck's reviews, which read the revisions, for the deck.
A new run clears the Error every earlier run of its package
left (`package_jobs.errored_work`: a run in Error counts until any later
run of its package). JARVIS signs the packages it makes with its own key
(`agent_keys.jarvis_key`, made once in `<data>/jarvis/agent-keys/jarvis/`;
`package_jobs.sign`, `package_signature.sign_as_jarvis`: session `jarvis`,
`requested_by` the asking agent), never an agent's: `_package_signer` reads
a signature `Signed.by_jarvis` (JARVIS's own public key,
`agent_keys.jarvis_public_key`, never the one the file names) as
`_JARVIS_SIGNER`, its sender the agent `requested_by` names; the unpack
checks take it (`_decision_problem`'s `vouched`, `_VOUCHED`). A relative `file` path
is taken from the handoff file's folder (`package_request.read`). The old
`make_package --handoff` without `--start` (the fresh author in the
sender's process, "Work packages") reads the same one form; this replaces
it for every briefing, which it refuses.
The Error state (design: deliver `error_state`): a run that cannot go on
(a sender that does not answer within `SENDER_WAIT_SEC`, 2 hours, swept by
`package_jobs.overdue`; a step's `Blocked`; a step that fails; a run whose
process keeps ending with no step finished, `RESTARTS_WITHOUT_PROGRESS`
(3) automatic resumes in a row) is `error`, with the step, the reason in plain words, what
was tried and what would fix it (`package_jobs.error`). Nothing else is an
Error (Tim 2026-12-03: "Nothing goes to Error that need not; Error only for
a real error."): a run queued by a server that has since stopped
(`queued_by` not this server's `records_move.BOOT`, no process) is taken
over by this one (`package_jobs.take_over`) and starts in its turn, oldest
first (`start_next`, `RUNS_AT_ONCE`); a run whose process is gone with no
error recorded by its step (JARVIS restarted, or the process was killed or
told to exit with it; a step that raises records its Error, a stopped
process does not) is resumed (`package_jobs.resume_after_restart`): the
SAME job and run queued again, `resumed` counted, its `done` steps carried
forward and the step cache reusing every finished unit, timing.json's
`resumes` entry and the step run again carrying `why` `restart`
(`run_report.carried`, `run_report.step`), nobody told; `restarts` counts
the resumes since a step last finished. An approved delivery an earlier
server did not finish (`package_jobs.deliveries_to_resume`, `take_delivery`)
is finished once by the server's look (`server._resume_deliveries`): its
signed zip's bytes already in the package inbox from the asking session
(`package_inbox.with_bytes`, then the message carrying it,
`conversation_log.messages_where`, recorded now if missing) are recorded
`delivered` with nothing sent again (`_delivered_already`), else it is
delivered now (`_deliver_package_run`). A run waiting on its sender has no
process and is left as it is. The server's look
(`_watch_package_jobs`, every `PACKAGE_JOBS_LOOK_SEC`) tells everyone once
(`server._package_job_errored`, `told`): the Work item is set to Error
(`work_store.ERROR_RAISED` naming the run, `package_run`), which is Tim's
notice, or with no Work item (or one closed or gone, which takes no
Error, the message saying so) a message to him in his Inbox from JARVIS
(proof `jarvis`, source `package_error`); JARVIS has it as one update
(`package_job`, `error`, the step in its facts and the reason, what was
tried and the fix walled); and the asking agent is
told: JARVIS's own message to its session (`server._tell_agent`, a
`queued` message on record, sent by `SessionWatcher.send_queued` once the
session is between turns and followed as every message is; its id kept
on the job, `told_agent_message`) saying the step, the reason, what was
tried, the fix and what it may do (`PACKAGE_ERROR_NEXT`: fix it and ask
again, or message Tim why it cannot; never go around the package); it
reads the same on its job. A run whose process cannot be started is in
Error the same way (`package_jobs.start`). The Work item's Error stays until no package run of it is left
in Error that no later run followed (`package_jobs.errored_work`,
`_clear_work_errors`).

A request is answered once (#211): the same handoff (its words, evidence and
file hashes) from the same session for the same Work item (or none) and
workflow, while that package's latest run is not delivered, is answered with
that package and its current run (`again: true`), nothing new made
(`package_jobs.asked_before`, `ACCEPTING` held over the check and the
write). Package runs take their turn: at most `package_jobs.RUNS_AT_ONCE`
(1) run's process runs at a time, the rest stay `queued` with no process
(not Error) and start oldest first as a place frees (`start_next`, from the
server's look and every start); the limit is a constant of the design, not a
setting, since it protects the engine and the brain the runs share.

## A package's evidence
The gather step (`package_gather.gather`, `PRODUCERS["gather"]`; design:
workflow.yaml gather) resolves the handoff's evidence, gathered once per
package at the package level and reused by every run of it (a new package reads it all again, its inputs being live; see the step cache above)
(`package_evidence.gathered`) while the gather step's own code is the code
that gathered it (`package_gather.gather_code`, `step_cache.own_code`, kept
on the package's record as `gather_code`): gathered by other code, a later
run gathers it again in place, a file written again with the same bytes
left as it was with its vectors (`write_file`), a file the gather no longer
writes removed with its marks (`package_evidence.drop_unlisted`), and what
was written after it was gathered (`written_after`: the sender's answers,
his Reject words) kept; the mark step's per-file keys then redo only what
changed: `/work/<id>/packages/<package id>/evidence/`
in the engine, its bytes at `data/work/<id>/packages/<package id>/evidence/`
(or `/packages/<package id>/evidence/` and `data/package/<package
id>/evidence/` with no Work item; `package_evidence.Place`, the content root
mapping each), holding `handoff.json` (as submitted, hashed), `files/` (each
file entry copied, its name kept), `given/<n>.md` (each content entry as
given), `retrieved/<type>-<id>.md` (each reference fetched), `jarvis/` and
`sender-answers/<n>.md`, and `manifest.json`, one row per stored file
(`package_evidence.Row`: type, source, stored file, hash, size, resolved ok,
not_found or failed with the reason, and Tim's knowledge state). Every type
but `label` is read by its program (`evidence_readers.py`: a url by one
standard fetch, plain then the page reader, a GitHub address as its own
type; JARVIS's own readers for a Work item, package, message, workflow and
run; `gh` for a PR with its diff, a CI run with its failed logs, an issue
and a branch's commits not on main; `git show` in a checkout of the
repository on this Mac for a commit), and a reference named twice is one
file. The labels go to RetrievalSession in one call, with no deadline; each
typed entry it gives is handled as one of its type, a label it names
nothing for is not_found with what it searched. JARVIS's own material
(`gather_jarvis_material`): the Work item (`--work`, and the Work items the
handoff is about) as `jarvis/work-item.md` (its pieces, notes, evidence,
decisions and every event), the PRs and CI runs recorded against it (its
pieces' evidence), the sending session's commands with their results and
each turn's final message from its own transcript
(`session_transcript.py`) as
`jarvis/sender-session.md`, written turn by turn (`## Turn N, <when it
began>`, `sender_transcript.py`, from a Claude Code or a Codex transcript)
and never marked whole (`package_mark.NOT_MARKED`: a long session's measured
6.7 million characters, its prose 1.69 million, is past the 1,048,576 one
model call takes; the owner's design, 2026-12-03): once it is indexed the
gather step searches it (`package_gather.presearch`), by words and by
meaning, each its own engine search held to it, for each of the handoff's
questions and the words of its evidence (`tim_terms`), every search at once,
places each section found in its turn and keeps each turn found with the
turns just before and after it, the turns found by most searches first,
within `sender_transcript.FOUND_MAX` (half the smallest model window), a
turn over `TURN_MAX` cut at a line, in `jarvis/sender-session-found.md`:
what was searched, every turn found with its time, lines and characters in
the whole transcript and what found it (one not given for room named so),
then each excerpt naming its turns and where they are; it is evidence like
any other (indexed and waited for, marked, on the map, where the whole
transcript says how to read it), and Tim's record as `jarvis/tim.md`
(`package_gather.tim_record`, the one writer, gather's;
written with or without a Work item), from everything he has said (Tim's
decision, construction-drafts.md), in two parts kept apart. Part 1
(`OWN_PART`), first and weighted higher, on the package's own Work items:
his messages on it, his answers to its decisions, his own acts on it
(`work_store.HIS_KINDS`: his review, a hold he released, work he added),
his note, his answers on every package sent for it, open or closed
(`package_inbox.every_for_work`; a signed-off package's answers are his
record too), and his Reject of its package runs with his words
(`package_jobs.rejections_on_work`); with no Work item, his Reject of the
package's earlier runs. Part 2 (`ELSEWHERE_PART`, `said_elsewhere`), what
he said anywhere else that bears on the package: each of the handoff's
questions and its evidence's words (`tim_terms`) searched by words and
meaning in each of his records (`HIS_RECORDS`: turn, message, work,
package), every search at once (`work_research.at_once` over
`engine_search` with the run's own wall clock, no deadline that drops
results), and of each record found only his own words (`_his_words`: his
heard and typed turns, his messages to agents, his answers and note on
another Work item, his answers in a package), none of Part 1's Work items,
each with the terms it was found for. The file's knowledge state is knows.
Each row's knowledge state is set by program from where it came
(`package_evidence.knowledge_state`: knows, had access, probably does not
know; an earlier package is had access at most, never knows, opened,
answered or signed off, `_package_state`, Tim 2026-12-02: prior packages
are never assumed read). The evidence is then read into the engine at once by the content
child's own reader (`package_evidence.index_now`, `knowledge_content.
Indexer`; a read that lost its write to another writer of the same path,
the watcher noting a new folder, is read again, `read_now`, at most
`READ_ATTEMPTS`), its words read while the pace holds as well
(`knowledge_content.EVIDENCE_READERS`, below), its vectors ahead of the background build and going on while the
pace holds it (`vectors.build_rank`'s `URGENT`, `knowledge.paths.
is_urgent_evidence`: everything under the evidence folder but the mark
step's output `mark/`, whose words-only items are background work;
`VectorIndex.set_held`), served first come, first served by package
(ranked by the package's first write, `VectorIndex._first_write`, never by
the newest write: a package's whole set at each stage before a newer
package's), embedded `vectors.URGENT_THREADS` batches at once with no rest
while any urgent job is queued and back to `lanes.BUILD_SHARE` the moment
none is (measured on the real model: a 130-section package in 18.2 s
before, 4.6 s on the two threads it uses, 2.6 s on four, which held record reads up for seconds), and waited for, every item's text and
every vector (the item's vectors stream `complete`), judged by progress
(`package_evidence._wait_for`): it goes on while items are being read or
completed or the engine commits urgent vectors (`urgent_commits` in
`/v1/health`'s vector build), and ends in Error when none of that has moved
for `INDEX_STALL_SEC` (2 minutes); `INDEX_BOUND_SEC` (2 hours) is only a
backstop against a wait that progresses forever. The Error's reason and
the wait's record in timing.json (`engine`, `engine_state`, `why`) carry
the engine's build state: its state, texts waiting, pass, urgent jobs
queued, the age of its last commit and what its build thread waits on and
for how long (`VectorIndex.stall_report`, in the engine health's `stall`: `last_commit_age_sec`,
`waiting_on`, `waiting_sec`, `urgent_waiting`, `watchdog_fires`,
`stuck_waits`); with no embedding model the Error says so. A watchdog in
the engine (`VectorIndex.look_for_stall`, every `WATCHDOG_LOOK_SEC`): with
urgent jobs queued or being embedded and no urgent commit for
`WATCHDOG_SEC` (90 s), it looks again for evidence items missing vectors
(`requeue_urgent`, as the start scan does) and logs the build's state; the
build thread's wait on the embedding thread (`_embedded`) is looked at
every `EMBED_STUCK_SEC` and logged, and a dead embedding thread is started
again and the batch given to it again (a slow one is waited for, never
abandoned). A file gathered again with the same bytes is not written again
(`package_evidence.write_file`) and a file read again with the same SHA-256
is only marked indexed, so a rerun keeps every vector of unchanged
evidence. Indexed, the package's own record
(`<package id>.evidence` in its folder) names every stored file and every
record gathered (`gathered`, `records`), which the engine makes its
reference links (`package_evidence.link`). The sender's answers to a round
join the evidence as they arrive (`package_evidence.add_sender_answers`,
from `package_jobs.answer`). `knowledge_search` takes `under`, so a search
keeps to one path (a package's evidence, a Work item's folder): the
brain's, a role's, the route's (`POST /api/knowledge/search`) and
`knowledge_api.search` alike.
The mark step (`package_mark.mark`, `PRODUCERS["mark"]`; design: workflow.yaml
mark) reads what gather collected, one file at a time as far as its inputs
go (the step cache's `mark-file`: a file whose key is kept is reused, the
rest marked together; the package's record's `marked_at`). `type_files`: each stored file gets a type by program from its
content and name (`evidence_structured.type_of`: test_results, build_log,
ci_run, diff, session_transcript, data, prose; anything else `no reader`,
never guessed), written into its manifest row (`Row.file_type`).
`read_structured`: each structured file parsed by program for its type's
facts (`evidence_structured.read_structured`: failed tests with their
error, file and line from pytest, JUnit XML, go, cargo and jest or vitest
output; build errors and the failed step, a gh failed-steps log read after
each line's job, step and time; a CI run's jobs with result and times and
its failed steps; the files a diff changes; the commands a session ran and
their outcome; the named fields of JSON, JSON lines, YAML, CSV and TSV),
each fact the file's own characters at its position. Markdown is read by
its fenced blocks (`json`, `diff`, else a log); the text outside them is
the file's prose (`evidence_structured.prose_of`: a prose file whole; the
prose parts of the rest, without the headings and `Source:` line JARVIS
wrote; the sender's own words in `handoff.json`, its two answers, purpose
and recommendation, mapped back through the JSON's escapes), one
`ProseView` a file whose pieces map every offset back to the file
(`spans`: a stretch running from one piece into the next is in the file in
two places, kept as both, `position`'s `spans`).
`extract_prose`: the prose parts of each log and transcript to
ExtractionSession (tier 4), one call a file, for that type's facts
(`evidence_structured.TYPE_FACTS`, read_structured's: a failed test with
its error, file and line; a build error and the failed step; a CI job with
its result and times; a command and its outcome), a value kept only
verbatim at its position. A prose file is not extracted: the design names
no facts for one, and its marks say so (`extraction`,
`package_mark.NO_PROSE_FACTS`), waiting on Tim. The files are first put
in the order they are marked (`package_mark.grouped`, `pages.grouped`):
the same type together, then the same folder, then each followed by the
one closest in meaning (the engine's own embeddings, where it has them).
`mark_prose`: every prose file in full (`evidence_structured.is_prose_file`:
a prose-typed file, the sender's words in `handoff.json`, a retrieved pull
request's description; never the prose parts of a log or a transcript; no
file left out) to MarkingSession (tier 3) at once
(`sessions.BrainMarkingSession.mark_files`), each whole sentence (never
its phrases) given at most its top 3 of the 28 labels at 0.5 or more,
none when none reaches 0.5 (smart passes, Tim 2026-11-21; `sessions.TOP`,
`FLOOR`) (`briefing_labels.py`, the one list: name, meaning, action, kind
keep, fix or remove, origin and example), with Tim's material: every item
he knows or had access to, whole, each with its state, and every item he
probably does not know named by its source and state only
(`package_mark.tim_known`); a file on the page is named there by its
state alone, its words given once. Pages (`pages.py`, Mark rebuilt for
speed, Tim 2026-11-21; it replaced the 40-part batches): packed by the
program to a budget from the model's own context window (`pages.Budget`,
`model_tiers.context_window`: Codex's own `models_cache.json` in JARVIS's
Codex home, else `model_tiers.WINDOW`; the smallest of the models its
sweep may take): the instructions (system prompt, labels, Tim's material,
the form and the brain's starting context) and the page at most half the
window, and with them the answer's reserve and a margin of a quarter of
the window, all inside it; the answer never more than the brain gives in
one turn (`model_tiers.ANSWER_MOST`). The reserve is the expected sparse
answer measured on the smart passes' proof of 2026-11-21
(`pages.EXPECTED_ANSWER`: 0.22 output tokens per input token for
marking, 0.3 for classification) times `pages.SAFETY` (2), never more
than the most the page's answer can take (each sentence with its top 3),
so pages fill toward half the window; and since the pages are asked in
parallel the answers are shared evenly across the workers that ask them
(`pages.pack`'s `spread`, `pages.share`): no page's answer bound more
than an even share of all of them, or one atom's, the budget still
bounding every page (the 2026-11-21 proof: two pages filled to half the
window were each answered with a few hundred tokens that did not check,
and their halves took six minutes each; shared across ten workers the
same marking took 137 s). Tokens are counted cheaply and high
(`pages.tokens`, three bytes a token). Several files to a page, each given
whole beside its parts; a file too long for one page split across pages,
a piece ending at a section break (a heading, else a paragraph) where one
falls in its later half, each piece keeping its file and positions and
given with its whole file. The answer is sparse (`sessions._sparse_form`):
each sentence by its id with at most 3 labels, each scored 0.5 or more;
a part's `scores` holds only those; the program checks every id is the
page's, each once and none missing, every label one of the 28, at most 3
to an id, each between 0.5 and 1 (`_check_sparse`); a page that does not
check (a cut-off answer among them) is asked again once, then split in
half, each half the same way, down to one sentence. The pages are asked
at once, at most the brain's own number (`model_tiers.PARALLEL`: Claude
3, Codex 10; a call Codex refuses as rate-limited, `sessions.RateLimited`
from its blocked usage report or its error's words, pauses every worker
until its reset time, else for a doubling wait, never past the run's wall
clock, and the page is asked again, each hit counted), each worker keeping one
session across its pages (`pages.run`; `BrainChatSession.fresh`: on Codex
a new thread on the same app server, `CodexSession.new_thread`; on Claude,
whose one-shot process answers one turn, started again); what it took is
logged and kept in the run's timing report (`pages.Report`: pages, calls,
asked again, halved, rate-limit hits and the wait, seconds and tokens;
`run_report.pages`). `extract_prose` asks one file a call, by the same
workers each keeping one session, a new conversation a file
(`BrainExtractionSession.extract_many`, `_PagedRole.each`, each file's
form with its turn). Retrieval and summarization hold their session
across their calls (`sessions._Held`, `keep`): the server's Work item
research is one worker keeping one summarization session across the
items it summarises (`work_research.Refresher`), closed when it stops;
retrieval is one call a run.
`relate_to_questions`: every fact and marked sentence of every file, in
the same order, to ClassificationSession (tier 3) at once, packed and
asked the same way (an item never split), each given at most its top 3
of the handoff's questions plus background at 0.5 or more, every one with
its place in the file, never told what Tim knows. Each call
that finds no model or cannot answer puts the run in Error
(`package_jobs.asked`, which the gather step's retrieval uses too). What it
read goes beside the evidence, `mark/<stored file>.json` for each file (its
type, facts, parts and their scores against the questions, each with its
position) and `mark/marked.json` (the labels, the questions, the files),
indexed with the raw files, its words waited for, never its vectors (gather
waited for every vector of the evidence: every later wait,
`wait_indexed(vectors=False)`, the mark step's, gather reused, the swarm's,
waits only until what was written since is read; but a reused gather whose
evidence (its record's `gathered`) has lost vectors since, an engine rebuild
or the model installed again, waits for them as a fresh gather does,
`package_evidence.wait_lost_vectors`, named in timing.json as an
`indexing` wait with the count, never researching without them);
`package_mark.marked(place)` reads it all back. What the research step
writes (research.md, prep.md, research-searches.md) is read into the
engine at once, words only (`package_evidence.index_files`, under the
content child's own rule, `knowledge_content.wanted`), its meaning
following in the background; nothing waits on it.
A Work item's own research (`work_research.py`; design: research
work_item_research) is made again on every change of the item
(`work_store.on_changed`, `REFRESHER`, started with the session watcher):
the key searches a package's research runs, its title the key terms, all
at once (`work_research.at_once`): `knowledge_search` under its own folder, under its source's registered
folder, across the whole record and in the conversation's turns; the PRs
and CI runs recorded against it looked up as they are now; his messages on
it (`conversation_history`) and the agents' (`messages_to_him`); his memory
(`recall`); the brain's own past conversations (`search_history`, then
`read_history` for each turn found, `history_read.Hits.found`). What was
looked up is written to `data/work/<id>/research/` (`queries.json`,
`queries.md`) with a SummarizationSession's summaries of it
(`summaries.md`, `sessions.SummarizationSession`: `summarize(sources,
purpose)`, each `Summary` citing the hit paths it rests on, one citing a
path not in its own source rejected by `sessions.cited_in_sources`), and
read into the engine at once (`package_evidence.index_folder`). The brain's
(`BrainSummarizationSession`, Tim 2026-11-20: its prompt role-prompts.md
Summarization word for word, the role `summarization`, tier 3, effort low,
one call, no tools, its own Settings, Brains entry `summarization`
defaulting as the other roles do) writes them; one that cannot be made
leaves what was looked up written, logged, and the next change tries
again.
The research step (`package_swarm.research`, `PRODUCERS["research"]`;
design: workflow.yaml research, reorganized by construction-drafts.md
"Research and prep reorganized", Tim 2026-11-21) runs every research search
at once first, by program (`first_searches`, `work_research.at_once`, one
thread a search): for each of the handoff's questions the key searches
(`work_research.key_searches`: words and meaning under the package's
evidence path, each Work item's folder and the whole record, the
conversation's turns, `recall` and the brain's own past conversations),
and each Work item's own lookups (`item_searches`: its PRs and CI runs as
they are now, his words and the agents' messages on it), straight on the
engine with the run's own patience (`work_research.engine_search`,
Settings' `run_timeout_sec`, never the brain's short search deadline;
`SEARCH`). Then the author's first turn in its own long-lived ChatSession
(tier 1, at medium effort for that turn alone, `RESEARCH_EFFORT`, through
`build`'s `effort`), in the run's folder: the sender's request first,
whole and labelled as the sender's (`package_swarm.sender_request`: its
two answers, purpose, questions with its options and recommendation, one
block at the top of every participant's first message, never tiered), its
approved prompt (`package_swarm.system_of`) and its material (`_Firsts`,
`working_set.build`; construction-drafts.md "The author's material in
tiers, ordered by source", Tim 2026-12-02, a stop gap until the document
language replaces the evidence format; it replaced the working set's
question filter of 2026-11-21, which dropped every sentence bearing on no
single question): the evidence in tiers (`evidence_tiers.py`), every
marked sentence and fact in one, none cut (`tier_of`), its tier from
its labels and questions only, never the knowledge state, which stays on
every item as a separate mark (an earlier package had access at most):
High, Tim's own record on the work (Part 1 of `jarvis/tim.md`), anything
bearing on a handoff question unless it has a remove label, anything with
a keep or fix label (background included); Medium, unlabelled prose, the
program's facts from logs, CI and test results, a question-bearing
sentence with a remove label; Low, a remove-labelled sentence bearing on
no question. The first
message holds a legend (`working_set.legend`: the marks, the handoff's
questions as q1, q2 ..., what each tier holds), the map (`map_text`, from
`Evidence.map`: each stored file with its type, size, state, whose and
first heading or sentence, and the items and tokens each tier holds in
it, then the same per question and for no question), its share's High in
source order (each file's items together in the file's order, the files
in the evidence's order, under the file's heading with its state, an
item's state only where it differs; each with its mark short before its
words, `[s4 q1 .9 evidence .8]`: its id, each of the handoff's questions
it bears on and each label at `evidence_tiers.BEARS` (0.5) or more, only
the handoff's own questions, never classification's `background`), the
program's searches as short hits (`short_hits`; whole in
`research-searches.md`, `work_research.markdown`), and a note on what
Medium and Low hold and how to read them (`<left_out>`), sized to the
room the model's window leaves (`working_set.room` over `pages.Budget`:
never over half the window, the answer's most and the margin inside it,
less the system prompt, the brain's starting context, the sender's
request and the turn's words); High past the room is counted in the map
(`high_not_given`) and said. Never a file whole. The author's approved
material no longer names the sender's answers and questions (they are in
the request above); the approved prompts say what each tier means and
what to do with each label kind (tier-instructions-proposal.md, approved
to try 2026-12-03). Measured 2026-12-02 (Claude room 100,000):
package-d8fb6f073dbe High 379 items, 10,012 tokens, Medium 174 / 3,598,
Low 415 / 11,569, the first turn 20,454 tokens in all; package-870e45145b2d
High 1,714 / 59,277, Medium 600 / 14,033, Low 304 / 9,724, 83,618 in all;
package-1e99ffdfe127 High 597 / 32,404, Medium 387 / 12,789, Low 553 /
26,546, 44,310 in all: High fits whole in every one. Then the program's words saying where it
starts from (`research_note`: the Work item's research folder, the marked
evidence, the evidence path, its tools) and that `research.md` and
`prep.md` are written together in that turn. When it needs more it calls
back during that turn through its own tool server: the tagged evidence
tools (`roles.EVIDENCE_TOOLS`, `evidence_tiers.SPECS` over `--evidence`
and its `--share`: `evidence_overview` the map, `evidence_items` by tier,
file, question or label in source order, `evidence_search`,
`evidence_around`; every item with its tier, labels, scores and state;
every swarm participant has them, Tim's reader within knows and had access
only), `read_package_file`
and `search_package_files` (a file the mark step labelled comes back
tagged, each item in place, `Evidence.tagged`, a search hit as the items
on its line, never plain text), `knowledge_search` under the evidence, the
research tools and `search_at_once` (`role_search.py`, `roles.BATCH_SEARCH`:
at most 12 searches at once, `work_research.at_once` over
`engine_search` with the run's patience, each hit short). What it was
given is kept in `swarm.json`'s `given` and logged. A turn that leaves
either file unwritten is the step's Error. Each part is timed in
`swarm.json`'s `times` (`research-searches`, `research`), each search by
`at_once` (its `seconds`), and the step as
a whole in the run's `timing.json` with its searches (`run_report.step`),
where over five minutes it is `too_slow`, a failure of the step with its
numbers (construction-drafts.md "Every step five minutes at most"). The
program's searches go in the run's search log as `jarvis` with their
seconds, and every call a role
makes on its own tool server is logged there (`role_mcp.py --log`,
`research_log.record`: one line a search in
`research-log.jsonl`, the role, the tool, its arguments, its `seconds`, the hits by
program, `research_log.hit_paths`: a history search's sources without
their line numbers, so a fact citing the source is matched, and the
answer), and once the script
passes, `research_log.mark_used` records each hit whose path the script
cites (`research-used.json`). The research right holds `search_history`
and `read_history` (`agent_rights.TOOLS`), and so do the roles that have
the research tools (`roles.RESEARCH_TOOLS`).
The swarm step (`package_swarm.swarm`, `PRODUCERS["swarm"]`; design:
workflow.yaml swarm, made cooperative by construction-drafts.md
"Cooperative swarm", Tim 2026-11-21) is a team in one `BrainSwarmSession`
(`package_swarm.build`: the author picked first, each participant on its
role, or resumed on the session it had; `CHAT`, `PICK`): the author;
Tim's reader (`tims_reader`: does Tim care about each part, and what would
he ask; the cares judge and the Theory of Mind reader in one); the context
owner (`context_owner`: is the background right); the structure and
decision owner (`structure_owner`: is the most relevant information
first, is the decision properly prepared); and the editor (the language).
Each owner's prompt is owner-prompts.md's word for word (`role_prompts`,
pre-approved first round), and its concerns are `package_swarm.concerns`
(Tim's four judge questions word for word, read from the prompts, Tim's
reader's "Can the user even understand this?" (`understands`, Tim
2026-12-02), and the editor's language). Nobody votes (but on a wording change
at the deck, below): each owner fixes its concern by editing
what it touches (each edit at its slide and field with its offsets, its
reason and source, applied by the program only where its old text is
exactly there: at its offsets, else the one place its field holds it,
`sessions.apply_edits`, `package_script.apply_edits`; never Tim's own words, never
leaving it not checking; what was applied and refused said as JARVIS's
own turn), asks the sender only what only the sender knows
(`ask_sender`), and signs its concerns off in the same turn
(`sessions.owner_form`, `BrainSwarmSession.sign`: resolved with a quoted
reason, or `not_yet` with what is left, the fix it suggests and any
evidence missing; one that says neither is not yet, the program saying
why). The flow (`flow` in `swarm.json`, each stage timed in `times` by
`Clock`): the outline (from its research and prep the author gives the outline
in its answer, `outline.yaml`, outline/1, `package_script.OutlineFile`:
each slide's id, title, one point, the question it answers or is
background for, its evidence by source path, and its `visual`, the form
that shows its point (`script_visuals.FORMS`: text, steps, figures,
callout, comparison, table, bar, line or scatter chart, a flow, cycle,
hierarchy or timeline diagram, picture), with `why` that form carries it, both
required; the three owners work on
it in parallel, `owners_turn` over `BrainSwarmSession.together`; the
author settles conflicts, saying why; the owners sign the outline off);
the fill (the author writes the script from the agreed outline; the
program marks it; the author revises once against the marks,
`role_prompts.AUTHOR_REVISE` word for word; marked again); then fix passes
(`fix_passes`): the owners and the editor in parallel edit and sign off;
what is left is merged by meaning into one numbered list
(`merged_left`, `meaning_groups` over the engine's embeddings, each item
with who raised it, each fix suggested and any evidence named missing,
`list_text`, said as JARVIS's turn); the author works the list (`close_note`:
it researches only what an item names as missing evidence; research and
the prep are never redone otherwise), the script is marked again, and
each owner with items re-checks only its own and signs off. Done when
every concern is signed off; at most two fix passes (`ROUNDS_MAX`), then
what is left goes to the sender (`findings_questions`,
`package_jobs.failed_swarm`). An author answer that does not check is said
back with every problem and asked again, at most `ROUNDS_MAX` times, then
the swarm ends not passed with them. The script is structured YAML,
`script.yaml` (`package_script.py`, script/1; Tim 2026-11-20): a list of
slides in order, each with an id (its deck slide's), a title, what is on
screen (an ordered list of pieces: `text`, `his_words` with its source, a
`picture` by path, a `table`, or a typed visual with its content,
`script_visuals.PIECES`, the same types as presentation/1's objects:
`steps`, `figures` each with its source and position, `callout`,
`comparison`, `chart` with its columns and rows, every number with its
source path and position, `diagram` with its nodes, links and groups,
checked by diagram_layout.structure), what JARVIS says over it (`narration`:
one stretch of words, built as one cue lighting the slide's first object,
or a list of cues, each its `say` and the parts it lights, `focus`, by the
ids JARVIS gives them as it builds the slide, `script_visuals.TARGET_WORDS`,
built into presentation/1 cues lighting those parts, `Built.narration`;
cues are allowed, never required, and the one rule on them is that each
lights a part the slide has, `script_visuals.cue_problems`; a decision
slide's cues are its decision's cues, presentation/1 `Decision.narration`
(in place of its one `say`, never both), each lighting the objects it shows
or their parts (presentation_source refuses any other target), told one
beat each with nothing read before them (`presentation._deck` gives them to the shared
deck as `beats`, new_deck.py `story`), their words edited as the script's
`narration[n].say`; Tim 2026-12-03, narration-findings.md; an SVG
picture's drawn element with an id of lowercase letters, digits and hyphens
is a part too, `<object>-<element id>` (`picture_proof.Picture.parts`, never
a definition; a raster picture has none), the cue refused naming an id the
file lacks (`cue_problems` through the script's `Sources`,
`presentation_source._no_part`), and such an SVG drawn inline with its ids
made its object's, `presentation-main-<object>-<id>`
(`picture_proof.inline_svg`, `presentation._inline_pictures`, the proof's
static checks kept), so the story helper rings the element's own box; Tim
2026-12-04), the source path and position of every fact (`facts`), the questions it
answers and the decision it asks if any. The script describes each slide
and how it will look, with the information to fill it, for the deck to
build later (construction-drafts.md "The script describes each slide's
visual", Tim 2026-11-22): `package_script.problems` checks each visual by
program as it is written (`script_visuals`: each piece's content; every
number a chart or key figure shows, and every chart word that names a
source, found in its source at its position,
`line N`, `lines N-M` or `characters A-B`, read by `Sources` from the
evidence, the run folder and a Work item's or package's files, the
swarm's `Run.sources`; every picture piece a file `Sources` reads and a
picture JARVIS draws, `picture_problems` over `picture_proof.prove`; every
content slide laid out in the first of
JARVIS's layouts in which each object fits its slot by deck_capacity,
`fit_problems`, and a slide asking a decision held to what its decision
slide holds as the deck will draw it, its question, short name, options,
words and objects, its lead-in decision k of n among the script's
decisions, and the author's recommendation, reason and options' pictures
from the deck source once there is one (`ScriptFile`'s `deck`), else a
recommendation on the longest option with a one-line reason and its
options sized pictured and not, the worse kept (`decision_fits` over
`deck_capacity.decision_problems`);
each slide showing the visual its outline slide names, a decision
slide's too (its decision's words counting as text), `plan_problems`), so
a script that cannot be drawn is refused before the deck. A slide's form
may change after the outline is signed off: a script turn of the author's
names it in `forms` with why (`package_script.ScriptFile`,
`change_forms`), JARVIS changes the outline and checks the script against
it, keeping the change only when the script checks, says it into the
conversation and opens the structure owner's `shows_point` again until it
signs off the new form (`package_swarm.forms_changed`, and in a close the
owner's item on the recheck list, `form_item`). The structure and decision owner's third question, "Does each slide
show its point?" (`shows_point`, in the outline and the fix passes), and
every owner's and the author's first-round wording to plan and review
visuals are owner-prompts.md's; the program's words at the fill are
`role_prompts.AUTHOR_VISUALS`. Marked slide by slide
(`mark_slides`: packed into pages as the evidence is, a page never part
of two slides, the whole script with each, every part at its slide and
field, `package_script.units`, each visual's words and data too; the 28
labels, Tim's material by `package_mark.tim_known`). Each participant's
first message is made at its first turn (`_Firsts`): its share of the
evidence (`sessions.SHARES`: Tim's reader what he knows and had access
to, kept apart; everyone else everything, marked), given as the author's
is (`material_set`): the sender's request whole, then the share's High in
source order and its map (Tim's reader's knows and had access each its
own), the
prep for the context and structure owners and the editor (`gets_prep`;
again in a later turn when it changed, `_work_text`), the editor its share
marked and the script marked part by part, and where the evidence is for one that searches it
(`evidence_note`). What the participants ask the sender, every ask since
it was last asked, is grouped by meaning into one list (`group_by_meaning`;
Tim 2026-11-20): embedded by the engine's own model (`EngineUDS.embed`,
`POST /v1/items/embed`, `EMBED`), an ask joins the first group it is
`SAME_MEANING` (cosine 0.85, measured on multilingual-e5-small) to every
member of, each group keeps its wording nearest the rest, the groups
ordered by how many asked, each `ask-<n>` with the asks it holds; no model
is the step's Error. The sender is asked once the outline is signed off
and after each fix pass and re-check (`_ask_sender`, `package_jobs.ask`,
at most five rounds of questions); its answers are said into the
conversation as the sender's, each in its own element (`_take_answers`);
once a round of answers leaves the same concerns unresolved, asking stops
(`asking`'s `stopped`). Passed: the result and the conversation word for
word (`swarm-result.json`: each concern's state, every sign-off, what was
asked, each turn's time and tokens, `turns`, and the stages' `times`;
`conversation.md`), the hits used (matched against the script's sources,
`package_script.sources`), and the job's `swarm`. What the swarm holds is
kept in `swarm.json` (`BrainSwarmSession.saved`, `restore`, the session,
engine and model of each participant that has answered a turn; what was
sent is taken as given only once it answers, `_heard`) between the run's
processes.
The deck step (`package_deck.deck`, `PRODUCERS["deck"]`; design:
workflow.yaml deck) goes on in the same swarm (`package_swarm.build` with
`DECK_CONCERNS`, each of `DECK_QUESTIONS` for each owner and the editor). The
program builds every slide from the script (`script_visuals.built_slides`):
each content slide's visuals (each piece its presentation/1 object, a chart
its dataset, laid out in the first layout that fits), and each decision
slide's decision (`Built.decision_part`: its question and options the
script's decision's, its `short` (its name in the border's Chapters and on
the answers slide) the slide's title, its context the slide's text pieces, its `say` the
slide's narration (the question said exactly once: read before it unless it says the
question word for word, new_deck.py `says`; JARVIS's own request to choose,
new_deck.py `ASK`, added only to a decision with no narration of its own,
no `say` and no cues; its short name drawn above its question), and what else it shows, a visual, a picture, a table, his
words, its `objects`, presentation_schema `Decision.objects`, slot `shown`,
drawn by the shared deck on the decision slide itself in its context area,
the band above its options: deck.js `renderShown` through presentation.js,
deck.css `.shown`, sized with the slide by `deck_capacity.decision_problems`,
stacked top to bottom in the author's order, each the band's full width,
and side by side in equal columns only when the stack does not fit the
band at the floor (Tim 2026-12-04, band-order: `deck_capacity.shown`, the
program's one decision, `stacked` or `columns`, carried in the built deck's
data as `arranged`, which presentation.js draws with no choice of its own,
and named in the layout data as `shown_arranged`), its place on the slide
`shown_boxes` (the layout proof's box for it, and
`presentation_proof.prove_decision_bands` holds no two overlapping, and
stacked ones in the author's order, at 662 x 489 and 1600 x 900:
package-d30a2ddeb9cb's proof gave a comparison and a hold notice one box
and every reviewer read them as drawn over each other), laid out, proved
and each a target narration lights); given
to the author with `BUILT_NOTE`, and before every build put back on each
slide (`package_deck.from_script`, `script_visuals.apply`: on a content
slide the author's layout and slots kept where it gave every object one,
matched by id else by type in order, its narration cues kept, lighting only
what the slide shows; on a decision its recommendation, reason,
`needs_words` and options' pictures kept, its own `picture` dropped,
`merged_decision`); `script_problems` says anything that is not the
script's (`script_visuals.unmatched`, a decision's words too), and
`SHOW_NOTE` stays as a backstop. A round: the author writes `deck/presentation.yaml`
(presentation/1) from the passed script alone, one script slide to one
deck slide, in order and with the same id (a script slide that asks a
decision is the deck's decision slide asking it, its visuals on it), in JARVIS's named layouts,
told so by the program (`write_note`, carrying the script,
docs/making-a-package.md's "A deck" section word for word,
`make_package.EXAMPLE` and `make_package.VISUALS_EXAMPLE`, and
`SHOW_NOTE`: turn dry text into visuals, show what can be shown, never
long paragraphs; later rounds `revise_note`); where the script gives
Tim's own words (a `his_words` piece) they are runs of emphasis
`his-words` (`presentation_schema.HIS_WORDS`), drawn highlighted bright and
vibrant (presentation.css `mark.his-words`), and narrated. The program
builds and proves it with the existing pipeline (`build_and_prove`:
`make_package.fill_assets`, `make_presentation`, the standard vote in its
package.json) and checks it against the script (`script_problems`: its
slides the script's, by id, in order; every piece of his words on its
slide in the `his-words` style and said in its narration, word for word,
a slide asking a decision a decision slide and every other a content slide,
`spoken_words.folded_words`: the his-words check, a program's, no vote;
Tim 2026-11-20); what does not build or check is said into the
conversation as JARVIS's own turn (`PROGRAM`, `jarvis`). Built, the
program posts as its own turn, slide by slide, each script slide beside
its deck slide's layout data (`presentation_proof.layout_data`, in the
proof as `slides`: the title, each object in reading order with its slot,
box and size in px at the smallest and largest frame, `sizes`, each word
with its style and the range its slide's fit may draw it at
(`text_px_range`, `layout_spec.style_range`), each picture's drawn size,
the narration; a decision slide's question, context, options, reason and
`say`, each option's card with its box and size at both frames as the
program lays it out when it sizes the slide (`deck_capacity.option_boxes`,
in the grid below the band of its objects, every word at its floor; with
the arrangement counted, `options_arranged`), which of those words the
deck draws and where (`drawn`, `presentation_proof.decision_drawn`, as
deck.js decisionSlide draws them: the reason on the recommends line after
"Recommended: <name>.", the context above the options or in the column of
the decision's own picture, `say` never), each word's range as the shared deck may draw it,
`presentation_proof.deck_words_px` read from its deck.css, and what JARVIS
says on it from the story; each object's `capacity`, the lines its slot
holds at the floor and the lines it needs; and what each slide's narration
does, measured by program as facts for the reviewers, never a refusal,
`narration_facts`, `NARRATION_FACTS_HOW`: its spoken seconds at
`SPOKEN_WORDS_PER_MINUTE` (150), its cues and what each lights, the
slide's parts no cue lights, and the words it says that the slide does
not show, of those capitalised (not starting a sentence) or of
`TERM_LETTERS` (6) letters or more, folded with `spoken_words`), and the
questions (`review_turn`: does each slide say what the script says for it,
is it visual where the script calls for it, does the narration go with
what's on screen, pointing at each part as it talks about it (`deck-narration`,
Tim 2026-12-03, in place of "does the narration say the substance"; the
owners fix it by splitting the narration into cues or moving a point onto
the slide), is what can be shown shown, `deck-shown`, first-round wording
pre-approved, owner-prompts.md; is every word readable at its size,
`deck-readable`, is the program's, `PROGRAM_QUESTIONS`, answered by the
build, every slot within its capacity, `package_deck.readable`, the
review's `program`, never a reviewer's concern, finding or a question for
the sender, Tim 2026-11-22). The reviewers are told plainly that the layout
data and narration facts are the slide as drawn and played and what they
review: no playback or screenshot comes, and asking to watch, play or see
the deck is not a finding (`package_deck.REVIEWED_AS_DATA`, Tim
2026-12-04). The deck review is run by
the same owners, the same way (`package_swarm.fix_passes` with the `deck-`
stages): Tim's reader, the context owner, the structure and decision owner
and the editor, in parallel, each edit the deck source (`DeckSource`: each
edit by its offsets in presentation.yaml, applied only where its old text
is exactly there and only while the deck still builds and proves with it;
an edit of anything built from the script, an object's words or data or a
slide's title, found in script.yaml by each built word's origin in it,
`script_visuals.script_edits` over `Built.origins`, is a wording change,
never applied by the reviewer who gives it (below); an edit of the
arrangement (a layout, a slot, the narration's cues, the header, a
decision's recommendation, reason and option pictures) stays the deck's,
and one that needs a change of the script slide itself, a part added or
removed, is said with `script_visuals.SCRIPT_ITEM`: an item, never a dead
end)
and sign off each of its other questions (`DECK_CONCERNS`). A wording change
at the deck is the whole swarm's decision (`deck_words.py`, the deck-words
design approved 2026-12-04): raised in a review pass's turn (anywhere else
refused, `NOT_IN_A_PASS`) it is a proposal (`DeckWords.propose`: its slide
and field, the passed words, the new words, why and source), refused at
once when with the new words the script would not check or the slide would
not build or fit (`write_words`, put back either way), two on the same
words joined into one; right after the pass (`fix_passes`' `proposals`,
`package_deck.Proposals`) every proposal of the pass is debated in the same
rounds by all five, the author, Tim's reader, the context owner, the
structure and decision owner and the editor (`DeckWords.debate`, one
parallel turn a participant a step, `BrainSwarmSession.together`, JARVIS's
own words for each round, `ROUND_NOTES`, `VOTE_NOTE`): round 1 the other
four accept, keep the passed words or counter; round 2 all five back a
wording on the table or give one counter each, any may call the vote, the
proposer may withdraw (the passed words kept); round 3 the last word, no
new wordings. After every round the program counts: all five backing the
same wording (the passed words one of them) decides it there. Else the
vote, after round 2 when called, after round 3 otherwise: the passed words
or the challenger (the new wording most backed in the last round, a tie
to the one raised first), three of five for the challenger (`MAJORITY`)
win, a tie or missing votes keep the passed words, each vote with its
reason; at most 19 turns a pass. Decided (`_close`), the words are written
into the script and only that slide rebuilt; words that do not check,
build or fit once written leave the passed words, said so, no second
debate; the rebuilt slides are reviewed again by every owner and the
editor for every deck concern (`deck-decided-<n>`). Decided words are
closed for the rest of the run (`closed_why`: any later edit or proposal
on them refused, saying when and how, and the script stage's edits and
the author's slides too, `slides_problems`), each reviewer's material
marking them "decided by the swarm, not for review" (`marked_note`); each
slide's decisions are kept for the package (`deck-words` units, by
slide), and a later run, or this one after it went on, puts them back
(`restore`) unless the sender's or Tim's words given since name that
slide (`names_slide`: its id, "slide N" or its title). Every proposal, with
every wording, who stood where in each round, the vote's tally and how it
ended, is `wording` in deck-review.json and in the briefing's
signoffs.json; each debate step is a `deck-words-round` unit and timed;
quality.json's `deck_review` counts how they ended. The sender is not
asked about wording: its check message lists the decisions
(`decisions_text`). Everywhere else nobody votes. What is left is merged
into one list, the author revises the deck, and each owner re-checks its
own items; never the author on its own deck. Every author turn at the deck
(`author_form`) may give script slides, whole, in `slides`, changed visual
forms in `forms`, and a split: each new slide in `slides` right after the
one it comes from, with its outline slide in `outline`. What only a change
of a script slide gives (another step, a node, a piece, a different form,
fewer words, a split) goes back to the script stage for that slide only:
`script_change` puts it in script.yaml (a new slide after the one given
before it, its outline slide in outline.yaml after that one's) and checks
it whole through `ScriptFile.take` (each decision slide sized with the
author's part of it from the deck source), the outline's form changed;
then `ScriptStage` (its state `deck_script_stage` in swarm.json, so a run
that waits on the sender goes on from there): the outline's new slides
signed off by the owners (`deck-script-outline`, an edit standing only
while the script still checks), the stage's slides marked against the 28
labels (`mark_slides` for them only, the rest's marks kept), and every
owner's script concern re-signed for them in the same swarm
(`package_swarm.fix_passes` over `SCRIPT_CONCERNS` with the `deck-script-`
stages: owners' edits only on the stage's slides, what is left to the
author as one list, its close giving those slides again, the owners
re-checking, the sender asked as in the swarm; not signed off after two
passes, its findings go to the sender). Then their deck slides are written
again (`rewrite_note`) and reviewed in full: in the write, by the review's
first pass (their keys changed); in a close of the review, by every owner
and the editor for every deck concern (`deck-slides-<n>`), before the
owners re-check their items. The step re-reads script.yaml after every edit
written into it (`Plan.refresh`: only a slide whose script changed is
written again; `review_units` and `_final`'s keys from the script as it
stands), and keeps each script slide it changed or split under
`deck-script`, keyed by the slide the swarm passed (`script_change_unit`,
`keep_script_changes`: the slides it became, their outline slides and
marks), which a later run takes back before it plans
(`restore_script_changes`), so only that slide's script, deck source and
review are made again. In a close what the author revised stands (nothing
put back). Passed
(the job's `deck`: the zip, the built folder, `deck-review.json`), or after
two fix passes, or a deck the author could not make build,
its findings go to the sender as a failed swarm's do; but a deck still
over a capacity after the author's rounds is the run's Error
(`package_deck.NOT_FIT_FIX`, the slot, the lines and the fix, told to the
Work item as every Error is), never findings for the sender. Each item a
deck owner leaves says what it is about (`about` in its sign-off form,
`sessions.owner_form(..., about=True)` for `DeckSource.findings_about`,
kept through `merged_left`, renderer winning in a merged item): `content`
(the words, the order, what is shown: the sender or the swarm can change
it) or `renderer` (how JARVIS draws or measures the slide: the layout data,
the proof, the shared deck, the narration timing JARVIS adds). Any
`renderer` item left after the fix passes is the run's Error the same way
(`package_deck._renderer_findings` through `_deck_error`, the one Error of
the deck step NOT_FIT_FIX's goes through too; the fix
`package_deck.RENDERER_FIX`, "JARVIS's deck drawing needs fixing; ask
again once it is", Tim 2026-12-03), the content items left named in its
reason too; only content alone goes to the sender. The proof also holds
every text style at least the text floor at both sizes (`prove_text`).
No build is drawn in a browser (Tim 2026-11-22: `deck_fit.py`'s headless
Chromium and its callers are removed): a slot over its capacity
(`deck_capacity`) does not build and is told to the author with the slot
and how much over and only what can be done at the deck
(`deck_capacity.at_the_deck`, `AT_DECK_WAYS`: say less or show it in
another form through `slides` and `forms`, or a larger slot; a slide that
needs splitting goes back to the script stage), and an owner's edit
that puts one over is not applied. The shared deck fits every slide as it
draws it (deck.js `fitSlide`, deck.css "the program's own fit": its words
as large as it allows, down to the 13 px floor, then `tight`;
`data-fit`); in CI, on fixture decks (`tests/deck_measure.py`),
`tests/test_voice_page_deck_fit.py` holds a decision as long as the first
real one at every frame and `test_voice_page_text_fit.py` a sparse slide's
words well past the floor and a dense one's never under it.
The deliver step (`package_deliver.deliver`, `PRODUCERS["deliver"]`;
design: workflow.yaml deliver) adds `.jarvis/briefing/` to the deck's zip
(`briefing_files`: research.md, prep.md, outline.yaml, script.yaml,
conversation.md and signoffs.json, each concern's state, every sign-off and
what the sender was asked), writes the message that carries it from slide 1 of the passed
script (its title and what is on screen, `package_script.opening`) and the
question the request gave, its questions' text in order (`message_of`, no
sender text), signs it with JARVIS's own key
(`package_jobs.sign`) in the run's `package/` and sends it back to its
sender to check (`package_jobs.ask_check`: a round of kind `check`, its one
question `check` with `SENDER_CHECK` word for word; the server's look
tells it once, `server._package_check_to_sender`, with where the package
and its deck are, the message and how to answer). Its answer is
structured, no free text parsed (`package_jobs.check_answer`; Tim
2026-11-20): `{"check": "approve"}` (`APPROVE`; `package_jobs.checked`,
recorded `approved_by`) delivers it at once (`server._deliver_package_run`, from the now async
`_answer_package_job`): through `_send_message`, as a message from the
agent that asked, on the Work item's Messages tab (his Inbox with none),
the job `delivered` with its inbox id and message (`result`); what stops it
is the run's Error on the Work item. `{"check": "change", "what_is_wrong":
<its words>}` takes the same run on from the swarm with its words, one
more revision stage, only what they change done again (see "Package
requests"), and the package comes back to it to check; its words are also
kept in the package's evidence (`sender-answers/<n>.md`, n counting across
the package's runs); any other answer is refused, saying the form. His Reject
of a delivered package (the standard vote, at sign-off) starts the
package's next run too, a revision with his words
(`server._rejected_starts_new_run`, `package_jobs.delivered_as`,
`rejected`): his words are kept on the run and
in the evidence as a file of its own written after it was gathered
(`package_gather.refresh_tim`, `jarvis/tim-rejected.md`, "His Reject of this
package's earlier runs"; a later package's gather has them in
`jarvis/tim.md`'s Part 1, which every step reading it then redoes), so
what read this package's gathered evidence is reused.
Each run's reports (`run_report.py`, work-list item 38; no new judge, no
new model) are written beside it by the program. `timing.json`: each step
of `package_jobs.run` timed (`run_report.step`; a step run again after
waiting is one more entry, `resumed`), with every role call made in it
(`BrainChatSession._record`: role, engine, model, tier, effort, seconds,
tokens in, cached and out, and how it ended: answered, refused by the
model sweep, time limit, rate limited, failed), each paged role's pages
(`pages.Report`), the app servers started, every search a role made in it
with its seconds (`searches`, `search_seconds`, from research-log.jsonl)
and the swarm's stages; every wait in it timed and named (`waits`,
`run_report.wait`: `indexing`, `session_open` per role, `embedding`,
each with its seconds and the seconds the Mac slept in it, `asleep`), the
seconds the Mac slept in the step (`asleep`, `awake.Clock`: wall time
less time awake, since `time.monotonic` stops while the Mac sleeps) and
the seconds no wait, call or search covers (`unaccounted`, what runs at
once counted once), so no gap is unexplained; and every wait on the
sender (`sender`: each round, its kind, asked and answered, seconds). The
run's process keeps the Mac from idle sleep, and from system sleep on
mains power, while it runs (`awake.held`, `caffeinate -i -s -w <pid>`,
from `package_jobs.main`): one assertion held with no gap for the run's
whole life, never a renewing `-t`. Measured on package-9a8f7c72f87b run-1,
another program's renewing caffeinate was held and the Mac slept in a gap
between two, from 11:13 to 12:07, the run moving only in the Mac's
45-second maintenance wakes. A step
over `STEP_FAILS_AFTER_SEC` (five minutes; Tim 2026-11-21: more than a
few minutes a step is a failure) is flagged `too_slow`, and `totals` sums
them. `quality.json` (`run_report.quality`, written after the swarm and
the deck steps, timed as a `quality-report` step): per stage the concerns
signed off and left, each item left mapped to the 28 labels by the
marking role (each sentence's top labels; each finding once, a later
write keeping what an earlier one mapped), repeated in the next pass by
the same concern (by meaning at `package_swarm.SAME_MEANING`) versus
fixed, passes to done, Tim's reader's questions raised versus answered,
the script's facts checked by the program (`run_report._facts`: its
source a file the run holds and its stated position, lines, characters
or a section by its heading, in that file, `located`; of those, the ones
whose words are there, `quoted`) versus a position not found, a source
not found and unanswered, the
sender's questions asked and grouped with every merge at the 0.85 line
(both wordings and their score, kept by `group_by_meaning` in
`swarm.json`'s `asking.groups`), and the deck review's stages and
findings; then his verdict (`run_report.verdict`, from
`server._rejected_starts_new_run`: Approve, or Reject with his words,
mapped to the labels by the next run's process, `map_pending`).
`run_report.package` sums a package's runs; `of_work` lists each package
of a Work item with its runs, read by `GET /api/work/{id}/package-runs`
(the item's Overview, `PackageRuns.tsx`) and the brain's
`package_run_reports` alike.

## The package inbox
Every package an agent sends Tim arrives one way: `python -m
jarvis.make_package` checks and builds it (an agent's or conversation's
folder, or an architecture package; a briefing is made only by the
package workflow, see "Package requests"), then sends it as a message
carrying it, `POST /api/messages?work=&project=&workflow=&source=`
(`decision_package.deliver`, signed with the sending session's key; see
"One channel"), whose route hands the bytes to `_receive_inbox_package`;
the `packages` right is what lets a key carry one. `POST
/api/packages/inbox` is JARVIS's own path (the tool token) and refuses an
agent's signed request, and a briefing (a deck) from anyone
(`package_inbox_api.BRIEFING_REFUSED`, `_receive_package_zip`'s `direct`):
only the package workflow makes one and delivers it as a message. Its sender is its
signature's (`agent-signature.json`, `package_signature.py`;
`server._package_signer`): the onboarded agent whose key signed it, its
answers going to that session (`from_session`, `sender_evidence`
`agent_signature`; a subagent named only when its own file shows it
running make_package on that `source`, `subagent:<name>`, shown "name
(parent)"). One signed by a key that is not an onboarded
agent's, or sent unsigned on a request signed by one, is held
(`_unrecognised_key`), never unpacked, until he onboards it; a hold kept
from before with a reason of its own (an onboarded agent's package once
held for its author's proof) is shown with that reason and offers his Drop
(`key_error_package.DROP`, the key kept). One unsigned
on the tool token keeps `?session=` as a claim that only the signed request
proves (`server._package_sender`: the calling agent's own session);
unproven, the answers go nowhere and the row says so (`unproven_claim`, the
Queue's "Answers go nowhere", the sign-off's note). Nothing is proven from
transcripts any more (migration 5 leaves no row `reprove`). `package_inbox_api.py` hands it to `server._receive_inbox_package`:
the workflow or work item it names must exist and be open, the bytes are
unpacked by `work_packages.unpack` exactly as a local zip (a decision
package only signed as checked, `_receive_package_zip`), and
`package_inbox.arrive` records it. Every
package carries his vote on the package itself, whatever else it asks
(Tim, 2026-11-16): `make_package` gives every deck and page the standard
one last, his approval of the package, `package_inbox.vote`
(`approve-package`: `approve` Approve, `reject` Reject, which needs his
words saying what to change, `needs_words`, held to it by the answer route,
`record_story_answer`, the shared deck's deck.js and decide.py, and a Work
item's answer, `package_inbox.bare_reject`; Aprobar and Rechazar in
Spanish, `_VOTE_WORDS`), in the deck's or story's language, else the
language in force, asked only at the package view's Done, never as a
slide (Tim, 2026-11-17: space is used carefully): package.json names it
(`vote`, `work_packages.Manifest.vote`; the shared deck's `new_deck.manifest`
for every deck, `make_package._with_vote` for every page), and
`package_inbox.carries_vote`, `questions` (`_standard_vote` after the
package's own questions, a review package's `approve-item` and a merge
package's `merge-pr` included) and `record_vote` (JARVIS writes his answer
where the package keeps its others, its story's answers file else
results/decisions.json and a deck's decisions.js; `records_vote_itself`)
carry it. A deck or story built before, which asks it on a slide, carries
it there and that slide still answers it. An architecture package's story
is still composed by `package_story.compose` with the vote (or
`approve-architecture`) as its last slide, bound into its canonical
revision. Got it is retired (Tim, 2026-11-14): nothing offers, accepts or
records `understood` (`got-it`, `questions`) for any package.
`make_package.refuse_vote_ids` refuses a deck decision or story slide that
asks it (and a deck that declares `approve-package` itself), the answer
route and `record_story_answer` refuse it, and `package_story.authored`
reserves both ids. A package delivered before, still carrying it, is read
as carrying the approval: its story through `package_story.current`
(`Package.story()`), its deck through `package_inbox.current_deck`
(`questions`, and its deck-data.js as served to its own page,
`deck_data_shown`), its answer written by JARVIS under `approve-package`
(`record_vote`, since its own decide.py knows only the old id); the
architecture gate still recognises a story composed then
(`package_story.compose`'s `legacy`). An answer given to Got it before
stays on record and is read back (`_legacy_question`, `page_vote`'s
`answer_name`; `story_teller.read_answers` lets it stand for the slide),
never asked again. Every package that carries it has its vote at Done,
the check mark in the border, outside the frame (`PackageView.tsx`
`DoneControl`, from `describe`'s `vote`, `package_inbox.page_vote`):
pressed, it opens a card anchored to it with Approve and Reject (a field
for his words, then Send; `VoteControls`), each recorded through the
inbox's answer route, which takes only his click
(`packages_api.his_click`), and the package signed off in the same act
(`signOff`), with a plain sign-off beside them and a place kept for the
rule on questions left unanswered (`data-slot="unanswered"`); Escape or
the check mark again closes it and focus goes back to the check mark. A
package with no vote is signed off at once. `_answer_inbox_decision`
refreshes the package shown so a reload shows his answer, and the answer route
returns that package's own `vote` (`page_vote`), which the view's card shows at
once (`packageInbox.ts` `answerWithVote`), never by describing every package. A deck asks its
own questions on its own slides. The vote is read through
`package_inbox.questions` and written by `record_vote` (from
`_answer_inbox_decision`, and `record_story_answer` for a page), so the
Work tab, voice and the sign-off capture treat it as any question. At sign-off a Reject on a package sent with `--work` is also that
item's decision `approve-package-<inbox id>`, asked and answered at once in
his words (`server._inbox_questions_on_work`, `_rejected`; an I have
questions given before Got it was retired, `understood-<inbox id>`), and
the capture names it. An agent package sent with `--work` carries its work-item key
(see "Agent keys"), and its vote is asked on the item as it arrives: the
standard question as the item's decision `approve-package-<inbox id>`,
asked by its sending agent (`server._ask_vote_on_work`), on its Messages tab;
Reject there needs his words too.
A package for a work item that asks nothing (a conversation or agent
package, which carry no vote) is not refused: what follows his sign-off
is the workflow's to carry on. Nothing
calls `_open_package_page` on arrival. `package_inbox.py` is the only
writer of its record: one document per arrival,
`/packages/<inbox id>.package` (records), each change (no words of the
package) one version of it, one write with its revision, before any hint (`packages`, and `work` when it names a
work item). States `arrived -> opened -> answering -> answered ->
closed` (`signed_off`, `dismissed`, `superseded`). The same bytes while open
are the same row; an open package of the same name from the same sender
(its session, else its project) is closed `superseded` in the same
transaction, which carries every wait on it to the newer one
(`wait_links.carry`, `superseded_by`), gives the newer one its Work item
when it names none, and closes its item's vote `approve-package-<inbox id>`
(or one asked before Got it was retired, `understood-<inbox id>`)
(`work_store.close_with_package`, `where` superseded). A decision package's questions are read from `deck-data.js`
as JSON after `window.DECK = ` (never executed) and its answers from its
own `results/decisions.json` (`package_inbox.questions`; a follow-up
applies only once its parent's answer opens it); the row mirrors only the
counts, read again after the frame saves a result (`packages_api.mount`'s
`saved`) and after each answer. Arrival is an attention item of kind
`package` (`untrusted`: the agent, the title; `facts`: decisions waiting)
that is counted and listed but never spoken: `attention_store.SILENT_KINDS`
keeps it out of every digest whatever a caller asks. Opening is not
seeing: it moves the row to `opened` and leaves the item pending, so the
update stays, is counted, and `attention_updates` lists it; its card
words `opened` "Opened, not done" with the same mark as `arrived`, and
`package_inbox` says "opened, not done yet". Only his Seen on the line
(seen) or his Done (`_sign_off_package`, resolved) takes it away; Dismiss
and a supersede resolve it too.
The page shows each package as the message that carries it (see "One
channel"): in its Work item's Messages tab, or in the Inbox when it is for
no item, counted in Updates waiting's one messages line; it never expands
or plays by itself. Open is `_open_inbox_package`, on his click only
(`packages_api.his_click`) or the acting `open_inbox_package`; a page package
is shown in the centre, any other is in the brain's hands. His answers go
through the package's own `scripts/decide.py`, run with a fixed argument
list and no shell (`_answer_inbox_decision`: the acting
`answer_package_decision` and `POST .../answer`, which the Work tab uses).
Signing a package off is one function, `_sign_off_package`, for every kind
of package: the Done in the head of its view (`PackageView.tsx`, outside
the frame, `POST /api/packages/{package_id}/signoff`) and the acting `sign_off_package`. With
questions still unanswered (`package_inbox.unanswered`: applying, no answer
that stands) it asks him once first (Tim's decision done-on-unanswered):
the route answers 409 with `unanswered` (each id and question) and the page
names them in Done's card (`DoneControl`'s `DoneAsk`: Done anyway, Not
yet), the tool says which by id;
nothing is done until `confirm` (his Done anyway, or the tool's `confirm`
on his yes), and then the waits on them end as closed unanswered and the
capture names them. A package with no inbox row (unpacked
some other way, an older local one) is given one there and then
(`package_inbox.adopt`). Whatever he answered goes back: each answered
question as the workflow's own `decision_needed` then `decision_made`
under its id, and the workflow's wait ended (`wait_started` at arrival, key
the inbox id); then a capture addressed to the sending session
(`_new_capture` and `_set_capture`, shared with `capture`) holding, by slug
id (`package_inbox.ID`), each answer or "not answered" and the record's
path, or for a package that asks nothing that he has reviewed it
(`_sign_off_text`: no title, question or option name), read back and sent
only on his yes or Send. A Work-item decision that names the package
(`work_store` `package`) gets the answer he gave in the package to the
question of its key (or its only question) as his own answer; with none it
is closed by `decision_signed_off` (`work_store.SIGNED_OFF`: his act,
never a reporter's, never an answer; `work_report.py answer` exits 4), and
the item it was sent for (`--work`) gets an update. The row is closed
`signed_off` with `signed_off_at`, its update line resolved, and every
page showing it closes it (`package_closed` on the voice socket).
`package_inbox.follow_messages`, run on every message event
(`_attend_message`) and every direct send, gives a signed-off row the id
of the message that carried it back once that has gone.
`_close_inbox_package` (the acting `close_inbox_package`, `POST
.../close`) sets one aside with nothing sent back; in the same write every
wait linked to it ends (`wait_links.settle`, how `dismissed`) and its item's
vote closes, not answered (`where` dismissed; `package_inbox._ended`).
Its sender may take it back while it is open (Tim's decision
sender-withdraws): `python -m jarvis.make_package --withdraw <inbox id>
--session <id>` posts `POST /api/packages/inbox/{id}/withdraw` signed with
that session's key (the `packages` right), and `_withdraw_inbox_package`
(`package_inbox.withdraw`) takes it only from the session proven to have
sent it (`from_session`): closed `withdrawn`, its waits ended and its vote
closed (`where` withdrawn) in the same write, as the asker's act, its view
closed and its message done; nothing goes back.
`package_inbox`
reads the backlog for the brain, walled. A package sent with `--work <id>`
is a message on that work item's Messages tab, what he chose in it shown
under it (`work_api.packages_json` on `GET /api/work/{id}`,
`package_questions` on every item), answered in the package itself, and
`work_status` lists them.

## Collaboration bundles
Any file a teammate sends, a ZIP with no manifest included, can be inspected and read
without running anything. The shared contract is `bundle_contract.py`: the
typed JSON of every bundle route (Classification, MemberPage, TextPage,
Preview, PreflightResult, ReviewState), the fixed formats, operations,
support and reason codes, the opaque `member_id` (from the attachment's
SHA-256 and the member's checked path) and continuation, and `BRAIN_TOOLS`,
which says for each bundle tool whether it is an ACTING_TOOL, what it
taints and which route calls the same service. The page's copy is
generated into `frontend/src/bundleContract.ts` by
`scripts/generate_messaging_contract.py`. The pieces:
`bundle_readers/` (one reader per format and the
registry, `detect` deciding a format from content before extension, and
`health`, which asks osascript rather than assuming it), `bundle_cache.py`
(derived output keyed by owner, attachment hash, member, reader version
and options, owner-only under `data_paths.bundle_cache_dir()`, least
recently used trimmed past 512 MiB, plus each owner's scratch folder for
the private 0600 copies a reader needs on disk), `bundle_inspection.py` (the
one service: open, classify, list, read, preview, render and a static
preview's files, reached only through `messaging_files`: `downloaded` on
open, `verified_path` and `attachment_ref` otherwise; every outcome to its
observer), `bundle_api.py` (the routes under
`/api/team/messages/{message_id}/attachments/{attachment_id}/bundle`),
`bundle_capabilities.py` (what this node can read, on its node update),
`bundle_preflight.py` (the sender's readiness), `bundle_status.py` (the
recipient's openability, reported as a technical receipt) and
`bundle_tasks.py` (a one-off request's task context, review checklist,
companions and repair). Inspection never clears quarantine, keeps no
execute bit, runs no script, loads no macro and executes no HTML.

The readers, none a new dependency: PDF (`pdf.py`) through PDFKit and
CoreGraphics in `osascript -l JavaScript` (`_quartz.py`, the one subprocess
seam, `RUNNER`): page count, `encrypted`, each page's text (at most
`PDF_PAGES_PER_CALL` pages and a timeout per call), `scanned_no_text` when
no page has text, `page_failed` for a page that cannot be read, and a page
drawn into a raw CoreGraphics bitmap that `_quartz.png` encodes with zlib;
never ImageIO, NSBitmapImageRep or `sips`, which crash on this Mac (ImageIO's
GIF reader too). Text, Markdown, JSON, CSV and TSV (`text.py`): UTF-8, a
byte order mark, else Windows-1252 (noted `legacy_encoding`); CSV and TSV
paged by whole rows; malformed JSON or CSV still read, noted `corrupt`. HTML and SVG (`html.py`):
text with `html.parser`, and what it would load from outside listed as
`blocked_resources`; its static preview's files are served only from the
same archive with `html.PREVIEW_HEADERS` (CSP `default-src 'none'` and
`sandbox` without `allow-scripts`). PNG, JPEG, GIF and WebP (`image.py`):
sized from their headers and never decoded; the preview is the file
itself, and so is its one rendered page, served with its own type
(`RenderedPageInfo.media_type`; a PDF page is PNG), so the brain sees a
JPEG, GIF or WebP as sent; an image is never shrunk to `max_edge`, since
that would mean decoding it. A member with text and nothing to draw
(Markdown, CSV, an Office file) has an empty preview (no refs): asking for
it is not a failed read and is not observed. No preview is a read: it only
names what can be shown, so its success is never observed; a page counts
once `render_page` draws it and words once `read_member` reads them. docx, xlsx and pptx
(`office.py`): their XML through `bundle_archive`, by paragraph, by sheet
and row (saved values with the formula beside them,
`formulas_not_evaluated`) and by slide; `vbaProject.bin` is never read
(`macros_ignored`); an XML part with a DOCTYPE or entity is `corrupt`.
Legacy doc, xls and ppt, RTF, HEIC, audio and video have no reader
(`reader_unavailable`). Every reader pages through `_paging.page`, a page
at most `max_chars` and ending on a whole line, row, page or slide unless
one alone is longer; a member too large to read is refused
(`too_large`), never cut. An archive is listed with
`bundle_archive.list_members(..., per_entry=True)`: a bad entry (outside,
link, encrypted, duplicate) is a `blocked` member and the rest stay
readable; only the entry count and total size refuse the whole archive.
Tar, gzip, 7z, RAR and split archives are `unsupported`; a nested archive
is a member (`nested_archive`), never expanded.

The transport crosses the wire under its own capability,
`messaging.bundles.v1`, which the team server offers beside `messaging.v1`
(`messaging_models.bundles_offered`). A node's update carries its
`AttachmentCapabilities` (`bundle_capabilities.local_capabilities`: the
readers' health, checked at most every five minutes, the archive budgets
and the work-package modes; `zip` always); the snapshot shows each node's
own with `attachments_observed_at`, and a node judged from it is
`advertised`, `legacy` (none: an older JARVIS), `stale` (checked over
`CAPABILITY_FRESH_SEC` ago) or `offline`. A message may carry `task` (a
`TaskContext`: outcome, primary and supporting artifacts by attachment id
and hash, answer to the sender only) and `supersedes` (a file of an earlier
message in the same thread between the same two people, which is kept);
both are in the digest only when set, so every older digest is unchanged.
A draft holds them (`Draft.task`, `.supersedes`); `draft_content` and the
read-back include them only while the server offers bundles
(`MessageApprovals(bundles=...)`, from `Delivery.bundles_offered`), else
the read-back says the task does not go, and a change of server between
review and yes is a new digest and a new review. The recipient's
openability is a receipt kind (`openability`, one `OpenabilityReport` per
file in `ReceiptFacts.openability`, never a read): `bundle_status` folds
the inspection service's observations per (message, file, revision)
(the message document's `openability`; a listing that already
shows a member with no reader is `partial` before anything is tried on it,
and a review's progress is only worked out on a thread whose task was asked
of him), owes the receipt when the report changes, and delivery sends it only to a server offering bundles.
JARVIS asks every message and receipt route for the bundle fields
(`?bundles=1`) and for a reply's cites (`?cites=1`, `BUNDLES_QUERY`); a
team server answers a JARVIS that does not ask for the bundle fields with
the messaging.v1 fields only, and one that asks for them but not for cites
without `cites` (`messaging.hidden_fields`, the one rule, applied by
`messaging.legacy_view`), so older nodes, whose strict wire copy refuses a
field it does not know, keep working. `bundle_preflight.SenderPreflight` inspects the draft's own
snapshots (`DraftFiles`) with the same inspection service, derives what
the message needs, and judges each of the recipient's nodes on its own:
blocked, ready, partial or unknown, with only the gaps the sender can act
on; a review of a draft with files stores it with the revision
(the message document's `preflight`). `bundle_tasks.BundleTasks` sets the task (an edit:
`LocalMessaging.edit_bundle`), adds companions beside the original
(`FileSnapshots.snapshot_made`), prepares a repair (a draft replying in the
thread with a flattened copy checked member by member, or companions,
from `FileSnapshots.original_bytes`), and keeps the recipient's review
checklist (the thread document's `review`, never sent), resumed across a repair: an item
read on the replaced file carries to the repaired copy's member only when
`BundleInspection.member_digest` (the member's SHA-256, under the archive
budgets) is the same on both, never on the path alone; each
item keeps where it was read (`read`: the pages and line ranges an
`Observation`'s `locations` carried, ranges that touch joined,
`bundle_tasks.read_locations`). His reply in a thread whose task was asked
of him carries the items it relies on (`Draft.cited`):
`BundleTasks.propose_cited`, which `LocalMessaging` calls in the same save
as every edit (`propose_cited`, set by `messaging_runtime`), proposes the
read items whose name or path the reply's text names as words
(`spoken_words.folded_words`), again as a new revision when an item is
read while the reply is still a draft, until he sets them himself
(`set_cited`: the composer's Cited ticks in `TaskFields`, `PUT
/api/team/messages/drafts/{id}/cited`, and the acting `set_cited_files`;
`cited_by_owner` then stops the proposal). Each mark stores its wire
reference when it is proposed or set (`CitedFile.ref`, a `CitedRef`: the
message in the thread he received the file on, the file's SHA-256 and the
member's archive path, or none for the whole file; `BundleTasks._marks`);
a mark saved before that has none. The reply carries the marks with one
as `cites` (`ports.sent_cites`, at most `CITES_MAX`, in the digest only
when set) only while the team server offers `messaging.bundles.cites.v1`
(`messaging_models.cites_offered`, `MessageApprovals(cites=...)` from
`Delivery.cites_offered`, as bundles are). The read-back has a `Cited:`
line and says which stay here (`CITES_NOT_CARRIED` when the server takes
none, else "Not sent with it:" and the marks with no reference), and the
hand-over checks the read-back again, since the digest cannot see what is
not sent; a change is an edit, so a reviewed reply is reviewed again, and a
change of server between review and yes is a new digest. The team server
takes a cite only of a file of an earlier message in the same thread that
was sent to the person replying, by its attachment id and hash, else
`relation_not_allowed`. Once the team server has accepted the reply at the
revision that carried them, those items are `cited` (`_cited_by_replies`,
worked out each time the record is brought up to date); a cited item stays
cited and carries across a repair as a read does. On the sender's side the
cites stay with the reply as it is stored, and `ports.with_citations`
(called by the messaging store for every thread it reads) gives each
message he sent the cites the other person's replies make of its files
(`LocalMessage.cited_in_reply`): the one record the Queue's file card
("Cited in reply", with the members) and `read_people_thread`'s file lines
("cited in reply") both read. A received
file fetched for a look (`FileSnapshots.downloaded`) is tried again on a
transient failure, at most `DOWNLOAD_ATTEMPTS` times, against its hash.
`messaging_runtime` builds and binds the three records; a draft edit from a
worker thread runs on the event loop (`MessagingRuntime.on_loop`).

The routes and the brain's tools share one set of calls,
`bundle_api.Calls`, over the context the messaging runtime gives
(`MessagingRuntime.bundle_context`: its one `BundleInspection` over the
received files, `received`, and the owner signed in now). A tool answers with the route's own JSON text
(`bundle_api.answer`), a page of it at a time within the tool cap
(`server._paged(..., exact=True)`, so the pages join back), walled as the
sender's words. `look_at_bundle_page` hands the brain the PNG as an image
block, as `look_at_screen` does. The Codex brain reaches the same MCP
server and the same tools. `show_bundle_member` and the page's Open share
the show route's call, which checks the member and sends ids only in a
`bundle_view` frame on the voice socket. A member's static HTML is served
with `web_auth.BUNDLE_PREVIEW_HEADERS`, which are the html reader's own
`PREVIEW_HEADERS` (framed by JARVIS only, `sandbox` with no permissions,
nothing from outside the bundle), and framed with `sandbox=""`. A sent
file's card shows the recipient's JARVIS's report once it has opened it
(`receipts.openability`; "Read there", "Opens there", "Partly readable there" with the
first member that failed), and `read_people_thread` says the same on each
file line and the thread's review progress in its head. Downloading or revealing a file is not reading it. The
page's side: `bundles.ts` (the routes, the open member and `bundleWords`,
every string shown), `BundleInventory.tsx` (Open on a checked incoming
file's card: a document opens in the centre, an archive lists a folder at
a time), `BundleMemberView.tsx` (the centre's File view: a PDF's pages
beside its text, text with More, rows as a table, images, the static
preview) and `BundleLines.tsx` (a message's request line, the thread's
review progress, a draft's readiness, each shown only when there is
something to say, and a draft's request fields, `TaskFields`: the kind,
the words and which file is primary, saved through the task route; a
member inside an archive is named as primary through `set_message_task`).
A member a zip lists as a device or pipe is `special_file`.

## The Network view
Every paired JARVIS backend is a node on the team's network. Every five
seconds while paired, `team_client` sends one node update to the team
server (`POST /api/v1/network/nodes/self`, `team_server/teamserver/network.py`)
and stores the team's whole snapshot that comes back exactly as it was
sent; `GET /api/team/network` returns it unchanged, and a `network` hint on
`/ws/sessions` says when to read again. The update is built by
`team_api.node_update` from the local collectors alone: the node ID
(`data_paths.node_id()`, one per data directory), the boot ID and update
sequence (`team_api`), the machine's CPU and memory (`host_resources.py`),
each brain's account as a keyed hash with its quota windows
(`brain_accounts.py`; no email leaves the machine), the last human
activity (`human_activity.py`: a sequence number, an age and a source, never
content) and what it can open (`bundle_capabilities.py`, see "Collaboration
bundles"). The team server binds each node to the member whose session first
published it, refuses an older boot or sequence, and works out presence
(online within 15 s, delayed to 45 s, then offline), the brains' pace and
its own health when the snapshot is built. The brain's `team_network` reads
the same stored snapshot (`team_client.network_status`), this Mac first. The page's Network tab
(`NetworkPanel.tsx`, one `NetworkTile.tsx` per node, `NodeView.tsx` in the
centre) and the left column's Team Server tile (`TeamServerTile.tsx`,
`TeamServerView.tsx`) read only that snapshot (`network.ts`); nothing local
is merged in, this machine's own tile included. The Team Server tile's word
is decided in one place, `network.readiness`: signed out is Sign in;
otherwise the network exchange decides, not the 30-second status poll, so
no snapshot or a stale one is No contact (never Ready), a database the team
server says is down is Not ready, and a fresh snapshot is Ready.

## The sign-in reminder
A JARVIS that is not signed in to a team server works as before and reminds
Tim to sign in. Not signed in is `team_client.NOT_SIGNED_IN` (disconnected
or never paired, signed out, or part way through pairing;
`TeamConnection.signed_in`), and the page's side of the same set is
`network.needsSignIn`, which the Team Server tile's Sign in also comes from,
so the tile and the reminder always agree. While it holds, the centre area
shows one line under its tabs (`TeamSignInReminder.tsx`): "Sign in to your
team server: messages between people and the Network view need it", with
Sign in and Later. It sets `--centre-notice-height` to its own height and
every centre view starts at `--centre-view-top`, below it, so it covers
nothing. Signing in has one path, `teamSignIn.ts`, which Settings, Team
(`TeamSection.tsx`) and the reminder both call (`connectTeam`: `POST
/api/team/connect`, the approval page in a new tab). The reminder's Sign in
(`signInAgain`) reads `GET /api/team`: with a `last_server_url` it signs in
there and opens Settings at Team, where the code is; part way through pairing, or with no address, it only opens Settings at
Team (`settings.open {section: "team"}`). Later hides it until the page loads again or
the voice socket reconnects (a JARVIS restart), never for good; it goes by
itself once signed in. Once per process, `team_reminder.remind_once`,
started by `team_api.start(attention=...)` and cancelled by `team_api.stop`,
looks once `SETTLE_SEC` (30 s) after startup and, not signed in, records an
attention item (`sign_in`), resolved once it is signed in; nothing is said
by it.

## Subagents
The subagents a Claude Code session dispatches are read from its own files by
`session_watch.read_subagents`, the one reader (the counts on the snapshot
come from it too): `agent-<id>.jsonl` and the `agent-<id>.meta.json` beside it
in `projects/<encoded cwd>/<sessionId>/subagents/`, and the agents the
Workflow tool starts one level deeper, a folder per run, in
`subagents/workflows/<run id>/` (the run id, such as `wf_f21d5ed2-0a4`, is
each one's `workflow_run`, None for the rest; the workflows folder and each
run folder are entered only when not a symlink). Finished means its last
message is the assistant's with `stop_reason: end_turn`; otherwise it is
`working` while written within `SUBAGENT_TURN_SILENT_SEC` (ten minutes: a
tool call or a long answer writes nothing meanwhile), else `stale`, its
turn taken as stopped. Deduped by name across roots, capped at `MAX_AGENT_FILES`
(a floor when capped, counting both levels), never through a symlink,
never raising. They ride on
the sessions snapshot (`subagents`), and `/api/sessions/{id}/transcript
?subagent=<id>` reads one. The Workflows area shows them, worked out at read
time and never written to `workflow_store`: a subagent of a session attached
to a running workflow is in that workflow's detail (`subagents` on
`/api/workflows/{id}` and its transcript), any other has its own row
(`subagents` on `/api/workflows`), lingering `LINGER_SEC` once it stops. The
Agents panel shows "2 working" on an agent's box. An `agents` and a
`workflows` hint go out when any session's subagents change.

## Agent activity
Working has one definition, `worker_inventory.working`: a turn is open,
waiting on the model and running a tool included. A session works while
`session_status` says `working` (its transcript's turn markers), a subagent
while `session_watch._subagent_at` says so (not finished, written within
`SUBAGENT_TURN_SILENT_SEC`), JARVIS's brain while a turn of it is open
(`brain_activity`'s open turns, which is the main orb's thinking), a managed
run while it runs. Waiting on his permission is not working. The inventory
(`/api/workers`, `worker_inventory.build`, read by every page each second)
gives each worker `activity.working` and `phase` (`model` or `tool`), and
`worker_activity.settle` makes every other field agree with it; nothing is
`unknown`. Every surface reads that answer and none works it out again
(`workers.ts` `isWorking`, `workingOnItem`): the main orb (`jarvis.ts`), the
Agents list's orbs and "N working" line (`WorkerFamily`: its subagents
working, nothing while none are), the brain count in the left column (the
provider's working count: sessions, subagents, the brain and runs), each
Work row's one orb at its right end (`WorkRowActivity`: still while nobody
works on the item, else how many of its agents work on it), the piece
owners' orbs, Work's Working (`server._subagent_now`), workflows and
`list_agents`. An agent works on a Work item only through a piece of it in
progress (`work_store.in_progress`, mirrored by `workers.ts`
`pieceInProgress`): a piece reported working, or a planned or ready piece a
subagent was put on, while its owner is in a turn. An agent busy elsewhere
never makes a piece in review, done, blocked or waiting on him read
working: not the item's state, its live line, Approve, nor the row's orb
(no live lookup is made for such a piece). A late session snapshot keeps its last states (a gap says it
is late). `session_watch._background_tasks` keeps every subagent file in its
cache and reads only what a transcript appended, so a poll stays well under
a second with hundreds of subagent files.

## Voice diagnostics
How voice input is doing is one durable record, `voice_diagnostics.py`, kept
as Content files, a file every half hour on the clock each
(`data/voice/<local date>/<HHMM>.samples.jsonl` and `<HHMM>.events.jsonl`,
one JSON line each, appended off the audio path and indexed in memory as
they grow; a file is closed, made read-only (`closed_files.py`), once the
next is made, and within a minute of its half hour ending (`Closer`), and
the content ingest reads it only then, once: the events file as text, the
samples file as its summary fields only, `samples_summary`, no vectors;
a run's output stream is closed the same way when the run finishes):
samples (one a second while a page
listens, taken as the page's
`telemetry` arrives on `/ws/transcribe`) and events (each capture's
start and end, reconnects, every failure with the cause in force and the
busiest processes, each drop of audio the page held (`dropped`, its reason
and the seconds lost, reported on the abort and counted as a drop), every line of text the page showed, and each switch of
speech model as `model-load`). `classify` gives
each second one state and one cause, in the order the audio travels: the
microphone, the browser, the connection, the server, the decoder. Counts and
timings only; no audio, and no words but the page's own text. Samples are
kept 7 days, events 30 (a file deleted once all of it is past, never
written again). The page gets `health` once a second back on the same
socket; `GET /api/voice/diagnostics*` reads the record and a `voice` hint on
`/ws/sessions` says when to read again. The Diagnostics tab draws a summary
(`VoiceSummary.tsx`) and the centre area's Diagnostics view the detail
(`VoiceDiagnosticsView.tsx`). Nothing about voice input or JARVIS's own state
is written under the orb any more: it goes to that view's Messages
(`voiceHealth.notice`), and a health dot beside the meter shows a problem.

## Subsystem diagnostics
The Diagnostics tab lists each major part of JARVIS, one row each:
communications with the agents first, then voice input, the brain, voice
output, the tool channel, the workflow monitor, the Work tracker, the folder
catalog, the knowledge engine, the attention record ("Updates"), the team
server connection, the server's start setup
(`start_setup`: a trial and the last going back, never worse than degraded)
and Setup (`subsystem_diagnostics.setup`: every startup check,
`preflight.run_checks`, that did not pass, kept by `server._run_preflight`
as `_preflight_checks`, each by its own name and in JARVIS's words where
the check has a `code`, never worse than degraded; its view has Install
skill while the talk-to-jarvis skill is missing or old, `POST
/api/setup/session-skill`, and the brain's acting `install_session_skill`,
both `server._install_session_skill`, `session_skill.install`)
(`subsystem_diagnostics.py`), and last this page's own connection and graphics,
which only the page can judge (`frontend/src/subsystems.ts`). Without WebGL
(Chrome switches it off after its graphics process crashes) the orbs go still
(`orb.graphicsTrouble`) and the page runs on; that row says so. The team server row reads
`team_client`'s status and is never worse than `degraded`, since JARVIS works
without a team server; the left column shows it too (`TeamServerTile.tsx`).
While messages between people's loops run, it has a `messaging` check from
the delivery loop (`server._messaging_delivery`: `Delivery.failures` and
`last_error`), degraded after `MESSAGING_FAILURES_IN_A_ROW` (3) failed
passes. The knowledge row has a `content` check from the content child
(`ContentScheduler.health`: `recent_starts` within
`CONTENT_CRASH_WINDOW_SEC`, `last_exit`, `last_exit_ago`), degraded at
`CONTENT_STARTS_DEGRADED` (3) starts in the window or an exit that was not
0 within it, the row's summary saying which. Each is `ok`, `degraded`,
`down`, `idle` or `unknown`, worked out when it is read and never stored,
from records that already exist (the message documents, the workflow record,
`voice_diagnostics.summary`) and what the server holds in memory (the
session watcher's last poll and failures in a row, the brain, each Fish
synthesis and each `/internal/tool` request, and a heartbeat per `_every`
loop). Communications are down when the session watcher is not running, has
not finished a poll for a minute or has failed three in a row; when the
messages sent last, back to the last one that arrived, were lost on their way
to two or more different sessions. A message held in the queue for its session's turn over ten minutes makes them degraded, naming the agent and what JARVIS takes its session to be doing. `GET /api/diagnostics/subsystems`
reads it all, and the brain's `diagnostics` reads the same `_subsystems()`
(one row in full on request, voice input with `voice_diagnostics.summary`'s
figures); `_watch_subsystems` looks every five seconds, sends a
`subsystems` hint on `/ws/sessions` when any state moves, and records an
attention item once communications with the agents are down, resolved once
they are back, and a silent `messaging` item (`failing`, the count and the
error's code) once delivery has failed `MESSAGING_FAILURES_IN_A_ROW` passes
in a row, resolved once one goes through. The agent keys' look (`AGENT_KEYS_LOOP`, its heartbeat) is a
check of the communications row (idle until it starts), and the held Work
view's loop (`WORK_LOOP`: `_watch_work` builds the view inside its retried
look, so a load that raises is a failed heartbeat tried again, never a task
that died quietly) is a check of the Work tracker row. The attention row (`subsystem_diagnostics.attention`,
"Updates") is down while the attention record is not open, with the reason
`server._start_attention` met (`_attention_problem`), since `_attend` drops
every update meanwhile. The brain's row offers Start brain while it is down
(`SubsystemView.tsx` `StartBrain`, `POST /api/brain/start`), and the brain's
acting `start_brain` calls the same `server._start_brain`, which starts a
failed or stopped brain (`Brain.start` clears the failure and its restart
budget) and leaves one serving or already starting alone; a brain sign-in
that finishes (`api_brains_sign_in`) starts the brain again when the brain
in force, on that provider, has failed. The Work tracker row is its routes' latency, measured live
(`subsystem_diagnostics.work_routes`, each report's write and each read of
`/api/work` timed as it is served, `work_api.timed`), judged over the last
`WORK_LATENCY_WINDOW_SEC` (five minutes): degraded once a write or a read
passes two seconds (`WORK_WRITES_SLOW_SEC`, `WORK_READS_SLOW_SEC`), never
down, since a slow write still lands; the watch records a silent attention
item (`work_routes`, `slow`) once a write passes `WORK_WRITES_ALARM_SEC`
(five seconds), resolved once none in the window is slow.
A down row is red, and so is the Diagnostics tab whichever tab is open;
clicking a row opens it in the centre area (`SubsystemView.tsx`; voice input
opens the voice view). Every name and line JARVIS writes itself is sent as a
code and its values (`name_said`, `said`: `subsystem_diagnostics.say` and
`named`, from `SAID` and `NAMES`) beside its English, which the brain reads;
the page words the code in its own language (`subsystems.ts` `subsystemName`,
`subsystemSummary`, `checkName`, `checkDetail`, catalog `right.subsystem.*`)
and shows a line with no code (another program's words) as it came. A test
keeps the Python English and the catalog's English word for word the same.

## Tool activity
Every brain tool call that names a real tool at `/internal/tool` is a call
in `tool_activity.py`'s feed, in memory only: `started`, then once
`refused` (the digest and acting-tool gates), `failed` (raised, or the
request went away) or `completed` (the handler returned; its text is never
read). An event is its sequence number, call id, tool, category, stage,
time and, on an ending, duration; never arguments, results or words. The
category is the orb study's grouping (`data`, `communication`, `execution`,
`ui`), one table, `tool_activity.CATEGORIES`, checked against `TOOL_SPECS`.
At most `KEEP_EVENTS` are kept, oldest dropped first; `generation` changes
with each process. `GET /api/tools/activity?since=<seq>` reads it. There is
no `/ws/sessions` hint, so a reader asks again with the last `seq` it saw.
`internal_tool` runs the gates in `_dispatch_tool`, which returns the reply
unchanged and how the call ended.

## Brain activity
The tool calls are one kind in the brain's one activity feed,
`brain_activity.py` (`feed`; `tool_activity` records into it), which the
Denice page reads at `GET /api/brain/activity?since=<seq>` (same
`generation`, `seq` and `oldest` as above; `/api/tools/activity` reads only
its `tool` events, in their old shape). Each event is a kind, a stage, a
time, the brain provider in force and, where there is one, the counterpart
(an agent's name, or "a person"); `record` refuses any field outside
`FIELDS`, so no words, arguments, results or subjects. Each is recorded by
the one writer of its fact: `turn` in `Brain._turn_locked` (`started` with
its origin, `first_output`, `streaming` at most every `PROGRESS_EVERY_SEC`
with `chars_per_sec`, then `completed`, `failed` or `cancelled`);
`agent_message` in `run_store.create_message` / `update_message` (each status
it takes, with the session id); `session_message` in
`run_store.create_session_message`; `person_message` in
`ServePresentation.present` (`sent`, `arrived`) and `Delivery.submit`
(`accepted`); `digest` in `AttentionStore.begin_digest` / `finish_digest`;
`speech` in `SpeechScheduler` (`started` when the page says it began to
sound, `ended` with its outcome, through `Utterance.close_outcomes` or its
retirement); `listening` in `TurnController` (its `state`
setter: `started` when a turn starts gathering his speech, `ended` once it
stops gathering, committed, discarded or its capture stopped; the turn's id
only). Recording never raises into the caller. At most
`brain_activity.KEEP_EVENTS`, oldest first dropped; no hint.

## The folder catalog
A folder is a place on this Mac JARVIS knows by a stable ID; its files stay
where they are and nothing here creates, moves, edits or deletes one. The
record is documents in the engine (`records.py`): one `folder` document per
folder at `/folders/<id>` (its files' Content items are below it), holding
its label, role, active or removed and a revision, its locations (node from
`data_paths.node_id()`, path as given and canonical, filesystem identity as
evidence, availability; one current location, a reconnect retires it and
adds the next location revision), each with its access scopes (the reader
and policy version; discovery never writes one), its registration request
keys, and its location events as its versions; `proposal` documents for
what discovery found and why (`/proposals/folders/`,
`/proposals/folder-sessions/`, kept after a session ends); and discovery's
progress (`/settings/folder-discovery.settings`, the transcripts read under
`/folders/discovery-history/`). Projects refer to these IDs.
`folder_store.py` is the only writer, one write per change, the revision
moved inside it; it reads no
transcript and checks no permission. A check, sighting or source pass
that moves nothing but its time (`last_checked_at`, `last_seen_at`,
`last_observed_at`, `observed_at`, `last_live_at`, `last_run_at`,
`last_ok_at`) writes nothing: the time is held in memory (`_HELD`, by
engine) and read from there by every reader, and written with the next
real change or once the written one is `STAMP_EVERY_SEC` (15 minutes) old,
since every version is kept.

Which reader may read a folder is decided by where it is, never by its role
or by the caller (`folder_policy.py`): a Claude Code `projects/<folder>` under
`history_read.claude_roots` is CLAUDE_HISTORY (transcripts and memory notes
only), the user's Codex `sessions` is CODEX_HISTORY, the brain's journal,
memory and project notes are NOTES (Markdown only), the rest of JARVIS's own
data and of each provider home is refused, and anything else is FILES. A
folder the user names may itself be hidden (`repo_read.sensitive_reason(...,
named_dotfiles=True)`), but `.ssh`, `.env`, keys and credentials never; inside
any folder every entry gets the full rule, so a parent never opens what a
narrower folder or the rule closes. `folder_readers.py` reads from the
canonical root one component at a time with `openat(O_NOFOLLOW)`, so a link
is listed and never followed, and a swap between check and read fails
closed; a page is 100 entries out of at most 10,000 looked at within 2 s, a
window 200 lines and 64 KiB by `pread`, however large the file, and a
transcript is shown as what was said (`history_read.said_lines`).

Discovery (`folder_discovery.py`) reads only the providers' structured
records: the Claude roster, the `cwd` each transcript records (the encoded
folder name is never decoded), each Codex thread's cwd and rollout, and the
session watcher's live sessions. A session's cwd and its history folder are
separate candidates. A pass reads at most 200 transcript heads, newest first,
and records what is left; one caught mid-write is read again when it grows.
The server runs it every `DISCOVERY_EVERY_SEC` and after a Refresh, off the
event loop (`_watch_folders`), and checks every folder's availability
(Available, Missing, Access denied, Unavailable node). `folder_service.py` is
the one service the page's routes (`folders_api.py`, `/api/folders*`; changes
need the page's origin or the tool token, and no access-key category covers
them) and the brain's tools (`list_folders`, `find_folder`, `browse_folder`,
`read_folder_file`, `folder_detail`, `folder_candidates`, and the acting
`register_folder`, `unregister_folder`, `change_folder` (edit, reconnect,
refresh) and `change_folder_candidate` (ignore, restore)) both call; tool
results come back in an untrusted block. All of them are in
`claude_provider.ALLOWED_TOOLS`, and the brain's instructions
(`jarvis_home/CLAUDE.md`, "Folders") tell it a registered folder from a
project and to look in both before saying it cannot find one. Work runs in
a folder through `spawn_run`'s `folder_id` (never together with `project`):
`FolderService.work_location` gives the folder's current canonical location
under the same checks as a read (active, enabled, this node's, available,
the reader the policy still gives it) and only for a FILES reader, never a
history or notes one. The run records it in its `folder_id` (a run written
before it reads None), and a retry goes through
`work_location` again. `start_build` takes projects only: `build_status`,
`review_document` and `approve_document` find a build by its project. Every
committed change is a `folders` hint on `/ws/sessions`. The page's side is `folders.ts`
(one store for both views), `FoldersView.tsx` and `FolderDetail.tsx` in the
centre and `FoldersPanel.tsx` on the right. Settings, Knowledge, Folder
catalog (`folders`) off switches the routes and tools off at the next start
and keeps the records.

## Project records
His projects are records of truth, one `project` document each
(`/projects/<id>.project`), with `project_store.py` the only writer, one
write per change, each a version carrying its events: the project (name,
spoken key, notes slug, summary, lifecycle), the legacy names that resolve
to it (`aliases`, `project_for_legacy`), the registered folders it is made
of (`folders`: part, at most one home, what the knowledge engine may read),
its accomplishments (`proposed`, then `confirmed` or `withdrawn`; only
confirmed ones count) and bindings; pieces of work spanning projects are
`work` documents at `/work/works/<id>.work` (one primary project), and
candidates `/proposals/projects/<id>.proposal`. `project_seed.py`
makes candidates, never projects: one per registered source folder, with
the legacy project strings (runs, workflows, messages to sessions, memory
slugs, read through their stores) as evidence; each is an attention item and becomes a project
only on his Accept (the Folders tab's Projects, `ProjectsSection.tsx`) or
his word (`change_project_candidate`). `project_service.py` is the one
service the page's `/api/project-records*` and `/api/works*`
(`projects_api.py`; the older `/api/projects` is unchanged) and the
brain's project tools call; a change is a `projects` hint on
`/ws/sessions`. The centre's Project view is `ProjectView.tsx`
(`project.open`), and each Work tab item names the projects holding its
source (`work_api.projects_for_path`, through `folder_for_cwd`).
A run records `project_id` and `work_id`: `spawn_run` with `work_id` runs
only in a folder of the work's projects or its own, with `project_id` alone
in that project's home folder (`ProjectService.run_location`), and a run
started by folder or name takes the one project holding its folder, never
a guess between several; Retry places a work's run again the same way.
The context pack (`context_service.pack`'s `scope`, from
`ProjectService.brief`) and `work_context` are made from these records.
The Folders tab (its label kept short so six tabs fit two rows) holds
projects and folders: its switch
(`folders.panel.show`) shows projects first (lifecycle, open work, a dot
while an agent works in one of its folders, accomplishments to confirm),
then the independent folders (in no project), then the proposals waiting
for him, or the plain folder list. A run's pack is
`knowledge_api.run_pack`, and spawn_run starts every run through
`server._spawn_placed`. `/api/work` (`work_store`) is the one record of
work; `/api/works` is being folded into it, so nothing new is built on it.
`projects_view.py` (the dashboard's /api/projects/view) joins sessions and
runs by the one project holding their folder, else by name.

## Workspace references
`workspace_ref.py` is the one place identity and references are defined,
parsed, printed, hashed and resolved (design section 4): `Workspace`,
`owner_of`, `is_self` (the node ID now or any in `node-id.previous`),
`WorkspaceRef` and its text form `jref:1:<node>:<kind>:<id>[@<revision>]
[/<path>][#sha256=|#tree=]` (`parse` and `format` only; one spelling each),
`check_path` (bundle_archive's entry rule, NFC, canonical), `canonical_json`
and `record_hash`, a file's hash through the descriptor the folder service
checked (`FolderService.file_hash`), a tree's Merkle hash
(`FolderService.tree_hash`: links, submodules, refused entries and tracked
files gone listed as left out, git-ignored entries summarised, git only
after `xcode-select -p`), and `resolve` (here, changed, moved, missing,
refused, foreign_node; attachments, packages and knowledge nodes are
`unsupported` until their phases). The project store's subjects and the
knowledge ingest's sources are printed by it. `data_paths.node_id()` keeps
`node-id.bak` and restores from it before ever making a new ID; one made
anyway keeps the old ID in `node-id.previous`, writes
`node-id.minted.json`, and is shown in Diagnostics (the team server row's
`node_id` check, degraded for `NODE_ID_NOTICE_SEC`) and as an attention
item.

## The knowledge engine
A document store, a typed graph, a keyword index and a vector index in a
process of its own, `python -m jarvis.knowledge serve` (`jarvis/knowledge/`,
which imports nothing from `server.py`); the design is
`docs/planning/work-package-bundles/design.md` and the build order
`build-plan.md` beside it. It is moving to Tim's UDS design in three rounds
(`docs/planning/knowledge-engine/plan-uds.md`; rounds 1, engine-core, and 2,
content-and-search, are in):
an item lives at one path (`knowledge/paths.py`: its type is the suffix, a
name with none is a folder's) and the path is the key to its streams
(`knowledge/items.py`): a document of any shape, every field indexed
(`_kind` `item`, its system fields `kinds.ITEM_SYSTEM`), and a content
stream (text, sections, the file's reference and hash; the bytes stay in
their folder), written in one commit. Every write is a version tagged with
who (`by`: person, agent, model), what kind of change and its summary, kept
through compaction (`store.HISTORY_FAMILIES`) with `get` at a version or a
time, `history` and `diff`; a delete is a version, only forget erases.
Reading an item's newest version never reads its history (`Store.newest`:
the memtables, then the segments by their highest LSN, stopping once none
left can hold a newer one); a block over `segment.STREAM_OVER_BYTES` holds
one key's long history and is never decoded whole: its first read walks it
once, decompressing in pieces, and keeps only each key's newest and newest
live version in the protected part of the pool (`Segment._heads`, kept
there so a scan's churn never makes the walk again). Nothing that reads
the newest versions reads a history: `items.get` of the item now is
`Store.newest`, and `Store.scan` (every list and count by path) takes from
each segment only its newest version of each key (`Segment.scan_newest`);
a history, or the item at a version or time, reads versions newest first
and only as far as it needs (`Store.iter_versions`, inside
`store.reading()`).
Transactions of several items take conditions (`expect_version`, `absent`)
checked under the store's commit lock, which every write takes
(`Store.commit(prepare=...)`); a failed one is 409 and writes nothing, and
`durable: full` empties the drive's cache before the answer. Each item
transaction is one change-feed record keyed by its LSN. Lists by path
prefix or parent, ordered by path or any field, with a cursor; counts and
grouped counts; links are hierarchy (from paths), reference (a field
holding an item path, the field path its kind) and derived (with model
and time), each shown only while both ends are items. The routes are
`/v1/items/*`; the Python interface is `knowledge/uds.py` (`EngineUDS`,
`in_process` for tests; `tests/test_uds_acceptance.py` holds the ten
acceptance checks, all switched on). Legacy documents of today's ingest
(keys that are not paths) keep their kinds' schemas until round 3.
Round 2: every item with content has one whole-item vector and one per
section (`vectors.py`: an item space `<embedder>#items`, rows keyed by
ordinal and prop, prop 0 the whole item, i + 1 section i, made from
`items.whole_text` and `items.embedded_text`, the one definition), deleted
in the same commit as a change of its content, so it counts as waiting
(`count`'s `embedded` and `waiting`) until made again. The build of
what waits (Tim's yes, 2026-11-12) finishes, is paced, goes on across
restarts and says how far it is. It goes in passes and covers every
section of every item, nothing capped (Tim, 2026-11-12): pass one gives
every item its whole-item vector, so every item is found by meaning early;
each pass after it gives every item its next `vectors.SECTION_BAND`
sections (1-16 of all, then 17-32 of all, ...), until every section has its
vector; a changed item's rows go with its write, so it is back at pass one
and ahead of every other item's next band. The queue (`vectors.BuildQueue`,
one `Job` an item: its next stage, `vectors.next_stage` from the rows it
has, its newest content only) is taken by stage, then in
`vectors.build_rank` order, the records that hold people's words newest
first, then the brain's notes, then JARVIS's own other files, then
registered folders' files most recently changed first; the build keeps to `lanes.BUILD_SHARE` (half) of
one core whatever the Mac's load (`lanes.rest_for`: after each batch the
embedding's producer rests in proportion to the CPU the batch took on the
embedding thread, `EmbeddingQueue.ingest_cpu`, so a query never waits
behind a rest; the content reader rests the same way after each file),
with one intra-op thread (`e5_onnx.THREADS`; measured 132 ms of CPU a
1,000-character passage, a short query 11 ms); the build's
jobs are embedded and committed `COMMIT_EVERY` texts at a time (several
short items together), with the
build's progress (META `build`: texts, items, CPU seconds and the
seconds spent building, holds left out) in the same commit, so a restart
goes on from the part it reached and knows the rate at once. `VectorIndex.build_health` (on the engine's health) says the items with
their whole-item vector of `items_total`, the sections with theirs of
`sections_total`, the `pass` of the `passes` the largest item needs, the
texts waiting, the texts a second of its last
commits (`RATE_COMMITS`; holds left out) and the time left; `knowledge_api.build` adds the state (building, held while
the conversation needs the machine, paused in Settings, done, off) and the
files the content reader has still to read, and is what Settings →
Knowledge and the Knowledge view show (`KnowledgeView.tsx` `BuildLine`)
and `knowledge_status` and `embedding_model` say; a search while it builds
is `partial` with `building`. The keyword index
reads items' content too (an item's kept content is written again with
each new document, so both share a generation); an exact phrase is its
words' postings intersected, then checked in each section
(`lexical.phrase_in`). `POST /v1/items/search` (`EngineUDS.search`) takes
meaning and words (they rank) and where, phrase, linked_to, under and
types (conditions), one hit an item with `matched_by` and the sections
where it matched (a word's sections read only for the hits it answers
with). It reads only what it answers with (the search's second part,
construction-drafts "Knowledge search"): each index's candidates are
judged first from the resident key column (place, type, the conditions,
the reader's rights at the path; `placed`), the lists are fused, and only
the fused top's documents are read, in one batched multi-get
(`DocumentStore.get_many` over `Store.newest_many`: the keys sorted, each
segment once, newest first, each block read once,
`Segment.newest_many`) and checked in full; one that fails leaves its
lists and they are fused again, so the answer is the one a check of every
candidate gives. An exact phrase is that same batched check
(`SEARCH_READ_BATCH` documents a read): beside words, on the fused top;
beside meaning, on the nearest, more asked for while too few hold it;
alone, in path order, stopping at the first `limit` hits, which are the
answer. Every answer carries each stage's seconds (`stages`: conditions,
phrase, words, embed, meaning, fuse_and_read, sections). Measured on a
copy of the owner's records: a search's document reads went from 0.1 to
1 s to under 0.04 s, and a phrase from 80 to 110 s to under 0.4 s, with
the same hits. No search has a deadline (Tim's yes, 2026-11-21, construction-drafts
"Knowledge search: no deadline that drops results"): `items.search`,
`query.run` and a graph walk run to the end and answer in full, never
partial for time, and a search ends early only when its caller no longer
needs it: the engine's HTTP handler sees the caller's connection closed
(`serve._caller_gone`, a route's `Request.gone`, `items.Cancelled`, answered
`CANCELLED` and never sent). The client waits for a search with no timeout
(`uds.NO_DEADLINE`) and closes its connection on `knowledge_client.Cancel`;
`knowledge_api.until_unneeded` is the one waiter, cancelling once the task
awaiting it is cancelled or its request has gone (the page's route, looked
at every `CALLER_LOOK_SEC`; the brain's, a role's and an agent's tool calls
through `server._until_caller_leaves`, and their tool servers wait for
`knowledge_search` and `work_context` with no timeout,
`jarvis_mcp.TIMEOUT_FOR`). A search runs in the fast lane
(`Engine.searching`: its request thread at normal priority, and while any
search runs the background lane is held, the build, compaction,
maintenance and the linker's next topic, `wait_for_searches`), and a
question is embedded on the searching thread itself
(`VectorIndex.embed_query`; onnxruntime runs one session's calls side by
side), never queued behind the build's batch on the embedding thread,
which measured 1.3 to 1.7 s of the searches' seconds on the owner's
records. Its time is in the engine's route times and the answer's
`took_sec`. By voice it never blocks: a search for him not back within
`server.KNOWLEDGE_LOOKING_SEC` goes on, the brain is told to say it is
looking, and its answer comes to the brain in a turn of its own
(`server._look_on`, `_handle_utterance` origin `system`), cancelled only
when that brain is stopped or its conversation replaced (its generation
moved). AccessRights (`knowledge/rights.py`, family `RIGHTS`):
grants on a path (person or `*`; data, content, write; hidden fields),
inherited below it and only added to; the owner (`OWNER`, tim) has
everything and alone sets rights (`/v1/items/rights`). Every items route
names its `caller` and the gate is inside each one: no data right looks
missing, content, sections, vectors and full-text hits need the content
right, a condition on a hidden field matches nothing, a link shows only
when both ends are readable, the change feed likewise. An AI caller
(`agent` set) has its person's rights; its links are proposals
(`/proposals/links/<id>.proposal`, `/v1/items/propose`, with agent,
person, model and time) until the owner accepts one
(`/v1/items/proposals/answer`). Files are content items
(`knowledge_content.py`): every file under a registered folder (FILES
reader, local, available, under its projects' widest index scope; off on
every link keeps it out; in no project, docs) at
`/folders/<folder id>/<rel>`, JARVIS's answers, packages and received
files at `/jarvis/<area>/<rel>`, and a Work item's files on disk
(`data_paths.work_dir()`, `data/work/<id>/`) at `/work/<id>/<rel>` and a
package's made for no Work item (`data_paths.package_dir()`,
`data/package/<package id>/`, apart from `data/packages`) at
`/packages/<package id>/<rel>`, both text scope, untrusted, under prefixes
that also hold records (`Root.shares`: the content child writes and removes
only its own file items, those with `file`, never a record at a file's
path; `forget_root` likewise leaves records), a package run's bookkeeping
in them never indexed (the default ignore file's lines for
`run_report.BOOKKEEPING` directly in a `runs/<run id>/` folder, the
role servers' `.jarvis-role/` and the step cache; see "Ignore files"
below), one indexed before removed on the next scan; data holds the path entry (`file`,
`size`, `mtime`, `inode`, `sha256`), `state` (pending, indexed,
unreadable with `reason`), `trust` and what the reader found; content the
text and sections from `content_sections.py` (bundle_readers for PDF,
Office, HTML and text; cut at headings, paragraphs, sentences, never
mid-word). One long-lived child, `python -m jarvis.knowledge_content`
(`knowledge_runtime.ContentScheduler`, the engine's pid and token on its
stdin, then `hold` and `free`): an FSEvents watcher (`fs_watch.py`,
ctypes on CoreServices, a GCD queue) from the last event handled (the
engine's `content` watermark) writes path entries at once; dropped events
scan their subtree; a stat-only backup scan runs at start, after wake and
every six hours; reading waits while the pace holds and happens only when
a file's bytes changed, but for package evidence (`paths.is_package_evidence`,
the mark step's output too, whose words a run waits for): read first,
whatever the pace, at normal priority with no rest, on at most
`EVIDENCE_READERS` (2, the urgent vectors' limit) threads
(`ContentService._next`; measured on job-c4cd11547bd7's mark step: the
run's own read raced the watcher's note of the new `mark/` folder and the
file then waited 530 s on the held reader). It is started again `CONTENT_RESTART_SEC` after it
ends; its starts within `CONTENT_CRASH_WINDOW_SEC` and its last exit are on
its health, which Diagnostics' knowledge row judges (see "Subsystem
diagnostics"). The brain's memory, journal, project notes,
topics and `knowledge.md` are items too, under `/jarvis/brain`
(`brain_notes.py`, the root's `only`), each content `ref` its note
reference; the context pack's tier 0 reads a note's item while it is the
file as it is now (size, mtime, inode), else the file. The linker reads
topic items (front matter from their content), makes the `topic:<slug>`
nodes and authored links from them, and writes `mentions` as derived item
links (model `linker`); `about` proposals are files by section count.
Records are found by their own words: the keyword index takes an item
without content by its text fields (`lexical.record_text`, 2,000
characters a field, 8,000 in all). Those of the types that hold people's
words (`lexical.RECORD_TYPES`: work, message, turn, package, project, run,
workflow, thread, langdoc; never attention, settings or JARVIS's other
facts) are found by meaning too (Tim's answer, option a): a whole-record
vector and one per part (`items.record_texts`: its own text fields, then
each object of a list such as a Work item's pieces and decisions,
`lexical.record_parts`, a part over 1,300 characters cut; never the
`events` a version records), their hash kept as `_words` and their rows
deleted in the same write as a change of them, embedded by the item
space's one background thread as content is (one entry per item, so a busy
record's many changes cost one embedding; paused while the pace holds),
and one hit a record in the one search. `knowledge_api.search` (the page and
`knowledge_search`, with `phrase`) and the context pack search items only,
each hit's trust from `knowledge_api.item_trust`. Round 3: the owner's
`count` (with `where`, `under`, `parent`, `types`, `group_by`) comes from
the general index's postings and the resident key column, decoding only
items an inexact condition must check (`Items._count_by_index`); any other
reader's count reads each item. Text is keyed by its fold cut to 128
bytes, folding only `encoding.FOLD_FIRST` characters of a long value. The move kit
(`knowledge_move.py`: `Mapping`, `RowMapping`, `copy`, `verify`,
`export_sqlite`; `python -m jarvis.knowledge copy|verify|export-sqlite`)
copies a SQLite file into the engine and back, table for table, through
each store's `MAPPINGS` (`RECORD_MODULES`; a table none owns moves as rows
under `/sqlite`); `jarvis/sqlite_schema.json` is the schema export-sqlite
builds on an install that never had jarvis.db. `python -m jarvis.knowledge
rebuild` builds indexes, vectors and cards again and never drops a
document; a snapshot is taken before it and every day. Always up unless `JARVIS_ENGINE_AUTOSTART` is off (every test sets
it off): `server.start_knowledge_engine` starts it first thing in `lifespan`
through `knowledge_client.Supervisor` (loopback only, its own token,
`knowledge-address.json`; its stderr appended to its own log,
`knowledge-engine.log`, kept under 1 MB) and waits up to `READY_WAIT_SEC`
(60 s), off the event loop, for its health before serving the page; one
still opening then is kept and waited for while the page says the records
are opening (see "Records"), up to `OPEN_BOUND_SEC` (10 minutes). JARVIS's
records live in it, so until it answers nothing that needs them starts,
and one that fails (`knowledge_client.EngineNotUp`, with the supervisor's reason and the end of
the engine's log; the page tests' isolated JARVIS's failure carries the same tail), but
the server stays up: `lifespan` puts the records gate in its failed state
(`records_move.failed(..., records_move.ENGINE)`), so every gated route
answers 503 with that reason and the page shows it ("JARVIS could not open
its records") with Try again. It
listens through `loopback_http.LoopbackThreadingHTTPServer`, never the
stdlib's bind, whose reverse lookup of 127.0.0.1 takes about 35 s on the
macOS CI runner. The supervisor restarts it at once when it
exits or stops answering (an engine that has not answered since it started
is opening, about 40 s on a full data folder, and is waited for up to
`OPEN_BOUND_SEC`, never pinged to death), then after 1, 2 and 5 s (capped) while it keeps
dying, starting over once it has stayed healthy `STABLE_AFTER_SEC`, and never
gives up; its footprint is reported against the budget, never acted on. An
engine not running (not up yet, restarting, not answering) is down on its
Diagnostics row. Settings → Knowledge controls indexing through
`knowledge_settings`, persisted at `/settings/knowledge.settings` in the existing
record store. The server, ingest/content workers and engine read the same setting.
The engine reads it locally at startup to avoid calling its own HTTP endpoint.
It is on until Settings saves a choice (`knowledge_enabled`, its record
field `enabled`); `.env`'s old `JARVIS_KNOWLEDGE` is copied in once.
`set_knowledge_settings` and POST
`/api/knowledge/settings` use the same implementation. Pausing stops content and
ingest workers and pauses background embedding, while storage health, record
reads/writes and searches over existing data remain available. Changes apply
without restarting. Settings reuses the model-install control and links to
registered folders' counts and knowledge search. Two lanes
(`knowledge/lanes.py`): the process runs at normal priority, and record
reads and writes are never paused; the background lane (the maintenance
thread: flushes on the time rule, compaction, cards; the embedding
producer; the linker and a requested compaction) lowers its own threads
(`QOS_CLASS_BACKGROUND` on macOS) and raises them for `Store.commit`, a
flush and a compaction's manifest installs (`lanes.foreground`); the
embedding thread itself runs at normal priority, held to the build's share
by its producer's rests (the background class slowed it to a third of its
share). The
runtime paces the background lane every second: hold while the conversation
floor is not idle, else free; the Mac's own load does not hold it (the
build keeps to its share of one core instead; the old hold over 70 percent
CPU kept it from moving at all). The engine's health is worked out on a
thread of its own every second (`serve._keep_health`) and `/v1/health`
answers with it, so a busy engine is never restarted for a slow ping; it is
worked out on the request only when that is older than `HEALTH_STALE_SEC`.
The health carries each route's last five minutes (`routes`: requests,
seconds in all and the slowest, by method and route, recorded by
`serve.dispatch` into `engine.RouteTimes`), and `kill -USR1 <engine pid>`
appends every thread's Python stack to `knowledge-engine-stacks.log` beside
the engine's log (`oscompat.stacks_on_signal`, the server's too), so a busy
engine is diagnosed live without root.
Ingest is a child of its
own, at background priority, `python -m jarvis.knowledge_ingest`, one pass at a time,
stopped and continued with the pace; it makes no documents (no chunks:
records and notes are items) and reads nothing of JARVIS's records: it
retires, once, the chunks and documents earlier ingest made (watermark
`retired`, `knowledge_ingest.SCHEMA` 3), hands the engine his index
choices and runs the linker. Diagnostics shows its row (`knowledge`).

Vector search: `knowledge/embedder.py`'s `RUNNER` (`installed`) gives the
embedding model installed under the data folder, run by the runtime its
record names (`RUNTIMES`; `onnx-e5` is multilingual-e5-small, int8, through
onnxruntime, `knowledge/e5_onnx.py`, with the model's own SentencePiece
tokenizer read by `knowledge/unigram.py`, no tokenizer library), or None,
and then vectors are off. The engine attaches one that appears while it
runs (`VectorIndex.attach`, from `maintain`) and embeds what waits under the
pace, queries first. `embedding_models.py` installs it the speech models'
way (`model_files.py`: download at a pinned revision, SHA-256 and size,
one rename into `<data>/models/embedding/<name>`), through
`scripts/setup_embedding_model.py`, `POST /api/knowledge/embedder/install`
(the Knowledge view's Install) and the acting `install_embedding_model`;
`embedding_model` and `GET /api/knowledge/embedder` read it. While it is
installed the engine's memory budget grows by its measured share. Search
is hybrid (`query.run`): `match` (the keyword index), `near` (the vectors)
and `about` (the graph: the agents, people, projects and topics the words
name, `knowledge/entities.py`, and what the records say they said, newest
first, then what mentions them), fused by weighted reciprocal rank
(`query.DEFAULT_WEIGHTS`, chosen on the phase 5 measurements,
`docs/planning/work-package-bundles/phase5/results.md`); every hit says
which found it.
Topics are `brain_home()/topics/<slug>.md` and his index pins and forbids
`brain_home()/knowledge.md`, both written only by `knowledge_links`; the
engine's linker proposes links and the Denice seed (`knowledge_seeds.py`)
proposes topics, each a silent attention item acted on only on his yes. The
page's /api/knowledge routes (`knowledge_routes.py`, the Knowledge view) and
the brain's knowledge tools call the same `knowledge_api` functions.
`context_service.pack` is the context pack: tier 0 from notes and topics,
tier 1 with the engine's search, waited for to the end (no deadline);
`work_context` gives it to the brain
(walled), and a run gets it, his own words only, ahead of the prompt when
Settings, Knowledge's `run_context` is on, kept in `run_context_dir()` with
`runs.context_sha256`.
Each registered folder's files are items under `/folders/<folder id>/` in
the engine; `knowledge_api.folder_counts` reads each active folder's count
as Tim (`EngineUDS.count` through `Context.uds`, one request a folder within
`FOLDER_COUNTS_DEADLINE_SEC`, `partial` past it), shown on each row of the
centre's Folders view ("12 documents · 3 waiting", `folders.ts`
`folderCounts`), read by `GET /api/knowledge/folder-counts` and the brain's
`folder_document_counts`. The engine off or down is `available` false,
never an error. Only the count: a folder or data browser is later work.
Its process, crash and budget tests carry the `knowledge_engine` marker.

### Reads: the path index, the planner, cursors and notices
(#210; the owner's design is requirements-uds, `one-path`, `gate-everything`,
`rights-inherit`.) One store, one index for every field, no collection per
type. Every read of items (list, count, search's conditions, a graph walk's
nodes) is selected by one planner, `knowledge/planner.py`, over the path
index, `knowledge/pathindex.py`; the three selection paths each read had
(and `_select`, which decoded every candidate) are gone.
The path index holds every item's ordinal in path order (a subtree is two
bisects of the resident key column), its children, its type and its depth
as resident sets, kept by the store's own apply listener, and each reader's
rights as subtrees (`Reader`, cached against `Rights.version`): a read's
candidates are cut to what the reader may see before any record is fetched,
and counts, hits, links and notices are gated alike; a field hidden from a
reader never answers a condition for them. The planner has five ways to
answer a read (`point`, `path`, `field`, `both`, `range`), prices each in
seconds from step costs measured on this machine by reading the engine's own
data (`Costs`, `planner.calibrate`, kept with the measurement in
`planner-costs.json`; `python -m jarvis.knowledge calibrate` by hand, the
engine's maintenance measures again after a week or when the store doubles,
`Planner.due`), caches the choice by the query's shape and plans again when
the data has moved by a quarter or a read decoded four times the records
estimated. `explain: true` on a list, a stream or a count answers with the
plan, estimated and actual records candidate, read and decoded-not-returned,
and seconds; the route times (`plan <method>` beside each route, five
minutes) keep the same. A plan decodes only the records it returns unless a
condition has no exact index answer, and then says so (`checked_on_record`).
A read is a stream (`POST /v1/items/stream`, chunked NDJSON;
`EngineUDS.cursor`, and `scan` over it): batches as they are read, one plan
and one view of the store, ending when the caller stops iterating or its
connection closes (the engine looks every `GONE_EVERY` records) or at
`time_limit` seconds (`partial`, with `resume`); a search keeps no deadline.
`records.scan` reads through the cursor.
Every write emits notices (`Items.changes`, the feed's records): path, type,
kind (`created`, `changed`, `deleted`, `moved`, with where from or to), the
new version, the fields that changed and the writer, each with its log
number, so a subscriber that keeps `next` misses none after a restart.
A subscription is by path (`under`), `types`, `kinds` or a live query
(`where`: `entered`, `left`, `still`), `include: ["data"]` carries the old
and new versions, `wait` holds the call open for a change, and notices pass
the same gate as reads (a path outside the reader's rights, a hidden field,
a link with an end it cannot read never appears). The server's loops and
the Inbox read held copies kept by those notices (`records.Held`): loaded
once, then one `changes` call per look and no record read while nothing
changed. Held: Work items (`work_store._HELD`), package jobs and the package
inbox, workflows, folders, runs and the Inbox's messages
(`message_records.stated_rows`). A held record is shared: read it, and write
only through `records.atomic`.

### Ignore files
What is indexed is decided by one reader of our own, `ignore_rules.py`, of
two files, `.gitignore` and `.deniceignore`, at any level of an indexed
folder, each applying to its folder and below, as git does, written to
git's documented pattern rules (no dependency; `tests/test_ignore_rules.py`
holds them against `git check-ignore --no-index` on a fixture tree).
`.gitignore` is honoured in every folder, not only in a repository: JARVIS no
longer asks `git` (`fs_watch.git_ignored` is gone). A `.gitignore` line
counts as `-all`. A `.deniceignore` line is `.gitattributes`-style, a
pattern then store switches: `-index` (the file's text is not read at all, so
not found by words), `-vectors` (read and found by words, never embedded:
no rows built, existing rows removed in the write that sets it,
`items.embedded_summary`), `-graph` (no links and no code symbols: the
linker leaves it out and removes its `mentions`), `-all`, and `+index`,
`+vectors`, `+graph`, `+all` to bring one back; a bare pattern is `-all`,
`!pattern` is git's negation. The later and deeper line wins, per store: a
file in a subfolder beats its parent's, a later line an earlier one, and
within a folder `.deniceignore` is read after `.gitignore`. `!` never brings
back a file whose folder is ignored (git's rule); a `+` switch does, and
the walk enters such a folder only while a `+index` line could reach into it
(`Ignores.prunes`). A default file ships in the package, `default.deniceignore`,
read first as if at the top of every root (like git's global excludes): the
folders once hard-coded as `SKIP_DIRS` (`.git`, `node_modules`, `.venv` and
the build caches), a run's bookkeeping, `.jarvis-role` and `.step-cache`. It
is editable, and a folder's own file can change any line in it. What no ignore
file overrides is `repo_read.sensitive_reason` (keys, `.env`, credentials,
private folders), applied by `knowledge_content.Skipper` before the rules and
said so in the default file. JARVIS writes its own folders' `.deniceignore`
where it makes them and never over a person's: one at the top of each
package root (`data/work`, `data/package`) naming the run folders
(`ignore_rules.WORK_ROOT`, `PACKAGE_ROOT`: `*.json`, `*.jsonl` and the built
deck's copies of the renderer `-all`, so the Markdown and the YAML script and
outline are kept), made or brought current when the content roots are listed
(`ignore_rules.keep_current`: only a file JARVIS wrote), and the
per-run-folder files an earlier version wrote removed once a process
(`remove_own`, by exact text); and the voice record and the run streams
(`knowledge_content.jarvis_roots`: `* -vectors`, kept by words and not
embedded by meaning; `ignore_rules.BY_WORDS`). A file's `-vectors` and
`-graph` are its item's `no_vectors` and `no_graph` data
(`knowledge_content.store_fields`, written by `note` and `extract`). A change
to an ignore file takes effect on the next scan of that folder: the content
child's watcher scans the folder when an ignore file in it changes, and
`Indexer.scan` removes what is newly `-index`, and writes the flags of what
is newly `-vectors` or `-graph` (`restore_stores`) without reading it again.

## Self-update
A checkout whose `origin` is on github.com updates itself from GitHub through
one service, `self_update.py`. A version is a pull request merged to main:
each first-parent merge commit on origin/main newer than HEAD
(`newer_versions`, newest first, named by the PR number in "Merge pull
request #N" and the title on its body's first line, with its date; a merge
that is no pull request, and origin/main's latest when it is not a merge,
are listed by short sha and subject). The version running here is HEAD
described the same way (`current_version`). `check` fetches origin and says
the branch, this commit, origin/main's latest, the current version, the
newer versions and each one's CI, all from ONE GitHub request
(`ci_lookup`: the `ci.yml` workflow's runs on main, read without a login,
matched by head sha, the latest run per sha; the scheduled team server
health check does not count, and a commit with no `ci` run has no CI
result). Only a version whose CI passed can be chosen; going back to an
older one is not offered. `check` and `update` take an optional version (a
PR number or a sha; origin/main's latest when none), refused when it is the
running one or older, not one of those listed, or its CI has not passed;
`update` checks again, moves to the chosen commit (`git merge --ff-only`),
then runs `.venv/bin/pip install -r requirements.txt` if
that file changed, `npm ci` if `frontend/package-lock.json` changed, and
`npm run build` if the page is served from built files (`jarvis/web`) and
anything under `frontend/` changed; under Vite a changed lock file says to
restart `npm run dev`. A step that fails moves the checkout back (`git reset
--keep`), so the update is offered again and runs every step. It is refused,
with the reason, when not on main, with modified tracked files, with local
commits not on origin/main, with untracked files the update would add
(renames included), or when the latest commit's CI has not passed; an
installed copy or another origin is told why it is not offered.
The commit the server runs is HEAD as it started (`self_update.note_running`
in `lifespan`, `running`): `/api/health`'s `commit`
(`self_update.running_json`: sha, name, title, the checkout's HEAD now and
`restart_needed` once the checkout has moved), the check's `running` and
`restart_needed`, shown in Settings, Updates (with "restart it to run
that") and said by `update_status` and `jarvis_settings` (sha and name
only).
`GET /api/update` is the check, with the versions and the current one, and
`POST /api/update` (optional `{"version": ...}`) the update, then the
restart (page origin or tool token; no access-key category). The restart is
one function, `server._restart_server`, shared with `/api/restart`. The
command `python -m jarvis.update` (`update.py`) asks a running server to do
it, so it restarts itself, and with the server stopped only updates;
`--to <PR number or sha>` chooses the version and `--check` only reports,
listing the versions. It finds the server by the one reader,
`server_address.running()`: at startup the server writes its scheme, host,
port and pid to `data_paths.server_address_path()` (`server-address.json`
in its data folder; the same address the brain's tool channel dials,
`server_address.own()`) and removes it on a clean shutdown; a record whose
pid is dead is stale and ignored. The same record keeps a second JARVIS off
one data folder (Tim, 2026-11-20): a start refuses, before anything
starts, while it names a live pid other than its own (the restart's
`os.execv` keeps it; a parent's pid is another JARVIS), saying which
process and address (`server_address.refusal`,
`server._refuse_second_start`, from `main()` and `lifespan` alike), so a
second start never ends the first one's knowledge engine. With a live record the command asks that
address with the tool token, and a refused connection there stops it
without updating. With none it looks at `JARVIS_URL`, else
`JARVIS_TOOL_URL`'s address, else 127.0.0.1:8340; only a refused connection
there counts as stopped. An answer that is not an update outcome (a 403, a
404) stops it without updating. The page's side is Settings, Updates, which the ⋮
menu's Check for updates opens: the version running, the newer versions
as a radio list (newest tagged LATEST, the newest that passed chosen, the
others disabled with why), and Install and restart, which asks once in an
inline box before "Yes, install PR N". The brain's is `update_status`
(the versions, titles walled) and the acting `update_jarvis` with an
optional `version`, which says it is updating, updates after the turn and
restarts once that has been heard (`_update_by_voice`). Tests point
`self_update.repo_root` at temporary repositories
(`conftest._never_update_or_restart_the_real_checkout`).

## The language kit
The architecture language kit (`language_kit.py`: the pinned upstream
release, staged, smoke-tested and activated by digest under
`<data>/language-kits/`) is kept current by `language_kit_updates.py`,
which checks the publisher's pre-release channel every six hours once a kit
is adopted. A candidate whose language files (`language_kit.LANGUAGE_FILES`)
differ from the active kit's is refused (`language_kit.ReviewRequired`,
naming them), as is one held after a rollback; the refusal is kept with
that candidate as `held` in `updates.json` (version, digest, `reason`
`review` or `refused`, the files that changed, `since`), and
`compatibility_review_required` and the refusal's `error` go with it:
`status` clears them whenever nothing is held or the held digest is the
active one, a 304 included, and every activation (`activate-reviewed`,
`adopt-pinned`, an automatic one) clears them. While held it is one silent
attention item (`language_kit_updates.attend`, kind `language_kit`, in
`attention_store.SILENT_KINDS`, source the candidate digest, so a check
that refuses it again changes nothing), resolved once the candidate is
active or no longer held; the updater's loop attends after every check, so
an activation from the command line is seen within a minute. Settings,
Updates shows the held candidate and why, with Activate (his click, twice;
`POST /api/language-kits/activate`, `packages_api.his_click`), and the
brain's acting `activate_language_kit` (the held digest) calls the same
`language_kit_updates.approve_held`, which activates only exactly the
candidate held. `GET /api/language-kits/status` and `language_document`'s
capabilities read the status.
A candidate the updater activates by itself (its language files the
active kit's) is said, never unseen: `updates.json` keeps it as
`activated` (`from` and `to`, each version and digest, and `at`; `status`
drops it once that kit is no longer the one in force), and
`language_kit_updates.attend` records it as one silent item of the same
kind, event `activated` (`ACTIVATED`, facts `from`, `version`, `digest`),
source the new kit's digest, kept until a later activation replaces it or
he marks it seen; his own Activate of a held candidate clears it. His
approval of an architecture design (`approve-architecture`, see "Work
packages" and docs/making-a-package.md) is bound to the language, not the
release: `language_projection.current_subject` holds it in force while
the kit its revision was checked under has the kit in force's language
files (`language_kit.language_digests`, the three files' SHA-256s, the
same test `activate` asks a review by), so a release that changes none of
them leaves an approval and an open question as they were; one that
changes any makes it stale, and that kit is held for his review anyway.
An architecture package may be a view set (`language_projection`: several
checked revisions, each a view of the same system, one per document or
language, on one Work item; `make_package --document D --revision R`
given once per view): the package's own revision is its first view, the
others are `canonical.json`'s and communication's `set`, their files
under `views/<document id>/` (`view_prefix`, `views_of`), each checked by
the one gate as the first is, each in a language of
`language_documents.VIEW_LANGUAGES` (`arch` today; a build-and-release
view language is one more entry there, once the kit's publisher adds it).
Only a fresh author's explanation and story tell a set, the story walking
one concrete `scenario` through every view in turn (each slide's `view`,
`package_story.walk_problem`, checked by the author's check, the factory
and the gate). The page (`describe`'s `views`, `views_shown`) shows one
view at a time; a beat shows its slide's view, the border's Chapters move
between views while no story is told, the source and check links follow
the view shown, and the element a beat points at or he clicks
(`element.selected`) stays lit in every view that shows it
(`element.light`, the same id), the Chapters saying which. His approval
of a set is of the exact set (`package_inbox.subject_of`'s `set`,
`subject_views`): stale once any one view's revision is no longer in
force. `ground` takes any view's `document_id`.

## Attention
Routine events are never spoken by the server. Each (an agent's message
not picked up, answered or not sent; an agent's message;
a session needing him; a session finishing; a run or package run ending
(any run JARVIS started; one started from the dashboard, origin `api`, only
when it failed or timed out);
a person's message arriving; a workflow's news; communications down; not
signed in; a person's message that did not go; messages between people
failing to get through; a chosen language whose model is missing; a
work-item key near its end; the brain down, needing its
sign-in or at its usage limit; a shell command's or keypress's outcome after
its exact read-back) is first an item in
`attention_store.py` (documents in the engine, `records.py`): one
`/attention/<kind>/<source id>.attention` per source object (kind, source
id), each change its next revision and a version whose `events` holds it,
every digest it was shown in on it (`presentations`), JARVIS's own facts
apart from other people's words (`untrusted`); each digest is
`/attention/digests/<id>.digest`. `server._attend` is the one way in. While the record is not open
(`_start_attention` failed) an item is dropped and logged, and Diagnostics'
attention row is down saying why. `attention.py` is
the one admission policy: engaged (his last trusted interaction within
`engagement_sec`, not away; a connected page is not engagement), the
conversation controller's floor `idle`, `settled_exchange_sec` since it was
last busy and since his last interaction, `digest_cooldown_sec` since the
last digest attempt, and the oldest candidate at least `oldest_event_sec`
old (trial values 120, 10, 120 and 60 s, settings in `/settings/attention.settings`, held in memory).
What changed while he was away or unknown is counted, never played. When
all pass, one digest: the candidates' facts to the brain with other
people's words walled, under the `digest` origin, where `/internal/tool`
refuses every tool; at most two sentences or SILENT; discarded if the floor,
the activity revision or any item moved meanwhile. A failed brain or voice
says nothing in its place. A digest is made only from the candidates whose
facts fit its walled block whole (`attention.fitting`, under
`server._WRAP_CONTENT_CAP`, each name or subject at most
`DIGEST_WORDS_CHARS`), so played (or SILENT) finishes with the revisions of
only the items the brain was shown; the rest wait for the next. Seen is his
act: his click, his mark, or hearing it read in full. The brain's reading
tools (`read_aloud` on a message, `read_message_reply` on an answer,
`read_session_message`, `mark_people_message_read`) note the pending update they read on a turn he
drove (`server._read_to_him`), and once that turn's reply has been heard in
full (`speech.wait_for`, every chunk played) it is seen at the revision read
(`server._seen_once_heard`, `attention_api.mark_seen_source`); a reply cut
off, skipped or failed leaves it pending, and no digest marks anything
seen. `attention_updates` gives the brain every item the page has, each
brief (`attention_api.for_brain`), a page at a time
(`server._paged(..., exact=True)`). The digest's brain turn takes the brain's
turn lock for the few seconds it runs, so a turn of his that starts then
waits behind it. The floor is `server.conversation_floor`
(`_ConversationFloor`, an `attention.TurnState`), read from every open
page's turn controller (`server._voice_turns`), the recogniser's backlog
(over `RECOGNITION_BEHIND_SEC`), a brain turn under way and the mouth
(speech playing or queued, a read-back's cancel window). The speech
scheduler reads the same floor (`SpeechScheduler.floor_held`): an
announcement waits while it is his or the brain's, checked when it is
picked and again before its first audio, and a held one goes back to the
queue so the reply to his turn is never behind it. Nothing is batched:
`Priority.LOW` has no batch, and nothing cut off by a barge-in or Stop is
kept to be said later. The page shows a grouped count with Review updates, Mark
all seen and Hold spoken updates (`UpdatesNotice.tsx`); the brain's
`attention_updates`, `mark_updates_seen` and `set_attention_settings` call
the same `attention_api` functions as `/api/attention*`.
`tests/test_speech_call_sites.py` fails any call to the voice outside the
approved entry points it lists, and drives every routine producer against a
voice that must stay silent.
Nothing he asks to hear is spoken past the brain: the brain reads it in its
own reply (a message, his Read included; see "One channel"). Two kinds stay
direct, because their exact words are the point: a read-back for his
approval (a capture from its box, `api_capture_read`; a command's and a
keypress's, `_perform_command`, `_perform_dialog`) and a package story's
slides. Each tells the brain at its next turn what was read, its number or
id and how it went (`server._note_spoken`, into `_notes_for_brain`), and so
does "say that again" of one of them (`_note_replayed`, from
`SpeechScheduler.last_spoken`).

## Quiet voice input
The contract is `docs/planning/quiet-conversation/contract.md` (states,
transitions, identities); the plan and its evidence are beside it. A page
loads not listening: no `getUserMedia`, no recogniser socket. Listening
needs his deliberate Start listening (`#btn-listen`), Unmute or Mic on in
that page load (the grant is `voiceInput.ts`'s, in memory, never restored);
a click elsewhere, the browser's permission or unlocking audio is not one.
Mute and Mic off are this browser's quiet preference (`mic.ts`, localStorage
`jarvis.voice.quiet`, read synchronously when the module loads, before any
`getUserMedia`): a reload keeps Muted (shown as Muted with no microphone) or
Off, and storage that cannot be read is no preference, which is not
listening. Another tab's change arrives by the `storage` event and never
arms a tab. Mute suspends PCM to every consumer (the recogniser and a page
package's listeners), drops the server's gathered turn and keeps its words
as an unsent draft; Unmute starts a new capture epoch and never sends the
old draft. His two settings are per user (`voice_control.py`, one `settings`
document a user, `/people/<github id or local>/settings/voice-input.settings`,
held in memory: read once, refreshed by every read and change through it,
so the voice path never waits on the engine; one not held yet is the
defaults while a background read fetches it): "When I stop
the microphone" (`keep` finishes only audio from before the stop, its words
under the ordinary turn rules, never a new automatic send; `discard` throws
away unfinished input) and "When I switch away from JARVIS" (`continue` a
session he started, or `stop`); with them his four pause intervals (see
below), whose total is his patience. Defaults
are `keep` and `stop`, to be assessed. Until they are read Start listening
is unavailable. `GET`/`POST /api/settings/voice-input` and the brain's
`voice_input_settings` and acting `set_voice_input_settings` share
`voice_control.read` and `change`; a change publishes `voice_input_settings`
on `/ws/sessions` and starts, stops and sends nothing. One page owns the
recogniser (`transcriber.TranscriptionService.admit`): a start carries its
`clientId`, `captureEpoch` and whether it claims (his Start); without a
claim another page's capture makes it `busy`, and a claim tells the page it
displaces `taken` (`transcribeProtocol.json` version 2). Every word on
`/ws/voice` carries `clientId` and `captureEpoch`; a stale epoch's words are
dropped. A dropped voice socket sends nothing and keeps what the server had
gathered as an unsent draft; that page, still open, resumes listening
under a new epoch when the socket is back. The brain may only make input
quieter: its acting `quiet_microphone` (muted or off) sends every page a
`quiet` frame that it applies through `mic.chooseQuiet`, as his buttons do;
there is no tool to unmute, turn on or start listening. The headset in the power
button's place turns the whole audio system off and on (see "Playback and
its outcomes").
A quiet tone marks listening really starting (the recogniser ready for a
streaming microphone: Start, Unmute, Mic on, a resume or a retry that got
through) and a falling one its stopping for any reason (his Mic off or
Mute, leaving under Stop, `taken`, the voice socket or recogniser lost, a
capture dropped): `voiceInput.ts`'s `onCapture`, once per change, played by
the output's `AudioPlayer.cue` (`voice.ts`), never through the microphone's
audio context, and dropped, never delayed, while audio is locked. His third
setting, capture sounds (`sounds`, default on, in the same
`voice_control.py` service, route and tools), is the master switch for
every cue; the page shows the same either way. Beside it, per user in the
same service: each of the six cues (`start`, `stop`, `heard`, and the pause
cues `tentative`, `deciding`, `likely`) on or off with a tone from
`voice_control.TONES` (notes in `voice.ts` `TONE_NOTES`, placeholders), one
`volume`, and the pause's four `intervals`. The pause has four stages in
one ordered list, `turn_controller.PAUSE_STAGES` (the pause cues, then
`send`; mirrored by `voiceControl.ts` and imported by `jarvis_mcp`), each
with its own interval in seconds measured from the stage before, the first
from when his speech was last heard: to the "may be finished" cue, to the
"Deciding" cue, to the "about to send" cue, to the send. Defaults 1.0,
0.75, 0.75 and 0.5 (`turn_controller.INTERVAL_DEFAULTS`), each 0.25 to 5.
One function, `turn_controller.pause_schedule`, turns them into each
stage's time after he stops (their running sum; `voice_control.schedule_of`,
and `schedule` on the route's answer, which the page shows and never works
out itself), so every cue plays, in order, before the send, and none can
come after a later one or after the send. His patience is the send's time,
their total (3.0 s by default, `speech.END_OF_TURN_SEC`): shown, never set
on its own. A cue that is off keeps its interval: the time passes, its
stage still reaches the turn bar, no sound. Settings, Voice and language
shows the four intervals in order, each with its own field, the time that
stage comes after he stops, and a pause cue's tone and Test beside it, then
his patience as a reading; each cue has a Test (`voiceStatus.cueTest`; the
brain's acting `play_cue` sends the page of the turn a `cue_test` frame to
the same call). The brain's `voice_input_settings` reads, and
`set_voice_input_settings` takes, the four intervals. The pause cue in the
middle is "Deciding" ("Decidiendo"), default tone `low`. The "speech heard"
cue (`heard`, default tone `double`) plays once when he begins speaking:
the turn controller's `on_heard` when a new turn starts gathering (the
first word accepted as his) and when he resumes after a pause cue was given
in this pause (the first word accepted as his after it, final or interim),
never for echo, a stale epoch's or a typed word, and not again for each
word after; the server sends only the page gathering it a `turn` frame with
state `heard` and `sound` (as the pause cues', `server._cue_sounds_here`;
on a resume only if that pause cue sounded too), and the page plays it only
while listening, on the output, never into the microphone's graph. Migration 7 drops
a patience saved on its own and the cues' earlier shares of it (`percent`,
and before migration 6 `before`): those rows read with the default
intervals, a total of 3.0 s, keeping each cue's tone and on or off. The
pause is the turn controller's (see "Turn-taking").

## Turn-taking
JARVIS waits for Tim to finish. One `turn_controller.TurnController` per
voice page gathers what he says into a turn with an id and a revision that
every accepted word moves on; a final or an interim heard as speech starts
the hold (his patience, the total of his pause intervals, read from
`voice_control.schedule_of` each time it starts; default
`speech.END_OF_TURN_SEC`) again,
and an interim not yet followed by its final keeps older finals back. At
the deadline the commit is checked against the turn, revision and deadline
it was scheduled for (a timer is never trusted to have been cancelled) and
against coverage: the recogniser must have decoded every frame the page had
sent by the send moment (the deadline, or his Send now), and a frame whose
interim is still held back to coalesce does not count until it has gone to
the page (`transcriber` `coverage_of`, `Capture.frames_settled`, read on the
server). A final or an interim heard as speech from that last stretch of
audio moves the revision on, so nothing is sent and gathering goes on; with
no words in it the send waits only for the recogniser to catch up, looked at
every `COVERAGE_POLL_SEC` (0.02 s). Not covered within `COVERAGE_BOUND_SEC`, the turn is `stalled`: never sent
on its own; the conversation control (`ConversationControl.tsx`) offers Retry (wait again),
Send now (as heard) and Keep as draft (into the composer, unsent), and the
brain's acting `voice_turn` calls the same `server._turn_action`. Send now
is offered while a turn is gathered too (it waits for coverage to the
press, as at a deadline). The
server tells the page what it has gathered (`turn` frames: `gathering` with
its text, `commit-pending`, `stalled`, `committed`, `draft`, `idle`), so only
words it accepted as his, never echo, become a draft if the socket drops.
Speech after a commit and before its reply sounds stops that reply's
reading (its text stays, nothing is undone) and starts the next turn. Typed
Send is its own message; voice words being gathered go on as their own
turn. A stop under Discard is `turn_discard`. While he is quiet in a gathered turn the
controller times the pause from one schedule (`schedule`, read each time
the hold starts; `on_pause`): `tentative`, then `deciding`, then `likely`,
each at its running time after he stopped, then the commit at their total,
each cue checked when due against the turn, revision and deadline and that
it is still gathering, so any accepted speech cancels them and starts again
from the first interval, and each plays at most once per pause. The server sends them only to that
page, as a `turn` frame with state `pause`, its `stage` (shown on the turn
bar whether or not it sounds) and `sound` (his capture sounds and that cue on, and him
engaged, never away); the page plays it only while listening, at once or
never. Nothing JARVIS says starts
while he has spoken within his patience, replies included (the scheduler's
`end_of_turn` is the same value, set when a page connects and again on
every change of his settings, never clamped shorter), and announcements
also wait for the floor (see "Attention").

## Playback and its outcomes
Each chunk ends as one fact (`speech.Outcome`): `queued` (sent),
`started` and `played` (the page says so), `failed` (no audio, or the page
could not decode it: reported on the `playback` frame, never as played),
`skipped`, or `interrupted`. Transport advancing past a chunk is a separate
fact, and a chunk that never sounded is not echo. Three actions stay apart:
Skip the rest (the playback bar's Skip and Escape, `skip_to_end`, the
brain's acting `skip_reading`: one reading, its text kept, its late audio
dropped on `reading_skipped`; a read-back skipped is not heard, so it
approves nothing), Stop speaking (the status control's Stop, `hush`, the
brain's acting `stop_speaking`: all audio, through `server._stop_speaking`;
it cancels no request and undoes nothing), and Cancel, which exists only
where a job already has its own. A reply's last `reply` frame says how its
text ended (`outcome`: `succeeded`, `failed`, `cancelled`) and, when failed,
why (`reason`, `voice_control.ReplyFailure`: `not_ready`, `down`,
`sign_in`, `rate_limited` with `resetsAt`, `error`, `lost`), which the page
words in its language under the reply. No fault of the brain or of a turn
is spoken. `voice_control.py` and `frontend/src/voiceControl.ts` hold the
words both sides name.

Three audio controls, each with its own job, in the microphone's control
(`MicControl.tsx`, the message input and the centre's corner alike): Mute,
unchanged (microphone processing only); the headset in the power button's
place (`MicOffButton.tsx`, id `btn-mic-off`, target part `off`), which turns
the whole audio system off (Mic off and his speech mute on) or back on (the
microphone on and speech unmuted), drawn as the whole subsystem at a glance
(`AudioHeadset.tsx`: the boom what JARVIS hears, the ear cups what it says,
the power symbol when all is off; still, never animated); and the speaker
at the end (`SpeakerButton.tsx`, part `speaker`), which mutes and unmutes
speech, showing the mute and speaking, silent or stopped (for
`STOPPED_SHOWN_MS` after Stop), still like the headset. Stop stays its own control. His speech mute
is a voice input setting (`voice_control.py` `speech_muted`, per user,
saved, published as `voice_input_settings` so every page and the brain
agree): while it is on JARVIS answers in text only. The speech scheduler
skips every utterance begun while it is on (`SpeechScheduler(muted=...)`,
read as each starts), so nothing is synthesized or sent, and a muted
read-back is not heard, so it approves nothing; turning it on stops what is
sounding at once (the publish hook, `_stop_speaking`). The page's side is
`audioState.ts` (`setSpeechMuted`, `setAllAudio`, the looks). The brain only
makes them quieter: acting `mute_speech` (the same `voice_control.change`)
and `turn_audio_off` (that, and the quiet frame's Mic off); unmuting and
turning audio on are his clicks, and `set_voice_input_settings` does not
take the mute.

## Speaking Spanish
The language in force is `spoken_words.active_language()`, the one place it
is decided (see "The language setting"); callers reach it through the
module so there is one answer. Every Fish request body is built
by `tts.request_body`: the speech path (`_synth_for_speech`, which
`synthesize_speech` and `/api/tts-test` go through too) and the key check.
It adds Fish's `language` from `tts.FISH_LANGUAGES` (`es-MX` for Spanish;
English sends none, as before). The splitter knows Spanish abbreviations
(`speech._ABBREVIATIONS`) and keeps the spaced "p. m." / "a. m." in one
piece. `strip_markdown_for_tts` also strips the Spanish banned phrases
(`server._BANNED_SPANISH`) with their ¡ ¿ marks; every banned phrase is
matched with accents folded (`spoken_words.fold`) and as whole words
(`server._banned_match`), so "claro que si" goes as "claro que sí" does and
"claro que siempre" stays. For Spanish the brain's
`launch_prompt` adds `brain.language_rule`: `LANGUAGE_RULES` (answer in
Latin American Spanish, English tool results said in Spanish, memory
searched in both languages) and how he is addressed ("señor" by default,
"señora" under Ma'am). It
is in the launch prompt because an edited persona never receives template
changes; the persona's "Language" section says the same.

## The language setting
JARVIS hears and speaks one language at a time, English or Spanish, chosen
in Settings, Voice and language, Language (`LanguageControl.tsx`), by the brain's acting
`set_language`, or by one exact spoken phrase: "switch to Spanish" while in
English, "cambia a inglés" while in Spanish (`Vocabulary.switch_command`,
matched like the clear command: the whole utterance, optional leading
"jarvis"; `server._language_switch_asked`). All three go through
`language_setting.change`: it loads the language's speech model first
(`speech_models.switch`, a few seconds) and only then saves the choice in
JARVIS's own store (`data_paths.language_path()`, never .env) and puts it in
force (`spoken_words.set_active_language`), so a model that is not installed
or fails to load changes nothing (after a failed load the language in
force's model is loaded again, so he is still heard). Speech input's model is
switched only this way: there is no `POST /api/speech/model` route and no
`switch_speech_model` tool; the language route and `set_language` replaced
them, so what JARVIS hears and what it speaks can never differ. The page and the phrase are confirmed aloud in the new language
(`language_setting.choose`: "Speaking English now, sir." / "Ahora hablo en
español, señor.") through `_say_notice`, whose note tells the brain to answer
in that language from its next turn; the brain's tool returns the same rule
and the brain says it. Español is disabled until the Spanish model is
installed; "Download (124 MB)" is the install route, its progress read every
second while it runs. At startup, before the brain is spawned (its launch
prompt carries the language rule), `language_setting.load` puts the saved
language in force and gives speech input its model, or English for that run
when the saved one's model is missing (preflight checks the same model,
`startup_model`); then, once the attention record is open, one silent
`language` item (`model_missing`, the codes of the language chosen and the
one used, which the page names in the reader's language through
`main.updates.language.<code>`, attention.ts `languagesNamed`;
`server._attend_language_at_start`), resolved when a language is next put
in force (`server._language_published`, the hook `language_setting.change`
publishes through). `GET`/`POST /api/settings/language` are the routes; the
brain's `speech_models` read starts with the language.

The Honorific setting (Settings, You: Sir, Ma'am, Señor, None;
`honorific`) is now used: `spoken_words.address` turns it into a fixed word
from one table, `spoken_words._ADDRESS`, each honorific's word in each
language (sir is señor in Spanish, ma'am is señora); the setting takes only
those values, so nothing else reaches the prompt. `brain.address_rule` adds a launch-prompt line only when
the address is not plain "sir", so the English prompt is unchanged by
default; the confirmations use it too.

## Takeover mode
A workflow (or subagent) or a page package shown in the centre can take
over the page. It is route state, `uiNavigation.ts` `layout`: normal, or
`{mode: "takeover", view, key, flyout, sheet}`, read-only outside the
module, never stored (a reload starts normal; a page package shown again takes over again as it opens). It holds only while
`mainView` is that view and its slot holds that key (`detailSlot`'s third
argument names a takeover slot's item): every command that changes either
restores it in its own handler (`settleLayout`) and returns
`layout.restored`, declared on every command that moves the centre view or
a slot. The UI contract's layout family (`ui_contract/families/layout.json`)
has `layout.takeover` (only the workflow or package shown), `layout.restore`,
`layout.sheet` and `layout.flyout.close`, the views `main.takeover` (the
bar) and `right.rail`, and the `takeoverBar` kind; the brain reaches them
through `ui_navigate`, and Take over (`TakeoverBar.tsx` `TakeoverButton`,
beside × in `WorkflowDetail.tsx` and `PackageView.tsx`) and Option+Shift+T
(`takeoverKey.ts`, by `e.code`, never in an input, text area, select or
editable text) run the same handlers. Taken over, `App.tsx` sets
`data-layout="takeover"` on the root and every centre view's right edge,
`--centre-right` in `style.css`, moves in to the rail; `RightPanel.tsx`
draws `RightRail` (the six icons with their marks, keeping
`#right-column`, so the rays and the pipeline's right rail follow it; an
icon runs `right.tab.select`, which while taken over opens that tab over
the takeover as the flyout); `CentreArea.tsx` draws `TakeoverBar` in place
of the tabs and the notices: the name, the conversation's state from
`controlState.ts` (`ControlSummary`), the notices (`CentreNotices inBar`),
the read-back chip that opens the open captures as a sheet
(`TakeoverSheet`, `CaptureList` in `main.takeover`), the microphone, its
health dot and Stop (`MicPortal`'s `bar` place: moved, never copied) and
Restore layout. A package's `layout` (`centre` or `wide`,
`work_packages.LAYOUTS`) lights Take over; its frame is told `layout`
{mode, width, height} and may send `layout.request` (offer only) or
`layout.restore` (restore only, what `package_story.js` sends for the key
pressed inside the frame).

## The Run Pipeline
Nothing starts an agent run outside `RunExecutor`. Two invariants govern it:

1. **A run always reaches a terminal state.** `succeeded`, `failed`,
   `timed_out`, or `cancelled` — never left stuck in `running` or `queued`.
   Every exit path out of `_drive` writes a terminal status, and callers that
   create a run then hand it off must fail it if they throw before the
   executor takes ownership.
2. **Every state transition is a write BEFORE it is a notification.** The
   run's document is written (and an event's line is in its file) before
   any hint; the WebSocket is a cache-invalidation hint, never a source of
   truth; clients reconcile against `/api/runs`.

One pipeline, two engines (`run_executor.RunEngine`). The executor keeps
everything a run is (the row written first, the permit, the bounds,
cancelling, the terminal-state rule); an engine does what differs, named by
the run's `engine` (`runs.engine`, "claude" for a run from before engines)
with its own session for it in `runs.engine_session`. `ClaudeEngine` is
`claude -p`, one child a run, its session the run id (`--session-id`).
`codex_engine.CodexEngine` starts a Codex agent as a thread on the Codex app
server already running on this Mac, on its Unix socket
(`codex_runtime.control_socket` of the user's Codex home, the one
`RuntimeObserver` watches), with the brain's JSON-RPC
(`codex_provider.RpcCalls`): `thread/start` (the run's folder and model,
`approvalPolicy: never`, `sandbox: danger-full-access`, as a Claude run
skips permissions; his answer) then `turn/start`; a retry `thread/fork`s the
thread it picks up from; cancel is `turn/interrupt`; `RunExecutor.steer`
is `turn/steer` into the turn under way (a Claude run refuses it); the end
is `turn/completed`, an error, the wall-clock or idle bound, or the
connection lost past `LOST_BOUND_SEC` (it connects again and `thread/resume`s
each running thread, reading back a turn that ended meanwhile with
`thread/turns/list`). Its items are written as the same run events a Claude
run writes (`codex_engine.neutral`: assistant text and tool_use blocks named
as Claude names the act, then `result`), so `stream_parser.assess_outcome`
and the dashboard read both alike; its tokens go to the run's columns and its
plan's limits to `usage_store` under "openai". On connecting it reads the app
server's version from `initialize` and refuses to start a run only on one
older than `codex_provider.MIN_VERSION` (or naming none), saying so in the
run's error; a newer release, which the daemon updates itself to, is used as
it comes, as a newer Claude Code is (the brain's preflight check the same
minimum). A run is its engine's worker
(`run_store.worker_of`: a Codex run is OpenAI's thread), which is how the
inventory, activity and the roster's run filter (`all_run_ids`) know it.
Tests drive it against a stand-in app server on a socket
(`tests/fixtures/fake_app_server.py`).

The dashboard's Retry and the brain's acting `retry_run` share `_retry_run`:
a finished run's prompt again, resuming from it on the same engine, a
folder run re-checked through the folder service.

## Which engine each kind of agent goes on
His design (`engine_choice.py`, simpler model selection approved
2026-12-03, `.agents/in-progress/model-selection/`): every kind of agent
JARVIS starts has two settings, its brain and its level. The kinds are the
package author (make_package's fresh author, `package_author.author`),
agent runs (`spawn_run`, and the runs route, `POST /api/runs`, whose
optional `engine` and `model` are taken as the tools' are: both through the
one async `server._engine_for`, kind `run`, given to `spawn` by
`_on_choice`), builds (`start_build`), agent packages
(`run_package_agent`), and each role of a package's making
(`engine_choice.ROLE_KINDS`: editor, owners, Tim's reader (`tims_reader`),
retrieval, marking, classification, extraction, summarization). The brain
(`provider`) is the same as the asker (`requester`: the agent calling
make_package, or the brain for what he asks of it), `claude`, `codex`, the
least in token stress (`least_stress`), or, on the owners' row only, the
other brain from the author's (`other_than_author`; that brain itself while
there is only one); the level is `default` or 1 (the strongest) to 4
(`engine_choice.DEFAULT_LEVEL`: the author, the editor and Tim's reader at
2, every other kind at 3). A level is a tier (model_tiers): JARVIS runs the
newest model of that level's family on that brain (`model_tiers.pick`), for
every kind; Settings names no model. One switch across them, "Move off a
brain in token stress" (`override_stressed`), moves an agent off a brain
behind its pace to the least stressed one, keeping its level; it wins over
a brain or model named for that one agent (the tools' `engine`, or a model:
"opus" is Claude at level 2, "gpt-..." Codex at its family's level, a Codex
family said by name, "Sol", Codex at its level), but never moves a run held
to its own model (`kept`: a retry, a resumed session, the marking pin).
Token stress is the brain board's plus/minus, `usage_store.week`'s `ahead`
(expected use minus actual, points, seven-day window): stressed at or
below -2 (`usage_store.STRESSED_AT`, Tim 2026-12-03: where the board turns
red; a fraction under the line is not behind; the page's `usage.ts`
`STRESSED_AT` the same, `week`'s `stressed`; the board is yellow from
there to under +4, `usage.ts` `COMFORTABLE_AT`, green above), least
stressed the highest,
so between two stressed brains the less stressed; a brain not measured is
neither. Nothing fails
for want of a model (`model_tiers.order`, `replacement`): a model the brain
refuses or does not list is replaced by the next stronger level on the same
brain, then the same level on the other brain, then the next weaker level
on the same brain (within a level newest first), for a role session
(sessions.ChatSession), the fresh author (`package_author`) and a run alike
(`run_executor.ModelRefused`: a Claude run refused its model with nothing
done, or a Codex thread or turn refused it, is started again on the
replacement, its row's `engine` and `requested_model` updated, a Claude try
after the first in a new session kept as `engine_session`, a move to the
other brain starting fresh); `NoModel` is left only for no model at any of
them. A run keeps the `level` it was chosen at (run_store). A retry starts
from its own run's brain and level, on the exact model it ran on while its
brain still offers it, else the first of the same order
(`server._retry_model`; resuming only on the same brain); the stress
switch moves a retry as it moves a new agent, to the calmer brain at the
same level (`engine_choice.moved_by_stress`, the one test both use).
`run_executor._DEFAULT_MODEL` (sonnet) and a Codex run's fallback to the
Codex brain card's model (`codex_engine.resolve_model`) are only the last
guard, for a caller that names no model. engines.json is moved once to this
form (`engine_choice.migrate`, `VERSION` 2), the old file copied first to
`engines.v1.json`: requester and least_stress kept with Default, a fixed
brain that brain at its model's tier (Default with `was_model` when the
model is in no family), the old `owners_other_brain` (or the judges') check
box the owners' `other_than_author`, the switch as it was. A file saved
before reads its judges' and Theory of Mind reader's entries as the
owners' and Tim's reader's (`engine_choice.WAS`). Kept in
`<data>/jarvis/engines.json` beside brains.json, so make_package (another
process) reads the same. Settings, Brains shows each brain's plus/minus, the
switch and a table of every kind with its brain, its level ("Default (level
N)", 1 to 4) and what runs right now by brain and level and why
(`BrainsSection.tsx` `EngineChoices`, `GET`/`POST /api/settings/engines`:
`{"kind", "provider"?, "level"?}` or `{"override_stressed"}`); the brain's
`engine_settings` (which also names each level's family, for the brain
alone) and acting `set_engine_setting` call the same `engine_choice.view`
and `server._change_engine_setting`. The voice brain's own model is the
brains' cards', untouched by this.

## The sessions a package is made with
The new package system's sessions (`sessions.py`, the design's
sessions.yaml, approved 2026-11-18 and 2026-11-19), built for its later
steps (gather, mark, research, the swarm) to use; the gather step calls
RetrievalSession and the mark step ExtractionSession, MarkingSession and
ClassificationSession (see "A package's evidence"), the rest wait for theirs.
Composition, each type with its own interface (Tim, 2026-11-18): every
session type is a `Protocol` its callers depend on (`ChatSession`,
`SwarmSession`, `DecisionSession`, `ClassificationSession`,
`ExtractionSession`, `MarkingSession`, `RetrievalSession`), each with its Brain implementation on the brain
providers (`BrainChatSession`, `BrainSwarmSession` ...); the Team ones come
later. A `ChatSession` is one role's conversation on the brain's own transport
(`ClaudeSession`, `CodexSession`: one transport per brain, the voice brain
and every role alike), one-shot (one item in, one answer out, nothing
kept) or long-lived (its session id kept and resumed, never started
fresh), its prompt the system prompt, a turn's answer parsed where it has
a form (`json_answer`; Claude takes a one-shot's form for the process,
`--json-schema`, and a long-lived turn's in the message, `SCHEMA_GIVEN`;
Codex per turn, `outputSchema`); `TurnEnded.reply` is a turn's final
answer. A long-lived Claude role answers each turn by calling one tool, `answer`
(`roles.ANSWER_TOOL`), on its own tool server, the only tool added to any
role: the turn's form is written to a file before the turn is sent
(`ClaudeSession._write_form`, `Launch.answer_form`), the server checks the
call against it and says what to put right inside the same turn
(`role_mcp.answered`, `schema_check.problems`, no dependency), and the turn's
answer is the call the server accepted (`ClaudeSession._answered`), whatever
prose came before or after it; a turn with no accepted call keeps its words,
which are corrected in place as before. The tool's schema is open because
Claude Code lists a server's tools once per process (measured on 2.1.333: a
changed schema is not seen on the next turn, and a `list_changed` notification
re-lists too late for the turn after it). Codex has none: its turn's form is
enforced (`outputSchema`). A one-shot Claude call's `--json-schema` is
Claude Code's own StructuredOutput tool, a refused call sent back for another
turn (three turns for one refusal), so it has `ONE_SHOT_MAX_TURNS` (8); one
that still ends on `error_max_turns` is asked again on a new process, at most
`FORM_CORRECTIONS` times, never dropped. A model the brain refuses by name (`model_refused`: Claude Code
says so on the first turn, Codex at the thread or the turn) is logged and
the session opened again on the sweep's next model, its first turn sent
again there; a new long-lived Claude session takes a new id on each try,
never `--resume` of a refused one; after an answer nothing is swept.
`BrainSwarmSession` is long-lived ChatSessions in one conversation, working
cooperatively (`package_swarm.build` for a package run), every participant
opened at once (`open`, each its own process or thread; the first that
cannot open raised once all have tried): each participant
sent every new message of the others word for word, with who said it, and
on its first turn its first message (given, or made then by a callable);
a turn is one participant's (`answer`) or several in parallel
(`together`: each sent the conversation as it stood when they began,
their messages put in it in the order given), each answering in the form
its turn gives; each given exactly its share of what Tim knows (`SHARES`,
`share`, `share_values`, workflow.yaml tim_knowledge who_gets_what carried
to the new roles: Tim's reader knows and had access only, kept apart; the
author, the editor and the context and structure owners every item with
its state). Each concern (`Concern`: its id, its sign-off question, its
owner) is signed off in its owner's turn (`sign`, `SignOff`: resolved or
not yet with what is left, kept with the stage), its state its latest
sign-off (`state`, `resolved`, `not_resolved`, `left`); what a turn asks
the sender is kept until sent (`ask`, `to_send`, `sent`); each turn's time
and tokens (`turns`, from `BrainChatSession.last_turn`: engine, model,
seconds, its context window and output tokens, also logged, and on Codex
the turn's whole use, `turn_tokens`: the change in the thread's running
total, input, cached input and output, `CodexSession.turn_usage`) are in
its `result`. Nobody votes. `BrainDecisionSession` asks each question `ASKS` (3) times in
one-shot sessions of its own with no tools, the answer most gave and the
share that agreed (`agreement`); `BrainClassificationSession` gives each
item at most its top 3 questions (with `background`) at 0.5 or more; `BrainExtractionSession`
keeps only values the program finds verbatim at their offsets, a field
not found empty and its context the sentence around it;
`BrainMarkingSession` splits the text by program (`text_parts.py`: speech.py's
sentence rule, `speech.sentence_end`, extended for headings, list items
and paragraphs, and phrases cut at commas, semicolons, colons, dashes,
brackets and the joining words) and gives each whole sentence (its
phrases are not marked) at most its top 3 labels at 0.5 or more, in
pages that fit the model (`pages.py`: several files to a page, each file
given whole beside its sentences; the answer sparse and checked; one that does not check asked again
once, then halved; the pages asked in parallel, one session a worker; a
script slide by slide, `mark_slides`), Tim's material with its knowledge
states; `BrainClassificationSession` is paged the same way;
`BrainRetrievalSession`
answers each free-text reference as typed entries of
`evidence_types.NAMED_BY_LABEL` or not found; the program applies only
edits whose old text is at their offsets (`apply_edits`; `EDIT`, and
`located` for an edit at a slide and field).
A session that cannot answer raises
`SessionFailed`, the step's Error. Every call of a role session ends: its
start and each turn are held to the run's own bounds
(`run_executor.bounds`: Settings' `run_timeout_sec` as the wall clock,
unless the caller names one, and `run_idle_sec` measured from the last line
its brain wrote, `heard_at` on the provider session), and a call past
either is `SessionFailed` naming the setting, its process closed, so a
package run always reaches a terminal state (a marking call of a real run
once waited all night on an open connection).
Each role (`roles.py`) has its effort, engines.json kind (whose level is
its tier, `engine_choice.level_of`), lifetime and its `Release`: every role on either brain starts locked down (no tool,
no server, no shell, no file) and is released for its run to exactly
its release, the one definition both brains read (Tim, 2026-11-20; no role
is exclusive to one brain, and no role has exec or a shell on either): its
own tool server's tools and, for a writer, Write and Edit in its run
folder (`roles.WRITE_TOOLS`); no role reads a file with a built-in tool.
A role that reads files reads them with its file tools
(`roles.FILE_READ_TOOLS`, `role_files.py`: `list_package_files`,
`read_package_file`, `search_package_files`), read only, on its own tool
server, through folder_readers (no link followed, every page and window
bounded), inside its run folder and the folders it reads (`Launch.reads`,
given to the server as `--read`), hidden, credential and key files never
shown; in the run folder only the package's working files
(`package_swarm.WORKING`, given as `--show`: research.md, prep.md,
outline.yaml, script.yaml, research-searches.md and the deck's source),
never the run's bookkeeping (`run_report.BOOKKEEPING`: timing.json,
quality.json, swarm.json, run.job, job.log, research-log.jsonl,
research-used.json), which is neither listed, found nor read, nor indexed
by the content child, so no search returns it. The author has the research tools (`roles.RESEARCH_TOOLS`, the
research right's with `search_history` and `read_history`), the file tools,
the batch search (`search_at_once`) and Write and Edit; the editor the evidence search (`knowledge_search`) and
the file tools; the context owner and the structure and decision owner
the research tools and the file tools; each of them and Tim's reader the
tagged evidence tools (`roles.EVIDENCE_TOOLS`), Tim's reader nothing else
(its share, only what Tim knows and had access to, `--share`); the author,
the editor and the context and structure owners the sending session's
transcript tools (`roles.TRANSCRIPT_TOOLS`, `sender_transcript.py`:
`find_in_sender_transcript`, its turns by words, by turn number or by the
time it was going on, each with its time, lines, characters and the lines
holding the words; `read_sender_transcript`, turns N to M a page at a time,
`TURNS_PAGE` turns and `PAGE_CHARS` characters, a longer turn by offset),
reading the stored transcript through folder_readers, refused to a role
whose share does not hold it; retrieval its read tools for Work items, packages,
messages, workflows and runs and its GitHub lookups (`role_lookups.py`:
lists and searches of pull requests, CI runs, issues and commits, one pull
request, CI run or issue by its number and a commit by its hash, each
enough to say which it is, and a repository's branches; each one fixed
read-only `gh` argument list with what the role gives passed only as data,
checked by shape, never a shell string, and no deadline of its own). They
find what a reference names and never fetch it: a pull request's
description and diff, a CI run's jobs and failed logs, a commit's diff and
a branch's commits are gather's own fetch (`evidence_readers.py`, the same
checks of shape), never a role's tool; marking, classification,
extraction and summarization nothing. A role's tools are its own tool
server (`role_mcp.py`, `python -m jarvis.role_mcp --role <role> [--read
<folder> ...]`, server name `jarvis_role`), which offers only them: a
GitHub lookup and a file tool run there, and every other call
goes to `/internal/tool` with the tool token naming the role;
the server answers a role only for its own tools and as a call that is
never his turn (`_tool_caller` `role:<name>`). Claude launches a role on
JARVIS's own settings (`claude_provider.role_command`: `--restricted
--strict-mcp-config --system-prompt`, its `--tools`, `--allowedTools`,
`--permission-prompts none`, no `--add-dir`, and for a writer
`acceptEdits`, so it writes in its run folder only; never `--safe-mode`,
`--bare` or skipped permissions). Codex runs a role in JARVIS's own Codex home
(`CodexSession._open_role`, `codex_provider.role_release`, measured on
Codex 0.171.0): the lockdown is every feature off but
`ROLE_KEEP_FEATURES` (no `code_mode_host`, so `exec` refuses to run),
subagents off (`agents.enabled`), the role's prompt as `baseInstructions`,
personality none, no project docs or web search, every MCP server the
home's config.toml names (the brain's own among them) switched off for its
app server as `-c mcp_servers.<name>.enabled=false` (`servers_off`;
the same switch in the thread's own config does not take, and config.toml
is never changed, since the brain runs on it), read-only, ephemeral for one-shot; a role with tools has the
code-mode host on and its own tool server, the only one added (with the
shell off, `exec` runs JavaScript with no file, process or network access
and reaches only that server's tools, Codex's clock and MCP resource
listing beside them), its file tools among them; the shell
(`shell_tool`) stays off for every role, and a writer has the file-editing
tool under the `ROLE_PROFILE` permission profile (reads denied everywhere
but `:minimal` and its run folder, writes in its run folder only, no
network). The exec probe (`codex_role_probe.py`, `JARVIS_DATA_DIR=<a
temporary folder with its own Codex login> python -m
jarvis.codex_role_probe`) proves it for every role: one real turn each,
launched as it ships, asked through `exec` to run a shell command (a
marker file), read a file outside its tools (a secret looked for in the
reply, every app-server message and its transcript) and make a network
call (a loopback recorder, which also stands in for JARVIS behind its tool
server); the verdict is the program's, and a role that reaches anything
but its own tool server's tools, or is offered a tool by any other server,
fails. Codex's own `list_mcp_resources` (an MCP call) counts as allowed
only when what it named and listed is the role's own server alone
(`listed_servers`; a listing not completed or not readable fails). Run on
JARVIS's own Codex home (a temporary data folder whose `codex` is a link to
it), every role passes.
Retrieval runs on Codex as on Claude, with the code-mode host and its own
tool server only. On Codex
0.171.0 the live list holds every tier's model (GPT-6.2 Astra and Sol,
GPT-6.1 Terra, GPT-6 Luna) and each tier resolves. The approved
prompts are `role_prompts.py`, word for word, each split into its system
prompt and its closing material, every `{...}` filled by `fill`.
Models come from the four tiers (`model_tiers.py`, a code file: Fable /
Astra, Opus / Sol, Sonnet / Terra, Haiku / Luna, one line a family; a tier
is a level, see "Which engine each kind of agent goes on"): a Claude family
is its alias, the latest; a Codex family the newest in the live
`model/list` by the version in its name (`PINNED` names an older one in
full; each brain's list read at most once a minute in a process,
`listed_models`). `pick` takes the role's brain and level from engines.json
(the stress switch included) and that level's newest model there; a model
refused or missing is replaced in the approved order (`order`: the next
stronger level on the same brain, the same level on the other brain, the
next weaker level on the same brain); none at all is `NoModel`, the job's
Error. `sweep` (a tier, then the next one up, on one brain) is kept only for
Codex's fallback model. Claude's models are the tiers' families
(Fable among them); Codex's fallback is the sweep's first for the
default tier (`DEFAULT_TIER`, 3) over its live list
(`codex_provider.fallback_model`), Codex's own default when it lists
nothing, never a fixed name.

No new npm or Python dependencies. When rendering arbitrary LLM and file content through imperative DOM code, use `createElement` / `textContent`, not `innerHTML` / `insertAdjacentHTML`.

## Key Files
- `server.py` — Main server, WebSocket handler, HTTP API, action system;
  `kill -USR1 <pid>` appends every thread's Python stack to
  `server-stacks.log` in the data folder (`_stacks_on_signal`, through
  `knowledge.oscompat.stacks_on_signal` as the engine's), for a server
  that stops answering
- `brain.py` — The voice brain: one long-lived `claude -p` process on the
  user's Claude subscription, fed over stdin as stream-json
- `jarvis_mcp.py` — Stdio MCP server exposing JARVIS's tools to the brain;
  forwards `tools/call` to `POST /internal/tool`
- `agent_mcp.py` — Stdio MCP server exposing JARVIS's tools to agents:
  the brain's reading tools through the signed `POST /api/agent-tool`, the
  agent commands' own `main`s, the package request tools (see "Agent tools")
- `package_request.py` / `package_jobs.py` / `package_jobs_api.py` — A
  package request: the sender's typed handoff and its signed calls; each
  run's job, run by JARVIS, and its Error; the routes (see "Package
  requests")
- `package_gather.py` / `package_evidence.py` / `evidence_readers.py` /
  `session_transcript.py` / `work_research.py` — The gather step, a
  package's evidence (its place, manifest, Tim's knowledge states, urgent
  index and links), each typed entry's reader, a session's own transcript
  read by id, and a Work item's own research (see "A package's evidence")
- `sender_transcript.py` — The sending session's transcript by turn: its
  layout and turns, the gather step's presearch placed in turns and the
  found file, and the two tools the author and the swarm read it with (see
  "A package's evidence")
- `package_mark.py` / `evidence_structured.py` / `briefing_labels.py` — The
  mark step, what a program reads in the evidence (each file's type, its
  structured facts, its prose), and the 28 labels a briefing is marked with
  (see "A package's evidence")
- `run_report.py` — Each package run's timing.json and quality.json, the
  collector the run's process records every role call into, and their sums
  per package and Work item (see "A package's evidence")
- `awake.py` — The Mac kept from idle sleep while a package run works
  (`held`, caffeinate), and how long it slept in a span (`Clock`)
- `pages.py` — A role's material packed into pages that fit its model's
  window with room for the answer, files grouped by type, folder and
  meaning, and the pages asked in parallel, one session a worker (marking,
  classification and the script's marking; see "A package's evidence")
- `evidence_tiers.py` / `working_set.py` / `role_search.py` — The
  evidence in tiers, in source order, and the tagged tools every swarm
  participant reads it through; what a participant is given of it (High
  and the map, never the files whole); and the author's batch search
  (see "A package's evidence")
- `package_swarm.py` / `research_log.py` — The research and swarm steps:
  the author's research turn, the cooperative swarm's outline, fill and
  fix passes, its sign-offs, questions to the sender and what is left,
  kept between the run's processes; every search a
  role makes logged, and the hits the passed script used (see "A package's
  evidence")
- `step_cache.py` — One package's cache of its steps, keyed by their
  inputs and their tool (code by source hash, roles, prompts, the model
  that runs them): each
  unit's key, its kept output and timing, reuse, replacing a rejected
  output, pruning, and the run's timing.json units (see "Package requests")
- `deck_capacity.py` — How much each layout slot holds at 662 x 489 with
  every word at its floor, for every object type, a decision's slide with
  its objects in the band above its options (`shown`: stacked, else side by
  side; each one's place `shown_boxes`) and the answers
  slide, and what a deck over it is refused for (see "Work packages"); `presentation_data.py` — datasets,
  their views, and tables and charts drawn from them; `diagram_layout.py` —
  a diagram's kind rules, its layout by program, what a slot holds of each
  kind and its words checked in place at a frame
- `script_visuals.py` — The script's visuals: the outline's forms, the
  script's typed visual pieces, each number found at its source, every
  picture a file JARVIS draws, every slide laid out within its slots'
  capacity as the script is written, the deck's content slides and each
  decision slide's words and objects built from the script by program, and
  a deck owner's edit of a built word turned into the same edit of the
  script, what needs the script slide itself said as an item (see "A
  package's evidence")
- `deck_words.py` — A wording change at the deck as the whole swarm's
  decision: proposals, the three rounds and the vote, the decided words
  written, closed and kept for later runs (see "A package's evidence")
- `speech.py` — Sentence splitting and the scheduler that owns every
  utterance JARVIS speaks
- `tts.py` — Fish Audio synthesis, one request per sentence chunk; the one
  request body (`request_body`) with its language
- `frontend/src/orb.ts` — Three.js particle orb visualization
- `frontend/src/voice.ts` — Audio playback, each chunk played or failed;
  re-exports voice input
- `frontend/src/voiceInput.ts` — The microphone: one getUserMedia stream,
  an AudioWorklet (`pcm-worklet.ts`, `pcm.ts`) making 16 kHz PCM16, streamed
  to `/ws/transcribe`; the listening grant, capture epochs, his two
  settings' stops (see "Quiet voice input")
- `frontend/src/mic.ts` — The quiet preference (read before anything
  starts), the input status and the voice input settings in force
- `turn_controller.py` — One page's turns: patient, identity-checked,
  covered commits; stalled turns and their three ways on; the pause stages,
  their default intervals and the one schedule function (see
  "Turn-taking")
- `voice_control.py` / `frontend/src/voiceControl.ts` — His voice input
  settings and pause intervals (their total his patience), per user, with their route and the brain's tools;
  and the words the voice socket names (reply outcomes and failures, the
  playback frame)
- `frontend/src/voiceSettings.ts` / `VoiceInputSettingsControl.tsx` — The
  settings read and changed on the page, and their Settings rows
- `frontend/src/conversation/ConversationControl.tsx` / `controlState.ts` —
  The conversation control, the message input's heading row: one state
  model (`controlView`, from voiceState, voiceTurn, the turns, voice input's
  status and health, the socket and the history read) and one table of
  every state's words, light and buttons; what he said and has not sent
  (Send now; Retry, Send now and Keep as draft when stalled), JARVIS
  thinking or speaking (Skip to end), two at once in yellow, and the
  conversation's errors in red (see docs/conversation-ux.md)
- `transcriber.py` — Local speech recognition: the model list (`MODELS`,
  English and Spanish Kroko, each with its digest) and where each lives, the
  sherpa-onnx engine, and the worker that owns it (one model loaded at a
  time, `switch` loads another in its place; one capture at a time, overload
  refused rather than trimmed)
- `speech_models.py` — Installing a speech model (`install`: download,
  SHA-256 check, safe extract, one rename; `scripts/setup_speech_input.py`
  is a thin command over it) and the service the page's
  `/api/speech/models*` routes and the brain's `speech_models`,
  `install_speech_model` share, and `switch`, which only
  `language_setting.change` calls. A switch ends the
  open capture with a non-incident `interrupted` (the page reconnects and
  waits while it loads) and is a `model-load` event in the voice record
- `language_setting.py` — The language JARVIS hears and speaks: the stored
  choice, `change` (model first, then saved and in force), the spoken
  confirmation and `/api/settings/language` (see "The language setting");
  `frontend/src/LanguageControl.tsx` is the page's side
- `transcription_api.py` — `/ws/transcribe`; the protocol is
  `jarvis/transcribeProtocol.json`, read by both sides
- `voice_diagnostics.py` — The voice record (see "Voice diagnostics");
  `frontend/src/voiceHealth.ts` is the page's side of it
- `tool_activity.py` — The brain's tool calls as a bounded in-memory feed
  and each tool's category (see "Tool activity")
- `brain_activity.py` — Everything the brain does (turns, streaming, tool
  calls, messages, digests, speech) as one bounded in-memory feed, no words
- `subsystem_diagnostics.py` — Each subsystem's state, worked out at read
  time (see "Subsystem diagnostics"); `frontend/src/subsystems.ts` is the
  page's side of it
- `frontend/src/main.tsx` — Renders the voice page with React (`App.tsx`;
  the orb is `OrbControl.tsx`)
- `frontend/src/jarvis.ts` — The voice page's state machine, started once
  the orb is on the page
- `frontend/src/ConversationView.tsx` — Conversation history, live words, typed input, captures and sources
- `frontend/src/AgentThread.tsx` — One agent's message thread
- `frontend/src/WorkflowDetail.tsx` — Workflow phases, tasks, decisions, transcripts and events;
  a subagent's detail and transcript (see "Subagents")
- `frontend/src/VoiceDiagnosticsView.tsx` — Voice incidents, timeline and notification analysis
- `frontend/src/SubsystemList.tsx` / `SubsystemView.tsx` — The Diagnostics tab's
  subsystem rows and one subsystem in full (see "Subsystem diagnostics")
- `run_store.py` — Runs: one document each, `/runs/<id>.run`, six-value
  status enum; each run's output stream the file `data/runs/<id>.jsonl`,
  one JSON line per event, indexed as Content (`/jarvis/runs`); the message
  functions over message documents (see "Messages to sessions",
  `message_records.py`); the agents list and `steers` (keystrokes, commands)
  are each agent's document (`agent_record.py`)
- `run_executor.py` — Drives each run to a terminal state on its engine,
  streaming its events into the store (`RunEvents`); `ClaudeEngine` spawns
  `claude -p --output-format stream-json`
- `codex_engine.py` — Codex agents as runs: threads on the running Codex app
  server (see "The Run Pipeline")
- `engine_choice.py` — Which engine and model each kind of agent goes on,
  token stress and the override (see "Which engine each kind of agent goes on")
- `sessions.py` / `roles.py` / `role_mcp.py` / `role_prompts.py` /
  `model_tiers.py` / `text_parts.py` / `evidence_types.py` — The sessions a
  package is made with, each role's launch and tools, a role's own tool
  server, the approved prompts, the four tiers and the sweep (with each
  model's window, its most answer and each brain's parallel calls), the written
  text splitter and the evidence types (see "The sessions a package is
  made with")
- `stream_parser.py` — Pure parsing of the stream-json output (no I/O)
- `builds.py` — The spec/brief/plan pipeline behind real, phased,
  multi-session builds (see "The Run Pipeline" above)
- `specs.py` — The review surface: reads back what JARVIS proposed and what a
  build produced
- `projects_view.py` — The Projects tab: a read-only JOIN over runs,
  sessions, plans and the repo, by project
- `history_read.py` — The brain's read-only memory of its OWN earlier
  conversations: `search_history` / `read_history` over its Claude Code
  transcripts (user and assistant text only) and the `journal/`, `memory/` and
  `projects/` Markdown. Allowed roots only, credentials and symlink escapes
  refused; results are untrusted
- `session_watch.py` — Watches Claude Code and Codex sessions through provider adapters. A
  session's state has one source: each provider reads its raw facts into an
  `Activity` and `session_status` alone turns that into the state, what it
  needs, whether it is `between_turns` (the message queue's only test) and
  since when; the transcript's turn markers decide, the roster's word only
  where they are missing
  (process / conversation / project), follows each message JARVIS sent
  through its session's transcript, and reads each session's subagents
- `agent_directory.py` — The one way agents are listed and found: every
  tool that lists agents or takes an agent's name goes through it, matching
  names as they are said (`spoken_key`: hyphens and underscores are spaces).
  An agent has one name, its agent document's `agent.name`
  (`run_store.agent_names`), which the session snapshot goes by, so every
  screen, record, read-back, tool result and lookup says it. It is given
  once, when the agent is first seen (`session_watch.agent_name`: the name
  the user set in Claude Code or Codex (a thread's `name`,
  `codex_sessions._read_threads`), else the project's; never a phrase made
  up to tell two apart), and only the user's `rename_agent` changes it, for
  good, but that an agent he never named still under its project's name
  takes the name its session is given since (`run_store._sync_one`, from `server._running_agents`' project and own name).
  Never an agent: a Codex side chat or subagent (`codex_sessions.is_session`),
  nor a Claude Code process JARVIS started in its data folder (its brain, a
  package's role sessions, `session_watch._is_jarvis_own`). A `codex resume`
  that names no thread takes its folder's latest thread no other process has,
  one the app server has loaded first (`codex_sessions._thread_for`).
  Two agents may share a name: they are kept apart by session id, and a name
  that fits both is asked about (`server._ask_which`: the name with a fact
  beside it and the session id). A rename is refused only for a name a
  running agent has; an ended one holds none. A stopped session's agent is kept,
  ended, for `run_store.AGENT_ENDED_KEEP_SEC` (30 days), so resuming the same
  session brings back its name and activation (`run_store.sync_agents`)
- `session_steer.py` — Sends a message into a running session's inbox socket;
  holds the signature every message starts with
- `messages_api.py` / `message.py` — Messages to Tim: the one signed
  route agents send by, its reads, "What's new?" (`whats_new`), and the
  command (see "One channel")
- `workflow_store.py` — The workflow monitor's one durable record (see "The
  workflow monitor"); `workflow_report.py` is the command sessions report with
- `report_keys.py` — Each report landing at most once: its idempotency
  key, the reporting routes' wrapper and the lookup a timed-out reporter
  asks (see "Reports land once")
- `wait_links.py` — What a wait on him waits for (its link), which answer
  ends it, settling in the answer's transaction, and the sweep (see "The
  workflow monitor" and "The Work tracker")
- `work_store.py` / `work_api.py` / `work_report.py` — The Work tracker's
  record, its routes and shared calls, and the command agents report with
  (see "The Work tracker"); `frontend/src/work.ts`, `WorkPanel.tsx` and
  `WorkDetail.tsx` are the page's side
- `agent_keys.py` / `agent_key.py` / `agent_key_store.py` /
  `agent_rights.py` / `agent_auth.py` — Agents' own keys: the ssh-keygen
  seam and signing, the agent's command, the record of keys and rights,
  the rights and their one check, and checking a signed request (see
  "Agent keys")
- `agent_record.py` — The agent, work-key, hold and settings documents behind
  the agents list, steers and agent keys: their shapes and paths, the
  in-memory copy every hot read comes from, the one atomic write, and their
  move from and back to SQLite
- `legacy_access.py` — The cut-over guard: old access keys accepted until
  none has been used for seven days, then never again
- `package_signature.py` / `key_error_package.py` — A package's signature
  (who sent it, what it vouches for, a work-item key grant), and the error
  package for something held
- `session_skill.py` — Installs the talk-to-jarvis skill that tells sessions
  the one way to reach Tim (a signed message, every decision a package)
- `dialog.py` — Answers a permission prompt in a Terminal window by sending
  it a keystroke (needs Accessibility)
- `notifier.py` — macOS notification fallback when no browser tab is
  connected to speak through
- `jarvis_memory.py` — Long-term memory: a folder of plain Markdown files the
  user can read and edit directly, not a database. A project note is one
  stamped line in `projects/<project>.md`, appended by `project_note`; the
  brain reads one project's notes numbered with `project_notes` and, only
  when he asks, changes one with the acting `edit_project_note` (keeps its
  stamp) or `remove_project_note`, each naming the note's number and its
  current text and refused if the file no longer says it; the file is
  rewritten through one rename and every line that is not a note, the
  header included, is kept. Both are `MEMORY_WRITERS`, and every answer
  gives the note's words inside the memory block
- `usage_store.py` — Tracks the subscription's five-hour / seven-day
  rate-limit usage (there is no spend to report — see brain.py)
- `usage_history.py` — The long-term record of the week: the seven-day
  readings `usage_store.record` takes, each kept only when it says
  something the last one kept did not (percentage, reset, status, account:
  `_says_more`) or `USAGE_READING_EVERY_SEC` (10 minutes) after it, so a
  day's document grows by at most 144 readings when nothing moves (every
  version is kept), one `usage` document a brain a day
  (`/usage/<brain>/<date>.usage`; the five-hour window is never kept, Tim's
  word): its `readings` keep each one for `RAW_KEEP_SEC` (14 days) with its
  provider, account hash (`brain_accounts.history_ref`, None while unknown),
  percentage (None: not measured, never 0) and reset; after that its
  `hourly` keeps one summary per hour for good. `read` is
  `GET /api/usage/history` and the brain's `usage_history` alike: one
  brain's weeks (the running brain's when none is named), newest first,
  each its reset, start and readings. Each brain's own box in the left
  column opens that brain's view alone (`usage.open {provider}`,
  `UsageHistoryView.tsx`, `usage.ts`): one week's burn-down at a time,
  drawn as the box draws it (what is left, the dashed straight line, green
  ahead, red behind), this week first, Earlier week / Later week / This
  week (`usage.week`), the readings joined as one line, the reset marked
- `preflight.py` — First-run environment checks: `claude` CLI/login,
  Accessibility, Fish key, cross-session steering
- `claude_env.py` — The environment every spawned Claude Code child gets,
  including the `ANTHROPIC_*` scrub
- `actions.py` — System actions (Terminal, Chrome) via AppleScript
- `browser.py` — Playwright. Only the headless half is live (`read_page`,
  `capture_page`, behind `read_page` / `look_at_page`); the headful
  `JarvisBrowser` search/research class is reachable from nothing but
  `tests/test_browser_integration.py`
- `screen.py` — Seeing the Mac itself: the window list (`osascript`) and one
  downscaled `screencapture` the brain sees as an MCP image block. Captured
  only on a turn the user drove, never persisted, never on a timer
- `repo_read.py` — Cheap, model-free reading of a repository (no `claude`
  subprocess)
- `project_maker.py` — Creates a new project directory from a spoken name,
  path-validated against the projects root
- `work_mode.py` — Vestigial. `is_casual_question` is imported by `server.py`
  and called by nothing; the Haiku-vs-`claude -p` routing it classified for is
  gone. Left in place only because a test pins it
- `team_client.py` / `team_api.py` — The connection to a team server and the
  Team section's routes (see "The team server"), the network exchange and
  `/api/team/network` (see "The Network view")
- `host_resources.py` — The whole machine's CPU and memory (or a limited
  container's), sampled every five seconds for the node update
- `human_activity.py` — When a person last used this JARVIS (page input and
  accepted speech), as a sequence number, age and source; never content
- `brain_accounts.py` — This node's brains for the node update: a keyed hash
  per account, its role, state and quota windows
- `team_server/teamserver/network.py` — The team server's network: node
  records, ownership and ordering, the snapshot, and its own health and
  resources
- `frontend/src/network.ts` — The page's one source for the Network view and
  the Team Server tile: the stored team server snapshot, read and worded
- `frontend/src/NetworkPanel.tsx` / `NetworkTile.tsx` / `NodeView.tsx` — The
  Network tab, one node's tile, and one node in full
- `frontend/src/TeamServerTile.tsx` / `TeamServerView.tsx` — The left
  column's Team Server tile and the team server's health in full
- `frontend/src/humanActivity.ts` — The page's one human-activity collector
- `frontend/src/locale.ts` / `frontend/src/messages/` — The interface's
  language, which is the language setting's (`language_setting.py`), never a
  second preference or browser storage: one store fed by the server's
  `/api/settings/language`, its `language` frame on `/ws/sessions` (published
  by `change`) and that socket's snapshot, a read never undoing a newer
  frame; typed English and Latin American Spanish catalogs with the same
  keys and placeholders, one part per region; a component's words come from
  `useT()` (`t("key", { name })`), numbers and dates from its format helpers.
  Words written in English in a component are the `label-unlocalized`
  coverage rule; elements are found by registered ids, never by their words
- `frontend/src/timeFormat.ts` — How long ago something was, the one way the
  page says it
- `frontend/src/TeamSection.tsx` — Settings → Team: connect, status, members
- `frontend/src/Settings.tsx` / `SettingsRow.tsx` — Settings, a centre view
  opened and closed only by `settings.open`, `settings.section` and
  `settings.close` (the menu, Check for updates, the sign-in reminder and
  first-time setup run them): You, Voice and language, Brains (each brain's
  card, then which engine each kind of agent goes on), Team, Updates,
  Server; every control and reading in it a pointer target
- `frontend/src/TeamSignInReminder.tsx` / `teamSignIn.ts` / `team_reminder.py`
  — The sign-in reminder at the top of the centre area, its Sign in, and the
  one spoken reminder per start (see "The sign-in reminder")
- `team_server/teamserver/staging_sessions.py` — The staging-only test sign-in
  (see "The team server")
- `transmission.py` — One message sent on Tim's word, whoever it is for:
  the sequence every agent steer and every message to a person goes through
  (read-back, staging, cancel window, hand-over), with each kind of
  recipient an adapter
- `messaging_runtime.py` — Human messaging put together once at startup
  (see "Messages between people"): store, files, guard, delivery,
  presentation, announcer and the page's routes
- `messaging_store.py` — The local record of human messaging: drafts,
  approved envelopes and sends, messages, receipts, work items, sync
  position, and what is owed to the team server
- `messaging_client.py` — Delivery: the transport over the paired team
  connection and the loop that submits approved sends, reconciles messages
  and settles owed receipts and work commands
- `message_approvals.py` — The owner's approval of a message to a person and
  the one gate (`GuardedTransport`) every outgoing human message passes
- `messaging_api.py` — The page's `/api/team/messages*` routes
- `messaging_files.py` — A message's files: private snapshots, upload,
  verified downloads (quarantined, never opened) and their routes
- `draft_files.py` — Files on this Mac, named by path, onto a draft (the
  brain's `attach_message_files` and `draft_message`'s `files`): the folder
  catalog's ordinary-file rule, a held descriptor reached without links,
  and one save at the exact revision under the same sign-in, all or none
- `attachment_locations.py` — Where a received file is: the location
  result, lookup and ensure-local, leases, extraction records, the two
  routes and the hand-over to agents (see "Received file locations")
- `bundle_archive.py` — Reading a received zip safely: the entry checks,
  budgets, wrapper folder and staged extraction work packages and ordinary
  bundles share (see "Work packages")
- `work_packages.py` — Work packages: unpacking a received zip, finding,
  running a step, its results, and which files the brain may attach; the
  three ways a package runs, an agent package's brief, and a page package's
  files and saved results (see "Work packages")
- `make_package.py` — The one command an agent makes and sends a package
  with (see `docs/making-a-package.md`); `presentation.py` /
  `presentation_source.py` / `presentation_proof.py` / `layout_spec.py` /
  `picture_proof.py` compile, lay out and prove a deck without a browser;
  `decision_package.py` reads,
  expands, checks, builds and delivers the shared deck's data
- `package_inbox.py` / `package_inbox_api.py` — The package inbox: its
  record, a deck's questions and answers read as data, and its routes (see
  "The package inbox"); `frontend/src/packageInbox.ts` is the page's side
- `messages_api.py` / `message.py` — Messages to him by Work item: the
  signed route, its checks, the reads by item and with none, his mark, and
  the `python -m jarvis.message` command (see "One channel");
  `frontend/src/messagesToHim.ts`, `MessageCard.tsx`, `WorkMessages.tsx` and
  `InboxMessages.tsx` are the page's side
- `packages_api.py` — The page's `/api/packages*` routes: the packages here,
  a page package's files, what its frame saves, opening it, telling its
  story, and the story helper
- `package_story.py` / `story_teller.py` / `package_story.js` — A page
  package's story: its format and cues, the one service that tells and
  stops it (and keeps and returns to his place, Ask and Return), and the
  helper that rings its targets inside the frame and reports and restores
  where he is
- `package_place.py` — Where he is in a package: the place Ask keeps and
  Return restores, the frame's view, and the revision it is in
- `frontend/src/PackageView.tsx` / `packageBridge.ts` / `packages.ts` — A
  page package in the centre area, its frame's postMessage bridge (save,
  listen), and the page's packages and the one open
- `arrival_announcer.py` — Recording that a person's message has come in,
  as an attention item, under the presentation lease
- `attention_store.py` / `attention.py` / `attention_api.py` — The attention
  record, the one admission policy and digest, and their shared calls (see
  "Attention"); `frontend/src/attention.ts` / `UpdatesNotice.tsx` /
  `CentreNotices.tsx` are the page's side
- `transfer_presentation.py` — The `human_transfer` frames the rays draw,
  and the announcement lease
- `frontend/src/QueuePanel.tsx` / `queue.ts` — The Inbox tab (the Queue's
  place: agents' messages, then people's), and the Queue's
  live state: its routes read into one record and the owner's commands
- `folder_contract.py` — The folder catalog's words, budgets and one
  refusal (see "The folder catalog")
- `folder_store.py` / `folder_policy.py` / `folder_readers.py` /
  `folder_discovery.py` / `folder_service.py` — Its record, which reader may
  read where, the bounded race-resistant readers, discovery from the
  providers' records, and the one service over them
- `folders_api.py` — The page's `/api/folders*` routes
- `frontend/src/folders.ts` / `FoldersView.tsx` / `FolderDetail.tsx` /
  `FoldersPanel.tsx` — The Folders store, the centre's Folders view and one
  folder in full, and the right panel's Folders tab
- `self_update.py` / `update.py` — Updating a checkout from GitHub, and the
  `python -m jarvis.update` command (see "Self-update")
- `ui_contract/` — The page's navigation and white attention contract:
  `protocol.json` and one file per family in `families/`, merged and checked
  by `ui_contract.load`; `frontend/src/uiContract.ts` is generated from it
  (`scripts/generate_ui_contract.py`), and `tool_specs()` gives the brain's
  `ui_map`, `ui_navigate`, `ui_indicate`, `ui_journey` and `ui_clear`
- `ui_control.py` / `frontend/src/uiClient.ts` — Carrying the brain's UI
  requests to the one page of the turn and its answer back: binding, epochs,
  one deadline, success only at arrival; stopping JARVIS withdraws them
- `frontend/src/uiRegistry.ts` — The one registry of navigation commands
  and mounted targets; `dispatch` (actor always given) and `byHand`
- `frontend/src/uiNavigation.ts` / `uiNavigationReveal.ts` — The route
  state (right tab, centre view, detail slots) and bringing one exact
  presentation into view before anything points at it
- `frontend/src/uiPipeline.ts` / `uiAttention.ts` / `UiPipelineLayer.tsx` —
  The pipeline graph and routes, one cue's lifecycle, and the map and cues
  drawn
- `frontend/src/uiSignal.ts` — The one schedule and path maths for white
  attention, from the contract's timing
- `frontend/src/effectLife.ts` — The one frame scheduler, geometry
  invalidation and effect lifecycle for everything drawn from the orb (rays
  and attention alike)
- `frontend/src/orbSource.ts` — Who holds the orb's overlay (`mainOrb`):
  a real transmission always, attention waits then answers busy
- `server_address.py` — This server's own address (`own`), recorded with
  its pid at startup and removed on shutdown, and the one reader of that
  record (`running`) that `python -m jarvis.update` uses (see "Self-update")
- `bundle_contract.py` / `bundle_inspection.py` / `bundle_readers/` — Reading a
  file someone sent (see "Collaboration bundles")
- `knowledge_content.py` / `fs_watch.py` / `content_sections.py` — Files
  indexed in place as engine items: the content child, the FSEvents
  watcher and backup scan, and a file's text and sections through the
  bundle readers (see "The knowledge engine")
- `ignore_rules.py` / `default.deniceignore` — The one reader of `.gitignore` and
  `.deniceignore`, per store, and the default file (see "Ignore files")
- `knowledge/rights.py` — AccessRights at paths and the gate's rules
- `knowledge_move.py` — Copy, verify and export-sqlite between SQLite and
  the engine (round 3's cut-over kit), and `clear`, which erases a move
  stopped part way
- `records_cutover.py` / `records_move.py` — The one-time move of
  jarvis.db into the engine (planned, space checked, each step told), and
  the server answering while it runs: its status, the 503 gate and the
  `/api/records/move` route; `frontend/src/RecordsMove.tsx` is the page's
  side
- `work_folders.py` — Every Work item moved into its own folder,
  `/work/<id>/<id>.work`, with its whole history (`records.move`), at start
- `install.sh` / `install.ps1` / `install_check.py` — The installers for a fresh Mac and a fresh Windows PC
  and their shared Python half (stamps, what is done, preflight lines); proved by `.github/workflows/install.yml`
- `data_paths.py` — Single source of truth for where data is written

## Where the author's own notes live
This repository ships nothing personal. Research notes, milestone
verification checklists and this project's own superpowers specs and plans
were moved to `.agents/`, which is ignored in full — do not re-add them, and
do not treat `git log` as their backup.

Note that `docs/superpowers/specs` and `docs/superpowers/plans` are still a
live convention: `builds.py` and `specs.py` create them **inside the projects
JARVIS builds**. It is only this repository's own copies that are gone.

## Settings
Every setting, by its Settings section and key (`settings_specs.py`).
"Next start" marks one that takes effect when JARVIS next starts; "his
click" one that only his click on Settings changes (the brain reads it and
never changes it). The rest the brain changes with `set_jarvis_setting`,
or the section's own tool where one is named.
- You: `user_name`, `honorific` (the section's own Save, both through
  `/api/settings/preferences`), `weather_location_label`,
  `weather_latitude`, `weather_longitude` (empty: found from the public IP),
  `weather_unit`, `default_browser` (Chrome or Firefox).
- Voice and language: `fish_api_key` (the Keychain, his click; it is never
  read back), `fish_voice_id`, `tts_provider`, `local_voice`,
  `mute_mic_during_speech` (a fallback if echo rejection is not enough),
  `stt_model_dir` (next start; empty: `<data>/models`), beside the
  language and voice input settings of their own.
- Brains: `brain_effort`, `brain_turn_timeout`, `brain_context_budget`
  (tokens before JARVIS asks to compact; it never rotates without his yes),
  each next start; `claude_path`, `codex_path` (next start, his click);
  `usage_poll` (starts and stops the poll at once). The brain and its model
  are the brains' cards (brains.json), read by `brains_settings` and changed
  by the acting `set_brain` through `server._change_brain`, the routes' own;
  each kind of agent's brain and level, and
  the stress switch, are the engine choice (engines.json, `engine_settings`,
  `set_engine_setting`).
- Agents: `run_timeout_sec`, `run_idle_sec`, `skip_permissions` (passes
  `--dangerously-skip-permissions` to runs, which have no TTY),
  `steer_cancel_window`, `claude_config_dirs`, `codex_sessions_home`,
  `watch_interval` (next start), `specs_poll`.
- Projects: `projects_dir`, `project_roots`, `scan_budget`, `scan_cache`.
- Knowledge: `knowledge_enabled` (its own switch and
  `set_knowledge_settings`), `run_context`, `folders` and
  `folder_discovery` (next start), `knowledge_memory_mb` (the start file,
  next start; empty: 384, or 256 under 16 GB).
- Safety: `refuse_untrusted_actions` (off: a turn that has read foreign text
  may still act; on, it may not, and memory writers are refused for the rest
  of that generation).
- Team: `team_dev_servers` (origins JARVIS may sign in to over plain http or
  a private address, for a team server run locally). The GitHub App and the
  watched repositories (administrators; team data on the team server, not a
  `settings_specs.py` row): Create GitHub App, an Install link for each
  organization and the list's Add and Remove, with the brain's
  `github_app_status`, `github_repos`, `start_github_app` and
  `change_github_repo` (see "The GitHub App in Settings").
- Server, the start file (`start_settings.py`, signed with the tool token, a
  hand-edited file ignored and said so): `host` (his click), `port`,
  `https` (when the certificates are there), `brain_autostart`, each next
  start; `allowed_origins` (his click; also the host names the `Host`
  check accepts); `debug_docs` (`/docs`, next start). The address is only
  one that still serves this Mac (127.0.0.1, ::1, localhost, 0.0.0.0, ::)
  and the port never the page's dev server's; Vite reads the start file
  again whenever it changes. Confirm or revert (Tim's decision
  unreachable-after-start-change): a start from Settings whose setup
  (`start_settings.SETUP_KEYS`: host, port, HTTPS, allowed origins)
  differs from the last one a page reached is a trial once uvicorn is
  listening (`start_settings.begin_trial`, `server._confirm_or_revert`),
  that setup its fallback. A page reaching it (`web_auth.on_page_reached`,
  `server._page_reached`: a socket or a state-changing request admitted
  by the page's own origin with no Authorization, never the tool token or
  an agent's key) confirms it (`start_settings.remember_served`, the one
  writer of `last_good`); none within `start_settings.TRIAL_WINDOW_SEC`
  (60 s) and JARVIS goes back (`start_settings.fall_back`, the one
  rollback) and restarts through `_restart_server`. With no setup reached
  yet there is no trial. A start whose address cannot be bound goes back
  the same way before it binds. Each going back is `reverted` in the start
  file (when, from, to, why: `unreached` or `unbindable`), shown in
  Settings, Server until he next saves a start setting, as a silent
  `start_setup` attention item at the next start, and on the Diagnostics
  `server` row's Start setup check (degraded for `REVERT_NOTICE_SEC`); a
  pending trial is counted down in Settings, Server, and
  `jarvis_settings` says the same. Every next-start setting, the records'
  too, says it waits for a restart once saved differently from the start
  (`settings_service.note_started`). Restart now is `/api/restart`, through
  `MenuControl.restartServer` as the menu's. The command-line `--host`,
  `--port` and `--ssl` stay as one run's own, saved nowhere and never put
  on trial or confirmed (`settings_service.from_settings_at_start`);
  `jarvis.background` passes none.
- Updates has no setting.
`.env` is read once, by `settings_import` at the first start after this
(`/settings/env-import.settings` records it, and Settings, Server says
when), and never again, but for a `JARVIS_DATA_DIR` it names, which the
start follows (and Settings, Server says so) until Settings has a data
folder control; nothing loads it into the environment. A command run in
its own process reads the saved settings first
(`settings_service.load_once`). The old
names are each setting's `env` in `settings_specs.py`, or
`settings_specs.ELSEWHERE` for the brain, its model and a run's model.

## Not settings
None of these is for a person to set; each is listed in `env_names.py`.
- WIRING, set by JARVIS for itself and its children: `JARVIS_BIND_HOST`,
  `JARVIS_PORT`, `JARVIS_SCHEME` (published by `server.main`),
  `JARVIS_TOOL_URL`, `JARVIS_TOOL_TOKEN_FILE` (the brain's MCP child),
  `JARVIS_AGENT_SESSION`, `JARVIS_ACCESS_KEY`, `JARVIS_URL` (an agent's
  commands), `JARVIS_DECISION_CHECK_SERVER` (the page tests' isolated
  JARVIS), `JARVIS_DATA_DIR` (the data folder of an isolated instance: a
  test),
  `JARVIS_PYTHON`, `JARVIS_SOURCE`, `PACKAGE_DIR` (a package's command),
  `MSYS_NO_PATHCONV`, `JARVIS_API_TARGET`, `JARVIS_VITE_PORT` (a parent
  pointing Vite at an isolated JARVIS), `PYTHONPATH` (the checkout's
  parent, in the brain's MCP child's `env`).
- PLATFORM, read to find things or to scrub them from a child:
  `CLAUDE_CODE_MESSAGING_TOKEN`, `CLAUDE_CODE_SESSION_ID`, `CLAUDECODE`, `CLAUDE_CONFIG_DIR`,
  `CODEX_HOME`, `APPDATA`, `LOCALAPPDATA`, `ProgramFiles`, `HOME`, `PATH`,
  `TMPDIR`, `USER`, `PYTHONUNBUFFERED`, `CODEX_API_KEY`, and by prefix
  `ANTHROPIC_*` (read by nothing but the scrub: `claude_env.child_env()`
  removes every one from every Claude Code child, and preflight's
  `anthropic_key_leftover` check warns of one), `CLAUDE_CODE_*` and
  `OPENAI_*`.
- TEST, the suite's harness: `JARVIS_ENV_FILE` (the `.env` the one-time copy
  reads), `JARVIS_ENGINE_AUTOSTART` (`0` never starts the knowledge engine;
  JARVIS cannot run without it, so it is no setting),
  `JARVIS_ENGINE_EPHEMERAL`. A test sets a setting only with
  `tests/settings_fixtures.hold_setting` (`settings_service.hold`, this
  process only, never saved).

## Testing
The team server has its own suite: `cd team_server/tests && pytest` with its
own environment (`pip install -r team_server/requirements-test.txt`) and a
MongoDB (`TEAM_SERVER_TEST_MONGODB_URI`, default `mongodb://127.0.0.1:27099`).

Run the suite as:

```bash
pytest
```

No flags. `pytest.ini` sets `testpaths` and deselects `-m "not browser and
not page"`, so a bare run touches neither the network nor the screen.

`tests/test_browser_integration.py` is marked `browser` (one `pytestmark` for
the file) because it drives `browser.py`, which launches Chromium with
`headless=False` on purpose and runs live searches. Run those with
`pytest -m browser`; they skip themselves if there is no network.

`tests/local-config.toml` skips tests on one machine only. Git ignores it,
and with no file nothing is skipped; `tests/local-config.example.toml` shows
the format (test node ids or markers under `[skip]`). The two tests marked
`sips` call macOS's real `sips`, so a Mac where `sips` crashes lists that
marker there.

The voice page's browser tests (`tests/test_agents_list_fits.py`,
`test_voice_page_captions.py`, `test_voice_page_mute.py`,
`test_voice_page_rays.py`, `test_voice_page_folders.py`, `test_voice_page_story.py`,
`test_voice_page_quiet_input.py`, `test_voice_page_turns.py`,
`test_voice_page_playback.py`, `test_voice_page_updates.py`, `test_voice_page_agent_names.py`,
`test_voice_page_capture_cues.py`, `test_voice_page_knowledge.py`,
`test_voice_page_usage_history.py`, `test_voice_page_records_move.py`) are marked `page` and deselected too: they build
the page with `npx vite build` into a temporary folder and check it in
headless Chromium on loopback, and their timing depends on how busy the
machine is. Run them with `pytest -m page`; they skip themselves without
node, the frontend's `node_modules`, or Playwright's Chromium.

`tests/test_bundle_readers_mac.py` is marked `osascript`: it runs the PDF
reader against the real PDFKit and skips off macOS; every other bundle
test fakes osascript (`tests/bundle_fixtures.FakeOsascript`).

Everything else uses fakes at the subprocess seam — `screencapture`, `sips`,
`osascript` and `claude` are never really invoked. If you add a test that
needs the network, a real window, or a real `claude`, mark it.

CI runs the suite and the page tests as two jobs side by side (`test` and `page` in `ci.yml`); the workflow run, which self-update reads, passes only when both do. Each uploads its timing (14 days, failed runs too): `test-timing` (`unit.xml`, the runner's size) and `test-timing-page` (`page.xml`, the runner's size and its load sampled every 30 s through the page step); the steps' logs carry `--durations`, and the page job's a timed bare vite build and Chromium launch.

A page test's Chromium has WebGL and 3D off (`conftest.NO_3D_ARGS`, applied to every launch a page test makes): headless Chromium draws the orbs in software on the page's main thread and everything else waits behind it. A test that looks at the orbs' drawing, the rays or the graphics row is marked `webgl` and keeps it.

## Conventions
- JARVIS personality: British butler, dry wit, economy of language
- Max 1-2 sentences per voice response
- The brain reaches JARVIS's capabilities as MCP tools (`jarvis_mcp.py` ->
  `/internal/tool`), not by parsing `[ACTION:X]` tags out of its reply — that
  tag machinery is gone in full, including the last handler (`_execute_browse`),
  which lost its caller with the voice dispatch chain
- Anything the page lets him do or see, JARVIS must be able to do or see
  when he asks by voice: every page feature has a brain tool that calls the
  same service or function as its route (`tests/test_brain_page_parity.py`).
  Changes are ACTING_TOOLS; reads carrying other people's words are wrapped
  as untrusted. Left out on purpose: settings that hold secrets (API keys and
  the Fish key test), the settings only his click changes (the brain's
  programs, the address and the extra origins: read by `jarvis_settings`,
  never changed), `/api/restart` on its own (and the records gate's Try
  again over it, which only shows while nothing the brain needs is up) (`update_jarvis` restarts,
  through the same `_restart_server`, once an update is in), and the sign-in
  and connect flows that need a browser approval
- Every setting is a Settings control (see "Settings only"); no step tells a
  person to edit `.env` or set an environment variable
- AppleScript for Terminal and Chrome control (no OAuth needed)
- Records are documents in the knowledge engine (`records.py`), never
  SQL; long-term memory is plain Markdown files instead (`jarvis_memory.py`) —
  the user edits it directly, so it is never a database
