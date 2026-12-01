/**
 * The Settings view's Team section: connect JARVIS to a team server
 * (team_server/), see who you are there and whether JARVIS can reach it, and
 * — for an administrator — manage the team's members. Messages between
 * people have no switch: they work whenever this JARVIS is signed in.
 *
 * Everything goes through JARVIS's own backend (/api/team*, team_api.py),
 * which holds the session in the Keychain; this page only ever sees status.
 * Connecting opens the team server's approval page in a new tab, where you
 * sign in with GitHub and approve this Mac with the code shown here. The
 * requests and the sign-in are teamSignIn.ts's, the one path the reminder
 * at the top of the centre area (TeamSignInReminder.tsx) takes too.
 *
 * The backend reads the server's status every 30 seconds whether or not this
 * view is open; while it is open, this view re-reads the backend's copy.
 *
 * Its words are the catalog's (left.team.*), in the interface's language.
 * What JARVIS says about the team server (a refusal, the last error) is
 * worded by its code (teamSignIn.ts `teamSaid`); what the team server says
 * in its own words is shown as it came, marked as original detail; names,
 * logins and addresses are never translated.
 *
 * Each control is a Settings target by its key, and each member by GitHub
 * id (SettingsRow.tsx).
 */

import { useEffect, useState, type ReactNode } from "react";
import { useLiveRead } from "./liveRead";
import { formatDateTime, placed, SaidText, saidShown, useT, type CodedLine, type Said, type Translate } from "./locale";
import { GithubPanel } from "./GithubPanel";
import { SettingsRow, useSettingsItem, useSettingsRow } from "./SettingsRow";
import { StatusDot, type Dot } from "./StatusDot";
import { connectTeam, openApproval, refusalSaid, teamCall as call, teamSaid } from "./teamSignIn";

interface Me { github_id: number; login: string; name?: string | null; role: "admin" | "member";
               state: string }
interface TeamInfo { name: string; member_count: number; member_limit: number }
interface TeamStatus {
  state: "disconnected" | "pairing" | "connecting" | "connected" | "stale" | "signed_out";
  server_url: string | null;
  last_server_url: string | null;
  team: TeamInfo | null;
  me: Me | null;
  last_contact_at: string | null;
  last_error: string | null;
  /** The last error by code, beside its English (older backends: absent). */
  last_error_said?: CodedLine | null;
  pairing: { user_code: string; verification_uri_complete: string; expires_at: string } | null;
}
interface Member { github_id: number; login: string; name?: string | null;
                   role: "admin" | "member"; state: "approved" | "active" | "suspended" }
interface Roster { revision: number; member_limit: number; members: Member[] }
interface Resolved { github_id: number; login: string; name?: string | null; html_url: string;
                     on_roster: boolean }

const readStatus = () => call<TeamStatus>("GET", "/api/team");

const STATE_TEXT = {
  disconnected: ["off", "left.team.state.disconnected"],
  pairing: ["yellow", "left.team.state.pairing"],
  connecting: ["yellow", "left.team.state.connecting"],
  connected: ["green", "left.team.state.connected"],
  stale: ["yellow", "left.team.state.stale"],
  signed_out: ["red", "left.team.state.signedOut"],
} as const satisfies Record<TeamStatus["state"], readonly [Dot, string]>;

/** What a disconnect did on the team server (team_client.disconnect's
 *  `remote`), in words. */
const DISCONNECTED = {
  none: "left.team.disconnected.none",
  revoked: "left.team.disconnected.revoked",
  unreachable: "left.team.disconnected.unreachable",
} as const;

function when(t: Translate, iso: string | null): string {
  if (!iso) return t("left.team.never");
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? t("left.team.unknown")
    : formatDateTime(d, { dateStyle: "medium", timeStyle: "short" });
}

const roleWords = (t: Translate, role: "admin" | "member") =>
  t(role === "admin" ? "left.team.role.admin" : "left.team.role.member");



export function TeamSection() {
  const t = useT();
  const live = useLiveRead(readStatus);
  const status = live.value;
  const refresh = live.refresh;
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  // What the last action said: the page's own words by key, or the
  // backend's by code or as they came.
  const [note, setNote] = useState<{ remote: keyof typeof DISCONNECTED } | { said: Said } | null>(null);

  // Offer the last address again once a code expires or is cancelled, so
  // starting over does not mean typing it again.
  const lastUrl = status?.last_server_url ?? null;
  useEffect(() => {
    if (lastUrl) setUrl((typed) => typed || lastUrl);
  }, [lastUrl]);

  // Re-read the backend's status while this view is open: quickly while a
  // pairing is waiting, otherwise at the backend's own pace.
  useEffect(() => {
    const ms = status?.state === "pairing" ? 2000 : 10000;
    const t = setInterval(refresh, ms);
    return () => clearInterval(t);
  }, [status?.state, refresh]);

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setNote(null);
    try { await work(); } catch (e) { setNote({ said: refusalSaid(e) }); }
    setBusy(false);
    refresh();
  };

  const state = status?.state ?? null;
  const connected = status !== null && status.server_url !== null && state !== "pairing" && state !== "disconnected";
  const stateUi = useSettingsItem("teamState", status ? t(STATE_TEXT[status.state][1]) : "", status !== null);
  const addressUi = useSettingsItem("teamAddress", t("left.team.address"), state === "disconnected");
  const signInUi = useSettingsItem("teamSignIn", t("left.team.signInGithub"), state === "disconnected");
  const approvalUi = useSettingsItem("teamApproval", t("left.team.openApproval"), Boolean(status?.pairing));
  const cancelUi = useSettingsItem("teamCancel", t("left.team.cancel"), Boolean(status?.pairing));
  const againUi = useSettingsItem("teamSignInAgain", t("left.team.signInAgain"),
                                  connected && state === "signed_out" && Boolean(status?.server_url));
  const disconnectUi = useSettingsItem("teamDisconnect", t("left.team.disconnect"), connected);

  const connect = (serverUrl: string) => act(() => connectTeam(serverUrl));
  const disconnect = () => act(async () => {
    const r = await call<{ remote: string; message: string }>("POST", "/api/team/disconnect");
    setNote(r.remote in DISCONNECTED ? { remote: r.remote as keyof typeof DISCONNECTED }
      : { said: { original: r.message } });
  });

  if (!status) {
    return <p className="settings-hint read-failure">
      {live.error ? t("left.team.unreadable", { error: live.error }) : t("left.team.reading")}</p>;
  }
  const [dot, stateKey] = STATE_TEXT[status.state];
  const signedIn = connected && status.state !== "signed_out";
  return (
    <div className="team">
      {!signedIn && <p className="settings-hint">{t("left.team.turnsOn")}</p>}
      <p className="settings-state" ref={stateUi.whole}>
        <StatusDot status={dot} /><span>{t(stateKey)}</span>
        {connected && <span className="status-detail">
          {t("left.team.lastContact", { when: when(t, status.last_contact_at) })}</span>}
      </p>
      {status.last_error && <SaidText said={teamSaid(status.last_error_said, status.last_error)}
                                      as="p" className="settings-hint" />}
      {note && ("remote" in note ? <p className="settings-hint">{t(DISCONNECTED[note.remote])}</p>
                                 : <SaidText said={note.said} as="p" className="settings-hint" />)}

      {status.state === "disconnected" && (
        <SettingsRow label={t("left.team.address")} labelRef={addressUi.part("label")} htmlFor="team-url">
          <input data-ui-action="input" id="team-url" type="text" placeholder={t("left.team.addressPlaceholder")}
                 value={url} ref={addressUi.whole} onChange={(e) => setUrl(e.target.value)} />
          <button data-ui-action="sign-in" className="settings-btn primary" disabled={busy || !url.trim()}
                  ref={signInUi.whole} onClick={() => connect(url.trim())}>{t("left.team.signInGithub")}</button>
        </SettingsRow>
      )}

      {status.pairing && (
        <div className="team-pairing">
          <p>{t("left.team.approve")}</p>
          <div className="team-code">{status.pairing.user_code}</div>
          <div className="settings-actions">
            <button data-ui-action="sign-in" className="settings-btn" ref={approvalUi.whole}
                    onClick={() => openApproval(status.pairing!.verification_uri_complete)}>
              {t("left.team.openApproval")}</button>
            <button data-ui-action="sign-in" className="settings-btn" disabled={busy} ref={cancelUi.whole}
                    onClick={() => act(() => call("POST", "/api/team/cancel"))}>{t("left.team.cancel")}</button>
          </div>
        </div>
      )}

      {connected && (
        <>
          <SettingsRow label={t("left.common.server")}>
            <span className="settings-value">{status.server_url}</span>
          </SettingsRow>
          {status.team && <SettingsRow label={t("left.team.team")}>
            <span className="settings-value">{t("left.team.teamSize", { team: status.team.name,
              count: status.team.member_count, limit: status.team.member_limit })}</span>
          </SettingsRow>}
          {status.me && <SettingsRow label={t("left.team.you")}>
            <span className="settings-value">
              {t("left.team.youAre", { login: status.me.login, role: roleWords(t, status.me.role) })}</span>
          </SettingsRow>}
          <div className="settings-actions">
            {status.state === "signed_out" && status.server_url && (
              <button data-ui-action="sign-in" className="settings-btn primary" disabled={busy} ref={againUi.whole}
                      onClick={() => connect(status.server_url!)}>{t("left.team.signInAgain")}</button>)}
            <button data-ui-action="sign-in" className="settings-btn" disabled={busy} onClick={disconnect}
                    ref={disconnectUi.whole}>{t("left.team.disconnect")}</button>
          </div>
          {status.me?.role === "admin" && status.state !== "signed_out" && (
            <><MembersPanel me={status.me} /><GithubPanel /></>)}
        </>
      )}
    </div>
  );
}

/** The roster's groups, by membership state (team_server/teamserver/team.py):
 *  `approved` is someone added who has not signed in yet. */
const GROUPS = [
  ["active", "left.team.group.active"],
  ["approved", "left.team.group.approved"],
  ["suspended", "left.team.group.suspended"],
] as const satisfies readonly (readonly [Member["state"], string])[];

/** Where an outcome is said: beside the Add controls, or in one member's row. */
type Where = "add" | number;
/** `say` gives the page's own words in the language in force; `reason` is
 *  the backend's by code, or the team server's as it came. */
interface Outcome { where: Where; refused: boolean; say: (t: Translate) => string; reason?: Said }

/** One member change's outcome, said where it was asked for. A refusal says
 *  first what did not happen, then the team server's reason, as it came. */
function Said({ outcome }: { outcome: Outcome }) {
  const t = useT();
  return outcome.refused
    ? <p className="team-refused" role="alert">{outcome.say(t)}{outcome.reason
        ? <> <SaidText said={outcome.reason} className="team-refused-reason" /></> : null}</p>
    : <p className="team-done">{outcome.say(t)}</p>;
}

/** One member's row: who, their role, what can be done, and the outcome
 *  of the last change asked for here; a target by GitHub id. */
function MemberRow({ m, me, busy, change, endSessions, said }: {
  m: Member; me: Me; busy: boolean; said: ReactNode;
  change: (m: Member, body: { role?: string; status?: string }, notDone: (t: Translate) => string) => void;
  endSessions: (m: Member) => void;
}) {
  const t = useT();
  const ui = useSettingsRow("teamMember", String(m.github_id), m.login);
  return (
    <li className="team-member" ref={ui.whole}>
      <span className="team-member-name" ref={ui.part("name")}>{m.login}{m.name ? ` — ${m.name}` : ""}</span>
      <span className="team-member-meta" ref={ui.part("role")}>{roleWords(t, m.role)}</span>
      <span className="team-member-actions" ref={ui.part("actions")}>
        {m.role === "member"
          ? <button data-ui-action="domain" className="settings-btn" disabled={busy}
                    onClick={() => change(m, { role: "admin" },
                                          (tr) => tr("left.team.notMadeAdmin", { login: m.login }))}>
              {t("left.team.makeAdmin")}</button>
          : <button data-ui-action="domain" className="settings-btn" disabled={busy}
                    onClick={() => change(m, { role: "member" },
                                          (tr) => tr("left.team.notMadeMember", { login: m.login }))}>
              {t("left.team.makeMember")}</button>}
        {m.state === "suspended"
          ? <button data-ui-action="domain" className="settings-btn" disabled={busy}
                    onClick={() => change(m, { status: "approved" },
                                          (tr) => tr("left.team.notReenabled", { login: m.login }))}>
              {t("left.team.reenable")}</button>
          : <button data-ui-action="domain" className="settings-btn" disabled={busy || m.github_id === me.github_id}
                    title={t("left.team.suspendNote")}
                    onClick={() => change(m, { status: "suspended" },
                                          (tr) => tr("left.team.notSuspended", { login: m.login }))}>
              {t("left.team.suspend")}</button>}
        {m.state === "approved" &&
          <button data-ui-action="domain" className="settings-btn" disabled={busy}
                  onClick={() => change(m, { status: "removed" },
                                        (tr) => tr("left.team.notRemoved", { login: m.login }))}>
            {t("left.team.remove")}</button>}
        {m.state === "active" && m.github_id !== me.github_id &&
          <button data-ui-action="domain" className="settings-btn" disabled={busy}
                  onClick={() => endSessions(m)}>{t("left.team.endSessions")}</button>}
      </span>
      {said}
    </li>
  );
}

function MembersPanel({ me }: { me: Me }) {
  const t = useT();
  const [roster, setRoster] = useState<Roster | null>(null);
  const [unread, setUnread] = useState<Said | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [login, setLogin] = useState("");
  const [found, setFound] = useState<Resolved | null>(null);
  const [role, setRole] = useState<"member" | "admin">("member");
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try { setRoster(await call<Roster>("GET", "/api/team/members")); setUnread(null); }
    catch (e) { setUnread(refusalSaid(e)); }
  };
  useEffect(() => { load(); }, []);

  /** Make one change. `notDone` says what did not happen, beside `where`,
   *  if the team server refuses it; the work returns what to say once it is
   *  done, if anything. The roster is read again either way. */
  type Say = (t: Translate) => string;
  const run = async (where: Where, notDone: Say, work: () => Promise<Say | void>) => {
    setBusy(true);
    setOutcome(null);
    try {
      const done = await work();
      if (done) setOutcome({ where, refused: false, say: done });
    } catch (e) {
      setOutcome({ where, refused: true, say: notDone, reason: refusalSaid(e) });
    }
    setBusy(false);
    await load();
  };
  const change = (m: Member, body: { role?: string; status?: string }, notDone: Say) =>
    run(m.github_id, notDone, async () => {
      await call("PUT", `/api/team/members/${m.github_id}`,
                 { expected_revision: roster!.revision, ...body });
    });
  const endSessions = (m: Member) => run(m.github_id, (tr) => tr("left.team.notEnded", { login: m.login }),
    async () => { await call("POST", `/api/team/members/${m.github_id}/revoke-sessions`); });
  const asked = login.trim();
  const resolve = () => run("add", (tr) => tr("left.team.notLookedUp", { login: asked }), async () => {
    setFound(null);
    setFound(await call<Resolved>("POST", "/api/team/members/resolve", { login: login.trim() }));
  });
  // A refused Add keeps the person and the role, so Add can be pressed again.
  const add = (who: Resolved) => run("add", (tr) => tr("left.team.notAdded", { login: who.login }), async () => {
    await call("PUT", `/api/team/members/${who.github_id}`,
               { expected_revision: roster!.revision, role });
    setFound(null);
    setLogin("");
    setRole("member");
    return (tr: Translate) => tr("left.team.added", { login: who.login });
  });
  const said = (where: Where) => outcome?.where === where
    && <Said outcome={outcome} />;
  const addRefused = outcome?.where === "add" && outcome.refused;
  const confirming = found !== null && !found.on_roster;
  const loginUi = useSettingsItem("teamLogin", t("left.team.addLabel"));
  const lookUpUi = useSettingsItem("teamLookUp", t("left.team.lookUp"));
  const roleUi = useSettingsItem("teamRole", t("left.team.role"), confirming);
  const addUi = useSettingsItem("teamAdd", t("left.team.add"), confirming);
  const addCancelUi = useSettingsItem("teamAddCancel", t("left.team.cancel"), confirming);

  return (
    <div className="team-members">
      <h4>{t("left.team.members")}</h4>
      {unread && <p className="settings-hint read-failure">
        {t("left.team.membersUnreadable", { error: saidShown(unread).text })}</p>}
      {!roster ? (!unread && <p className="settings-hint">{t("left.team.membersReading")}</p>) : <>
        {GROUPS.map(([state, title]) => {
          const members = roster.members.filter((m) => m.state === state);
          return members.length > 0 && (
            <section key={state} className={`team-member-group state-${state}`}>
              <h5>{t(title, { count: members.length })}</h5>
              <ul className="team-member-list">{members.map((m) => (
                <MemberRow key={m.github_id} m={m} me={me} busy={busy} change={change} endSessions={endSessions}
                           said={said(m.github_id)} />
              ))}</ul>
            </section>
          );
        })}
        <p className="settings-hint">{t("left.team.rosterNote", { count: roster.members.length,
                                                                  limit: roster.member_limit })}</p>
      </>}
      <SettingsRow label={t("left.team.addLabel")} labelRef={loginUi.part("label")} htmlFor="team-add">
        <input data-ui-action="input" id="team-add" type="text" placeholder={t("left.team.addPlaceholder")} value={login}
               ref={loginUi.whole} onChange={(e) => { setLogin(e.target.value); setFound(null); setOutcome(null); }} />
        <button data-ui-action="domain" className="settings-btn" disabled={busy || !login.trim()} onClick={resolve}
                ref={lookUpUi.whole}>{t("left.team.lookUp")}</button>
      </SettingsRow>
      {found && (
        <div className="team-confirm">
          {found.on_roster
            ? <p>{t("left.team.onTeam", { login: found.login })}</p>
            : <>
                <p>{placed((mark) => found.name
                     ? t("left.team.confirmAddNamed", { login: mark, name: found.name, id: String(found.github_id) })
                     : t("left.team.confirmAdd", { login: mark, id: String(found.github_id) }),
                   <strong>{found.login}</strong>)}
                  {addRefused ? null : <> {t("left.team.canSignIn")}</>}</p>
                <div className="settings-controls">
                  <select data-ui-action="input" value={role} ref={roleUi.whole}
                          onChange={(e) => setRole(e.target.value as "member" | "admin")}>
                    <option value="member">{t("left.team.roleMember")}</option>
                    <option value="admin">{t("left.team.roleAdmin")}</option>
                  </select>
                  <button data-ui-action="domain" className="settings-btn primary" disabled={busy || !roster}
                          ref={addUi.whole} onClick={() => add(found)}>{t("left.team.add")}</button>
                  <button data-ui-action="input" className="settings-btn" ref={addCancelUi.whole}
                          onClick={() => { setFound(null); setOutcome(null); }}>{t("left.team.cancel")}</button>
                </div>
              </>}
        </div>
      )}
      {said("add")}
    </div>
  );
}
