"""
engine_choice.py — which brain, and at which level, each kind of agent
JARVIS starts goes on.

His design (universal Codex, section 8), made simpler (model-selection,
approved 2026-12-03 from the Settings picture): every kind of agent JARVIS
starts has two settings, a brain and a level. The kinds are the package
author (make_package's fresh author and a package run's author), agent
runs (`spawn_run` and the runs route), builds (`start_build`), agent
packages (`run_package_agent`) and each role of a package's making
(`ROLE_KINDS`). A retry is not a kind: it keeps its own run's brain and
level.

The brain (`provider`) is one of

    "requester"           the brain of whoever asks: the agent calling
                          make_package, or the brain for what he asks of it
    "claude", "codex"     that brain
    "least_stress"        the brain with the most plan left against its pace
    "other_than_author"   the owners only: the other brain from the author's

The level is "default" or 1 to 4, one of the four tiers (model_tiers.py:
1 Fable and Astra, the strongest, 2 Opus and Sol, 3 Sonnet and Terra, 4
Haiku and Luna). A level becomes the newest model of that family on that
brain (model_tiers.pick), so no setting names a model and none goes stale.
Each kind's Default is `DEFAULT_LEVEL` (Tim 2026-12-03: the author, the
editor and the reader for Tim level 2, every other kind level 3).

One switch across them, "Move off a brain in token stress"
(`override_stressed`): when on, an agent whose brain came out behind its
pace goes on the least stressed brain instead, at the same level. It wins
over a brain or model named for that one agent, which is a preference, not
a lock (Tim 2026-12-03). It never moves a run's own model held to it (a
retry, a resumed session, a pin: `kept`). Token stress is the brain
board's plus/minus figure, `usage_store.week`'s `ahead` (expected use minus
actual, percentage points, seven-day window): stressed is ahead at or
below usage_store.STRESSED_AT (-2), and between two the more stressed is
the lower,
least stressed is the highest ahead. A brain not measured is never called
stressed, nor chosen as least.

Kept in `<data>/jarvis/engines.json`, beside brains.json, so the page, the
brain's tools and make_package (another process) read the same choice. A
missing or unreadable file is the defaults below. A file in the form
before levels (`{"pick": ...}`, no `version`) is moved to this form once,
on its first read, the old file copied first to `engines.v1.json` beside it
(`migrate`).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Optional

from jarvis import brain_provider, brains_config, data_paths, model_tiers, usage_store

log = logging.getLogger("jarvis.engines")

VERSION = 2

# The roles of a package's making beside its author (sessions.py).
ROLE_KINDS = ("editor", "owners", "tims_reader", "retrieval", "marking",
              "classification", "extraction", "summarization")
KINDS = ("package_author", "run", "build", "agent_package") + ROLE_KINDS
# The names a kind or the setting had before the cooperative swarm
# (construction-drafts.md "Cooperative swarm", 2026-11-21), read in their
# successors' place from a file saved then.
WAS = {"owners": "judges", "tims_reader": "theory_of_mind_reader",
       "owners_other_brain": "judges_other_brain"}
ENGINES = brain_provider.ENGINES
OTHER_THAN_AUTHOR = "other_than_author"
PROVIDERS = ("requester", "claude", "codex", "least_stress", OTHER_THAN_AUTHOR)
# The one kind that may choose the other brain from the author's.
OTHER_THAN_AUTHOR_KINDS = ("owners",)
DEFAULT = "default"
LEVELS = model_tiers.TIERS

# Each kind's Default level (Tim 2026-12-03, approved from the Settings
# picture): the package author, the editor and the reader for Tim level 2;
# the owners, the reading roles, agent runs, builds and agent packages 3.
DEFAULT_LEVEL = {
    "package_author": 2, "editor": 2, "tims_reader": 2,
    "owners": 3, "retrieval": 3, "marking": 3, "classification": 3,
    "extraction": 3, "summarization": 3,
    "run": 3, "build": 3, "agent_package": 3,
}

DEFAULTS = {
    "package_author": {"provider": "requester", "level": DEFAULT},
    "run": {"provider": "claude", "level": DEFAULT},
    "build": {"provider": "claude", "level": DEFAULT},
    "agent_package": {"provider": "claude", "level": DEFAULT},
    # Each role on the brain of whoever asks, as its author is.
    **{kind: {"provider": "requester", "level": DEFAULT} for kind in ROLE_KINDS},
}


class Refused(ValueError):
    """A change that was not made: English words for the brain and the
    route, and a code and values the page words in its own language
    (left.brains.engines.refused.*)."""

    def __init__(self, message: str, code: str, **values: str) -> None:
        super().__init__(message)
        self.code = code
        self.values = values


@dataclass(frozen=True)
class Choice:
    engine: str               # "claude" or "codex"
    level: int                # 1 (strongest) to 4
    model: Optional[str]      # a model named for this one agent, kept as named; None: the level's
    why: str                  # "asked", "kept", the provider ("claude", "requester", ...) or "override"


# ── the stored settings ───────────────────────────────────────────────────

def _path():
    return data_paths.brains_path().with_name("engines.json")


def _level(raw) -> Optional[object]:
    if raw == DEFAULT:
        return DEFAULT
    if isinstance(raw, bool):
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n in LEVELS and str(raw).strip() == str(n) else None


def _setting(kind: str, raw) -> Optional[dict]:
    """A stored setting of the form with levels, or None."""
    if not isinstance(raw, dict):
        return None
    provider, level = raw.get("provider"), _level(raw.get("level", DEFAULT))
    if provider not in PROVIDERS or level is None:
        return None
    if provider == OTHER_THAN_AUTHOR and kind not in OTHER_THAN_AUTHOR_KINDS:
        return None
    return {"provider": provider, "level": level}


def migrate(old: dict) -> dict:
    """A file in the form before levels as one in this form (design 7):
    "requester" and "least_stress" kept with Default; a fixed brain with
    no model that brain with Default; a fixed brain with a model in a tier
    that brain at the model's tier; with a model in no tier that brain with
    Default, the old model kept as `was_model` and logged; the owners on
    the other brain from the author's (`owners_other_brain`) as the owners'
    brain, its level kept; the override as it was."""
    kinds = old.get("kinds") if isinstance(old.get("kinds"), dict) else {}

    def saved(where: dict, key: str):
        return where[key] if key in where else where.get(WAS.get(key, key))

    out: dict = {}
    for kind in KINDS:
        raw = saved(kinds, kind)
        if not isinstance(raw, dict):
            continue
        pick = raw.get("pick")
        if pick in ("requester", "least_stress"):
            out[kind] = {"provider": pick, "level": DEFAULT}
        elif pick == "fixed" and raw.get("engine") in ENGINES:
            engine, model = raw["engine"], raw.get("model")
            tier = model_tiers.tier_of(engine, model) if isinstance(model, str) and model else None
            out[kind] = {"provider": engine, "level": tier or DEFAULT}
            if model and tier is None:
                out[kind]["was_model"] = model
                log.warning(f"engines: {kind}'s model {model} is in no level; "
                            f"it is now {engine} at its Default level")
    if saved(old, "owners_other_brain"):
        owners = out.get("owners") or dict(DEFAULTS["owners"])
        out["owners"] = {**owners, "provider": OTHER_THAN_AUTHOR}
    return {"version": VERSION, "kinds": out,
            "override_stressed": bool(old.get("override_stressed"))}


def _read() -> dict:
    """The file as stored, moved to this form first when it is older."""
    path = _path()
    try:
        body = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning(f"engines: unreadable engines.json ignored ({e})")
        return {}
    if not isinstance(body, dict):
        return {}
    if body.get("version") != VERSION:
        moved = migrate(body)
        try:
            kept = path.with_name("engines.v1.json")
            if not kept.exists():
                shutil.copy2(path, kept)
            _save(moved)
            log.info(f"engines: engines.json moved to levels (the old file is {kept.name})")
        except OSError as e:
            log.warning(f"engines: engines.json could not be moved to levels ({e}); "
                        f"read as moved this time")
        return moved
    return body


def load() -> dict:
    body = _read()
    kinds = body.get("kinds") if isinstance(body.get("kinds"), dict) else {}
    return {"kinds": {k: _setting(k, kinds.get(k)) or dict(DEFAULTS[k]) for k in KINDS},
            "override_stressed": bool(body.get("override_stressed"))}


def _save(cfg: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = {"version": VERSION, "kinds": cfg.get("kinds") or {},
            "override_stressed": bool(cfg.get("override_stressed"))}
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".engines-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(kept, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def available() -> list[str]:
    """The engines that can be chosen: each brain JARVIS has (Settings,
    Brains), Claude always."""
    added = brains_config.load()["brains"]
    return [engine for engine, provider in ENGINES.items() if provider in added]


def other_engine(engine: str) -> Optional[str]:
    """The brain beside this one, or None while JARVIS has only one."""
    others = [e for e in available() if e != engine]
    return others[0] if others else None


def set_kind(kind: str, provider: Optional[str] = None, level=None) -> dict:
    """One kind's brain, its level, or both; the one not given stays as it
    was."""
    if kind not in KINDS:
        raise Refused(f"no kind of agent called {kind!r}; the kinds are {', '.join(KINDS)}",
                      "unknown-kind", kind=kind)
    if provider is None and level is None:
        raise Refused("give a brain, a level or both", "nothing-to-change")
    cfg = load()
    setting = dict(cfg["kinds"][kind])
    if provider is not None:
        if provider not in PROVIDERS:
            raise Refused(f"choose one of {', '.join(PROVIDERS)}", "unknown-provider",
                          provider=str(provider))
        if provider == OTHER_THAN_AUTHOR and kind not in OTHER_THAN_AUTHOR_KINDS:
            raise Refused("only the owners may run on the other brain from the author's",
                          "owners-only", kind=kind)
        if provider in ENGINES and provider not in available():
            raise Refused(f"{provider} is not a brain JARVIS has", "not-added", engine=provider)
        setting["provider"] = provider
    if level is not None:
        checked = _level(level)
        if checked is None:
            raise Refused(f"a level is default or one of {', '.join(map(str, LEVELS))}",
                          "unknown-level", level=str(level))
        setting["level"] = checked
    cfg["kinds"][kind] = setting
    _save(cfg)
    return cfg


def set_override(on: bool) -> dict:
    cfg = load()
    cfg["override_stressed"] = bool(on)
    _save(cfg)
    return cfg


def level_of(kind: str, setting: Optional[dict] = None) -> int:
    """The level a kind runs at: its row's, else its Default's."""
    level = (setting or load()["kinds"][kind])["level"]
    return DEFAULT_LEVEL[kind] if level == DEFAULT else int(level)


# ── token stress ──────────────────────────────────────────────────────────

def stress(engine: str) -> Optional[float]:
    """The brain board's plus/minus for this engine's brain: `ahead` in
    percentage points, or None while it is not measured."""
    week = usage_store.week(service=ENGINES[engine])
    return week["ahead"] if week.get("measured") else None


def stressed(engine: str) -> bool:
    return usage_store.is_stressed(stress(engine))


def least_stressed(engines: Optional[list[str]] = None) -> Optional[str]:
    """The measured brain with the highest ahead (the first listed on a
    tie), or None when none is measured."""
    measured = [(stress(e), i, e) for i, e in enumerate(engines or available())]
    measured = [(ahead, i, e) for ahead, i, e in measured if ahead is not None]
    if not measured:
        return None
    return max(measured, key=lambda m: (m[0], -m[1]))[2]


# ── the choice ────────────────────────────────────────────────────────────

def _brain(kind: str, provider: str, requester: Optional[str],
           author_engine: Optional[str]) -> str:
    """The brain a row's provider gives."""
    if provider in ENGINES:
        return provider
    if provider == "requester":
        return requester if requester in ENGINES else "claude"
    if provider == "least_stress":
        return least_stressed() or "claude"
    # The other brain from the author's: the author's as it runs, else as
    # the author's row would put it now.
    author = author_engine if author_engine in ENGINES else choose(
        "package_author", requester=requester).engine
    return other_engine(author) or author


def choose(kind: str, *, engine: Optional[str] = None, model: Optional[str] = None,
           level: Optional[int] = None, requester: Optional[str] = None,
           author_engine: Optional[str] = None, kept: bool = False) -> Choice:
    """The brain and level for one agent of `kind` (approved 2026-12-03):
    start from a brain or model named for this one agent (`engine`,
    `model`; a model in a family is read as that brain at its level;
    `level`, a level named for it, as a family said by its name: "Sol" is
    Codex at level 2), else the kind's row; if the stress switch is on and that brain is behind its
    pace, move to the least stressed brain, keeping the level (this wins
    over a named choice, never over `kept`, a run's own model held to it);
    the level is the named model's, else the row's, else Default's.
    `requester` is the engine of whoever asks; `author_engine` the author's
    brain, for the owners' other brain from the author's."""
    if engine is not None and engine not in ENGINES:
        raise Refused(f"no engine called {engine!r}", "unknown-engine", engine=engine)
    if kind not in KINDS:
        raise Refused(f"no kind of agent called {kind!r}", "unknown-kind", kind=kind)
    cfg = load()
    setting = cfg["kinds"][kind]
    if level is not None and level not in LEVELS:
        raise Refused(f"no level {level}", "unknown-level", level=str(level))
    named_level, level = level, level_of(kind, setting)
    if engine or model or named_level:
        chosen = engine or next(
            (e for e in ENGINES if model and model_tiers.tier_of(e, model)), None) \
            or _brain(kind, setting["provider"], requester, author_engine)
        level = (model_tiers.tier_of(chosen, model) if model else None) or named_level or level
        # A family name ("opus") is its level, so it too is the newest of
        # its family; a full name is kept as named.
        named = None if (model and model == model_tiers.family_of(chosen, level)
                         and chosen == "claude") else (model or None)
        choice = Choice(chosen, level, named, "kept" if kept else "asked")
        moves = not kept
    else:
        provider = setting["provider"]
        choice = Choice(_brain(kind, provider, requester, author_engine), level, None, provider)
        moves = provider != "least_stress"
    calmer = moved_by_stress(choice.engine, cfg) if moves else None
    if calmer:
        return Choice(calmer, choice.level, None, "override")
    return choice


def moved_by_stress(engine: str, cfg: Optional[dict] = None) -> Optional[str]:
    """The least stressed brain an agent on `engine` moves to when the
    stress switch is on and `engine` is behind its pace, else None: the
    one test a new agent and a retry (approved 2026-12-03) both go by."""
    cfg = cfg if cfg is not None else load()
    if not (cfg["override_stressed"] and stressed(engine)):
        return None
    calmer = least_stressed()
    return calmer if calmer and calmer != engine else None


def now(kind: str, requester: Optional[str] = None) -> dict:
    """What a kind runs on now, as its row says it (the asker taken as the
    brain running when none is given): its brain, level and why; no model,
    since Settings shows none."""
    choice = choose(kind, requester=requester)
    return {"engine": choice.engine, "level": choice.level, "why": choice.why}


def view(requester: Optional[str] = None) -> dict:
    """Every setting with the figures it is decided on, for the page and
    the brain alike: each kind's brain and level, its Default level, what
    it runs on now (brain and level), the switch, and each brain's plus or
    minus this week."""
    cfg = load()
    engines = []
    for engine in available():
        ahead = stress(engine)
        engines.append({"engine": engine, "provider": ENGINES[engine], "ahead": ahead,
                        "stressed": usage_store.is_stressed(ahead)})
    return {**cfg, "kinds_order": list(KINDS), "default_levels": dict(DEFAULT_LEVEL),
            "levels": list(LEVELS), "providers": list(PROVIDERS),
            "now": {k: now(k, requester) for k in KINDS},
            "engines": engines, "least_stressed": least_stressed()}
