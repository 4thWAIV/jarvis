"""
model_tiers.py — the four model tiers, and finding a model that works.

Tim approved the model tiers on 2026-11-18: Fable and Astra in tier 1,
Opus and Sol in tier 2, Sonnet and Terra in tier 3, Haiku and Luna in tier 4.
Tim approved keeping the assignments in code on 2026-11-19. Each model
family has its own line, so its tier can be changed independently. The scored
ranking (model-ranking.md) replaces it later, when there is data.

How a family becomes a model (`resolve`):
- Claude: the family name is Claude Code's alias, which always means the
  latest model (v1: latest only; the team server may give older versions'
  names later).
- Codex: every model of the family in the app server's live `model/list`,
  newest first, ordered by the version in its name (gpt-6.2 above gpt-6.1
  above gpt-6). A family pinned to an older version is named in full in
  `PINNED`.

Levels (approved 2026-12-03, model-selection): every kind of agent has a
level, 1 (the strongest) to 4, a tier by another name; engine_choice gives
its brain and level, and `pick` makes the level the newest model of its
family on that brain, for every kind, runs, builds and agent packages
included. It never fails for want of a model: one the brain refuses or
does not list is replaced (`order`, `replacement`) by the next stronger
level on the same brain, then the same level on the other brain, then the
next weaker level on the same brain; within a level newest to oldest, the
next stronger level's oldest available to newest (his word of 2026-11-19).
`NoModel` is left only for no model at any of them. A model the brain
lists but refuses when asked is replaced the same way (sessions.ChatSession,
run_executor, package_author).

`sweep` is the older form of the same walk within one brain (a tier, then
the next one up), kept for Codex's fallback model when nothing names one
(codex_provider.fallback_model), the last guard.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator, Optional

# Each brain's model families and their tier: one line a family.
FAMILY_TIER: dict[str, dict[str, int]] = {
    "claude": {
        "fable": 1,
        "opus": 2,
        "sonnet": 3,
        "haiku": 4,
    },
    "codex": {
        "astra": 1,
        "sol": 2,
        "terra": 3,
        "luna": 4,
    },
}

# A family held to an older version, named in full ("terra": "gpt-6.1-terra").
# Empty: every family resolves to its newest listed version.
PINNED: dict[str, dict[str, str]] = {"claude": {}, "codex": {}}

TIERS = (1, 2, 3, 4)

# The tier each brain starts on when brains.json names no model: Claude's
# sonnet and Codex's terra, as before there were tiers.
DEFAULT_TIER = 3

_CODEX_MODEL = re.compile(r"gpt-(\d+(?:\.\d+)*)-([a-z]+)")


class NoModel(LookupError):
    """A sweep that found no model: the job goes to Error."""


def families(engine: str) -> list[str]:
    """The engine's families, strongest first."""
    return sorted(FAMILY_TIER[engine], key=lambda f: FAMILY_TIER[engine][f])


def family_of(engine: str, tier: int) -> str:
    """The engine's family in this tier."""
    for family, at in FAMILY_TIER[engine].items():
        if at == tier:
            return family
    raise KeyError(f"{engine} has no family in tier {tier}")


def tier_of(engine: str, model: str) -> Optional[int]:
    """The tier a model (a family alias or a full name) is in, or None."""
    family = model if engine == "claude" else _codex_family(model)
    return FAMILY_TIER[engine].get(family or "")


def _codex_family(model: str) -> Optional[str]:
    found = _CODEX_MODEL.fullmatch(model or "")
    return found.group(2) if found else None


def _codex_version(model: str) -> tuple[int, ...]:
    found = _CODEX_MODEL.fullmatch(model)
    return tuple(int(p) for p in found.group(1).split(".")) if found else ()


def resolve(engine: str, family: str, listed: list[str]) -> list[str]:
    """The family's models that are available, newest first."""
    pinned = PINNED.get(engine, {}).get(family)
    if pinned:
        return [pinned] if pinned in listed else []
    if engine == "claude":
        return [family] if family in listed else []
    found = [m for m in listed if _codex_family(m) == family]
    return sorted(found, key=_codex_version, reverse=True)


def sweep(engine: str, tier: int, listed: list[str]) -> list[str]:
    """Every model to try for this tier, in order: the expected family's
    versions newest to oldest, then the next model up's versions oldest
    available to newest (none above tier 1)."""
    order = list(resolve(engine, family_of(engine, tier), listed))
    if tier > 1:
        order += list(reversed(resolve(engine, family_of(engine, tier - 1), listed)))
    return order


def first(engine: str, tier: int, listed: list[str]) -> str:
    """The first model the sweep finds. Raises NoModel."""
    found = sweep(engine, tier, listed)
    if not found:
        raise NoModel(f"no {engine} model in tier {tier} or the next one up is available "
                      f"(listed: {', '.join(listed) or 'none'})")
    return found[0]


# ── the order a refused or missing model is replaced in ───────────────────
#
# Approved 2026-12-03 (model-selection, "Never fail for want of a model"): a
# level becomes the newest model of its family on its brain; one the brain
# refuses, or does not list, is replaced by, in order, the next stronger
# level on the same brain, the same level on the other brain, then the next
# weaker level on the same brain. Within a level its versions go newest to
# oldest; the next stronger level's oldest available to newest, as the sweep
# has gone since his word of 2026-11-19.

@dataclass(frozen=True)
class Candidate:
    engine: str
    model: str
    tier: int                 # the level it is at


def order(engine: str, tier: int, listed: Callable[[str], list[str]], *,
          other: Optional[str] = None, model: Optional[str] = None) -> Iterator[Candidate]:
    """Every model to try, in the approved order, each once: `model` first
    when one was named for this agent (or a retry ran on it) and its brain
    still offers it (Claude's full names are not listed, so a Claude model
    is always tried), then the level's own versions, the next stronger
    level's, the other brain's at the same level (`other`, the brain beside
    this one, None with one brain), and the next weaker level's. Lazy: a
    brain's list is read only once its turn comes."""
    seen: set[tuple[str, str]] = set()

    def fresh(found: Iterable[Candidate]) -> Iterator[Candidate]:
        for c in found:
            if (c.engine, c.model) not in seen:
                seen.add((c.engine, c.model))
                yield c

    def level(on: str, at: int, oldest_first: bool = False) -> list[Candidate]:
        found = resolve(on, family_of(on, at), listed(on))
        return [Candidate(on, m, at) for m in (reversed(found) if oldest_first else found)]

    if model and (engine == "claude" or model in listed(engine)):
        yield from fresh([Candidate(engine, model, tier)])
    yield from fresh(level(engine, tier))
    if tier > min(TIERS):
        yield from fresh(level(engine, tier - 1, oldest_first=True))
    if other and other != engine:
        yield from fresh(level(other, tier))
    if tier < max(TIERS):
        yield from fresh(level(engine, tier + 1))


def replacement(engine: str, tier: int, tried: Iterable[tuple[str, str]],
                listed: Optional[Callable[[str], list[str]]] = None, *,
                other: Optional[str] = None, model: Optional[str] = None) -> Optional[Candidate]:
    """The next model in the approved order that has not been tried (by
    engine and model), or None when every one has."""
    gone = {(e, m) for e, m in tried}
    for c in order(engine, tier, listed or listed_models, other=other, model=model):
        if (c.engine, c.model) not in gone:
            return c
    return None


# ── the brain and model an agent runs on ──────────────────────────────────

@dataclass(frozen=True)
class Pick:
    engine: str               # "claude" or "codex"
    model: str
    tier: int                 # the level it was chosen at
    why: str                  # engine_choice's reason, "resumed" or "kept"
    # The order, for the job's log and the session's sweep: each a Candidate,
    # or a model on `engine` by its name alone.
    tried: list = field(default_factory=list)

    @property
    def candidates(self) -> list[Candidate]:
        """`tried` as Candidates, the first `model` when it is empty."""
        out = []
        for c in self.tried or [self.model]:
            out.append(c if isinstance(c, Candidate)
                       else Candidate(self.engine, c, tier_of(self.engine, c) or self.tier))
        return out


# Each brain's list, read at most once a minute in one process: a package
# run picks many roles, and Codex's list starts its app server.
_LISTED: dict[str, tuple[float, list[str]]] = {}
LISTED_FRESH_SEC = 60.0


def listed_models(engine: str) -> list[str]:
    """The models the engine offers now (its provider's own list)."""
    import time
    from jarvis import brain_provider
    now = time.monotonic()
    had = _LISTED.get(engine)
    if had is not None and now - had[0] < LISTED_FRESH_SEC:
        return list(had[1])
    found = list(brain_provider.provider(brain_provider.ENGINES[engine]).models())
    _LISTED[engine] = (now, found)
    return list(found)


def pick(kind: str, *, requester: Optional[str] = None,
         engine: Optional[str] = None, model: Optional[str] = None,
         level: Optional[int] = None, author_engine: Optional[str] = None, kept: bool = False,
         listed: Optional[Callable[[str], list[str]]] = None,
         refused: Optional[dict[str, list[str]]] = None, lazy: bool = False) -> Pick:
    """The brain, level and model for one agent of `kind` (engine_choice
    decides the brain and level; here the level becomes the newest model of
    its family on that brain, and the order behind it). `engine`, `model`
    and `level` are what was named for this one; `kept`, the run's own model
    held to it (a pin), never moved; `author_engine` the author's brain, for
    the owners' "the other brain from the author's"; `refused`, by engine,
    the models the brain refused before in the same package's runs
    (step_cache.refused), passed over as the sweep passed over them, so the
    model picked is the one the sweep ends on. `lazy`: only the first model
    is found (a run's later ones are found when it needs them). Raises
    NoModel only when no brain offers a model at the level, the next
    stronger or the next weaker one."""
    from jarvis import engine_choice
    listed = listed or listed_models
    choice = engine_choice.choose(kind, engine=engine, model=model, level=level,
                                  requester=requester, author_engine=author_engine, kept=kept)
    gone = {(e, m) for e, ms in (refused or {}).items() for m in ms or ()}
    other = engine_choice.other_engine(choice.engine)
    found: list[Candidate] = []
    for c in order(choice.engine, choice.level, listed, other=other, model=choice.model):
        if (c.engine, c.model) in gone:
            continue
        found.append(c)
        if lazy:
            break
    if not found:
        raise NoModel(f"no {choice.engine} model at level {choice.level}, the next level up "
                      f"or down, nor on the other brain, is available "
                      f"(listed: {', '.join(listed(choice.engine)) or 'none'})")
    first = found[0]
    return Pick(first.engine, first.model, first.tier, choice.why, found)


# ── how much a model takes and gives in one turn ──────────────────────────

# Each family's context window and the most it answers in one turn, in
# tokens, where its brain's own model list does not say (Mark rebuilt for
# speed, Tim 2026-11-21: a page fits the model's window with the
# instructions, room for the answer and room to spare). Codex's list
# (`models_cache.json` in JARVIS's Codex home) gives each model's window;
# neither brain lists what a model answers at most, so that is here for
# both, on the low side.
WINDOW: dict[str, dict[str, int]] = {
    "claude": {"fable": 200_000, "opus": 200_000, "sonnet": 200_000, "haiku": 200_000},
    "codex": {"astra": 272_000, "sol": 272_000, "terra": 272_000, "luna": 272_000},
}
ANSWER_MOST: dict[str, int] = {"claude": 32_000, "codex": 100_000}

# How many of a role's calls each brain is given at once: Claude the three
# a managed run is held to (run_executor's permits); Codex ten, a call it
# refuses as rate-limited pausing every worker (pages.run), each such hit
# counted in the step's report (2026-11-21: three to ten; Claude stays at
# three until ten is measured safe on it).
PARALLEL: dict[str, int] = {"claude": 3, "codex": 10}


def _listed_window(model: str) -> Optional[int]:
    """The model's usable window as Codex's own model list gives it (its
    window times the share Codex lets a turn use), or None when the list
    does not name it."""
    import json
    from jarvis import data_paths
    try:
        listed = json.loads((data_paths.codex_home() / "models_cache.json").read_text())
    except (OSError, ValueError):
        return None
    for entry in listed.get("models") or [] if isinstance(listed, dict) else []:
        if isinstance(entry, dict) and entry.get("slug") == model:
            window = entry.get("context_window")
            share = entry.get("effective_context_window_percent") or 100
            if isinstance(window, int) and window > 0:
                return window * int(share) // 100
    return None


def context_window(engine: str, model: str) -> int:
    """A model's context window in tokens: its brain's own list where it
    gives one (Codex), else its family's in `WINDOW`."""
    if engine == "codex":
        found = _listed_window(model)
        if found:
            return found
    family = model if engine == "claude" else (_codex_family(model) or "")
    table = WINDOW[engine]
    return table.get(family, min(table.values()))


def answer_most(engine: str) -> int:
    """The most a model of this brain answers in one turn, in tokens."""
    return ANSWER_MOST[engine]
