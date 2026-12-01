"""Cost terms, SIL provisioning and the static evaluator on small problems.

All prices, execution times, SILs, memory sizes and cost multipliers in this
file are illustrative, chosen so that every term and every rule shows in the
result.

Platform: card ``A`` (price 100) with two ``big`` cores (slots 0 and 1; modes
``fast`` price 30 and ``slow`` price 20; SIL 4; memory 100; partitioning
offered at 50), and two cards ``B`` (price 60) with one ``small`` core each
(slots 2 and 3; mode ``std`` price 10; SIL 2; memory 10; no partitioning).
Applications: ``app1`` is ``x -> y`` with a back edge holding one token;
``app2`` is the single actor ``z``.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

import pytest

from randmodels import to_plain
from safesadf.check import maxplus as mp
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.bag import merge
from safesadf.evaluate.cost import (Costs, DesignMismatch, NodeDemand, development_cost,
                                    provision)
from safesadf.evaluate.evaluator import Evaluator, Violation
from safesadf.evaluate.hsdf import unfold
from safesadf.model.constraints import DesignConstraints
from safesadf.model.cost import CostModel, CostProfile
from safesadf.model.platform import CoreType, Fcr, FcrTemplate, Mode, Platform, Slot
from safesadf.model.problem import Problem
from safesadf.model.safety import SafetySpec
from safesadf.model.sdf import SdfActor, SdfChannel, SdfGraph
from safesadf.model.wcet import WcetTable

MULTIPLIERS = (100, 110, 200, 400, 800)


def platform(partitionable: bool = True, partition_cost: int = 50) -> Platform:
    big = CoreType("big", (Mode("fast", monetary=30), Mode("slow", monetary=20)), max_sil=4,
                   mem=100, partitionable=partitionable, partition_cost=partition_cost)
    small = CoreType("small", (Mode("std", monetary=10),), max_sil=2, mem=10)
    a = FcrTemplate("A", 1, 100, ((big, 2),))
    b = FcrTemplate("B", 2, 60, ((small, 1),))
    fcrs = (Fcr(0, "A#0", "A", 100), Fcr(1, "B#0", "B", 60), Fcr(2, "B#1", "B", 60))
    slots = (Slot(0, big, 0, 0), Slot(1, big, 0, 1), Slot(2, small, 1, 0), Slot(3, small, 2, 0))
    return Platform("test", (a, b), fcrs, slots, (big, small))


def problem(sil: Mapping[str, int] | None = None, partitionable: bool = True,
            partition_cost: int = 50, allow_promotion: bool = True,
            bounds: Mapping[str, int | None] | None = None,
            multipliers: tuple[int, ...] = MULTIPLIERS,
            baseline: Mapping[str, int] | None = None, cost_model: bool = True,
            state: tuple[int, int, int] = (0, 0, 0)) -> Problem:
    app1 = SdfGraph("app1", (SdfActor("x", "tx", state_size=state[0]),
                             SdfActor("y", "ty", state_size=state[1])),
                    (SdfChannel("xy", "x", "y"), SdfChannel("yx", "y", "x", initial_tokens=1)))
    app2 = SdfGraph("app2", (SdfActor("z", "tz", state_size=state[2]),))
    wcet = WcetTable({("tx", "big", "fast"): 3, ("tx", "big", "slow"): 5,
                      ("tx", "small", "std"): 4,
                      ("ty", "big", "fast"): 2, ("ty", "big", "slow"): 3,
                      ("ty", "small", "std"): 6,
                      ("tz", "big", "fast"): 7, ("tz", "big", "slow"): 9})
    safety = SafetySpec(cost_profile="p", allow_promotion=allow_promotion,
                        sil=dict(sil if sil is not None else {"x": 2, "y": 0, "z": 1}))
    costs = CostModel({"p": CostProfile("p", multipliers)}, "p", 100,
                      dict(baseline if baseline is not None else {"tx": 300}))
    return Problem("test", (app1, app2), platform(partitionable, partition_cost), wcet,
                   constraints=DesignConstraints(dict(bounds or {})), safety=safety,
                   cost_model=costs if cost_model else None)


def design(cores: Mapping[int, CoreConfig], orders: Mapping[int, list[str]],
           patterns: Mapping[str, PatternChoice] | None = None,
           scenarios: Mapping[str, Mapping[int, list[str]]] | None = None) -> Design:
    pats = patterns if patterns is not None else {
        a: PatternChoice("none") for a in ("app1.x", "app1.y", "app2.z")}
    return Design(pats, cores, scenarios if scenarios is not None else {"nominal": orders})


class NoAnalysis:
    """A back end for tests that only build models or price designs."""
    rel_tol = 1e-5

    def throughput(self, model):
        return 1.0


PROMOTED = design({0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
                  {0: ["app1.x", "app1.y"], 1: ["app2.z"]})
PARTITIONED = design({0: CoreConfig("fast", 2, partitioned=True), 1: CoreConfig("slow", 1)},
                     {0: ["app1.x", "app1.y"], 1: ["app2.z"]})


def evaluate(p: Problem, d: Design):
    return Evaluator(NoAnalysis()).evaluate(p, d)


# ---------------------------------------------------------------------------
# Cost terms
# ---------------------------------------------------------------------------
def test_terms_with_promotion() -> None:
    # card A 100 + fast 30 + slow 20; x 300*200 + y 100*200 (promoted from 0)
    # + z 100*110; promotion of y 100*(200-100)
    assert evaluate(problem(), PROMOTED).costs == Costs(
        hardware=150, development=910, partitioning=0, patterns=0, promotion=100)
    assert evaluate(problem(), PROMOTED).costs.total == 1060


def test_terms_with_partitioning() -> None:
    # y stays at SIL 0 on the partitioned core; the core pays 50
    c = evaluate(problem(), PARTITIONED).costs
    assert c == Costs(hardware=150, development=810, partitioning=50, patterns=0, promotion=0)
    assert c.total == 1010


def test_cards_are_bought_once_and_only_when_used() -> None:
    # z has no WCET on small cores in problem(); allow it there for this test
    p = problem()
    p = Problem(p.name, p.applications, p.platform,
                WcetTable({**p.wcet.entries, ("tz", "small", "std"): 1}), p.constraints,
                p.safety, p.cost_model)
    d = design({0: CoreConfig("fast", 2), 2: CoreConfig("std", 0), 3: CoreConfig("std", 1)},
               {0: ["app1.x"], 2: ["app1.y"], 3: ["app2.z"]})
    # cards A, B#0, B#1: 100 + 60 + 60; cores 30 + 10 + 10
    assert evaluate(p, d).costs.hardware == 270


def test_development_divides_by_100_on_the_total() -> None:
    profile = CostProfile("p", (100, 113, 225, 518, 906))
    demands = [NodeDemand(f"a.n{i}", 0, 1, 50) for i in range(3)]
    # 3 * 50 * 113 = 16950 -> 169; per node it would be 3 * 56 = 168
    assert development_cost(profile, demands, {0: CoreConfig("m", 1)}) == (169, 0)


def test_pattern_cost_without_catalogue_is_zero_for_none() -> None:
    assert evaluate(problem(), PROMOTED).costs.patterns == 0


# ---------------------------------------------------------------------------
# Provisioning
# ---------------------------------------------------------------------------
X = NodeDemand("app1.x", 0, 2, 300)
Y = NodeDemand("app1.y", 0, 0, 100)


def test_provision_partitions_when_cheaper() -> None:
    # promotion of y: 100 * (200 - 100) = 10000; partitioning: 50 * 100 = 5000
    assert provision(problem(), 0, "fast", [X, Y]) == CoreConfig("fast", 2, partitioned=True)


def test_provision_promotes_on_a_tie_and_when_cheaper() -> None:
    assert provision(problem(partition_cost=100), 0, "fast", [X, Y]) == CoreConfig("fast", 2)
    assert provision(problem(partition_cost=150), 0, "fast", [X, Y]) == CoreConfig("fast", 2)


def test_provision_promotes_when_partitioning_is_not_offered() -> None:
    assert provision(problem(partitionable=False), 0, "fast", [X, Y]) == CoreConfig("fast", 2)


def test_provision_equal_sils_need_neither() -> None:
    assert provision(problem(), 0, "slow", [X, NodeDemand("app1.y", 0, 2, 100)]) == \
        CoreConfig("slow", 2)
    assert provision(problem(), 1, "fast", []) == CoreConfig("fast", 0)


def test_provision_without_promotion_partitions_or_fails() -> None:
    assert provision(problem(allow_promotion=False, partition_cost=10_000), 0, "fast",
                     [X, Y]) == CoreConfig("fast", 2, partitioned=True)
    with pytest.raises(DesignMismatch, match="promotion is forbidden"):
        provision(problem(allow_promotion=False, partitionable=False), 0, "fast", [X, Y])


def test_provision_respects_the_sil_ceiling() -> None:
    with pytest.raises(DesignMismatch, match="SIL 2 at most"):
        provision(problem(), 2, "std", [NodeDemand("app1.x", 2, 3, 300)])


def test_provisioned_design_costs_what_provision_compared() -> None:
    p = problem()
    config = provision(p, 0, "fast", [X, Y])
    d = design({0: config, 1: CoreConfig("slow", 1)}, {0: ["app1.x", "app1.y"], 1: ["app2.z"]})
    assert evaluate(p, d).costs.total < evaluate(p, PROMOTED).costs.total


# ---------------------------------------------------------------------------
# Designs that do not fit the problem
# ---------------------------------------------------------------------------
BAD = {
    "unknown mode": (design({0: CoreConfig("turbo", 2), 1: CoreConfig("slow", 1)},
                            {0: ["app1.x", "app1.y"], 1: ["app2.z"]}), "no mode 'turbo'"),
    "SIL above ceiling": (design({0: CoreConfig("fast", 2), 2: CoreConfig("std", 3)},
                                 {0: ["app1.x", "app2.z"], 2: ["app1.y"]}),
                          "SIL 2 at most"),
    "under-provisioned": (design({0: CoreConfig("fast", 1), 1: CoreConfig("slow", 1)},
                                 {0: ["app1.x", "app1.y"], 1: ["app2.z"]}),
                          "requires SIL 2"),
    "slot out of range": (design({0: CoreConfig("fast", 2), 9: CoreConfig("slow", 1)},
                                 {0: ["app1.x", "app1.y"], 9: ["app2.z"]}),
                          "slot 9 does not exist"),
    "forbidden binding": (design({0: CoreConfig("fast", 2), 2: CoreConfig("std", 1)},
                                 {0: ["app1.x", "app1.y"], 2: ["app2.z"]}),
                          "no entry for 'tz'"),
    "node missing": (design({0: CoreConfig("fast", 2)}, {0: ["app1.x", "app1.y"]}),
                     "app2.z fires .* not bound"),
    "node extra": (design({0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
                          {0: ["app1.x", "app1.y", "app1.w"], 1: ["app2.z"]}),
                   r"binds \['app1.w'\]"),
    "pattern without catalogue": (design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
        {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
        patterns={"app1.x": PatternChoice("tmr"), "app1.y": PatternChoice("none"),
                  "app2.z": PatternChoice("none")}), "no pattern catalogue"),
    "variant": (design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
        {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
        patterns={"app1.x": PatternChoice("none", "hot"), "app1.y": PatternChoice("none"),
                  "app2.z": PatternChoice("none")}), "variant 'hot'"),
    "actor missing": (design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)},
        {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
        patterns={"app1.x": PatternChoice("none"), "app2.z": PatternChoice("none")}),
        "chooses patterns for"),
    "several health scenarios": (design(
        {0: CoreConfig("fast", 2), 1: CoreConfig("slow", 1)}, {},
        scenarios={"nominal": {0: ["app1.x", "app1.y"], 1: ["app2.z"]},
                   "degraded": {0: ["app1.x", "app1.y", "app2.z"]}}), "only static designs"),
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_mismatch_raises(case: str) -> None:
    d, message = BAD[case]
    with pytest.raises(DesignMismatch, match=message):
        evaluate(problem(), d)


def test_partitioning_not_offered_raises() -> None:
    with pytest.raises(DesignMismatch, match="offers no certified partitioning"):
        evaluate(problem(partitionable=False), PARTITIONED)


def test_forbidden_promotion_raises() -> None:
    with pytest.raises(DesignMismatch, match="forbids promotion"):
        evaluate(problem(allow_promotion=False), PROMOTED)
    assert evaluate(problem(allow_promotion=False), PARTITIONED).costs.promotion == 0


def test_missing_cost_model_raises() -> None:
    with pytest.raises(DesignMismatch, match="no cost model"):
        evaluate(problem(cost_model=False), PROMOTED)


def test_inflated_core_sil_is_priced_not_rejected() -> None:
    d = design({0: CoreConfig("fast", 3), 1: CoreConfig("slow", 1)},
               {0: ["app1.x", "app1.y"], 1: ["app2.z"]})
    c = evaluate(problem(), d).costs
    # x and y both at SIL 3: 300*400 + 100*400 + z 100*110; promotion 300*200 + 100*300
    assert (c.development, c.promotion) == (1710, 900)


# ---------------------------------------------------------------------------
# Memory and period violations
# ---------------------------------------------------------------------------
def test_memory_violation() -> None:
    e = evaluate(problem(state=(60, 50, 5)), PROMOTED)
    assert e.memory == {0: (110, 100), 1: (5, 100)}
    assert e.violations == (Violation("memory", "slot 0", 10),)
    assert not e.feasible


@pytest.mark.sdf3
def test_period_violation(evaluator: Evaluator) -> None:
    # app1 on one fast core: 3 + 2 = 5; app2 alone on a slow core: 9
    e = evaluator.evaluate(problem(bounds={"app1": 4, "app2": 9}), PROMOTED)
    assert e.groups == (("app1",), ("app2",))
    assert math.isclose(e.period["app1"], 5, rel_tol=evaluator.rel_tol)
    assert math.isclose(e.period["app2"], 9, rel_tol=evaluator.rel_tol)
    assert [v.kind for v in e.violations] == ["period"]
    assert e.violations[0].subject == "app1"
    assert math.isclose(e.violations[0].amount, 1, rel_tol=1e-4)
    assert evaluator.evaluate(problem(bounds={"app1": 5, "app2": None}), PROMOTED).feasible
    assert math.isclose(e.worst_period, 9, rel_tol=evaluator.rel_tol)


# ---------------------------------------------------------------------------
# Periods of several applications
# ---------------------------------------------------------------------------
SHARED = design({0: CoreConfig("fast", 2), 1: CoreConfig("fast", 2)},
                {0: ["app1.x", "app2.z"], 1: ["app1.y"]})


def exact(p: Problem, d: Design) -> dict[tuple[str, ...], object]:
    return {g.applications: mp.guaranteed_period(to_plain(g.model))
            for g in Evaluator(NoAnalysis()).models(p, d)}


def test_disjoint_cores_give_separate_periods() -> None:
    assert exact(problem(), PROMOTED) == {("app1",): 5, ("app2",): 9}


def test_a_shared_core_couples_the_applications() -> None:
    # core 0 runs x (3) and z (7): 10; the cycle x -> y -> x across cores: 5
    assert exact(problem(), SHARED) == {("app1", "app2"): 10}


def test_coupling_is_transitive() -> None:
    p = problem()
    d = design({0: CoreConfig("fast", 2), 1: CoreConfig("fast", 2)},
               {0: ["app1.x"], 1: ["app1.y", "app2.z"]})
    assert exact(p, d) == {("app1", "app2"): 9}


@pytest.mark.sdf3
def test_sdf3_agrees_on_grouped_periods(evaluator: Evaluator) -> None:
    for d in (PROMOTED, SHARED):
        e = evaluator.evaluate(problem(), d)
        for apps, period in exact(problem(), d).items():
            for app in apps:
                assert math.isclose(e.period[app], period, rel_tol=evaluator.rel_tol)


def test_merged_names_are_qualified_and_distinct() -> None:
    g = SdfGraph("g", (SdfActor("a", "t"), SdfActor("b", "t")),
                 (SdfChannel("ab", "a", "b", 2, 1), SdfChannel("ba", "b", "a", 1, 2, 2)))
    h = unfold(g)
    m = merge("both", [h, h])
    assert len(m.nodes) == 2 * len(h.nodes)
    assert {n.name for n in m.nodes} == {f"A{k}_{n.name}" for k in (0, 1) for n in h.nodes}
    assert {e.name for e in m.edges} == {f"A{k}_{e.name}" for k in (0, 1) for e in h.edges}
    assert dict(m.repetition) == {"A0_a": 1, "A0_b": 2, "A1_a": 1, "A1_b": 2}
    assert not any(n.name.startswith("_") for n in m.nodes)


def test_shared_model_uses_qualified_names() -> None:
    (g,) = Evaluator(NoAnalysis()).models(problem(), SHARED)
    (scenario,) = g.model.scenarios
    assert {"A0_x", "A0_y", "A1_z"} <= set(scenario.exec_time)
