/**
 * The brains JARVIS has (/api/brains): for the Settings view's Brains section
 * (every card, with its account and setup checks) and for the Diagnostics
 * view (the brief list: which are added, which one is running). `brainsChanged`
 * moves on whenever something about them changes, such as a sign-in
 * finishing, so both read them again.
 */

import { liveRead } from "./liveRead";
import { t } from "./locale";
import { createStore } from "./store";

export interface BrainCheck {
  name: string;
  status: "ok" | "warn" | "fail";
  message: string;
  remedy: string | null;
}

export interface BrainCard {
  name: string;
  title: string;
  added: boolean;
  default: boolean;
  active: boolean;
  model: string;
  models?: string[];
  account?: { signed_in: boolean; plan: string; detail: string };
  checks?: BrainCheck[];
  signs_in_here?: boolean;
}

export const brainsChanged = createStore(0);

export function brainsMayHaveChanged(): void {
  brainsChanged.set(brainsChanged.get() + 1);
}

export async function listBrains(brief = false): Promise<BrainCard[]> {
  const res = await fetch(brief ? "/api/brains?brief=1" : "/api/brains");
  if (!res.ok) throw new Error(t("left.common.serverAnswered", { status: String(res.status) }));
  return ((await res.json()) as { brains: BrainCard[] }).brains;
}

/** A refusal of a brains change: brains_config's `code` and `values`
 *  (brains_config.Refused) worded in the language in force, else the
 *  server's own words as they came. */
const REFUSALS: Record<string, (values: Record<string, string>) => string> = {
  "unknown-brain": (v) => t("left.brains.refused.unknownBrain", { name: v.name ?? "" }),
  "always-there": () => t("left.brains.refused.alwaysThere"),
  "default-first": () => t("left.brains.refused.defaultFirst"),
  "not-added": (v) => t("left.brains.refused.notAdded", { name: v.name ?? v.engine ?? "" }),
  "unknown-kind": () => t("left.brains.engines.refused.unknownKind"),
  "unknown-provider": () => t("left.brains.engines.refused.unknownProvider"),
  "unknown-engine": () => t("left.brains.engines.refused.unknownEngine"),
  "unknown-level": () => t("left.brains.engines.refused.unknownLevel"),
  "owners-only": () => t("left.brains.engines.refused.ownersOnly"),
  "nothing-to-change": () => t("left.brains.engines.refused.nothingToChange"),
};

async function refusal(res: Response): Promise<Error> {
  const detail = await res.json().then((b) => b?.detail).catch(() => null) as
    string | { code?: string; values?: Record<string, string>; message?: string } | null;
  if (detail && typeof detail === "object") {
    const words = detail.code ? REFUSALS[detail.code] : undefined;
    if (words) return new Error(words(detail.values ?? {}));
    if (detail.message) return new Error(detail.message);
  }
  if (typeof detail === "string" && detail) return new Error(detail);
  return new Error(t("left.common.serverAnswered", { status: String(res.status) }));
}

async function send(method: string, url: string, body: unknown): Promise<void> {
  const res = await fetch(url, { method, headers: { "Content-Type": "application/json" },
                                 body: JSON.stringify(body) });
  if (!res.ok) throw await refusal(res);
}

export const addBrain = (name: string) => send("POST", `/api/brains/${name}`, { action: "add" });
export const removeBrain = (name: string) => send("POST", `/api/brains/${name}`, { action: "remove" });
export const setModel = (name: string, model: string) => send("PUT", `/api/brains/${name}`, { model });
export const setDefault = (name: string) => send("POST", "/api/brains/default", { name });

/** Start the brain's own sign-in; returns the address to open. */
export async function startSignIn(name: string): Promise<string> {
  const res = await fetch(`/api/brains/${name}/sign-in`, { method: "POST" });
  if (!res.ok) throw await refusal(res);
  return ((await res.json()) as { url: string }).url;
}

/** The brief list (which brains are added, which one runs), read at load,
 *  on every reconnect, when a brain becomes ready and after a Settings
 *  change, and retried until it is read. The Diagnostics view and the orb's
 *  logo both draw from it. */
export const brains = liveRead(() => listBrains(true), [brainsChanged]);

/** The brain running now, by provider name, or null when none is known. */
export function activeBrain(cards: BrainCard[] | null): string | null {
  return cards?.find((b) => b.active)?.name ?? null;
}

// ── which brain and level each kind of agent goes on (engine_choice.py) ──

export type EngineKind = "package_author" | "run" | "build" | "agent_package" | "editor" | "owners"
  | "tims_reader" | "retrieval" | "marking" | "classification" | "extraction"
  | "summarization";
/** Every kind, in the order Settings lists them (the approved picture). */
export const ENGINE_KINDS: EngineKind[] = ["package_author", "editor", "tims_reader", "owners",
  "retrieval", "marking", "classification", "summarization", "extraction", "run", "build",
  "agent_package"];
export type Engine = "claude" | "codex";
/** Where a kind's brain comes from: the asker's, a brain, the least
 *  stressed, or (the owners only) the other brain from the author's. */
export type EngineProvider = "requester" | "claude" | "codex" | "least_stress" | "other_than_author";
export type EngineLevel = "default" | 1 | 2 | 3 | 4;
export const ENGINE_LEVELS = [1, 2, 3, 4] as const;

export interface EngineSetting {
  provider: EngineProvider;
  level: EngineLevel;
}

/** What a kind runs on now: a brain and a level (never a model), and why
 *  (its row's brain, or `override` when the stress switch moved it). */
export interface EngineNow {
  engine: Engine;
  level: number;
  why: EngineProvider | "override";
}

export interface EngineSettings {
  kinds: Record<EngineKind, EngineSetting>;
  kinds_order: EngineKind[];
  /** Each kind's Default level. */
  default_levels: Record<EngineKind, number>;
  now: Record<EngineKind, EngineNow>;
  /** The stress switch: move off a brain behind its pace, keeping the level. */
  override_stressed: boolean;
  /** Each brain JARVIS has, with its plus/minus against its pace this week. */
  engines: { engine: Engine; provider: string; ahead: number | null; stressed: boolean }[];
  least_stressed: Engine | null;
}

/** Each engine's brain provider: the cards are by provider. */
export const ENGINE_PROVIDER: Record<Engine, string> = { claude: "anthropic", codex: "openai" };

export async function readEngines(): Promise<EngineSettings> {
  const res = await fetch("/api/settings/engines");
  if (!res.ok) throw new Error(t("left.common.serverAnswered", { status: String(res.status) }));
  return (await res.json()) as EngineSettings;
}

/** One kind's brain or level, or the stress switch; the settings as they now stand. */
export async function changeEngines(change: { kind: EngineKind; provider?: EngineProvider;
                                              level?: EngineLevel }
                                     | { override_stressed: boolean }): Promise<EngineSettings> {
  const res = await fetch("/api/settings/engines", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(change) });
  if (!res.ok) throw await refusal(res);
  return (await res.json()) as EngineSettings;
}
