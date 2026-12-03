/**
 * The Settings view's Brains section: a card for each brain JARVIS has, and
 * a way to add the others.
 *
 * A card shows the brain's logo and plan, its model (from the brain's own
 * list), any setup check that is not passing, with what to do about it
 * (passing checks are the ordinary state and are not listed), a sign-in button for a brain that signs in from here
 * (Codex: the page opens ChatGPT's sign-in in a new tab, and the card turns
 * when Codex reports it finished), and "Start with this brain", one choice
 * across the cards, which takes effect at the next start. The brain running
 * now is marked. Switching the running brain is not here yet: it needs a
 * handover, because a new brain is a new conversation.
 *
 * Each card is a target by its brain, with its model, checks, sign-in,
 * start choice and Remove as parts; each Add button is one too
 * (SettingsRow.tsx).
 *
 * Below the cards, which brain and level each kind of agent JARVIS starts
 * goes on (engine_choice.py, /api/settings/engines; the brain's
 * engine_settings and set_engine_setting are the same; the approved
 * picture, model-selection/settings-mockup.html): each brain's plus or
 * minus against its pace this week, the one switch that moves an agent off
 * a brain in token stress keeping its level, and a table of every kind with
 * its brain (the same as the asker, Claude, Codex, the least token stress,
 * and for the owners the other brain from the author's), its level
 * (Default, which names its number, or 1 to 4) and what runs right now, by
 * brain and level and why. No model is named: a level is the newest model
 * of its family on that brain (model_tiers).
 */

import { useState } from "react";
import { addBrain, brainsChanged, brainsMayHaveChanged, changeEngines, ENGINE_KINDS, ENGINE_LEVELS,
         ENGINE_PROVIDER, listBrains, readEngines, removeBrain, setDefault, setModel, startSignIn,
         type BrainCard, type BrainCheck, type Engine, type EngineKind, type EngineLevel,
         type EngineProvider, type EngineSetting, type EngineSettings } from "./brains";
import { useLiveRead } from "./liveRead";
import { useT, type Translate } from "./locale";
import { PROVIDERS } from "./providers";
import { SettingsRow, useSettingsItem, useSettingsRow, type SettingsItem } from "./SettingsRow";
import { StatusDot } from "./StatusDot";

// How each setup check is named on its card, by the check's name; a
// product's own name is kept as it is. A check's message and remedy are
// preflight's own words, shown as they came.
const CHECK_LABEL: Record<string, (t: Translate) => string> = {
  claude_cli: () => "Claude Code", claude_login: (t) => t("left.brains.check.signedIn"),
  anthropic_key_leftover: (t) => t("left.brains.check.noApiKey"),
  codex_cli: () => "Codex", codex_login: (t) => t("left.brains.check.signedIn"),
};

const DOT = { ok: "green", warn: "yellow", fail: "red" } as const;

export function BrainsSection() {
  const t = useT();
  // Read when Settings opens, on every reconnect and whenever the brains
  // change, and retried until read.
  const live = useLiveRead(() => listBrains(), [brainsChanged]);
  const cards = live.value;
  const [problem, setProblem] = useState<string | null>(null);

  // A change here is a change everywhere: the orb and Diagnostics read the
  // brains again too.
  const act = (work: Promise<unknown>) =>
    work.then(() => { setProblem(null); brainsMayHaveChanged(); })
      .catch((e: Error) => setProblem(e.message));

  if (!cards) {
    return <p className="settings-hint read-failure">
      {live.error ? t("left.brains.unreadable", { error: live.error }) : t("left.brains.reading")}
    </p>;
  }
  const added = cards.filter((c) => c.added);
  const others = cards.filter((c) => !c.added);
  return (
    <div className="brains">
      {live.error && <p className="settings-hint read-failure">
        {t("left.brains.staleRead", { error: live.error })}</p>}
      {problem && <p className="settings-hint">{problem}</p>}
      <div className="brain-cards">
        {added.map((card) => (
          <BrainCardView key={card.name} card={card} act={act} onProblem={setProblem} />
        ))}
      </div>
      {others.length > 0 && (
        <div className="settings-actions brain-add">
          {others.map((card) => <AddBrain key={card.name} card={card} act={act} />)}
        </div>
      )}
      <EngineChoices cards={added} />
    </div>
  );
}

const KIND_ITEM: Record<EngineKind, SettingsItem> = {
  package_author: "enginePackageAuthor", run: "engineRun", build: "engineBuild",
  agent_package: "engineAgentPackage", editor: "engineEditor", owners: "engineOwners",
  tims_reader: "engineTimsReader", retrieval: "engineRetrieval",
  marking: "engineMarking", classification: "engineClassification", extraction: "engineExtraction",
  summarization: "engineSummarization",
};

/** The order Settings lists the kinds in: the approved picture's, as
 *  brains.ts gives it, whatever order the server keeps them in. */
function listed(order: EngineKind[]): EngineKind[] {
  return [...ENGINE_KINDS.filter((k) => order.includes(k)), ...order.filter((k) => !ENGINE_KINDS.includes(k))];
}

function EngineChoices({ cards }: { cards: BrainCard[] }) {
  const t = useT();
  const live = useLiveRead(() => readEngines(), [brainsChanged]);
  const [shown, setShown] = useState<EngineSettings | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const read = shown ?? live.value;
  // Until they are read the same rows are drawn, idle, so nothing below
  // moves when they arrive (a section scrolled to stays in view).
  const settings = read ?? waiting(cards);
  const overrideUi = useSettingsItem("engineOverride", t("left.brains.engines.override"));
  const title = (engine: Engine) =>
    cards.find((c) => c.name === ENGINE_PROVIDER[engine])?.title ?? engine;
  const change = (work: Promise<EngineSettings>) =>
    work.then((next) => { setShown(next); setProblem(null); })
      .catch((e: Error) => setProblem(e.message));
  const engines = (Object.keys(ENGINE_PROVIDER) as Engine[])
    .filter((engine) => cards.some((c) => c.name === ENGINE_PROVIDER[engine]));
  return (
    <div className="brain-engines">
      <h4>{t("left.brains.engines.heading")}</h4>
      {problem && <p className="settings-hint read-failure">{problem}</p>}
      <div className="engine-paces">
        {settings.engines.map((e) => (
          <p key={e.engine} className="engine-pace">
            <b>{title(e.engine)}</b>{" "}
            {e.ahead === null
              ? t("left.brains.engines.notMeasured")
              : <>{t("left.brains.engines.thisWeek")}{" "}
                  <span className={e.stressed ? "engine-pace-behind" : "engine-pace-ahead"}>
                    {(e.ahead > 0 ? "+" : "") + e.ahead.toFixed(1)}</span>
                  {e.stressed && <> {t("left.brains.engines.inStress")}</>}</>}
          </p>
        ))}
        <p className="settings-hint">{t("left.brains.engines.paceHint")}</p>
      </div>
      <div className="engine-switch-row">
        <button id="engine-override" type="button" role="switch" className="engine-switch"
                data-ui-action="domain" ref={overrideUi.whole} disabled={!read}
                aria-checked={settings.override_stressed}
                aria-labelledby="engine-override-label"
                onClick={() => change(changeEngines({ override_stressed: !settings.override_stressed }))} />
        <div>
          <b id="engine-override-label" ref={overrideUi.part("label")}>
            {t("left.brains.engines.override")}</b>
          <p className="settings-hint">{t("left.brains.engines.overrideHint")}</p>
        </div>
      </div>
      <table className="engine-table">
        <thead>
          <tr>
            <th>{t("left.brains.engines.column.kind")}</th>
            <th>{t("left.brains.engines.column.brain")}</th>
            <th>{t("left.brains.engines.column.level")}</th>
            <th>{t("left.brains.engines.column.now")}</th>
          </tr>
        </thead>
        <tbody>
          {listed(settings.kinds_order).map((kind) => (
            <EngineKindRow key={kind} kind={kind} settings={settings} engines={engines}
                           title={title} disabled={!read}
                           onChange={(next) => change(changeEngines({ kind, ...next }))} />
          ))}
        </tbody>
      </table>
      <p className="settings-hint">{t("left.brains.engines.askerHint")}</p>
      {settings.engines.length < 2 && (
        <p className="settings-hint">{t("left.brains.engines.ownersOneBrain")}</p>
      )}
    </div>
  );
}

/** The settings' shape before they are read: every kind on its Default,
 *  every brain the cards show, nothing measured. */
function waiting(cards: BrainCard[]): EngineSettings {
  const kinds_order = ENGINE_KINDS;
  const engines = (Object.keys(ENGINE_PROVIDER) as Engine[])
    .filter((engine) => cards.some((c) => c.name === ENGINE_PROVIDER[engine]));
  const first: Engine = engines[0] ?? "claude";
  return {
    kinds: Object.fromEntries(kinds_order.map((k) => [k, { provider: "requester", level: "default" }])) as
      Record<EngineKind, EngineSetting>,
    kinds_order,
    default_levels: Object.fromEntries(kinds_order.map((k) => [k, 3])) as Record<EngineKind, number>,
    now: Object.fromEntries(kinds_order.map((k) => [k, { engine: first, level: 3, why: "requester" }])) as
      EngineSettings["now"],
    override_stressed: false, least_stressed: null,
    engines: engines.map((engine) => ({ engine, provider: ENGINE_PROVIDER[engine], ahead: null, stressed: false })),
  };
}

/** Why a kind runs where it does now, in the reader's words. */
function nowWhy(t: Translate, kind: EngineKind, settings: EngineSettings,
                title: (engine: Engine) => string): string {
  const now = settings.now[kind];
  const provider = settings.kinds[kind].provider;
  const author = settings.now.package_author?.engine;
  const why = provider === "other_than_author"
    ? t("left.brains.engines.why.other_than_author", { brain: author ? title(author) : "" })
    : t(`left.brains.engines.why.${provider}`);
  if (now.why !== "override") return why;
  const from = settings.engines.find((e) => e.engine !== now.engine);
  return `${why}; ${t("left.brains.engines.why.moved", { brain: from ? title(from.engine) : "" })}`;
}

function EngineKindRow({ kind, settings, engines, title, disabled, onChange }: {
  kind: EngineKind;
  settings: EngineSettings;
  engines: Engine[];
  title: (engine: Engine) => string;
  disabled: boolean;
  onChange: (change: { provider?: EngineProvider; level?: EngineLevel }) => void;
}) {
  const t = useT();
  const label = t(`left.brains.engines.kind.${kind}`);
  const ui = useSettingsItem(KIND_ITEM[kind], label);
  const setting = settings.kinds[kind];
  const now = settings.now[kind];
  const providers: EngineProvider[] = [
    ...(kind === "owners" ? ["other_than_author" as const] : []),
    "requester", ...engines, "least_stress"];
  // A brain the row names that is no longer added is still shown as set.
  if (!providers.includes(setting.provider)) providers.push(setting.provider);
  return (
    <tr>
      <td><label ref={ui.part("label")} htmlFor={`engine-${kind}`}>{label}</label></td>
      <td>
        <select id={`engine-${kind}`} data-ui-action="domain" ref={ui.whole} disabled={disabled}
                value={setting.provider}
                onChange={(e) => onChange({ provider: e.target.value as EngineProvider })}>
          {providers.map((p) => (
            <option key={p} value={p}>
              {p === "claude" || p === "codex" ? title(p) : t(`left.brains.engines.provider.${p}`)}
            </option>))}
        </select>
      </td>
      <td>
        <select data-ui-action="domain" ref={ui.part("level")} disabled={disabled}
                aria-label={t("left.brains.engines.levelOf", { kind: label })}
                value={String(setting.level)}
                onChange={(e) => onChange({ level: e.target.value === "default" ? "default"
                                                     : Number(e.target.value) as EngineLevel })}>
          <option value="default">
            {t("left.brains.engines.level.default", { level: String(settings.default_levels[kind]) })}
          </option>
          {ENGINE_LEVELS.map((level) => (
            <option key={level} value={String(level)}>{t(`left.brains.engines.level.${level}`)}</option>))}
        </select>
      </td>
      <td ref={ui.part("now")}>
        <span className={`engine-now engine-now-${now.engine}`}>
          {t("left.brains.engines.now", { brain: title(now.engine), level: String(now.level) })}
        </span>
        <span className={now.why === "override" ? "engine-why moved" : "engine-why"}>
          {nowWhy(t, kind, settings, title)}
        </span>
      </td>
    </tr>
  );
}

function AddBrain({ card, act }: { card: BrainCard; act: (work: Promise<unknown>) => void }) {
  const t = useT();
  const words = t("left.brains.add", { brain: card.title });
  const ui = useSettingsRow("brainAdd", card.name, words);
  return (
    <button data-ui-action="domain" className="settings-btn" ref={ui.whole}
            onClick={() => act(addBrain(card.name))}>{words}</button>
  );
}

function BrainCardView({ card, act, onProblem }: {
  card: BrainCard;
  act: (work: Promise<unknown>) => void;
  onProblem: (problem: string) => void;
}) {
  const t = useT();
  const logo = PROVIDERS[card.name]?.logo;
  const [signing, setSigning] = useState(false);
  const signedIn = card.account?.signed_in ?? false;
  const ui = useSettingsRow("brainCard", card.name, card.title);
  const failing = (card.checks ?? []).filter((check) => check.status !== "ok");

  const signIn = async () => {
    setSigning(true);
    try {
      const url = await startSignIn(card.name);
      window.open(url, "_blank", "noopener");
    } catch (e) {
      setSigning(false);
      onProblem((e as Error).message);
    }
  };

  return (
    <div className={`brain-card${card.active ? " active" : ""}`} data-brain={card.name} ref={ui.whole}>
      {card.active && <span className="brain-card-state">{t("left.brains.inUse")}</span>}
      <div className="brain-card-head">
        {logo && <img className="brain-card-logo" src={logo} alt="" />}
        <span className="brain-card-title">{card.title}</span>
        {card.account?.plan && <span className="brain-card-plan">{t("left.brains.plan", { plan: card.account.plan })}</span>}
      </div>

      <SettingsRow label={t("left.brains.model")} htmlFor={`brain-model-${card.name}`}>
        <select data-ui-action="domain" id={`brain-model-${card.name}`} value={card.model} ref={ui.part("model")}
                onChange={(e) => act(setModel(card.name, e.target.value))}>
          {(card.models ?? [card.model]).map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
      </SettingsRow>

      {failing.length > 0 && (
        <div className="brain-checks" ref={ui.part("checks")}>
          {/* Signing in is one of each brain's own checks, so it is said once, there. */}
          {failing.map((check) => <CheckRow key={check.name} check={check} />)}
        </div>
      )}

      {card.signs_in_here && !signedIn && (
        <button data-ui-action="sign-in" className="settings-btn primary" onClick={signIn} disabled={signing}
                ref={ui.part("signIn")}>
          {t(signing ? "left.brains.signingIn" : "left.brains.signInChatGpt")}
        </button>
      )}

      <div className="brain-card-foot">
        <label className="brain-default" ref={ui.part("startWith")}>
          <input data-ui-action="domain" type="radio" name="brain-default" checked={card.default}
                 onChange={() => act(setDefault(card.name))} />
          {t("left.brains.startWith")}
        </label>
        {!card.default && card.name !== "anthropic" && (
          <button data-ui-action="domain" className="settings-btn brain-remove" ref={ui.part("remove")}
                  onClick={() => act(removeBrain(card.name))}>
            {t("left.brains.remove")}
          </button>
        )}
      </div>
    </div>
  );
}

function CheckRow({ check }: { check: BrainCheck }) {
  const t = useT();
  return (
    <div className="check-row" title={check.remedy ?? ""}>
      <StatusDot status={DOT[check.status]} />
      <span>{CHECK_LABEL[check.name]?.(t) ?? check.name}</span>
      <span className="status-detail" data-original-detail="">{check.message}</span>
      {check.remedy && <p className="settings-hint" data-original-detail="">{check.remedy}</p>}
    </div>
  );
}
