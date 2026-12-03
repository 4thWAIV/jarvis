"""A level becomes a model (model_tiers.py, approved 2026-12-03): the
newest model of that level's family on that brain, for every kind; never a
failure for want of a model while one is left, a refused or missing model
replaced by the next stronger level on the same brain, then the same level
on the other brain, then the next weaker level on the same brain."""
import pytest

from jarvis import brains_config, engine_choice, model_tiers

CODEX = ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-terra",
         "gpt-6-luna"]
CLAUDE = ["fable", "opus", "sonnet", "haiku"]


def lists(claude=CLAUDE, codex=CODEX):
    return lambda engine: list(claude if engine == "claude" else codex)


@pytest.fixture
def both():
    brains_config.add("openai")


def _order(engine, tier, listed=lists(), other=None, model=None):
    return [(c.engine, c.model, c.tier)
            for c in model_tiers.order(engine, tier, listed, other=other, model=model)]


def test_a_level_is_the_newest_model_of_its_family():
    assert _order("codex", 3)[0] == ("codex", "gpt-6.1-terra", 3)
    assert _order("claude", 2)[0] == ("claude", "opus", 2)


def test_the_approved_order_stronger_then_other_brain_then_weaker():
    got = _order("codex", 3, other="claude")
    assert got == [
        ("codex", "gpt-6.1-terra", 3), ("codex", "gpt-6-terra", 3),     # its own versions
        ("codex", "gpt-6.1-sol", 2), ("codex", "gpt-6.2-sol", 2),       # (1) next stronger
        ("claude", "sonnet", 3),                                        # (2) other brain
        ("codex", "gpt-6-luna", 4),                                     # (3) next weaker
    ]


def test_a_missing_level_falls_back_in_the_same_order():
    no_terra = lists(codex=["gpt-6.2-sol", "gpt-6-luna"])
    assert _order("codex", 3, no_terra, other="claude")[0] == ("codex", "gpt-6.2-sol", 2)
    nothing_strong = lists(codex=["gpt-6-luna"])
    assert _order("codex", 3, nothing_strong, other="claude")[0] == ("claude", "sonnet", 3)
    only_weaker = lists(codex=["gpt-6-luna"])
    assert _order("codex", 3, only_weaker)[0] == ("codex", "gpt-6-luna", 4)


def test_level_one_has_no_stronger_and_level_four_no_weaker():
    assert [c[2] for c in _order("claude", 1, other="codex")] == [1, 1, 2]
    assert [c[2] for c in _order("claude", 4, other="codex")] == [4, 3, 4]


def test_replacement_skips_what_was_tried():
    tried = [("codex", "gpt-6.1-terra"), ("codex", "gpt-6-terra")]
    took = model_tiers.replacement("codex", 3, tried, lists(), other="claude")
    assert (took.engine, took.model, took.tier) == ("codex", "gpt-6.1-sol", 2)
    every = [(e, m) for e, m, _ in _order("codex", 3, other="claude")]
    assert model_tiers.replacement("codex", 3, every, lists(), other="claude") is None


def test_a_named_model_is_tried_first_while_its_brain_offers_it():
    assert _order("codex", 2, model="gpt-6.1-sol")[0] == ("codex", "gpt-6.1-sol", 2)
    # Gone from the list: the level's own order instead.
    assert _order("codex", 2, model="gpt-5-sol")[0] == ("codex", "gpt-6.2-sol", 2)


def test_pick_makes_each_kind_s_level_its_model(both):
    pick = model_tiers.pick("run", listed=lists())
    assert (pick.engine, pick.model, pick.tier) == ("claude", "sonnet", 3)
    engine_choice.set_kind("run", "codex", "1")
    pick = model_tiers.pick("run", listed=lists())
    assert (pick.engine, pick.model, pick.tier) == ("codex", "gpt-6.2-astra", 1)
    pick = model_tiers.pick("package_author", requester="codex", listed=lists())
    assert (pick.engine, pick.model, pick.tier) == ("codex", "gpt-6.2-sol", 2)


def test_pick_passes_over_refused_models_in_the_same_order(both):
    engine_choice.set_kind("marking", "codex")
    refused = {"codex": ["gpt-6.1-terra", "gpt-6-terra", "gpt-6.1-sol", "gpt-6.2-sol"]}
    pick = model_tiers.pick("marking", listed=lists(), refused=refused)
    assert (pick.engine, pick.model) == ("claude", "sonnet")


def test_pick_never_fails_while_a_model_is_left_and_says_so_when_none_is():
    pick = model_tiers.pick("run", listed=lists(claude=["haiku"]))
    assert (pick.model, pick.tier) == ("haiku", 4)
    with pytest.raises(model_tiers.NoModel):
        model_tiers.pick("run", listed=lists(claude=[]))


def test_lazy_pick_finds_only_the_first(both):
    seen = []

    def listed(engine):
        seen.append(engine)
        return lists()(engine)
    pick = model_tiers.pick("run", listed=listed, lazy=True)
    assert pick.model == "sonnet" and len(pick.candidates) == 1
    assert seen == ["claude"]                   # the other brain's list never read
