"""Which brain and level each kind of agent JARVIS starts goes on
(engine_choice.py, approved 2026-12-03): each kind's brain (the same as the
asker, Claude, Codex, the least token stress, and for the owners the other
brain from the author's) and its level (Default or 1 to 4), one stress
switch that moves an agent off a brain behind its pace keeping its level,
and engines.json moved once to that form, the old file copied first. Token
stress is the brain board's plus/minus (usage_store.week's `ahead`)."""
import json
import time

import pytest

from jarvis import brains_config, engine_choice, usage_store


def _week(service: str, used: float) -> None:
    """A seven-day reading half way through its week: expected 50%, so
    `ahead` is 50 - used."""
    usage_store.record({"status": "allowed", "unifiedWindows": {"seven_day": {
        "utilization": used / 100.0, "resetsAt": time.time() + 3.5 * 24 * 3600}}},
        provider={"service": service, "subscription": "max"})


@pytest.fixture
def both():
    brains_config.add("openai")


# --- defaults ----------------------------------------------------------------

def test_defaults_author_editor_and_reader_at_two_every_other_kind_at_three():
    assert {k for k, v in engine_choice.DEFAULT_LEVEL.items() if v == 2} == \
        {"package_author", "editor", "tims_reader"}
    assert {k for k, v in engine_choice.DEFAULT_LEVEL.items() if v == 3} == \
        set(engine_choice.KINDS) - {"package_author", "editor", "tims_reader"}


def test_with_nothing_set_each_kind_runs_on_its_default_level():
    assert engine_choice.choose("run") == engine_choice.Choice("claude", 3, None, "claude")
    assert engine_choice.choose("package_author", requester="codex") == \
        engine_choice.Choice("codex", 2, None, "requester")
    assert engine_choice.choose("package_author").engine == "claude"
    assert engine_choice.load()["kinds"]["owners"] == {"provider": "requester",
                                                       "level": "default"}


# --- each kind's brain and level ---------------------------------------------

def test_a_brain_and_a_level_are_two_settings(both):
    engine_choice.set_kind("build", "codex")
    assert engine_choice.choose("build") == engine_choice.Choice("codex", 3, None, "codex")
    engine_choice.set_kind("build", level="1")
    assert engine_choice.choose("build") == engine_choice.Choice("codex", 1, None, "codex")
    engine_choice.set_kind("build", level="default")
    assert engine_choice.choose("build").level == 3
    # Each kind is its own setting.
    assert engine_choice.choose("run").engine == "claude"


def test_least_token_stress(both):
    engine_choice.set_kind("agent_package", "least_stress")
    _week("anthropic", 30)
    _week("openai", 45)
    assert engine_choice.choose("agent_package") == \
        engine_choice.Choice("claude", 3, None, "least_stress")


def test_the_owners_on_the_other_brain_from_the_author_s(both):
    engine_choice.set_kind("owners", "other_than_author", "2")
    assert engine_choice.choose("owners", author_engine="claude") == \
        engine_choice.Choice("codex", 2, None, "other_than_author")
    assert engine_choice.choose("owners", author_engine="codex").engine == "claude"
    # With no author given, the author's own row decides it.
    engine_choice.set_kind("package_author", "codex")
    assert engine_choice.choose("owners").engine == "claude"


def test_only_the_owners_may_take_the_other_brain_from_the_author_s(both):
    with pytest.raises(engine_choice.Refused) as e:
        engine_choice.set_kind("editor", "other_than_author")
    assert e.value.code == "owners-only"


def test_with_one_brain_the_owners_other_brain_is_that_brain():
    engine_choice.set_kind("owners", "other_than_author")
    assert engine_choice.choose("owners", author_engine="claude").engine == "claude"


def test_no_check_box_for_the_owners_is_left():
    assert "owners_other_brain" not in engine_choice.load()
    assert not hasattr(engine_choice, "set_owners_other_brain")


def test_settings_name_no_model(both):
    view = engine_choice.view("claude")
    assert set(view["now"]["run"]) == {"engine", "level", "why"}
    for setting in view["kinds"].values():
        assert set(setting) == {"provider", "level"}


# --- the stress switch -------------------------------------------------------

def test_token_stress_is_the_board_s_plus_minus(both):
    _week("anthropic", 70)                 # 20 points behind its pace
    _week("openai", 30)                    # 20 ahead
    assert engine_choice.stress("claude") == -20.0
    assert engine_choice.stressed("claude") and not engine_choice.stressed("codex")
    assert engine_choice.least_stressed() == "codex"


def test_a_brain_not_measured_is_neither_stressed_nor_least():
    assert engine_choice.stress("claude") is None
    assert not engine_choice.stressed("claude")
    assert engine_choice.least_stressed() is None


def test_the_switch_moves_a_stressed_brain_and_keeps_the_level(both):
    engine_choice.set_kind("run", level="1")
    _week("anthropic", 70)
    _week("openai", 30)
    assert engine_choice.choose("run").engine == "claude"          # off: kept
    engine_choice.set_override(True)
    assert engine_choice.choose("run") == engine_choice.Choice("codex", 1, None, "override")
    assert engine_choice.choose("package_author", requester="claude") == \
        engine_choice.Choice("codex", 2, None, "override")
    # Not stressed: nothing moves.
    _week("anthropic", 40)
    assert engine_choice.choose("run").engine == "claude"


def test_the_switch_wins_over_a_brain_or_model_named_for_one_agent(both):
    engine_choice.set_override(True)
    _week("anthropic", 90)
    _week("openai", 30)
    # "opus" is Claude at level 2: moved to Codex, still level 2.
    assert engine_choice.choose("run", engine="claude", model="opus") == \
        engine_choice.Choice("codex", 2, None, "override")
    assert engine_choice.choose("run", engine="claude").engine == "codex"


def test_a_named_choice_stands_when_the_switch_is_off(both):
    _week("anthropic", 90)
    assert engine_choice.choose("run", engine="claude", model="opus") == \
        engine_choice.Choice("claude", 2, None, "asked")
    assert engine_choice.choose("run", engine="codex", model="gpt-6.2-astra") == \
        engine_choice.Choice("codex", 1, "gpt-6.2-astra", "asked")


def test_a_run_held_to_its_own_model_is_never_moved(both):
    engine_choice.set_override(True)
    _week("anthropic", 90)
    _week("openai", 30)
    assert engine_choice.choose("run", engine="claude", model="opus", kept=True) == \
        engine_choice.Choice("claude", 2, None, "kept")


def test_the_least_stress_row_is_not_moved_again(both):
    engine_choice.set_override(True)
    engine_choice.set_kind("run", "least_stress")
    _week("anthropic", 30)
    _week("openai", 45)
    assert engine_choice.choose("run").why == "least_stress"


# --- engines.json moved once -------------------------------------------------

OLD = {
    "kinds": {
        "run": {"pick": "fixed", "engine": "claude", "model": None},
        "build": {"pick": "fixed", "engine": "claude", "model": "opus"},
        "agent_package": {"pick": "fixed", "engine": "codex", "model": "gpt-9-unknown"},
        "marking": {"pick": "fixed", "engine": "codex", "model": None},
        "editor": {"pick": "least_stress"},
        "package_author": {"pick": "requester"},
        "judges": {"pick": "least_stress"},
    },
    "override_stressed": True,
    "judges_other_brain": True,
}


def test_the_old_form_is_moved_once_and_the_old_file_kept(both):
    path = engine_choice._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(OLD))
    kinds = engine_choice.load()["kinds"]
    assert kinds["run"] == {"provider": "claude", "level": "default"}
    assert kinds["build"] == {"provider": "claude", "level": 2}          # opus is level 2
    assert kinds["agent_package"]["provider"] == "codex"
    assert kinds["agent_package"]["level"] == "default"                 # a model in no family
    assert kinds["marking"] == {"provider": "codex", "level": "default"}
    assert kinds["editor"] == {"provider": "least_stress", "level": "default"}
    assert kinds["package_author"] == {"provider": "requester", "level": "default"}
    # The judges' entries are the owners' (engine_choice.WAS); the old
    # check box is the owners' row now, its level kept.
    assert kinds["owners"] == {"provider": "other_than_author", "level": "default"}
    assert engine_choice.load()["override_stressed"] is True
    stored = json.loads(path.read_text())
    assert stored["version"] == engine_choice.VERSION
    assert "judges_other_brain" not in stored and "owners_other_brain" not in stored
    assert stored["kinds"]["agent_package"]["was_model"] == "gpt-9-unknown"
    kept = path.with_name("engines.v1.json")
    assert json.loads(kept.read_text()) == OLD
    # Read again: already moved, the copy not made again.
    kept.write_text("{}")
    engine_choice.load()
    assert kept.read_text() == "{}"


def test_this_machine_s_file_moves_as_expected():
    """The owner's engines.json as it stood (2026-12-03)."""
    old = {"kinds": {
        **{k: {"pick": "fixed", "engine": "claude", "model": None}
           for k in ("agent_package", "build", "run")},
        **{k: {"pick": "fixed", "engine": "codex", "model": None}
           for k in ("classification", "extraction", "marking", "summarization")},
        **{k: {"pick": "least_stress"}
           for k in ("editor", "owners", "package_author", "retrieval", "tims_reader")}},
        "override_stressed": False, "owners_other_brain": False}
    moved = engine_choice.migrate(old)
    assert moved["version"] == 2 and moved["override_stressed"] is False
    assert {k: (v["provider"], v["level"]) for k, v in moved["kinds"].items()} == {
        "agent_package": ("claude", "default"), "build": ("claude", "default"),
        "run": ("claude", "default"), "classification": ("codex", "default"),
        "extraction": ("codex", "default"), "marking": ("codex", "default"),
        "summarization": ("codex", "default"), "editor": ("least_stress", "default"),
        "owners": ("least_stress", "default"), "package_author": ("least_stress", "default"),
        "retrieval": ("least_stress", "default"), "tims_reader": ("least_stress", "default")}


# --- refusals ----------------------------------------------------------------

def test_refusals_say_what_was_wrong():
    with pytest.raises(engine_choice.Refused) as e:
        engine_choice.set_kind("run", "codex")              # Codex not added
    assert e.value.code == "not-added"
    with pytest.raises(engine_choice.Refused) as e:
        engine_choice.set_kind("lunch", "requester")
    assert e.value.code == "unknown-kind"
    with pytest.raises(engine_choice.Refused) as e:
        engine_choice.set_kind("run", level="5")
    assert e.value.code == "unknown-level"
    with pytest.raises(engine_choice.Refused) as e:
        engine_choice.set_kind("run", "fixed")
    assert e.value.code == "unknown-provider"
    with pytest.raises(engine_choice.Refused) as e:
        engine_choice.set_kind("run")
    assert e.value.code == "nothing-to-change"


def test_an_unreadable_file_is_the_defaults():
    engine_choice._path().parent.mkdir(parents=True, exist_ok=True)
    engine_choice._path().write_text("{not json")
    assert engine_choice.load()["kinds"] == engine_choice.DEFAULTS


def test_moved_by_stress_moves_only_with_the_switch_on_and_the_brain_behind(monkeypatch):
    from jarvis import engine_choice
    monkeypatch.setattr(engine_choice, "stress", lambda e: {"claude": 12.0, "codex": -45.0}[e])
    monkeypatch.setattr(engine_choice, "available", lambda: ["claude", "codex"])
    on, off = {"override_stressed": True}, {"override_stressed": False}
    assert engine_choice.moved_by_stress("codex", on) == "claude"
    assert engine_choice.moved_by_stress("claude", on) is None
    assert engine_choice.moved_by_stress("codex", off) is None


def test_a_brain_a_fraction_under_the_line_is_not_stressed(monkeypatch):
    from jarvis import engine_choice
    monkeypatch.setattr(engine_choice, "stress", lambda e: {"claude": -0.5, "codex": -3.0}[e])
    monkeypatch.setattr(engine_choice, "available", lambda: ["claude", "codex"])
    on = {"override_stressed": True}
    assert not engine_choice.stressed("claude") and engine_choice.stressed("codex")
    assert engine_choice.moved_by_stress("codex", on) == "claude"
    assert engine_choice.moved_by_stress("claude", on) is None


def test_two_stressed_brains_go_to_the_less_stressed(monkeypatch):
    from jarvis import engine_choice
    monkeypatch.setattr(engine_choice, "stress", lambda e: {"claude": -4.0, "codex": -45.0}[e])
    monkeypatch.setattr(engine_choice, "available", lambda: ["claude", "codex"])
    on = {"override_stressed": True}
    assert engine_choice.moved_by_stress("codex", on) == "claude"
    assert engine_choice.moved_by_stress("claude", on) is None
