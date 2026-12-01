/**
 * Settings, Team, for administrators: the team's GitHub App and the
 * repositories the team server watches (githubApp.ts; design
 * docs/planning/github-intake/design.md). The App's state in words; Create
 * GitHub App, which asks the team server for the address and opens it in a
 * new tab on this click alone; an Install link for each organization;
 * and the watched list with Add and Remove (asked once), a refusal said
 * beside the control in words by the team server's code.
 *
 * Each control is a Settings target by its key, each repository by its
 * GitHub id (SettingsRow.tsx).
 */

import { useCallback, useEffect, useState } from "react";
import {
  GithubRefusal, KNOWN_ERRORS, addRepo, githubLink, openCreate, otherSaid, readGithub, readRepos,
  removeRepo, startApp, type GithubStatus, type Organization, type Repo, type RepoList,
} from "./githubApp";
import { formatDateTime, SaidText, saidShown, useT, type Said, type Translate } from "./locale";
import { useSettingsItem, useSettingsRow, SettingsRow, type SettingsItem } from "./SettingsRow";

/** The page's words by the team server's code, each key written out so a
 *  catalog change is a compile error. */
const ERROR_WORDS: Record<(typeof KNOWN_ERRORS)[number], (t: Translate, organization: string) => string> = {
  app_not_installed: (t, organization) => t("left.team.github.error.app_not_installed", { organization }),
  repo_not_in_installation: (t) => t("left.team.github.error.repo_not_in_installation"),
  repo_not_found: (t) => t("left.team.github.error.repo_not_found"),
  permissions_missing: (t) => t("left.team.github.error.permissions_missing"),
  list_full: (t) => t("left.team.github.error.list_full"),
  repo_already_watched: (t) => t("left.team.github.error.repo_already_watched"),
  repo_not_watched: (t) => t("left.team.github.error.repo_not_watched"),
  app_exists: (t) => t("left.team.github.error.app_exists"),
  app_from_environment: (t) => t("left.team.github.error.app_from_environment"),
  store_key_missing: (t) => t("left.team.github.error.store_key_missing"),
  github_rate_limited: (t) => t("left.team.github.error.github_rate_limited"),
  github_unavailable: (t) => t("left.team.github.error.github_unavailable"),
  forbidden: (t) => t("left.team.github.error.forbidden"),
};
const STATE_WORDS: Record<GithubStatus["state"], (t: Translate) => string> = {
  ready: (t) => t("left.team.github.state.ready"),
  not_configured: (t) => t("left.team.github.state.not_configured"),
  store_key_missing: (t) => t("left.team.github.state.store_key_missing"),
  credentials_unreadable: (t) => t("left.team.github.state.credentials_unreadable"),
};
const REPO_STATUS_WORDS: Record<Repo["status"], (t: Translate) => string> = {
  active: (t) => t("left.team.github.status.active"),
  app_removed: (t) => t("left.team.github.status.app_removed"),
  permissions_missing: (t) => t("left.team.github.status.permissions_missing"),
  unreachable: (t) => t("left.team.github.status.unreachable"),
};

/** Each of the team's organizations has its own registered Install target. */
const INSTALL_KEY: Record<string, SettingsItem> = {
  Nuevco: "githubInstallNuevco", "4thWAIV": "githubInstall4thWAIV", "denice-aios": "githubInstallDenice",
};

/** Something that did not happen, said first, then why: by the team
 *  server's code in the page's words, else as it came. */
interface Refused { notDone: (t: Translate) => string; error: unknown }

function Why({ error }: { error: unknown }) {
  const t = useT();
  if (error instanceof GithubRefusal && error.code && error.code in ERROR_WORDS) {
    const organization = error.organization ?? "";
    return <>
      {ERROR_WORDS[error.code as keyof typeof ERROR_WORDS](t, organization)}
      {error.installUrl && <> <a href={error.installUrl} target="_blank" rel="noopener noreferrer">
        {t("left.team.github.installNow", { organization })}</a></>}
    </>;
  }
  const said: Said = otherSaid(error);
  return <SaidText said={said} className="team-refused-reason" />;
}

function Problem({ refused }: { refused: Refused }) {
  const t = useT();
  return <p className="team-refused" role="alert">{refused.notDone(t)} <Why error={refused.error} /></p>;
}

function OrgRow({ org }: { org: Organization }) {
  const t = useT();
  const key = INSTALL_KEY[org.login];
  const installUi = useSettingsItem(key ?? "githubInstallNuevco",
                                    t("left.team.github.install", { org: org.login }), Boolean(key));
  const inst = org.installation;
  const said = !inst ? t("left.team.github.notInstalled")
    : inst.suspended ? t("left.team.github.suspended")
    : inst.repository_selection === "all" ? t("left.team.github.installedAll")
    : t("left.team.github.installedSelected");
  const link = githubLink(org.install_url);
  return (
    <SettingsRow label={org.login}>
      <span className="settings-value">{said}</span>
      {!inst && link && <a className="settings-btn" href={link} target="_blank" rel="noopener noreferrer"
                           ref={installUi.whole}>{t("left.team.github.install", { org: org.login })}</a>}
    </SettingsRow>
  );
}

function RepoRow({ repo, busy, remove, refused }: {
  repo: Repo; busy: boolean; remove: (r: Repo) => void; refused: Refused | null;
}) {
  const t = useT();
  const ui = useSettingsRow("githubRepo", String(repo.repo_id), repo.full_name);
  const [asking, setAsking] = useState(false);
  const last = repo.last_delivery_at ? new Date(repo.last_delivery_at) : null;
  const checked = repo.last_reconciled_at ? new Date(repo.last_reconciled_at) : null;
  return (
    <li className="team-member" ref={ui.whole}>
      <span className="team-member-name" ref={ui.part("name")}>{repo.full_name}</span>
      <span className="team-member-meta" ref={ui.part("status")}>
        {REPO_STATUS_WORDS[repo.status](t)}
        {last && !Number.isNaN(last.getTime()) && <> · {t("left.team.github.repoLast", {
          when: formatDateTime(last, { dateStyle: "medium", timeStyle: "short" }) })}</>}
        {checked && !Number.isNaN(checked.getTime()) && <> · {t("left.team.github.repoChecked", {
          when: formatDateTime(checked, { dateStyle: "medium", timeStyle: "short" }) })}</>}
      </span>
      <span className="team-member-actions" ref={ui.part("actions")}>
        {asking ? <>
          <span>{t("left.team.github.removeAsk", { repo: repo.full_name })}</span>
          <button data-ui-action="domain" className="settings-btn" disabled={busy}
                  onClick={() => { setAsking(false); remove(repo); }}>{t("left.team.github.removeYes")}</button>
          <button data-ui-action="input" className="settings-btn"
                  onClick={() => setAsking(false)}>{t("left.team.github.removeKeep")}</button>
        </> : <button data-ui-action="domain" className="settings-btn" disabled={busy}
                      onClick={() => setAsking(true)}>{t("left.team.github.remove")}</button>}
      </span>
      {refused && <Problem refused={refused} />}
    </li>
  );
}

export function GithubPanel() {
  const t = useT();
  const [status, setStatus] = useState<GithubStatus | null>(null);
  const [statusError, setStatusError] = useState<unknown>(null);
  const [repos, setRepos] = useState<RepoList | null>(null);
  const [reposError, setReposError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  // Where the last outcome is said: beside Create, beside Add, or in one repository's row.
  const [outcome, setOutcome] = useState<
    { where: "create" | "add" | number; done?: string; refused?: Refused } | null>(null);

  const load = useCallback(async () => {
    try { setStatus(await readGithub()); setStatusError(null); } catch (e) { setStatusError(e); }
    try { setRepos(await readRepos()); setReposError(null); } catch (e) { setReposError(e); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const run = async (where: "create" | "add" | number, notDone: (tr: Translate) => string,
                     work: () => Promise<string | void>) => {
    setBusy(true);
    setOutcome(null);
    try {
      const done = await work();
      if (done) setOutcome({ where, done });
    } catch (e) {
      setOutcome({ where, refused: { notDone, error: e } });
    }
    setBusy(false);
    await load();
  };
  const create = () => run("create", (tr) => tr("left.team.github.notStarted"), async () => {
    openCreate((await startApp()).create_url);
    return t("left.team.github.started");
  });
  const asked = name.trim();
  const add = () => run("add", (tr) => tr("left.team.github.notAdded", { repo: asked }), async () => {
    const repo = await addRepo(asked);
    setName("");
    return t("left.team.github.added", { repo: repo.full_name ?? asked });
  });
  const remove = (r: Repo) => run(r.repo_id, (tr) => tr("left.team.github.notRemoved", { repo: r.full_name }),
    async () => { await removeRepo(r.repo_id); });

  const canCreate = status?.state === "not_configured";
  const stateUi = useSettingsItem("githubAppState", t("left.team.github.heading"), status !== null);
  const createUi = useSettingsItem("githubAppCreate", t("left.team.github.create"), canCreate);
  const nameUi = useSettingsItem("githubRepoName", t("left.team.github.repoLabel"), status?.state === "ready");
  const addUi = useSettingsItem("githubRepoAdd", t("left.team.github.add"), status?.state === "ready");
  const said = (where: "create" | "add" | number) => outcome?.where === where && (
    outcome.refused ? <Problem refused={outcome.refused} />
      : <p className="team-done">{outcome.done}</p>);

  return (
    <div className="team-members team-github">
      <h4>{t("left.team.github.heading")}</h4>
      <p className="settings-hint">{t("left.team.github.intro")}</p>
      {statusError ? <p className="settings-hint read-failure">{t("left.team.github.unreadable",
          { error: saidShown(otherSaid(statusError)).text })}</p>
        : !status ? <p className="settings-hint">{t("left.team.github.reading")}</p> : <>
        <p className="settings-state" ref={stateUi.whole}>{STATE_WORDS[status.state](t)}</p>
        {canCreate && <div className="settings-actions">
          <button data-ui-action="domain" className="settings-btn primary" disabled={busy} ref={createUi.whole}
                  onClick={create}>{t("left.team.github.create")}</button>
          <span className="settings-hint">{t("left.team.github.createNote")}</span>
        </div>}
        {said("create")}
        {status.state === "ready" && <>
          {(status.rate ?? []).filter((r) => r.level !== "ok").map((r) => (
            <p key={r.account_login ?? "app"} className="settings-hint read-failure" role="status">
              {t("left.team.github.budgetLow", { organization: r.account_login ?? "GitHub",
                level: t(r.level === "paused" ? "left.team.github.budgetPaused" : "left.team.github.budgetLowLevel"),
                remaining: r.remaining ?? "?", limit: r.limit ?? "?" })}</p>))}
          <h5>{t("left.team.github.installs")}</h5>
          {status.organizations.map((o) => <OrgRow key={o.login} org={o} />)}
        </>}
      </>}
      {status?.state === "ready" && <>
        <h5>{t("left.team.github.repos")}</h5>
        {reposError ? <p className="settings-hint read-failure">{t("left.team.github.reposUnreadable",
            { error: saidShown(otherSaid(reposError)).text })}</p>
          : !repos ? <p className="settings-hint">{t("left.team.github.reposReading")}</p>
          : repos.repos.length === 0 ? <p className="settings-hint">{t("left.team.github.reposNone")}</p>
          : <>
            <ul className="team-member-list">{repos.repos.map((r) => (
              <RepoRow key={r.repo_id} repo={r} busy={busy} remove={remove}
                       refused={outcome?.where === r.repo_id ? outcome.refused ?? null : null} />))}</ul>
            <p className="settings-hint">{t("left.team.github.repoCount",
              { count: repos.repos.length, limit: repos.limit })}</p>
          </>}
        <SettingsRow label={t("left.team.github.repoLabel")} labelRef={nameUi.part("label")} htmlFor="github-repo">
          <input data-ui-action="input" id="github-repo" type="text" value={name} ref={nameUi.whole}
                 placeholder={t("left.team.github.repoPlaceholder")}
                 onChange={(e) => { setName(e.target.value); setOutcome(null); }} />
          <button data-ui-action="domain" className="settings-btn primary" disabled={busy || !asked}
                  ref={addUi.whole} onClick={add}>{t("left.team.github.add")}</button>
        </SettingsRow>
        {said("add")}
      </>}
    </div>
  );
}
