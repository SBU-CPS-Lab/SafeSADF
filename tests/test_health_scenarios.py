"""Health scenarios composed from the pattern modes of the catalogue, and the
throughput of every mode (docs/design.md#health-scenarios-and-the-fault-hypothesis,
docs/design.md#per-mode-timing).

- The duplex of ``data/patterns_modes.yaml`` gives the values of the
  hand-built model on one core and on two cores. On one core the fault unit
  is the node (the fault is in the primary channel; with card or core units
  the loss of the only core would stop everything), on two cores the card.
  Hot standby: 1/24 on one core, 1/14 on two. Cold standby: periods 14, 29
  and 14; 1/14 under the single-fault hypothesis, 1/29 without one. The exact
  analysis gives these values exactly, and SDF3 agrees within its six digits.
- The doer/checker with its fail-safe reaction gives the hand-built
  example's 1/15, with periods 15 and 5.
- The number of health scenarios grows linearly with the fault units.
- Fault units per granularity, exact matching of reactions, loss reactions,
  scenarios pruned per group, per-mode period bounds, the mismatches a
  design can have, static designs (one scenario, the static periods), and
  the new inputs.

The one-core duplex binds every node to one core of a platform with several
cards. It breaks the pattern's DIFFERENT_FCR relation on purpose, to
reproduce the one-core model of tests/test_duplex_standby.py; composition and
timing do not check placement relations (the decoder and the checker do).

All execution times are illustrative (``data/modes/WCETs.xml``).
"""
from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

import doer_checker
import duplex_standby
from randdesigns import ExactBackend, random_design
from randmodels import to_plain
from safesadf.check import maxplus as mp
from safesadf.design import CoreConfig, Design, DesignMismatch, PatternChoice
from safesadf.evaluate.evaluator import Evaluator
from safesadf.evaluate.timing import mode_models, mode_timing
from safesadf.model import (DesignConstraints, InputError, Problem, SafetySpec, SdfActor,
                            SdfChannel, SdfGraph, WcetTable, load_catalogue, load_problem,
                            parse_constraints, parse_platform, parse_safety)
from safesadf.patterns.modes import (SINGLE_FAULT, UNRESTRICTED, StateMachine, compose,
                                     health_model, product, scenario_orders)

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
MODES = DATA / "modes"
CATALOGUE = DATA / "patterns_modes.yaml"
F = Fraction


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def problem(name: str = "duplex", **safety) -> Problem:
    """A problem of ``data/modes``; keyword arguments replace fields of its
    safety specification."""
    p = load_problem(MODES / f"{name}.yaml")
    return replace(p, safety=replace(p.safety, **safety)) if safety else p


def binding(base: Mapping[int, Sequence[str]]) -> dict[str, int]:
    return {n: s for s, order in base.items() for n in order}


def make_design(p: Problem, patterns: Mapping[str, PatternChoice],
                base: Mapping[int, Sequence[str]], hypothesis: str = SINGLE_FAULT,
                sil: int = 2) -> Design:
    """A design whose health scenarios are composed from ``base``: one static
    order per slot over every copy that fires in some scenario."""
    health = compose(p, patterns, binding(base), hypothesis=hypothesis)
    return Design(patterns, {s: CoreConfig("default", sil) for s in base},
                  scenario_orders(health, base), problem=p.name)


def exact(p: Problem, d: Design, hypothesis: str = SINGLE_FAULT
          ) -> list[tuple[tuple[str, ...], Fraction, dict[str, Fraction]]]:
    """Per group: applications, exact guaranteed throughput, exact period of
    every scenario."""
    out = []
    for g in mode_models(p, d, hypothesis=hypothesis):
        plain = to_plain(g.model)
        out.append((g.applications, mp.throughput(plain),
                    {s: mp.period(plain, s) for s in plain["scenarios"]}))
    return out


def duplex(variant: str) -> dict[str, PatternChoice]:
    return {"duplex.Src": PatternChoice("none"),
            "duplex.P": PatternChoice("duplex_standby", variant),
            "duplex.K": PatternChoice("none")}


DOER_CHECKER = {"doer_checker.Src": PatternChoice("none"),
                "doer_checker.Ctl": PatternChoice("doer_checker_failsafe"),
                "doer_checker.K": PatternChoice("none")}

# P's component slots: the standby channel and the detector
B, D = "duplex.P_c0", "duplex.P_c1"
ONE_CORE = {0: ["duplex.Src", "duplex.P", B, D, "duplex.K"]}
TWO_CORES = {0: ["duplex.P"], 1: ["duplex.Src", B, D, "duplex.K"]}
DC_TWO_CORES = {0: ["doer_checker.Ctl"],
                1: ["doer_checker.Src", "doer_checker.Ctl_c0", "doer_checker.K"]}

NODE_TAKEOVER = {"nominal": 14, "takeover_duplex_P": 29, "post_duplex_P": 14}
CARD_TAKEOVER = {"nominal": 14, "takeover_f0": 29, "post_f0": 14}

# fault unit, base orders, variant, hypothesis, guaranteed throughput, periods (by hand)
CASES = {
    "one core, hot": ("node", ONE_CORE, "hot", SINGLE_FAULT, F(1, 24),
                      {"nominal": 24, "post_duplex_P": 14}),
    "one core, cold, single fault": ("node", ONE_CORE, "cold", SINGLE_FAULT, F(1, 14),
                                     NODE_TAKEOVER),
    "one core, cold, unrestricted": ("node", ONE_CORE, "cold", UNRESTRICTED, F(1, 29),
                                     NODE_TAKEOVER),
    "two cores, hot": ("fcr", TWO_CORES, "hot", SINGLE_FAULT, F(1, 14),
                       {"nominal": 14, "post_f0": 14}),
    "two cores, cold, single fault": ("fcr", TWO_CORES, "cold", SINGLE_FAULT, F(1, 14),
                                      CARD_TAKEOVER),
    "two cores, cold, unrestricted": ("fcr", TWO_CORES, "cold", UNRESTRICTED, F(1, 29),
                                      CARD_TAKEOVER),
    # warm: the standby runs in its idle state (3) in the nominal mode
    "one core, warm": ("node", ONE_CORE, "warm", SINGLE_FAULT, F(1, 17),
                       {"nominal": 17, "takeover_duplex_P": 29, "post_duplex_P": 14}),
    "two cores, warm": ("fcr", TWO_CORES, "warm", SINGLE_FAULT, F(1, 14), CARD_TAKEOVER),
}


def case(name: str) -> tuple[Problem, Design, str, Fraction, dict]:
    unit, base, variant, hypothesis, throughput, periods = CASES[name]
    p = problem(fault_unit=unit)
    return p, make_design(p, duplex(variant), base, hypothesis), hypothesis, throughput, periods


# ---------------------------------------------------------------------------
# Exit test: the catalogue-driven duplex
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", CASES, ids=CASES.keys())
def test_duplex_from_the_catalogue_gives_the_hand_values(name: str) -> None:
    p, d, hypothesis, throughput, periods = case(name)
    ((apps, got, got_periods),) = exact(p, d, hypothesis)
    assert apps == ("duplex",)
    assert got == throughput
    assert got_periods == periods
    assert set(d.scenarios) == set(periods)                     # the design names them all


@pytest.mark.sdf3
@pytest.mark.parametrize("name", CASES, ids=CASES.keys())
def test_sdf3_equals_the_oracle(sdf3_backend, name: str) -> None:
    p, d, hypothesis, throughput, periods = case(name)
    t = mode_timing(p, d, sdf3_backend, hypothesis=hypothesis)
    tol = sdf3_backend.rel_tol
    assert math.isclose(t.group("duplex").throughput, throughput, rel_tol=tol)
    assert math.isclose(t.period("duplex"), 1 / throughput, rel_tol=tol)
    got = t.mode_periods("duplex")
    assert set(got) == set(periods)
    assert all(math.isclose(got[s], periods[s], rel_tol=tol) for s in periods)
    assert t.feasible                                  # data/modes/desConst.xml: period 30


def test_state_machines_state_the_fault_hypothesis() -> None:
    p = problem()
    single = compose(p, duplex("cold"), binding(TWO_CORES))
    assert dict(single.transitions) == {"nominal": ("nominal", "takeover_f0"),
                                        "takeover_f0": ("post_f0",), "post_f0": ("post_f0",)}
    free = compose(p, duplex("cold"), binding(TWO_CORES), hypothesis=UNRESTRICTED)
    names = ("nominal", "takeover_f0", "post_f0")
    assert dict(free.transitions) == {s: names for s in names}
    hot = compose(p, duplex("hot"), binding(TWO_CORES))     # no takeover iteration
    assert dict(hot.transitions) == {"nominal": ("nominal", "post_f0"), "post_f0": ("post_f0",)}


def test_role_states_become_the_scenario_graphs() -> None:
    h = compose(problem(), duplex("cold"), binding(TWO_CORES))
    assert [(s.name, s.kind, s.unit) for s in h.scenarios] == [
        ("nominal", "nominal", None), ("takeover_f0", "takeover", "f0"),
        ("post_f0", "post", "f0")]
    nominal, takeover, post = h.scenarios
    # cold standby: the spare does not fire until the primary's card is lost
    assert dict(nominal.firing) == {"duplex.Src": "Src", "duplex.P": "P", D: "detector_P",
                                    "duplex.K": "K"}
    assert dict(takeover.firing) == {"duplex.Src": "Src", B: "takeover_P", D: "detector_P",
                                     "duplex.K": "K"}
    assert dict(post.firing) == {"duplex.Src": "Src", B: "P", D: "detector_P", "duplex.K": "K"}
    assert dict(takeover.modes) == {"duplex": "takeover"}
    assert dict(post.modes) == {"duplex": "operational"}
    # the loss of card 1 (source, spare, detector, sink) stops the application
    assert [u.name for u in h.units] == ["f0", "f1"]
    assert h.units[1].members == {"duplex.Src", B, D, "duplex.K"}


def test_the_doer_checker_from_the_catalogue_gives_the_hand_values() -> None:
    p = problem("doer_checker")
    d = make_design(p, DOER_CHECKER, DC_TWO_CORES)
    assert dict(health_model(p, d).transitions) == {"nominal": ("nominal", "post_f0"),
                                                     "post_f0": ("post_f0",)}
    assert exact(p, d) == [(("doer_checker",), F(1, 15), {"nominal": 15, "post_f0": 5})]
    (post,) = health_model(p, d).scenarios[1:]
    assert post.modes == {"doer_checker": "fail_safe"}
    assert "doer_checker.Ctl" not in post.firing        # the checker keeps the safe value


@pytest.mark.sdf3
def test_the_doer_checker_on_sdf3(sdf3_backend) -> None:
    p = problem("doer_checker")
    t = mode_timing(p, make_design(p, DOER_CHECKER, DC_TWO_CORES), sdf3_backend)
    tol = sdf3_backend.rel_tol
    assert math.isclose(t.period("doer_checker"), 15, rel_tol=tol)
    assert math.isclose(t.mode_periods("doer_checker")["post_f0"], 5, rel_tol=tol)
    assert t.feasible                                  # fail_safe_period 10 holds


@pytest.mark.parametrize("composed, hand, names", [
    ("two cores, cold, single fault",
     lambda: duplex_standby.model("cold", duplex_standby.SINGLE_FAULT),
     {"nominal": "nominal", "takeover_f0": "takeover", "post_f0": "standby_active"}),
    ("two cores, cold, unrestricted",
     lambda: duplex_standby.model("cold", duplex_standby.UNRESTRICTED),
     {"nominal": "nominal", "takeover_f0": "takeover", "post_f0": "standby_active"}),
], ids=["single fault", "unrestricted"])
def test_same_values_as_the_hand_built_example(composed, hand, names) -> None:
    p, d, hypothesis, _, _ = case(composed)
    ((_, throughput, periods),) = exact(p, d, hypothesis)
    plain = to_plain(hand())
    assert throughput == mp.throughput(plain)
    assert {s: periods[s] for s in names} == {s: mp.period(plain, h) for s, h in names.items()}


def test_same_values_as_the_hand_built_doer_checker() -> None:
    p = problem("doer_checker")
    ((_, throughput, periods),) = exact(p, make_design(p, DOER_CHECKER, DC_TWO_CORES))
    plain = to_plain(doer_checker.model())
    assert throughput == mp.throughput(plain)
    assert (periods["nominal"], periods["post_f0"]) == (mp.period(plain, "nominal"),
                                                        mp.period(plain, "fail_safe"))


# ---------------------------------------------------------------------------
# Exit test: the number of scenarios is linear in the fault units
# ---------------------------------------------------------------------------
def chain(k: int, unit: str = "fcr", variants: Sequence[str] | None = None,
          loss: Mapping[str, str] | None = None) -> tuple[Problem, dict[str, PatternChoice]]:
    """``Src -> A1 -> ... -> Ak -> K``, every ``Ai`` at SIL 2 and protected by
    the duplex (cold unless ``variants`` says otherwise); illustrative times."""
    names = ["Src", *(f"A{i}" for i in range(1, k + 1)), "K"]
    g = SdfGraph("chain", tuple(SdfActor(n, n) for n in names),
                 tuple(SdfChannel(f"c{i}", a, b) for i, (a, b) in enumerate(zip(names, names[1:]))))
    times = {"Src": 1, "K": 1}
    for i in range(1, k + 1):
        times |= {f"A{i}": 10, f"detector_A{i}": 2, f"standby_A{i}": 3, f"takeover_A{i}": 25}
    p = Problem("chain", (g,), parse_platform(MODES / "platform.xml"),
                WcetTable({(t, "default", "default"): v for t, v in times.items()}),
                safety=SafetySpec(sil={f"A{i}": 2 for i in range(1, k + 1)}, fault_unit=unit,
                                  loss=dict(loss or {})),
                catalogue=load_catalogue(CATALOGUE))
    variants = variants or ["cold"] * k
    patterns = {"chain.Src": PatternChoice("none"), "chain.K": PatternChoice("none")}
    patterns |= {f"chain.A{i}": PatternChoice("duplex_standby", v)
                 for i, v in enumerate(variants, start=1)}
    return p, patterns


def chain_base(k: int, owners: Sequence[int] | None = None) -> dict[int, list[str]]:
    """Owner ``Ai`` on slot ``owners[i-1]`` (default: slot i, its own card);
    the source, the spares, the detectors and the sink on slot 0."""
    owners = owners or list(range(1, k + 1))
    base: dict[int, list[str]] = {0: ["chain.Src"]}
    for i, slot in enumerate(owners, start=1):
        base.setdefault(slot, []).append(f"chain.A{i}")
        base[0] += [f"chain.A{i}_c0", f"chain.A{i}_c1"]
    base[0].append("chain.K")
    return base


@pytest.mark.parametrize("unit", ["fcr", "core", "node"])
def test_scenario_count_is_linear_in_the_fault_units(unit: str) -> None:
    for k in range(1, 7):
        p, patterns = chain(k, unit)
        h = compose(p, patterns, binding(chain_base(k)))
        assert len(h.scenarios) <= 1 + 2 * len(h.units)
        # every owner's loss: one takeover, one post-fault scenario; every
        # other unit's loss stops the application (fail_safe)
        assert len(h.scenarios) == 1 + 2 * k
        assert len(h.units) == {"fcr": k + 1, "core": k + 1, "node": 3 * k + 2}[unit]


def test_the_single_fault_guarantee_is_the_worst_mode() -> None:
    """Under the single-fault hypothesis the only cycles are the nominal and
    the post-fault self-loops: the guaranteed period is the largest of their
    periods, whatever the takeovers cost."""
    p, patterns = chain(3)
    d = make_design(p, patterns, chain_base(3))
    ((_, throughput, periods),) = exact(p, d)
    assert 1 / throughput == max(v for s, v in periods.items() if not s.startswith("takeover"))
    ((_, free, _),) = exact(p, make_design(p, patterns, chain_base(3), UNRESTRICTED),
                            UNRESTRICTED)
    assert free <= throughput


def test_product_with_the_application_machine() -> None:
    health = compose(problem(), duplex("cold"), binding(TWO_CORES)).machine
    same, parts = product([health, StateMachine({"default": ("default",)}, "default")])
    assert same == health and all(parts[s] == (s, "default") for s in same.states)

    app = StateMachine({"a": ("a", "b"), "b": ("a",)}, "a")
    both, parts = product([health, app])
    assert len(both.states) <= 2 * len(health.states)
    assert both.initial == "nominal__a"
    for s, succ in both.transitions.items():
        h, a = parts[s]
        assert {parts[t] for t in succ} == {(h2, a2) for h2 in health.transitions[h]
                                            for a2 in app.transitions[a]}
    assert sorted(both.states) == sorted(
        f"{h}__{a}" for h in health.states for a in app.states)


# ---------------------------------------------------------------------------
# Fault units
# ---------------------------------------------------------------------------
DUAL = """<?xml version="1.0"?>
<platform name="dual">
  <fcr_template name="dual" max_instances="1" monetary="10">
    <processor model="core" count="2" max_sil="4" mem="1000">
      <mode name="default" monetary="5"/></processor>
  </fcr_template>
  <fcr_template name="single" max_instances="2" monetary="10">
    <processor model="core" count="1" max_sil="4" mem="1000">
      <mode name="default" monetary="5"/></processor>
  </fcr_template>
</platform>
"""


@pytest.mark.parametrize("unit, units, scenarios", [
    # the card holds the primary, the source and the sink: its loss stops the application
    ("fcr", ["f0", "f1"], ["nominal"]),
    ("core", ["s0", "s1", "s2"], ["nominal", "takeover_s0", "post_s0"]),
    ("node", ["duplex_Src", "duplex_P", "duplex_K", "duplex_P_c0", "duplex_P_c1"],
     ["nominal", "takeover_duplex_P", "post_duplex_P"]),
])
def test_fault_units_per_granularity(tmp_path: Path, unit, units, scenarios) -> None:
    path = tmp_path / "dual.xml"
    path.write_text(DUAL)
    p = replace(problem(fault_unit=unit), platform=parse_platform(path))
    base = {0: ["duplex.P"], 1: ["duplex.Src", "duplex.K"], 2: [B, D]}
    h = compose(p, duplex("cold"), binding(base))
    assert [u.name for u in h.units] == units
    assert list(h.names) == scenarios
    if unit == "fcr":
        assert h.units[0].members == {"duplex.P", "duplex.Src", "duplex.K"}
        assert h.units[0].slots == {0, 1}


def test_node_unit_names_must_not_collide() -> None:
    g1 = SdfGraph("x_y", (SdfActor("z", "t"),))
    g2 = SdfGraph("x", (SdfActor("y_z", "t"),))
    p = Problem("names", (g1, g2), parse_platform(MODES / "platform.xml"),
                WcetTable({("t", "default", "default"): 1}), safety=SafetySpec(fault_unit="node"))
    patterns = {"x_y.z": PatternChoice("none"), "x.y_z": PatternChoice("none")}
    with pytest.raises(InputError, match="would both be named 'x_y_z'"):
        compose(p, patterns, {"x_y.z": 0, "x.y_z": 1})


# ---------------------------------------------------------------------------
# Reactions and loss reactions
# ---------------------------------------------------------------------------
def test_a_reaction_matches_the_lost_roles_exactly() -> None:
    """Primary and detector on one card (against the placement relation): no
    reaction is keyed by both, so P's loss reaction applies."""
    base = {0: ["duplex.P", D], 1: ["duplex.Src", B, "duplex.K"]}
    assert compose(problem(), duplex("cold"), binding(base)).names == ("nominal",)
    dropped = problem(loss={"P": "drop"})
    h = compose(dropped, duplex("cold"), binding(base))
    assert h.names == ("nominal", "post_f0")
    (post,) = h.scenarios[1:]
    # the pattern's roles are all off; the sink runs on a default value
    assert dict(post.firing) == {"duplex.Src": "Src", "duplex.K": "K"}
    assert post.modes == {"duplex": "degraded"}


def test_loss_reactions_of_an_unprotected_actor() -> None:
    p = problem(fault_unit="node")
    stopped = compose(p, duplex("cold"), binding(ONE_CORE))
    assert "post_duplex_Src" not in stopped.names              # fail_safe: the application stops
    shed = problem(fault_unit="node", loss={"Src": "drop"})
    d = make_design(shed, duplex("cold"), ONE_CORE)
    post = health_model(shed, d).scenario("post_duplex_Src")
    assert set(post.firing) == {"duplex.P", D, "duplex.K"} and post.modes == {"duplex": "degraded"}
    ((_, _, periods),) = exact(shed, d)
    assert periods["post_duplex_Src"] == 13                    # P, detector, sink on one core


def test_the_loss_of_a_role_without_reaction_follows_the_actor() -> None:
    """The loss of the standby channel alone: the duplex has no reaction for
    it, so P's loss reaction applies to all of P's roles."""
    assert "post_duplex_P_c0" not in compose(problem(fault_unit="node"), duplex("cold"),
                                             binding(ONE_CORE)).names
    h = compose(problem(fault_unit="node", loss={"P": "drop"}), duplex("cold"), binding(ONE_CORE))
    post = h.scenario("post_duplex_P_c0")
    assert set(post.firing) == {"duplex.Src", "duplex.K"} and post.modes == {"duplex": "degraded"}


def test_owners_on_one_unit_share_one_takeover() -> None:
    # A1 cold (takeover iteration), A2 hot (switches directly); both on slot 1
    p, patterns = chain(2, variants=["cold", "hot"])
    h = compose(p, patterns, binding(chain_base(2, owners=[1, 1])))
    assert h.names == ("nominal", "takeover_f1", "post_f1")
    takeover, post = h.scenarios[1:]
    assert takeover.firing["chain.A1_c0"] == "takeover_A1"
    assert takeover.firing["chain.A2_c0"] == "A2"               # already in its post-fault mode
    assert "chain.A1" not in takeover.firing and "chain.A2" not in takeover.firing
    assert post.firing["chain.A1_c0"] == "A1" and post.firing["chain.A2_c0"] == "A2"
    assert takeover.modes == {"chain": "takeover"} and post.modes == {"chain": "operational"}
    hot, both_hot = chain(2, variants=["hot", "hot"])
    assert compose(hot, both_hot, binding(chain_base(2, owners=[1, 1]))).names == \
        ("nominal", "post_f1")


# ---------------------------------------------------------------------------
# Several applications: groups
# ---------------------------------------------------------------------------
def two_applications() -> tuple[Problem, dict[str, PatternChoice], dict[int, list[str]]]:
    a, b = problem(), problem("doer_checker")
    p = Problem("two", (*a.applications, *b.applications), a.platform, a.wcet,
                constraints=DesignConstraints({"duplex": 30, "doer_checker": 20},
                                              fail_safe={"doer_checker": 10}),
                safety=SafetySpec(sil={"P": 2, "Ctl": 2}), catalogue=a.catalogue)
    base = {**TWO_CORES, **{s + 2: o for s, o in DC_TWO_CORES.items()}}
    return p, duplex("cold") | DOER_CHECKER, base


def test_groups_keep_the_scenarios_that_hold_their_nodes() -> None:
    p, patterns, base = two_applications()
    d = make_design(p, patterns, base)
    h = health_model(p, d)
    assert h.names == ("nominal", "takeover_f0", "post_f0", "post_f1", "post_f2", "post_f3")
    # the loss of card 1 stops the duplex; card 3 stops the doer/checker
    assert h.scenario("post_f1").modes == {"doer_checker": "nominal"}
    assert h.scenario("post_f3").modes == {"duplex": "nominal"}
    assert h.scenario("post_f2").modes == {"duplex": "nominal", "doer_checker": "fail_safe"}
    groups = {g.applications: g.model for g in mode_models(p, d)}
    assert [s.name for s in groups[("duplex",)].scenarios] == \
        ["nominal", "takeover_f0", "post_f0", "post_f2", "post_f3"]
    assert [s.name for s in groups[("doer_checker",)].scenarios] == \
        ["nominal", "takeover_f0", "post_f0", "post_f1", "post_f2"]
    found = {apps: (t, ps) for apps, t, ps in exact(p, d)}
    assert found[("duplex",)][0] == F(1, 14) and found[("doer_checker",)][0] == F(1, 15)
    assert found[("duplex",)][1]["post_f2"] == 14 and found[("doer_checker",)][1]["post_f2"] == 5
    t = mode_timing(p, d, ExactBackend())
    assert t.feasible
    assert t.mode_periods("doer_checker") == {"nominal": 15, "takeover_f0": 15, "post_f0": 15,
                                              "post_f1": 15, "post_f2": 5}


# ---------------------------------------------------------------------------
# Per-mode period bounds
# ---------------------------------------------------------------------------
def with_bounds(p: Problem, **kw) -> Problem:
    return replace(p, constraints=DesignConstraints(**kw))


def broken(t) -> list[tuple[str, str, float]]:
    return [(v.kind, v.subject, v.amount) for v in t.violations]


def test_every_mode_but_the_takeover_meets_the_period_bound() -> None:
    p, d, *_ = case("two cores, cold, single fault")
    t = mode_timing(with_bounds(p, period={"duplex": 13}), d, ExactBackend())
    assert broken(t) == [("period", "duplex", 1), ("mode_period", "duplex in post_f0", 1)]
    t = mode_timing(with_bounds(p, period={"duplex": 14}), d, ExactBackend())
    assert t.feasible                                    # the takeover's 29 is not bounded


def test_degraded_and_fail_safe_modes_have_bounds_of_their_own() -> None:
    shed = problem(fault_unit="node", loss={"Src": "drop"})
    d = make_design(shed, duplex("cold"), ONE_CORE)
    t = mode_timing(with_bounds(shed, period={"duplex": 14}, degraded={"duplex": 12}), d,
                    ExactBackend())
    assert broken(t) == [("mode_period", "duplex in post_duplex_Src", 1)]
    t = mode_timing(with_bounds(shed, period={"duplex": 12}, degraded={"duplex": None}), d,
                    ExactBackend())
    assert [v.subject for v in t.violations] == ["duplex", "duplex in post_duplex_P"]

    dc = problem("doer_checker")
    d = make_design(dc, DOER_CHECKER, DC_TWO_CORES)
    t = mode_timing(with_bounds(dc, period={"doer_checker": 15}, fail_safe={"doer_checker": 4}),
                    d, ExactBackend())
    assert broken(t) == [("mode_period", "doer_checker in post_f0", 1)]
    # without a bound of its own the fail-safe mode takes the period bound
    t = mode_timing(with_bounds(dc, period={"doer_checker": 4}), d, ExactBackend())
    assert [v.kind for v in t.violations] == ["period", "mode_period"]


# ---------------------------------------------------------------------------
# Designs that do not fit
# ---------------------------------------------------------------------------
def test_designs_that_do_not_fit_their_health_scenarios() -> None:
    p, d, *_ = case("two cores, cold, single fault")
    s = {n: dict(o) for n, o in d.scenarios.items()}

    def check(scenarios, phrase: str, patterns=None) -> None:
        bad = Design(patterns or d.patterns, d.cores, scenarios)
        with pytest.raises(DesignMismatch, match=phrase):
            mode_models(p, bad)

    check({"nominal": s["nominal"], "post_f0": s["post_f0"]}, r"missing \['takeover_f0'\]")
    check(s | {"post_f1": s["post_f0"]}, r"not composed \['post_f1'\]")
    check(s | {"nominal": {0: ("duplex.P",), 1: ("duplex.Src", B, D, "duplex.K")}},
          r"'nominal' binds \['duplex.P_c0'\], which do not fire")
    check(s | {"post_f0": {1: ("duplex.Src", B, "duplex.K")}},
          r"'post_f0': \['duplex.P_c1'\] fire but are not bound")
    check(s | {"post_f0": {0: (D,), 1: ("duplex.Src", B, "duplex.K")}},
          "keeps its slot in every health scenario")
    check(s, "has no variant 'lukewarm'",
          d.patterns | {"duplex.P": PatternChoice("duplex_standby", "lukewarm")})
    check(s, "pattern 'duplex_standby' is not admissible",
          d.patterns | {"duplex.Src": PatternChoice("duplex_standby", "cold")})


def test_a_mode_key_without_an_entry_on_the_bound_core_type() -> None:
    p, d, *_ = case("two cores, cold, single fault")
    entries = dict(p.wcet.entries)
    entries[("takeover_P", "other", "default")] = entries.pop(("takeover_P", "default", "default"))
    with pytest.raises(DesignMismatch, match="no entry for 'takeover_P'"):
        mode_models(replace(p, wcet=WcetTable(entries)), d)


def test_base_orders_must_place_every_firing_copy() -> None:
    h = compose(problem(), duplex("cold"), binding(TWO_CORES))
    with pytest.raises(ValueError, match=r"\['duplex.P_c0'\] fire in health scenario 'takeover_f0'"):
        scenario_orders(h, {0: ["duplex.P"], 1: ["duplex.Src", D, "duplex.K"]})


# ---------------------------------------------------------------------------
# Static designs: one health scenario, the static periods
# ---------------------------------------------------------------------------
OPTIMA = {"f_both3": ("rasta_fm_both3", 1130), "f_random_hw": ("rasta_fm_random_hw", 1079),
          "v_nvp": ("rasta_nvp", 1185)}


@pytest.mark.parametrize("name", sorted(OPTIMA))
def test_static_records_compose_to_the_nominal_scenario(name: str) -> None:
    """SafeDSE's records have no reactions: the loss of any card stops the
    application (fail_safe), so its verified optima, with one application
    each, have one health scenario and their static periods."""
    problem_name, period = OPTIMA[name]
    p = load_problem(DATA / "problems" / f"{problem_name}.yaml")
    d = Design.load(ROOT / "tests" / "designs" / f"{name}.design.json")
    assert health_model(p, d).names == ("nominal",)
    assert mode_timing(p, d, ExactBackend()).period("c_rasta") == period


@pytest.mark.parametrize("name", ["rasta_patterns", "rasta_nvp", "jpeg_sdf_mixed",
                                  "rosvall_all", "rasta_mixed"])
def test_random_static_designs_have_the_static_models(name: str) -> None:
    """Without reactions, the loss of a card stops every application that
    uses it. With one application nothing is left; with several, the others
    keep running in their nominal mode, on fewer nodes: not slower than in
    the nominal scenario, which has the static period."""
    p = load_problem(DATA / "problems" / f"{name}.yaml")
    rng = random.Random(name)
    static = Evaluator(ExactBackend())
    for _ in range(5):
        d = random_design(p, rng)
        h = health_model(p, d)
        assert all(s.kind == "post" and set(s.modes.values()) == {"nominal"}
                   for s in h.scenarios[1:])
        if len(p.applications) == 1:
            assert h.names == ("nominal",)
        want = {g.applications: mp.throughput(to_plain(g.model)) for g in static.models(p, d)}
        modal = Design(d.patterns, d.cores, scenario_orders(h, d.scenarios["nominal"]))
        for g in mode_models(p, modal):
            plain = to_plain(g.model)
            nominal = mp.period(plain, "nominal")
            assert 1 / nominal == want[g.applications] == mp.throughput(plain)
            assert all(mp.period(plain, s) <= nominal for s in plain["scenarios"])


# ---------------------------------------------------------------------------
# Inputs: fault unit, loss reactions, per-mode bounds
# ---------------------------------------------------------------------------
def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def test_safety_specification_states_fault_unit_and_loss_reactions(tmp_path: Path) -> None:
    s = parse_safety(write(tmp_path, "s.xml", """<safety fault_model="random_hw" fault_unit="core">
        <default sil="1" loss="drop"/>
        <actor name="P" sil="2"/>
        <actor name="K" loss="fail_safe"/>
        <actor name="duplex.Src" sil="0" loss="drop"/>
    </safety>"""))
    assert (s.fault_unit, s.default_loss) == ("core", "drop")
    assert dict(s.sil) == {"P": 2, "duplex.Src": 0}
    assert dict(s.loss) == {"K": "fail_safe", "duplex.Src": "drop"}
    p = replace(problem(), safety=s)
    assert [p.loss_reaction("duplex", a) for a in ("Src", "P", "K")] == \
        ["drop", "drop", "fail_safe"]
    assert p.required_sil("duplex", "K") == 1
    # SafeDSE's files get the defaults
    s = parse_safety(DATA / "safety_rasta.xml")
    assert (s.fault_unit, s.default_loss, dict(s.loss)) == ("fcr", "fail_safe", {})


@pytest.mark.parametrize("text, phrase", [
    ('<safety fault_unit="board"/>', "<safety>: fault_unit='board' must be one of"),
    ('<safety><default loss="stop"/></safety>', "<default>: loss='stop' must be one of"),
    ('<safety><actor name="P" loss="ignore"/></safety>', "<actor name='P'>: loss='ignore'"),
    ('<safety><actor name="P"/></safety>', "<actor name='P'>: states neither 'sil' nor 'loss'"),
    ('<safety><actor name="P" loss="drop"/><actor name="P" sil="1"/></safety>',
     "<actor name='P'>: a second entry"),
])
def test_malformed_safety_specifications(tmp_path: Path, text: str, phrase: str) -> None:
    with pytest.raises(InputError, match=phrase):
        parse_safety(write(tmp_path, "s.xml", text))


def test_a_loss_reaction_for_an_unknown_actor_is_an_error() -> None:
    with pytest.raises(InputError, match="names actor 'Q', which is in no application"):
        problem(loss={"Q": "drop"})


def test_per_mode_bounds_in_the_constraints(tmp_path: Path) -> None:
    c = parse_constraints(write(tmp_path, "c.xml", """<designConstraints>
        <constraint app_name="a" period="10" degraded_period="20" fail_safe_period="-1"/>
        <constraint app_name="b" period="-1" degraded_period="30"/>
    </designConstraints>"""))
    assert [c.period_bound("a", m) for m in ("nominal", "operational", "degraded", "fail_safe")] \
        == [10, 10, 20, None]
    assert [c.period_bound("b", m) for m in ("nominal", "degraded", "fail_safe")] == \
        [None, 30, None]
    assert c.period_bound("other", "degraded") is None
    with pytest.raises(ValueError, match="mode kind 'takeover'"):
        c.period_bound("a", "takeover")
    with pytest.raises(InputError, match="degraded_period=0: use a positive bound"):
        parse_constraints(write(tmp_path, "d.xml", '<designConstraints><constraint app_name="a" '
                                                    'period="10" degraded_period="0"/>'
                                                    '</designConstraints>'))
