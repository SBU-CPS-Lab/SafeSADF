"""The exact max-plus analysis (safesadf.check.maxplus) and its agreement with SDF3.

The analysis is checked three ways: on small models whose matrices and cycle
means are computed by hand, on the duplex example whose values are known
exactly, and against SDF3 on seeded random mapped models (randmodels.py),
where the two must agree within SDF3's six significant digits. All execution
times are illustrative.
"""
from __future__ import annotations

import ast
import math
import random
from fractions import Fraction
from pathlib import Path

import pytest

from randmodels import deadlocked_instance, random_instance, to_plain, unbound_models
from safesadf.check import maxplus as mp
from safesadf.evaluate.backend import Deadlock
from test_duplex_standby import SINGLE_FAULT, UNRESTRICTED, cold_standby, hot_standby

SEEDS_ONE = range(100)            # one scenario
SEEDS_THREE = range(100, 200)     # three scenarios with parked tokens
SEEDS_DEADLOCK = range(20)
SEEDS_UNBOUND = range(50)


def _model(scenarios: dict, states: dict, initial: str) -> dict:
    return {"scenarios": scenarios, "states": states, "initial": initial}


def _single(scenario: dict) -> dict:
    return _model({"s": scenario}, {"q": {"scenario": "s", "next": ["q"]}}, "q")


def _loop(time) -> dict:
    return {"actors": {"x": time}, "channels": [{"src": "x", "dst": "x", "tokens": ["t"]}]}


# --------------------------------------------------------------------------
# Known values
# --------------------------------------------------------------------------
@pytest.mark.parametrize("build, throughput", [
    (lambda: hot_standby(), Fraction(1, 24)),
    (lambda: cold_standby(SINGLE_FAULT, "cold"), Fraction(1, 14)),
    (lambda: cold_standby(UNRESTRICTED, "cold"), Fraction(1, 29)),
], ids=["hot standby", "cold standby, single fault", "takeover unrestricted"])
def test_duplex_example_exactly(build, throughput):
    model = to_plain(build())
    assert mp.throughput(model) == throughput
    periods = {s: mp.period(model, s) for s in model["scenarios"]}
    if len(periods) == 1:
        assert periods == {"normal": 24}
    else:
        assert periods == {"normal": 14, "takeover": 29, "standby_active": 14}


def test_two_tokens_on_a_channel_form_a_queue():
    # x takes the head token t0 and appends its result: after the iteration
    # the old t1 is at the head (new t0) and x's result is new t1.
    s = {"actors": {"x": 3}, "channels": [{"src": "x", "dst": "x", "tokens": ["t0", "t1"]}]}
    assert mp.scenario_matrix(s) == {"t0": {"t1": 0}, "t1": {"t0": 3}}
    assert mp.period(_single(s), "s") == Fraction(3, 2)


def test_a_firing_starts_at_the_latest_of_the_tokens_it_takes():
    # a fires twice (on u, then on v), b once on both results; b returns two
    # tokens, which become the new u and v.
    s = {"actors": {"a": 2, "b": 5},
         "channels": [{"src": "b", "dst": "a", "prod": 2, "tokens": ["u", "v"]},
                      {"src": "a", "dst": "b", "cons": 2}]}
    assert mp.scenario_matrix(s) == {"u": {"u": 7, "v": 7}, "v": {"u": 7, "v": 7}}
    assert mp.throughput(_single(s)) == Fraction(1, 7)


def test_an_actor_without_inputs_constrains_nothing():
    s = {"actors": {"src": 4, "x": 1},
         "channels": [{"src": "src", "dst": "x"}, {"src": "x", "dst": "x", "tokens": ["t"]}]}
    assert mp.scenario_matrix(s) == {"t": {"t": 1}}


def test_rational_execution_times():
    assert mp.throughput(_single(_loop(Fraction(5, 2)))) == Fraction(2, 5)


def test_karp_on_a_graph_with_two_cycles():
    # a 3-cycle of mean 5/3 and a 2-cycle of mean 3/2, joined by an edge
    succ = {"a": [("b", 1)], "b": [("c", 1)], "c": [("a", 3), ("d", 0)],
            "d": [("e", 1)], "e": [("d", 2)]}
    assert mp.max_cycle_mean(succ) == Fraction(5, 3)
    assert mp.max_cycle_mean({"a": [("b", 1)], "b": []}) is None
    assert mp.max_cycle_mean({"a": [("a", 4)]}) == 4


def test_scenario_sequences_decide_the_guarantee():
    # fast (period 1) and slow (period 4) scenarios; alternating gives 5/2
    scenarios = {"fast": _loop(1), "slow": _loop(4)}
    alternate = {"f": {"scenario": "fast", "next": ["s"]},
                 "s": {"scenario": "slow", "next": ["f"]}}
    assert mp.guaranteed_period(_model(scenarios, alternate, "f")) == Fraction(5, 2)
    free = {"f": {"scenario": "fast", "next": ["f", "s"]},
            "s": {"scenario": "slow", "next": ["f", "s"]}}
    assert mp.guaranteed_period(_model(scenarios, free, "f")) == 4


def test_only_states_reachable_from_the_initial_one_count():
    deadlocked = {"actors": {"x": 1, "y": 1},
                  "channels": [{"src": "x", "dst": "y"}, {"src": "y", "dst": "x"},
                               {"src": "x", "dst": "x", "tokens": ["t"]}]}
    scenarios = {"fast": _loop(1), "slow": _loop(9), "dead": deadlocked}
    states = {"q0": {"scenario": "fast", "next": ["q0"]},
              "q1": {"scenario": "slow", "next": ["q1", "q0"]},
              "q2": {"scenario": "dead", "next": ["q0"]}}
    assert mp.throughput(_model(scenarios, states, "q0")) == 1


def test_deadlock_is_raised():
    s = {"actors": {"x": 1, "y": 1},
         "channels": [{"src": "x", "dst": "y"}, {"src": "y", "dst": "x"}]}
    with pytest.raises(mp.Deadlock, match="deadlocks"):
        mp.scenario_matrix(s)
    with pytest.raises(mp.Deadlock):
        mp.throughput(_single(s))


def test_a_deadlock_names_the_actors_that_wait():
    # z runs, x and y wait for each other, and w waits for y
    s = {"actors": {"w": 1, "x": 1, "y": 1, "z": 1},
         "channels": [{"src": "x", "dst": "y"}, {"src": "y", "dst": "x"},
                      {"src": "y", "dst": "w"}, {"src": "z", "dst": "z", "tokens": ["t"]}]}
    with pytest.raises(mp.Deadlock, match=r"\['w', 'x', 'y'\] cannot complete"):
        mp.scenario_matrix(s)


def test_unbounded_throughput_is_raised():
    s = {"actors": {"x": 1, "y": 1}, "channels": [{"src": "x", "dst": "y"}]}
    assert mp.guaranteed_period(_single(s)) == 0
    with pytest.raises(mp.Unbounded):
        mp.throughput(_single(s))


@pytest.mark.parametrize("model, message", [
    (_single({"actors": {"x": -1}}), "non-negative"),
    (_single({"actors": {"x": True}}), "non-negative"),
    (_single({"actors": {"x": 1}, "channels": [{"src": "x", "dst": "y"}]}), "unknown actor"),
    (_single({"actors": {"x": 1}, "channels": [{"src": "x", "dst": "x", "prod": 0}]}), "rate"),
    (_single({"actors": {"x": 1}, "channels": [{"src": "x", "dst": "x", "tokens": ["t", "t"]}]}),
     "twice"),
    (_single({"actors": {"x": 1}, "channels": [{"src": "x", "dst": "x", "token": ["t"]}]}),
     "unknown keys"),
    (_single({"actors": {"x": 1, "y": 1},
              "channels": [{"src": "x", "dst": "y", "prod": 2}, {"src": "y", "dst": "x"}]}),
     "inconsistent"),
    (_model({"a": _loop(1), "b": {"actors": {"x": 1}}},
            {"qa": {"scenario": "a", "next": ["qb"]}, "qb": {"scenario": "b", "next": ["qa"]}},
            "qa"), "different tokens"),
    (_model({"a": _loop(1)}, {"q": {"scenario": "a", "next": []}}, "q"), "no successor"),
    (_model({"a": _loop(1)}, {"q": {"scenario": "a", "next": ["r"]}}, "q"), "unknown successor"),
    (_model({"a": _loop(1)}, {"q": {"scenario": "a", "next": ["q"]}}, "r"), "initial"),
], ids=["negative time", "bool time", "unknown actor", "zero rate", "duplicate token",
        "misspelt key", "inconsistent", "token sets differ", "no successor",
        "unknown successor", "unknown initial state"])
def test_malformed_models_are_rejected(model, message):
    with pytest.raises(mp.InvalidModel, match=message):
        mp.guaranteed_period(model)


# --------------------------------------------------------------------------
# Regions, and one execution per scenario
# --------------------------------------------------------------------------
def test_a_region_counts_every_start_state():
    # two loops that never meet: the slow one counts although no path leads
    # to it from the initial state
    scenarios = {"fast": _loop(1), "slow": _loop(4)}
    states = {"f": {"scenario": "fast", "next": ["f"]}, "s": {"scenario": "slow", "next": ["s"]}}
    model = _model(scenarios, states, "f")
    assert mp.guaranteed_period(model) == 1
    assert mp.region_period(model, {"f": ["f"], "s": ["s"]}) == 4
    assert mp.region_period(model, {"f": ["f"]}) == 1
    # transitions of its own: alternating gives 5/2, a chain without a cycle 0
    assert mp.region_period(model, {"f": ["s"], "s": ["f"]}) == Fraction(5, 2)
    assert mp.region_period(model, {"f": ["s"], "s": []}) == 0


def test_a_region_equals_the_worst_of_its_start_states():
    """The definition: one model per start state, the largest result counts."""
    apart = 0
    for seed in SEEDS_THREE:
        plain = to_plain(random_instance(seed, scenarios=3))
        rng = random.Random(seed)
        names = list(plain["states"])
        following = {q: rng.sample(names, rng.choice((1, 1, 2))) for q in names}
        states = {q: {"scenario": plain["states"][q]["scenario"], "next": following[q]}
                  for q in names}
        each = [mp.guaranteed_period(_model(plain["scenarios"], states, q)) for q in names]
        assert mp.region_period(plain, following) == max(each), seed
        apart += len(set(each)) > 1
    assert apart >= 20                  # the start state matters in these regions


@pytest.mark.parametrize("region, message", [
    ({"q": ["r"]}, "not a state of the model"),
    ({"q": ["q", "p"]}, "not a state of the region"),
    ({"q": ["p"], "p": ["q"]}, "different tokens"),
], ids=["unknown state", "leaves the region", "token sets differ"])
def test_malformed_regions_are_rejected(region, message):
    model = _model({"a": _loop(1), "b": {"actors": {"x": 1}}},
                   {"q": {"scenario": "a", "next": ["q"]}, "p": {"scenario": "b", "next": ["p"]}},
                   "q")
    with pytest.raises(mp.InvalidModel, match=message):
        mp.region_period(model, region)


@pytest.mark.parametrize("seed", SEEDS_UNBOUND)
def test_the_order_of_the_actors_does_not_matter(seed):
    rng = random.Random(seed)
    for model in unbound_models(seed):
        for s in to_plain(model)["scenarios"].values():
            actors, channels = list(s["actors"].items()), list(s["channels"])
            want = mp.scenario_matrix(s)
            for _ in range(3):
                rng.shuffle(actors)
                rng.shuffle(channels)
                assert mp.scenario_matrix({"actors": dict(actors), "channels": channels}) == want


def test_a_model_read_once_executes_each_scenario_once(monkeypatch):
    plain = to_plain(cold_standby(UNRESTRICTED, "cold"))
    want = (mp.guaranteed_period(plain), {s: mp.period(plain, s) for s in plain["scenarios"]})
    executed: list[str] = []
    iteration = mp._iteration
    monkeypatch.setattr(mp, "_iteration", lambda name, *rest: executed.append(name)
                        or iteration(name, *rest))
    model = mp.Model(plain)
    for _ in range(2):
        assert (mp.guaranteed_period(model),
                {s: mp.period(model, s) for s in plain["scenarios"]}) == want
    assert sorted(executed) == sorted(plain["scenarios"])


def test_oracle_imports_nothing_from_safesadf():
    source = Path(mp.__file__).read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and not (node.module or "").startswith("safesadf"), \
                f"line {node.lineno}: imports {node.module!r}"
        elif isinstance(node, ast.Import):
            assert not any(a.name.startswith("safesadf") for a in node.names), \
                f"line {node.lineno}"


# --------------------------------------------------------------------------
# Agreement with SDF3 on random mapped models
# --------------------------------------------------------------------------
def _assert_agree(evaluator, model) -> None:
    plain = to_plain(model)
    timing = evaluator.timing(model)
    assert math.isclose(float(mp.throughput(plain)), timing.throughput,
                        rel_tol=evaluator.rel_tol)
    for s in model.scenarios:
        assert math.isclose(float(mp.period(plain, s.name)), timing.period[s.name],
                            rel_tol=evaluator.rel_tol), s.name


@pytest.mark.sdf3
@pytest.mark.parametrize("seed", SEEDS_ONE)
def test_sdf3_equals_oracle_one_scenario(evaluator, seed):
    _assert_agree(evaluator, random_instance(seed, scenarios=1))


@pytest.mark.sdf3
@pytest.mark.parametrize("seed", SEEDS_THREE)
def test_sdf3_equals_oracle_three_scenarios(evaluator, seed):
    model = random_instance(seed, scenarios=3)
    assert any(a.startswith("_park__") for s in model.scenarios for a in s.exec_time)
    _assert_agree(evaluator, model)


@pytest.mark.sdf3
@pytest.mark.parametrize("seed", SEEDS_DEADLOCK)
def test_sdf3_and_oracle_both_report_a_deadlock(sdf3_backend, seed):
    model = deadlocked_instance(seed)
    with pytest.raises(mp.Deadlock):
        mp.throughput(to_plain(model))
    with pytest.raises(Deadlock):
        sdf3_backend.throughput(model)


@pytest.mark.parametrize("seed", SEEDS_UNBOUND)
def test_unfolding_keeps_the_throughput(seed):
    sdf, hsdf = unbound_models(seed)
    assert mp.throughput(to_plain(sdf)) == mp.throughput(to_plain(hsdf))


@pytest.mark.sdf3
@pytest.mark.parametrize("seed", SEEDS_UNBOUND)
def test_sdf3_equals_oracle_on_multi_rate_scenarios(sdf3_backend, seed):
    sdf, _ = unbound_models(seed)
    assert math.isclose(float(mp.throughput(to_plain(sdf))), sdf3_backend.throughput(sdf),
                        rel_tol=sdf3_backend.rel_tol)
