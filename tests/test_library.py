"""The pattern library: the templates with modes of ``data/patterns_modes.yaml``
on a reference graph (docs/patterns.md).

- Every record loads and cites its source; every record with modes cites a
  publication with its year.
- Every record is admissible on the reference chain ``Src -> P -> K``
  (``data/library``) for its own SIL and fault model.
- For every pattern and variant, in two layouts, the composition gives the
  expected health scenarios, and the exact analysis (``check/maxplus``) gives
  the periods worked out by hand. On one core each period is the sum of the
  execution times of the copies that fire, a rule that does not depend on
  the composition. SDF3 agrees with the exact analysis within its six digits.

Layouts:

- ``one core``: every node on one core, fault unit ``node`` (the loss of one
  software channel; with card or core units the loss of the only core would
  stop everything).
- ``cards``: source and sink on card 0, every other node on a card of its
  own, fault unit ``fcr``; the placement relations of every record hold.

Composition and timing do not check placement relations (the decoder and the
checker do), so the one-core layout may break them, as in
``tests/test_health_scenarios.py``.

All execution times are illustrative (``data/library/WCETs.xml``).
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

import pytest

from randmodels import to_plain
from safesadf.check import maxplus as mp
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.timing import mode_models, mode_timing
from safesadf.model import Problem, load_catalogue, load_problem
from safesadf.patterns.modes import UNRESTRICTED, HealthModel, compose, scenario_orders
from safesadf.patterns.superpose import Superposition, superpose

ROOT = Path(__file__).resolve().parent.parent
CATALOGUE = ROOT / "data" / "patterns_modes.yaml"
LIBRARY = ROOT / "data" / "library"
APP = "chain"
F = Fraction

LIBRARY_IDS = ("none", "duplex_standby", "doer_checker_failsafe", "tmr_two_of_three",
               "recovery_block", "dual_two_of_two_standby", "degraded_fallback")

# pattern: (SIL of P, fault model) under which the record is admissible
CLAIMS = {
    "duplex_standby": (2, "random_hw"),
    "doer_checker_failsafe": (2, "random_hw"),
    "tmr_two_of_three": (3, "random_hw"),
    "recovery_block": (2, "systematic_sw"),
    "dual_two_of_two_standby": (3, "random_hw"),
    "degraded_fallback": (2, "random_hw"),
}
VARIANTS = [(p, v.id) for p in CLAIMS
            for v in load_catalogue(CATALOGUE).pattern(p).all_variants]
LAYOUTS = {"one core": "node", "cards": "fcr"}

# Exact guaranteed throughput and period of every health scenario, by hand.
# Times: Src 1, K 1, P (and every replica or standby channel) 10, detector 2,
# standby 3, takeover 25, checker 3, voter 2, alternate 12, acceptance test 2,
# recovery 16, selector 1, fallback 4, fallback takeover 6, executive 2.
# One core: the sum of what fires. Cards: the longest cycle, either a core's
# static-order cycle (card 0's through source, chain and sink, 1 + chain + 1,
# when the sink waits for the pattern's output; in the doer/checker's
# fail-safe mode it does not, and the checker's core, 3, is the longest) or a
# pattern cycle with an initial token (a compared pair: 10 + 10; the doer and
# its checker: 10 + 3).
# Node unit names on one core: chain_<node>; the component slots of P are
# P_c0, P_c1, ... in the order of the superposition, which depends on the
# patterns admissible together (data/library/WCETs.xml has every key).
EXPECTED: dict[tuple[str, str, str], tuple[Fraction, dict[str, int]]] = {
    # duplex: P_c0 backup, P_c1 detector
    ("duplex_standby", "hot", "one core"): (F(1, 24), {"nominal": 24, "post_chain_P": 14}),
    ("duplex_standby", "warm", "one core"): (F(1, 17), {
        "nominal": 17, "takeover_chain_P": 29, "post_chain_P": 14}),
    ("duplex_standby", "cold", "one core"): (F(1, 14), {
        "nominal": 14, "takeover_chain_P": 29, "post_chain_P": 14}),
    ("duplex_standby", "hot", "cards"): (F(1, 14), {"nominal": 14, "post_f1": 14}),
    ("duplex_standby", "warm", "cards"): (F(1, 14), {
        "nominal": 14, "takeover_f1": 29, "post_f1": 14}),
    ("duplex_standby", "cold", "cards"): (F(1, 14), {
        "nominal": 14, "takeover_f1": 29, "post_f1": 14}),
    # doer/checker: fail-safe mode without the doer (Src 1, checker 3, K 1)
    ("doer_checker_failsafe", "default", "one core"): (F(1, 15), {
        "nominal": 15, "post_chain_P": 5}),
    ("doer_checker_failsafe", "default", "cards"): (F(1, 13), {"nominal": 13, "post_f1": 3}),
    # TMR: P_c0, P_c1 replicas, P_c2 voter; the loss of any channel leaves a pair
    ("tmr_two_of_three", "default", "one core"): (F(1, 34), {
        "nominal": 34, "post_chain_P": 24, "post_chain_P_c0": 24, "post_chain_P_c1": 24}),
    ("tmr_two_of_three", "default", "cards"): (F(1, 14), {
        "nominal": 14, "post_f1": 14, "post_f2": 14, "post_f3": 14}),
    # recovery block: P_c0 alternate, P_c1 acceptance test; the alternate (12)
    # is slower than the primary, so the post-fault mode sets the guarantee
    ("recovery_block", "default", "one core"): (F(1, 16), {
        "nominal": 14, "takeover_chain_P": 20, "post_chain_P": 16}),
    ("recovery_block", "default", "cards"): (F(1, 16), {
        "nominal": 14, "takeover_f1": 20, "post_f1": 16}),
    # dual 2-of-2: P_c0 primary_b, P_c1 standby_a, P_c3 standby_b, P_c4 selector
    ("dual_two_of_two_standby", "hot", "one core"): (F(1, 43), {
        "nominal": 43, "post_chain_P": 23, "post_chain_P_c0": 23, "post_chain_P_c1": 23,
        "post_chain_P_c3": 23}),
    ("dual_two_of_two_standby", "cold", "one core"): (F(1, 23), {
        "nominal": 23, "takeover_chain_P": 53, "post_chain_P": 23,
        "takeover_chain_P_c0": 53, "post_chain_P_c0": 23, "post_chain_P_c1": 23,
        "post_chain_P_c3": 23}),
    ("dual_two_of_two_standby", "hot", "cards"): (F(1, 20), {
        "nominal": 20, "post_f1": 20, "post_f2": 20, "post_f3": 20, "post_f4": 20}),
    ("dual_two_of_two_standby", "cold", "cards"): (F(1, 20), {
        "nominal": 20, "takeover_f1": 50, "post_f1": 20, "takeover_f2": 50, "post_f2": 20,
        "post_f3": 20, "post_f4": 20}),
    # degraded fallback: P_c3 fallback, P_c4 executive
    ("degraded_fallback", "hot", "one core"): (F(1, 18), {"nominal": 18, "post_chain_P": 8}),
    ("degraded_fallback", "cold", "one core"): (F(1, 14), {
        "nominal": 14, "takeover_chain_P": 10, "post_chain_P": 8}),
    ("degraded_fallback", "hot", "cards"): (F(1, 14), {"nominal": 14, "post_f1": 8}),
    ("degraded_fallback", "cold", "cards"): (F(1, 14), {
        "nominal": 14, "takeover_f1": 10, "post_f1": 8}),
}
CASES = [(p, v, layout) for p, v in VARIANTS for layout in LAYOUTS]

# the post-fault service of the protected application, per pattern
OUTCOME = {"duplex_standby": "operational", "doer_checker_failsafe": "fail_safe",
           "tmr_two_of_three": "operational", "recovery_block": "operational",
           "dual_two_of_two_standby": "operational", "degraded_fallback": "degraded"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Built:
    problem: Problem
    superposition: Superposition
    design: Design
    health: HealthModel
    base: Mapping[int, tuple[str, ...]]


def library_problem(pattern: str, fault_unit: str = "fcr") -> Problem:
    """The reference chain with P at the SIL and fault model of ``pattern``."""
    p = load_problem(LIBRARY / "chain.yaml")
    sil, faults = CLAIMS[pattern]
    return replace(p, safety=replace(p.safety, sil={"P": sil}, fault_model=faults,
                                     fault_unit=fault_unit))


def topological(sup: Superposition, choice: Mapping[str, str]) -> list[str]:
    """The active nodes in an order that respects every channel without
    initial tokens: a static order of one core that cannot deadlock."""
    g = sup.application(APP).active_graph(choice)
    order: list[str] = []
    todo = [a.name for a in g.actors]
    while todo:
        n = next(n for n in todo if all(c.src in order for c in g.channels
                                         if c.dst == n and c.initial_tokens == 0 and c.src != n))
        order.append(n)
        todo.remove(n)
    return order


def build(pattern: str, variant: str, layout: str, hypothesis: str = "single_fault") -> Built:
    p = library_problem(pattern, LAYOUTS[layout])
    sup = superpose(p)
    choice = {"Src": "none", "P": pattern, "K": "none"}
    nodes = [f"{APP}.{n}" for n in topological(sup, choice)]
    if layout == "one core":
        base = {0: tuple(nodes)}
    else:
        ends = (f"{APP}.Src", f"{APP}.K")
        base = {0: ends} | {i: (n,) for i, n in
                            enumerate((n for n in nodes if n not in ends), start=1)}
    patterns = {f"{APP}.{a}": PatternChoice(c, variant if a == "P" else "default")
                for a, c in choice.items()}
    binding = {n: s for s, order in base.items() for n in order}
    health = compose(p, patterns, binding, superposition=sup, hypothesis=hypothesis)
    sil = CLAIMS[pattern][0]
    design = Design(patterns, {s: CoreConfig("default", sil) for s in base},
                    scenario_orders(health, base), problem=p.name)
    return Built(p, sup, design, health, base)


def exact(b: Built, hypothesis: str = "single_fault") -> tuple[Fraction, dict[str, Fraction]]:
    ((g),) = mode_models(b.problem, b.design, superposition=b.superposition,
                         hypothesis=hypothesis)
    assert g.applications == (APP,)
    plain = to_plain(g.model)
    return mp.throughput(plain), {s: mp.period(plain, s) for s in plain["scenarios"]}


def case_id(c: tuple[str, str, str]) -> str:
    return "-".join(c).replace(" ", "_")


# ---------------------------------------------------------------------------
# Records and sources
# ---------------------------------------------------------------------------
def test_the_library_has_six_patterns_with_modes() -> None:
    cat = load_catalogue(CATALOGUE)
    assert cat.ids == LIBRARY_IDS
    assert [i for i in cat.ids if cat.pattern(i).has_modes] == list(CLAIMS)


_YEAR = re.compile(r"\b(19|20)\d\d\b")


@pytest.mark.parametrize("pid", LIBRARY_IDS)
def test_every_record_cites_a_source(pid: str) -> None:
    p = load_catalogue(CATALOGUE).pattern(pid)
    assert p.source, f"{pid} cites no source"
    if pid == "none":                                  # SafeDSE's baseline, unchanged
        assert p.source == ("baseline",)
        return
    # a publication: an author or a standard, the title and the year
    for s in p.source:
        assert _YEAR.search(s), f"{pid}: source {s!r} names no year"
        assert len(s.split(",")) >= 2 or ":" in s, f"{pid}: source {s!r} names no title"


def test_docs_describe_every_pattern() -> None:
    text = (ROOT / "docs" / "patterns.md").read_text()
    for pid in CLAIMS:
        assert f"`{pid}`" in text, f"docs/patterns.md does not describe {pid}"


@pytest.mark.parametrize("pattern", CLAIMS)
def test_every_record_is_admissible_for_its_sil_and_fault_model(pattern: str) -> None:
    sup = superpose(library_problem(pattern))
    assert pattern in sup.application(APP).applicable["P"]


def test_the_card_layout_meets_every_placement_relation() -> None:
    # every card of data/modes/platform.xml has one core, so related nodes on
    # different core slots lie in different fault containment regions
    for pattern, variant in VARIANTS:
        b = build(pattern, variant, "cards")
        slot = {n.split(".", 1)[1]: s for s, order in b.base.items() for n in order}
        pairs = b.superposition.application(APP).active_placements(
            {"Src": "none", "P": pattern, "K": "none"})
        assert pairs or pattern == "recovery_block"
        for pair in pairs:
            assert pair.relation in ("DIFFERENT", "DIFFERENT_FCR"), (pattern, pair)
            assert slot[pair.u] != slot[pair.v], (pattern, pair)


# ---------------------------------------------------------------------------
# Exit test: per-mode periods of every pattern equal the oracle's
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("c", CASES, ids=case_id)
def test_exact_periods_are_the_hand_values(c: tuple[str, str, str]) -> None:
    b = build(*c)
    throughput, periods = EXPECTED[c]
    got_throughput, got = exact(b)
    assert got == periods
    assert got_throughput == throughput
    assert set(b.design.scenarios) == set(periods)              # the design names them all


@pytest.mark.parametrize("pattern,variant", VARIANTS)
def test_on_one_core_a_period_is_the_sum_of_what_fires(pattern: str, variant: str) -> None:
    b = build(pattern, variant, "one core")
    _, got = exact(b)
    for s in b.health.scenarios:
        times = [b.problem.wcet.get(key, "default", "default")
                 for key in s.firing.values()]
        assert got[s.name] == sum(times), s.name


@pytest.mark.sdf3
@pytest.mark.parametrize("c", CASES, ids=case_id)
def test_sdf3_equals_the_oracle(sdf3_backend, c: tuple[str, str, str]) -> None:
    b = build(*c)
    throughput, periods = exact(b)
    t = mode_timing(b.problem, b.design, sdf3_backend, superposition=b.superposition,
                    latency=False)
    tol = sdf3_backend.rel_tol
    assert math.isclose(t.group(APP).throughput, throughput, rel_tol=tol)
    got = t.mode_periods(APP)
    assert set(got) == set(periods)
    assert all(math.isclose(got[s], periods[s], rel_tol=tol) for s in periods), got


# ---------------------------------------------------------------------------
# Modes and reactions
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("c", CASES, ids=case_id)
def test_scenarios_carry_the_outcome_of_the_reaction(c: tuple[str, str, str]) -> None:
    pattern = c[0]
    h = build(*c).health
    assert h.scenarios[0].name == "nominal" and dict(h.scenarios[0].modes) == {APP: "nominal"}
    for s in h.scenarios[1:]:
        expected = "takeover" if s.kind == "takeover" else OUTCOME[pattern]
        assert dict(s.modes) == {APP: expected}, s.name


def test_tmr_leaves_a_pair_after_the_loss_of_any_channel() -> None:
    b = build("tmr_two_of_three", "default", "cards")
    channels = {"chain.P", "chain.P_c0", "chain.P_c1"}
    for unit in ("f1", "f2", "f3"):
        firing = set(b.health.scenario(f"post_{unit}").firing)
        assert len(firing & channels) == 2 and "chain.P_c2" in firing      # the voter stays
    # the voter's own card has no reaction: the loss reaction (fail_safe) stops chain
    assert "post_f4" not in b.health.names


def test_dual_two_of_two_hands_over_to_the_standby_pair() -> None:
    b = build("dual_two_of_two_standby", "cold", "cards")
    primary, standby = {"chain.P", "chain.P_c0"}, {"chain.P_c1", "chain.P_c3"}
    nominal = set(b.health.scenario("nominal").firing)
    assert primary <= nominal and not standby & nominal
    for unit in ("f1", "f2"):                          # a primary channel's card
        assert set(b.health.scenario(f"takeover_{unit}").firing.values()) >= {"takeover_P"}
        post = set(b.health.scenario(f"post_{unit}").firing)
        assert standby <= post and not primary & post
    for unit in ("f3", "f4"):                          # a standby channel's card
        post = set(b.health.scenario(f"post_{unit}").firing)
        assert primary <= post and not standby & post
        assert f"takeover_{unit}" not in b.health.names


def test_recovery_block_recurring_under_the_unrestricted_hypothesis() -> None:
    # the per-execution reading: the recovery iteration may follow any
    # iteration, so the guarantee is set by it (20), not by the alternate (16)
    b = build("recovery_block", "default", "one core", hypothesis=UNRESTRICTED)
    throughput, periods = exact(b, hypothesis=UNRESTRICTED)
    assert periods == {"nominal": 14, "takeover_chain_P": 20, "post_chain_P": 16}
    assert throughput == F(1, 20)


def test_degraded_fallback_is_bounded_by_the_degraded_period() -> None:
    b = build("degraded_fallback", "cold", "cards")
    assert b.problem.period_bound(APP, "degraded") == 40
    assert dict(b.health.scenario("post_f1").modes) == {APP: "degraded"}
    assert b.health.scenario("post_f1").firing["chain.P_c3"] == "fallback_P"
