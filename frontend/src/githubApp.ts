/**
 * The team's GitHub App and its watched repositories, as Settings, Team
 * asks for them: JARVIS's own /api/team/github* routes (team_api.py), which
 * forward to the team server with the session JARVIS holds. The page never
 * sees a credential.
 *
 * A refusal keeps the team server's code and the values it gave (the
 * organization and its install link), so the page words it in the language
 * in force and offers the link; a refusal with no catalog entry is shown as
 * the team server said it.
 */

import type { Said } from "./locale";
import { TeamRefusal, refusalSaid, teamCall } from "./teamSignIn";

export type AppState = "ready" | "not_configured" | "store_key_missing" | "credentials_unreadable";
export interface Installation { id: number; account_login: string; repository_selection: string;
                                suspended: boolean }
/** One organization the App is for, its installation if the team server saw one. */
export interface Organization { login: string; install_url: string | null;
                                installation: Installation | null }
export interface GithubStatus { state: AppState; store_key_configured: boolean;
                                app: { slug?: string | null; name?: string | null } | null;
                                organizations: Organization[];
                                /** Each organization's request budget; `level` is ok, low or paused. */
                                rate?: { account_login?: string | null; level: string;
                                         remaining?: number | null; limit?: number | null }[] }
export type RepoStatus = "active" | "app_removed" | "permissions_missing" | "unreachable";
export interface Repo { repo_id: number; full_name: string; status: RepoStatus;
                        last_delivery_at?: string | null; last_reconciled_at?: string | null }
export interface RepoList { limit: number; repos: Repo[] }

/** A refusal with its team server code and values. */
export class GithubRefusal extends Error {
  constructor(message: string, readonly code: string | null,
              readonly organization: string | null, readonly installUrl: string | null) {
    super(message);
  }
}

/** The codes the page words itself (left.team.github.error.<code>). */
export const KNOWN_ERRORS = [
  "app_not_installed", "repo_not_in_installation", "repo_not_found", "permissions_missing",
  "list_full", "repo_already_watched", "repo_not_watched", "app_exists", "app_from_environment",
  "store_key_missing", "github_rate_limited", "github_unavailable", "forbidden",
] as const;

/** Only a GitHub address is ever offered as a link. */
export const githubLink = (url: unknown): string | null =>
  typeof url === "string" && url.startsWith("https://github.com/") ? url : null;

async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method, headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let payload: unknown = null;
  try { payload = await res.json(); } catch { /* not JSON */ }
  if (res.ok) return payload as T;
  const err = (payload as { error?: Record<string, unknown> } | null)?.error ?? {};
  const text = typeof err.message === "string" ? err.message : `${res.status}`;
  if (typeof err.code === "string" && err.code !== "team") {
    throw new GithubRefusal(text, err.code,
      typeof err.organization === "string" ? err.organization : null, githubLink(err.install_url));
  }
  // The connection's own refusal (not signed in, unreachable): the Team section's wording.
  return teamCall<T>(method, url, body).catch((e) => {
    throw e instanceof TeamRefusal ? e : new TeamRefusal(text, null);
  });
}

export const readGithub = () => call<GithubStatus>("GET", "/api/team/github");
export const readRepos = () => call<RepoList>("GET", "/api/team/github/repos");
export const startApp = () => call<{ create_url: string }>("POST", "/api/team/github/app");
export const addRepo = (name: string) => call<Repo>("POST", "/api/team/github/repos", { name });
export const removeRepo = (id: number) => call<{ removed: boolean }>("DELETE", `/api/team/github/repos/${id}`);

/** Open the address the team server gave to create the App, in a new tab:
 *  only on his click. Anything but an http(s) address is refused. */
export function openCreate(url: string): void {
  if (/^https?:\/\//.test(url)) window.open(url, "_blank", "noopener,noreferrer");
}

/** What a thrown refusal says when the page has no wording of its own. */
export const otherSaid = (e: unknown): Said =>
  e instanceof GithubRefusal ? { original: e.message } : refusalSaid(e);
