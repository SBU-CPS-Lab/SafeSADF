"""The hand-built examples on two cores (examples/duplex_standby.py and
examples/doer_checker.py).

Each example states its design as a ``Design`` and derives the static orders
of its scenario graphs from it. The exact oracle must give the values
computed by hand in the example's docstring, and SDF3 must agree with the
oracle within its six significant digits. All execution times are
illustrative.
"""
from __future__ import annotations

import math
from fractions import Fraction

import pytest

import doer_checker
import duplex_standby
from randmodels import to_plain
from safesadf.check import maxplus as mp
from safesadf.design import Design

# model builder, its design, guaranteed throughput, period per scenario (by hand)
CASES = {
    "duplex cold, single fault": (
        lambda: duplex_standby.model("cold", duplex_standby.SINGLE_FAULT),
        lambda: duplex_standby.design("cold"), Fraction(1, 14),
        {"nominal": 14, "takeover": 29, "standby_active": 14}),
    "duplex cold, unrestricted": (
        lambda: duplex_standby.model("cold", duplex_standby.UNRESTRICTED),
        lambda: duplex_standby.design("cold"), Fraction(1, 29),
        {"nominal": 14, "takeover": 29, "standby_active": 14}),
    "duplex hot": (
        lambda: duplex_standby.model("hot"), lambda: duplex_standby.design("hot"),
        Fraction(1, 14), {"nominal": 14}),
    "doer/checker, fail-safe": (
        lambda: doer_checker.model(), lambda: doer_checker.design(),
        Fraction(1, 15), {"nominal": 15, "fail_safe": 5}),
}

DESIGNS = {
    "duplex cold": duplex_standby.design("cold"),
    "duplex hot": duplex_standby.design("hot"),
    "doer/checker": doer_checker.design(),
}


@pytest.mark.parametrize("build, design, throughput, periods", CASES.values(),
                         ids=CASES.keys())
def test_oracle_gives_the_hand_computed_values(build, design, throughput, periods):
    plain = to_plain(build())
    assert mp.throughput(plain) == throughput
    assert {s: mp.period(plain, s) for s in plain["scenarios"]} == periods


@pytest.mark.sdf3
@pytest.mark.parametrize("build, design, throughput, periods", CASES.values(),
                         ids=CASES.keys())
def test_sdf3_equals_the_oracle(evaluator, build, design, throughput, periods):
    model = build()
    plain = to_plain(model)
    timing = evaluator.timing(model)
    assert math.isclose(timing.throughput, float(mp.throughput(plain)), rel_tol=evaluator.rel_tol)
    assert set(timing.period) == set(periods)
    for s in periods:
        assert math.isclose(timing.period[s], float(mp.period(plain, s)),
                            rel_tol=evaluator.rel_tol), s


@pytest.mark.parametrize("design", DESIGNS.values(), ids=DESIGNS.keys())
def test_example_designs_round_trip(design):
    assert Design.from_json(design.to_json()) == design


@pytest.mark.parametrize("build, design, throughput, periods", CASES.values(),
                         ids=CASES.keys())
def test_scenario_graphs_follow_the_design(build, design, throughput, periods):
    # Every scenario of the model is a scenario of the design, and the nodes
    # that fire in it are exactly the nodes the design binds.
    model, design = build(), design()
    assert {s.name for s in model.scenarios} == set(design.scenarios)
    for s in model.scenarios:
        actors = {a for a in s.exec_time if not a.startswith("_")}
        assert actors == {n.rpartition(".")[2] for n in design.binding(s.name)}, s.name


def test_placement_relations_of_the_catalogue_records_hold():
    # two_of_two_high_sil (DIFFERENT_FCR) and low_sil_doer_checker (DIFFERENT):
    # each slot of the examples is its own fault containment region, so the
    # two members must be on different slots in every scenario.
    for name in ("duplex cold", "duplex hot"):
        d = DESIGNS[name]
        primary = {d.binding(s)["duplex.P"] for s in d.scenarios if "duplex.P" in d.binding(s)}
        backup = {d.binding(s)["duplex.B"] for s in d.scenarios if "duplex.B" in d.binding(s)}
        assert primary and backup and not primary & backup, name
    d = DESIGNS["doer/checker"]
    for s in d.scenarios:
        b = d.binding(s)
        if "doer_checker.Ctl" in b:
            assert b["doer_checker.Ctl"] != b["doer_checker.Chk"], s


def test_the_lost_slot_is_unused_after_the_fault():
    # the fault is the loss of slot 0; the scenarios after it bind nothing there
    cold = DESIGNS["duplex cold"]
    for s in ("takeover", "standby_active"):
        assert set(cold.binding(s).values()) == {duplex_standby.SLOT_SPARE}
    dc = DESIGNS["doer/checker"]
    assert set(dc.binding("fail_safe").values()) == {doer_checker.SLOT_CHECKER}
