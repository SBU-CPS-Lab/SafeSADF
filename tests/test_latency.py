"""Takeover latency against the process safety time (docs/design.md#takeover-latency).

The takeover latency of an application on the loss of a fault unit is the
longest interval without a correct output across the loss, the iteration in
which the unit fails included, measured against the nominal output schedule:
``mu + lat(nominal*, [lost,] [takeover,] post, end^omega) - lat(nominal^omega)``
with ``mu`` the nominal period and ``lat`` SDF3's latency relative to ``mu``.

- The duplex of ``data/patterns_modes.yaml`` (Src 1, P 10, D 2, K 1;
  takeover 25; standby 3): cold standby 43 = 14 + 29 on one core and on two
  cards (the iteration of the fault, then the takeover); warm 46 = 17 + 29
  on one core; hot standby keeps the output of the iteration of the fault
  (the detector has the spare's result), so 24 on one core and 14 on two
  cards, the nominal period. The doer/checker loses the doer's output and
  then emits the safe value: 20 = 15 + 5. The lengthening of the takeover
  iteration alone, 29 - 14 = 15, is the difference of two latencies without
  the lost iteration.
- The exact analysis gives these values; SDF3 agrees within its six digits,
  on the duplex and on seeded random models and random modal designs.
- A latency above the process safety time is a violation; at it, or without
  one, there is none.

All execution times are illustrative (``data/modes/WCETs.xml``).
"""
from __future__ import annotations

import math
import random
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from randdesigns import ExactBackend
from randmodels import random_instance, to_plain
from safesadf.check import maxplus as mp
from safesadf.design import Design, PatternChoice
from safesadf.evaluate.backend import AnalysisError, LatencyUndefined, ScenarioSequence
from safesadf.evaluate.bag import AppChannel, MappedScenario, build
from safesadf.evaluate.sdf3_backend import parse_latency
from safesadf.evaluate.timing import (END, LOST, NOMINAL, OUTPUT, LatencyQuery, latency_queries,
                                      mode_models, mode_timing)
from safesadf.model import (DesignConstraints, InputError, Problem, SafetySpec, load_problem,
                            parse_constraints)
from safesadf.patterns.modes import compose, health_model
from test_health_scenarios import (B, CASES, D, DC_TWO_CORES, DOER_CHECKER, ONE_CORE, TWO_CORES,
                                   binding, case, duplex, make_design, problem, two_applications)

ROOT = Path(__file__).resolve().parent.parent
MODES = ROOT / "data" / "modes"
F = Fraction

# case of test_health_scenarios -> (latency of the loss, output of the fault iteration lost)
EXPECTED = {
    "one core, hot": (24, False),
    "one core, cold, single fault": (43, True),
    "one core, cold, unrestricted": (43, True),
    "two cores, hot": (14, False),
    "two cores, cold, single fault": (43, True),
    "two cores, cold, unrestricted": (43, True),
    "one core, warm": (46, True),
    "two cores, warm": (43, True),
}


def dc_design() -> tuple[Problem, Design]:
    p = problem("doer_checker")
    return p, make_design(p, DOER_CHECKER, DC_TWO_CORES)


def with_pst(p: Problem, **pst: int | None) -> Problem:
    c = p.constraints
    return replace(p, constraints=DesignConstraints(c.period, c.degraded, c.fail_safe, pst))


def only(t) -> object:
    (x,) = t.latencies
    return x


# ---------------------------------------------------------------------------
# Exit test: the duplex
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", CASES, ids=CASES.keys())
def test_duplex_latency_is_the_longest_interval_without_a_correct_output(name: str) -> None:
    p, d, hypothesis, throughput, periods = case(name)
    want, lost = EXPECTED[name]
    t = mode_timing(p, d, ExactBackend(), hypothesis=hypothesis)
    x = only(t)
    assert x.application == "duplex" and x.output_lost is lost
    assert x.value == pytest.approx(want, rel=1e-9)
    # the interval is the nominal period plus the delay of the first correct
    # output after the loss beyond the time the lost one was due
    assert x.reference == pytest.approx(periods["nominal"], rel=1e-9)
    assert x.nominal == pytest.approx(periods["nominal"], rel=1e-9)
    assert x.fault == pytest.approx(want, rel=1e-9)
    assert t.latency("duplex") == {x.unit: x.value}
    assert (LOST in x.sequence.then) is lost


def test_one_core_cold_duplex_gives_43_and_its_parts() -> None:
    p, d, *_ = case("one core, cold, single fault")
    x = only(mode_timing(p, d, ExactBackend()))
    assert x.unit == "duplex_P"
    assert x.sequence == ScenarioSequence(NOMINAL, (LOST, "takeover_duplex_P", "post_duplex_P"),
                                          END)
    assert x.sequence.regex() == "nominal*,lost,takeover_duplex_P,post_duplex_P.end@"
    # exact: 14 (the lost iteration) + 29 (the takeover iteration)
    (g,) = mode_models(p, d)
    (q,) = latency_queries(health_model(p, d), g)
    plain = to_plain(q.model)

    def lat(seq: ScenarioSequence) -> Fraction:
        return mp.latency(plain, {"repeat": seq.repeat, "then": list(seq.then),
                                  "forever": seq.forever}, 14, OUTPUT)

    assert lat(LatencyQuery.NOMINAL_SEQUENCE) == 14
    assert lat(x.sequence) == 43
    # the lengthening of the takeover iteration alone, a definition not
    # taken: the same sequence without the lost iteration, minus the nominal
    # latency
    without = ScenarioSequence(NOMINAL, ("takeover_duplex_P", "post_duplex_P"), END)
    assert lat(without) - lat(LatencyQuery.NOMINAL_SEQUENCE) == 15


def test_doer_checker_loses_the_doers_output_then_emits_the_safe_value() -> None:
    p, d = dc_design()
    x = only(mode_timing(p, d, ExactBackend()))
    assert (x.application, x.unit, x.output_lost) == ("doer_checker", "f0", True)
    assert x.sequence.then == (LOST, "post_f0")                    # no takeover iteration
    assert x.value == pytest.approx(20, rel=1e-9)                  # 15 + 5


@pytest.mark.sdf3
@pytest.mark.parametrize("name", CASES, ids=CASES.keys())
def test_sdf3_latency_equals_the_oracle_on_the_duplex(sdf3_backend, name: str) -> None:
    p, d, hypothesis, *_ = case(name)
    exact = only(mode_timing(p, d, ExactBackend(), hypothesis=hypothesis))
    got = only(mode_timing(p, d, sdf3_backend, hypothesis=hypothesis))
    tol = sdf3_backend.rel_tol
    assert (got.unit, got.output_lost, got.sequence) == \
        (exact.unit, exact.output_lost, exact.sequence)
    for field in ("value", "reference", "nominal", "fault"):
        assert math.isclose(getattr(got, field), getattr(exact, field), rel_tol=2 * tol), field


@pytest.mark.sdf3
def test_sdf3_latency_of_the_doer_checker(sdf3_backend) -> None:
    p, d = dc_design()
    assert math.isclose(only(mode_timing(p, d, sdf3_backend)).value, 20,
                        rel_tol=2 * sdf3_backend.rel_tol)


# ---------------------------------------------------------------------------
# Exit test: the process safety time
# ---------------------------------------------------------------------------
def latency_violations(t) -> list[tuple[str, str, float]]:
    return [(v.kind, v.subject, v.amount) for v in t.violations if v.kind == "latency"]


def test_a_latency_above_the_process_safety_time_is_a_violation() -> None:
    p, d, *_ = case("one core, cold, single fault")
    t = mode_timing(with_pst(p, duplex=40), d, ExactBackend())
    ((kind, subject, amount),) = latency_violations(t)
    assert (kind, subject) == ("latency", "duplex on loss of duplex_P")
    assert amount == pytest.approx(3, rel=1e-9)
    assert not t.feasible


def test_a_latency_at_the_process_safety_time_or_without_one_is_none() -> None:
    p, d, *_ = case("one core, cold, single fault")
    for q in (with_pst(p, duplex=43), with_pst(p, duplex=None), p):
        t = mode_timing(q, d, ExactBackend())
        assert latency_violations(t) == [] and t.feasible


def test_the_same_pattern_meets_the_process_safety_time_hot_but_not_cold() -> None:
    # 30 lies between hot standby's 24 and cold standby's 43 on one core
    for name, broken in (("one core, hot", False), ("one core, cold, single fault", True)):
        p, d, *_ = case(name)
        assert bool(latency_violations(mode_timing(with_pst(p, duplex=30), d,
                                                   ExactBackend()))) is broken


@pytest.mark.sdf3
def test_sdf3_reports_the_same_violation(sdf3_backend) -> None:
    p, d, *_ = case("one core, cold, single fault")
    ((_, subject, amount),) = latency_violations(mode_timing(with_pst(p, duplex=40), d,
                                                             sdf3_backend))
    assert subject == "duplex on loss of duplex_P"
    assert math.isclose(amount, 3, rel_tol=1e-3)
    assert latency_violations(mode_timing(with_pst(p, duplex=43), d, sdf3_backend)) == []


# ---------------------------------------------------------------------------
# Which iteration of the fault loses its output
# ---------------------------------------------------------------------------
def test_the_iteration_of_the_fault_loses_its_output_unless_the_survivor_already_ran() -> None:
    p = problem(fault_unit="fcr")
    lost = {}
    for variant in ("hot", "warm", "cold"):
        h = compose(p, duplex(variant), binding(TWO_CORES))
        lost[variant] = {s.name: set(s.lost) for s in h.scenarios}
    assert lost["hot"] == {"nominal": set(), "post_f0": set()}
    for variant in ("warm", "cold"):                    # a takeover iteration follows
        assert lost[variant] == {"nominal": set(), "takeover_f0": {"duplex"},
                                 "post_f0": {"duplex"}}
    p, d = dc_design()                                  # the output comes from the lost doer
    assert {s.name: set(s.lost) for s in health_model(p, d).scenarios} == \
        {"nominal": set(), "post_f0": {"doer_checker"}}


def catalogue_with_hot_reaction(tmp_path: Path, nominal_backup) -> Problem:
    """The duplex problem with a variant ``hot`` whose spare runs with
    ``nominal_backup`` in the nominal mode and switches without a takeover."""
    catalogue = yaml.safe_load((ROOT / "data" / "patterns_modes.yaml").read_text())
    for r in catalogue["patterns"]:
        if r["id"] == "duplex_standby":
            r["variants"]["hot"]["nominal"] = {"backup": nominal_backup}
    (tmp_path / "patterns.yaml").write_text(yaml.safe_dump(catalogue, sort_keys=False))
    spec = yaml.safe_load((MODES / "duplex.yaml").read_text())
    spec = {k: (str(MODES / v) if k != "applications" else [str(MODES / a) for a in v])
            for k, v in spec.items()}
    spec["patterns"] = str(tmp_path / "patterns.yaml")
    (tmp_path / "problem.yaml").write_text(yaml.safe_dump(spec))
    return replace(load_problem(tmp_path / "problem.yaml"), safety=SafetySpec(
        sil={"P": 2}, fault_unit="fcr"))


def test_a_spare_that_ran_with_other_work_does_not_keep_the_output(tmp_path: Path) -> None:
    # the spare ran in its idle state (standby_P), not the work it does after
    # the switch (P): the iteration of the fault has no correct result
    p = catalogue_with_hot_reaction(tmp_path, {"wcet_type": "standby_<owner>"})
    h = compose(p, duplex("hot"), binding(TWO_CORES))
    assert h.names == ("nominal", "post_f0") and set(h.scenario("post_f0").lost) == {"duplex"}
    p = catalogue_with_hot_reaction(tmp_path, "on")
    h = compose(p, duplex("hot"), binding(TWO_CORES))
    assert set(h.scenario("post_f0").lost) == set()


def test_a_dropped_actor_loses_the_output_of_the_iteration_of_the_fault() -> None:
    p = problem(fault_unit="node", loss={"Src": "drop"})
    d = make_design(p, duplex("hot"), ONE_CORE)
    h = health_model(p, d)
    assert set(h.scenario("post_duplex_Src").lost) == {"duplex"}
    assert set(h.scenario("post_duplex_P").lost) == set()
    t = mode_timing(p, d, ExactBackend())
    assert {x.unit: x.output_lost for x in t.latencies} == {"duplex_Src": True,
                                                            "duplex_P": False}


# ---------------------------------------------------------------------------
# Which applications get a figure
# ---------------------------------------------------------------------------
def test_an_application_that_stops_has_no_latency() -> None:
    # one core, card units: the loss of the only card stops the duplex
    p = problem(fault_unit="fcr")
    t = mode_timing(p, make_design(p, duplex("cold"), ONE_CORE), ExactBackend())
    assert t.latencies == () and t.health.names == ("nominal",)
    # two cards: the loss of card 1 (source, spare, detector, sink) stops it
    p, d, *_ = case("two cores, cold, single fault")
    assert [x.unit for x in mode_timing(p, d, ExactBackend()).latencies] == ["f0"]


def test_an_application_without_an_output_after_the_loss_has_no_latency() -> None:
    p = problem(fault_unit="node", loss={"K": "drop"})
    d = make_design(p, duplex("hot"), ONE_CORE)
    t = mode_timing(p, d, ExactBackend())
    assert "post_duplex_K" in t.health.names
    assert sorted(t.latency("duplex")) == ["duplex_P"]


def test_latency_can_be_left_out() -> None:
    p, d, *_ = case("one core, cold, single fault")
    t = mode_timing(with_pst(p, duplex=1), d, ExactBackend(), latency=False)
    assert t.latencies == () and t.feasible


def shared_core() -> tuple[Problem, Design]:
    """The duplex (cold) and the doer/checker sharing card 1: the duplex's
    takeover on card 1 delays the doer/checker, which loses nothing."""
    p, patterns, _ = two_applications()
    base = {0: ["duplex.P"],
            1: ["doer_checker.Src", "duplex.Src", B, D, "duplex.K", "doer_checker.Ctl_c0",
                "doer_checker.K"],
            2: ["doer_checker.Ctl"]}
    return p, make_design(p, patterns, base)


def test_a_takeover_on_a_shared_core_delays_an_application_that_loses_nothing() -> None:
    p, d = shared_core()
    t = mode_timing(p, d, ExactBackend())
    (g,) = t.groups
    assert g.applications == ("duplex", "doer_checker")
    found = {(x.application, x.unit): x for x in t.latencies}
    assert found[("duplex", "f0")].output_lost
    dc = found[("doer_checker", "f0")]
    assert not dc.output_lost and dc.sequence.then == ("takeover_f0", "post_f0")
    # exact values; the common nominal period is 19. The spare's 25 on card 1
    # holds the doer/checker's sink back by 15 although it loses nothing
    assert {k: x.value for k, x in found.items()} == pytest.approx(
        {("duplex", "f0"): 53, ("duplex", "f2"): 19, ("doer_checker", "f0"): 34,
         ("doer_checker", "f2"): 38}, rel=1e-9)
    assert dc.reference == pytest.approx(19, rel=1e-9)
    # the loss of card 2 (the doer) is the doer/checker's own fault
    assert found[("doer_checker", "f2")].output_lost
    assert not found[("duplex", "f2")].output_lost


@pytest.mark.sdf3
def test_sdf3_equals_the_oracle_on_a_shared_core(sdf3_backend) -> None:
    p, d = shared_core()
    exact = {(x.application, x.unit): x.value for x in mode_timing(p, d, ExactBackend()).latencies}
    got = {(x.application, x.unit): x.value for x in mode_timing(p, d, sdf3_backend).latencies}
    assert set(got) == set(exact)
    for k in exact:
        assert math.isclose(got[k], exact[k], rel_tol=2 * sdf3_backend.rel_tol), k


# ---------------------------------------------------------------------------
# Agreement of SDF3 and the oracle on seeded instances
# ---------------------------------------------------------------------------
def random_modal_design(seed: int) -> tuple[Problem, Design]:
    """The duplex and the doer/checker with random variants, fault unit, loss
    reactions of the unprotected actors and binding that keeps the placement
    relations; the static orders are subsequences of one merge of the two
    applications' topological orders, so they cannot deadlock.

    A draw in which a bound copy fires in no health scenario is drawn again:
    a design records a binding only through the static orders of the
    scenarios, so such a copy's core is lost and the design would not
    describe the composition it came from."""
    rng = random.Random(seed)
    while True:
        p, patterns, base = _random_modal_draw(rng)
        health = compose(p, patterns, binding(base))
        fired = set().union(*(health.firing_copies(s) for s in health.names))
        if fired == set(binding(base)):
            return p, make_design(p, patterns, base)


def _random_modal_draw(rng: random.Random
                       ) -> tuple[Problem, dict[str, PatternChoice], dict[int, list[str]]]:
    p, _, _ = two_applications()
    loss = {f"{app}.{a}": rng.choice(["fail_safe", "drop"])
            for app in ("duplex", "doer_checker") for a in ("Src", "K")}
    p = replace(p, safety=replace(p.safety, fault_unit=rng.choice(["fcr", "core", "node"]),
                                  loss=loss))
    patterns = duplex(rng.choice(["hot", "warm", "cold"])) | DOER_CHECKER
    orders = [["duplex.Src", "duplex.P", B, D, "duplex.K"],
              ["doer_checker.Src", "doer_checker.Ctl", "doer_checker.Ctl_c0", "doer_checker.K"]]
    merged = []
    while any(orders):
        merged.append(rng.choice([o for o in orders if o]).pop(0))
    # every slot is a card of its own; the placement relations of the
    # patterns (spare and detector off the primary's card, checker off the
    # doer's) hold, as the decoder guarantees
    slots = rng.sample(range(len(p.platform.slots)), rng.randint(2, 4))
    apart = {B: "duplex.P", D: "duplex.P", "doer_checker.Ctl_c0": "doer_checker.Ctl"}
    where: dict[str, int] = {}
    for n in ("duplex.P", "doer_checker.Ctl", *merged):
        if n not in where:
            where[n] = rng.choice([x for x in slots if n not in apart or x != where[apart[n]]])
    base: dict[int, list[str]] = {}
    for n in merged:
        base.setdefault(where[n], []).append(n)
    return p, patterns, base


@pytest.mark.sdf3
def test_sdf3_equals_the_oracle_on_random_modal_designs(sdf3_backend) -> None:
    compared = 0
    for seed in range(40):
        p, d = random_modal_design(seed)
        exact = mode_timing(p, d, ExactBackend())
        got = mode_timing(p, d, sdf3_backend)
        assert [(x.application, x.unit, x.output_lost, x.sequence) for x in got.latencies] == \
            [(x.application, x.unit, x.output_lost, x.sequence) for x in exact.latencies], seed
        for a, b in zip(got.latencies, exact.latencies):
            assert math.isclose(a.value, b.value, rel_tol=2 * sdf3_backend.rel_tol), (seed, a, b)
            compared += 1
    assert compared >= 40                               # most designs have several figures


def random_sequence(rng: random.Random, names: list[str]) -> ScenarioSequence:
    return ScenarioSequence(rng.choice([None, names[0]]),
                            tuple(rng.choice(names) for _ in range(rng.randint(0, 2))),
                            rng.choice(names))


@pytest.mark.sdf3
def test_sdf3_equals_the_oracle_on_random_models(sdf3_backend) -> None:
    defined = undefined = 0
    for seed in range(60):
        rng = random.Random(1000 + seed)
        model = random_instance(seed, 3)
        plain = to_plain(model)
        names = [s.name for s in model.scenarios]
        everywhere = set.intersection(*(set(s.exec_time) for s in model.scenarios))
        output = rng.choice(sorted(a for a in everywhere if not a.startswith("_")))
        seq = random_sequence(rng, names)
        slowest = max(mp.period(plain, s) for s in names)
        # half the slowest period is below the cycle time of a scenario that
        # repeats, unless the output fires more than once per iteration
        mu = math.nextafter(float(slowest * F(rng.choice([1, 2, 3, 4]), 2)), math.inf)
        as_dict = {"repeat": seq.repeat, "then": list(seq.then), "forever": seq.forever}
        try:
            want = mp.latency(plain, as_dict, F(mu), output)
        except mp.Undefined:
            with pytest.raises(LatencyUndefined):
                sdf3_backend.latency(model, seq, mu, output)
            undefined += 1
            continue
        got = sdf3_backend.latency(model, seq, mu, output)
        assert math.isclose(got, float(want), rel_tol=sdf3_backend.rel_tol, abs_tol=1e-9), \
            (seed, seq, mu, output, got, want)
        defined += 1
    assert defined >= 30 and undefined >= 5


# ---------------------------------------------------------------------------
# The exact latency analysis
# ---------------------------------------------------------------------------
def pipeline(times: dict[str, int] | None = None) -> dict:
    """A on core 0 feeds B on core 1, without a channel back: B's core falls
    behind when it is the slower one. ``out`` joins B's output."""
    t = {"A": 3, "B": 5, **(times or {})}
    sc = MappedScenario("s", t, [AppChannel("A", "B")], {"c0": ["A"], "c1": ["B"]})
    plain = to_plain(build("pipe", [sc], {"s": ["s"]}, "s"))
    plain["scenarios"]["s"]["actors"]["out"] = 0
    plain["scenarios"]["s"]["channels"].append({"src": "B", "dst": "out"})
    return plain


def test_latency_of_a_pipeline_by_hand() -> None:
    once = {"repeat": None, "then": [], "forever": "s"}
    # B(k) completes at 8 + 5k: latency 8 against period 5, and against 6
    # (the reference falls behind the outputs after the first)
    assert mp.latency(pipeline(), once, 5, "out") == 8
    assert mp.latency(pipeline(), once, 6, "out") == 8
    # A slower than B: A(k) completes at 7(k+1), B(k) at 7(k+1) + 5
    assert mp.latency(pipeline({"A": 7}), once, 7, "out") == 12
    assert mp.latency(pipeline({"A": 7}), once, F(15, 2), "out") == 12


def test_latency_needs_a_reference_period_at_least_the_cycle_time() -> None:
    once = {"repeat": None, "then": [], "forever": "s"}
    with pytest.raises(mp.Undefined, match="no bound"):
        mp.latency(pipeline(), once, F(49, 10), "out")
    # a scenario without outputs that repeats for ever: undefined unless it
    # takes no time, which is why the takeover latency ends in a zero-time one
    p = pipeline()
    quiet = {"actors": dict(p["scenarios"]["s"]["actors"]),
             "channels": list(p["scenarios"]["s"]["channels"])}
    quiet["actors"].pop("out")
    quiet["channels"].pop()
    p["scenarios"]["t"] = quiet
    p["states"]["t"] = {"scenario": "t", "next": ["t"]}
    p["states"][p["initial"]]["next"].append("t")
    with pytest.raises(mp.Undefined):
        mp.latency(p, {"repeat": "s", "then": [], "forever": "t"}, 100, "out")
    p["scenarios"]["t"]["actors"] = {a: 0 for a in quiet["actors"]}
    assert mp.latency(p, {"repeat": "s", "then": [], "forever": "t"}, 5, "out") == 8


def test_latency_rejects_bad_sequences() -> None:
    once = {"repeat": None, "then": [], "forever": "s"}
    with pytest.raises(mp.InvalidModel, match="lacks"):
        mp.latency(pipeline(), {**once, "forever": "t"}, 5, "out")
    with pytest.raises(mp.InvalidModel, match="unknown keys"):
        mp.latency(pipeline(), {**once, "extra": 1}, 5, "out")
    with pytest.raises(mp.InvalidModel, match="period"):
        mp.latency(pipeline(), once, 0, "out")
    with pytest.raises(mp.InvalidModel, match="period"):
        mp.latency(pipeline(), once, 5.0, "out")


def test_sequence_notation() -> None:
    assert LatencyQuery.NOMINAL_SEQUENCE.regex() == ".nominal@"
    assert ScenarioSequence("n", ("a", "b"), "e").regex() == "n*,a,b.e@"
    assert ScenarioSequence(None, ("a",), "e").regex() == "a.e@"
    assert ScenarioSequence("n", ("a",), "e").scenarios == ("n", "a", "e")


# ---------------------------------------------------------------------------
# The back end's parser
# ---------------------------------------------------------------------------
def test_parse_latency() -> None:
    out = "The latency vector is : 13 14 with respect to initial tokens a  b  \nanalysis time: 1ms\n"
    assert parse_latency(out) == 14
    out = "The latency vector is : -mp_inf 2.5 with respect to initial tokens a  b  \n"
    assert parse_latency(out) == 2.5
    with pytest.raises(AnalysisError, match="no output firing"):
        parse_latency("The latency vector is : -mp_inf with respect to initial tokens a  \n")
    with pytest.raises(LatencyUndefined):
        parse_latency("The latency is not defined. The period is lower than the maximum "
                      "cycle time of the application\n")
    with pytest.raises(AnalysisError, match="2 values for 1"):
        parse_latency("The latency vector is : 1 2 with respect to initial tokens a  \n")
    with pytest.raises(AnalysisError, match="unreadable"):
        parse_latency("The latency vector is : x with respect to initial tokens a  \n")
    with pytest.raises(AnalysisError, match="no latency"):
        parse_latency("something else\n")


@pytest.mark.sdf3
def test_sdf3_rejects_a_period_below_the_cycle_time(sdf3_backend) -> None:
    p, d, *_ = case("one core, cold, single fault")
    (g,) = mode_models(p, d)
    (q,) = latency_queries(health_model(p, d), g)
    with pytest.raises(LatencyUndefined):
        sdf3_backend.latency(q.model, LatencyQuery.NOMINAL_SEQUENCE, 13.9, OUTPUT)
    with pytest.raises(ValueError, match="does not have"):
        sdf3_backend.latency(q.model, ScenarioSequence(None, (), "x"), 14, OUTPUT)
    with pytest.raises(ValueError, match="positive"):
        sdf3_backend.latency(q.model, LatencyQuery.NOMINAL_SEQUENCE, 0, OUTPUT)


# ---------------------------------------------------------------------------
# The process safety time input
# ---------------------------------------------------------------------------
def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "desConst.xml"
    path.write_text(text)
    return path


def test_process_safety_time_is_read_per_application(tmp_path: Path) -> None:
    c = parse_constraints(write(tmp_path, """<designConstraints>
      <constraint app_name="a" period="30" process_safety_time="50"/>
      <constraint app_name="b" period="30" process_safety_time="-1"/>
      <constraint app_name="c" period="30"/>
    </designConstraints>"""))
    assert (c.pst("a"), c.pst("b"), c.pst("c"), c.pst("other")) == (50, None, None, None)
    with pytest.raises(InputError, match="process_safety_time=0"):
        parse_constraints(write(tmp_path, """<designConstraints>
          <constraint app_name="a" period="30" process_safety_time="0"/></designConstraints>"""))


def test_an_application_with_a_process_safety_time_needs_a_sink() -> None:
    p = problem()
    assert p.application("duplex").sinks == ("K",)
    assert with_pst(p, duplex=50).process_safety_time("duplex") == 50
    from safesadf.model import SdfActor, SdfChannel, SdfGraph
    ring = SdfGraph("ring", (SdfActor("x", "Src"), SdfActor("y", "K")),
                    (SdfChannel("xy", "x", "y"), SdfChannel("yx", "y", "x", initial_tokens=1)))
    assert ring.sinks == ()
    with pytest.raises(InputError, match="no sink actor"):
        Problem("r", (ring,), p.platform, p.wcet,
                constraints=DesignConstraints({"ring": 30}, process_safety_time={"ring": 50}))
    Problem("r", (ring,), p.platform, p.wcet, constraints=DesignConstraints({"ring": 30}))


def test_the_latency_models_hold_the_output_actor_only_where_it_counts() -> None:
    p, d, *_ = case("one core, cold, single fault")
    (g,) = mode_models(p, d)
    (q,) = latency_queries(health_model(p, d), g)
    m = q.model
    have = {s.name: OUTPUT in s.exec_time for s in m.scenarios}
    assert have == {NOMINAL: True, "takeover_duplex_P": True, "post_duplex_P": True,
                    LOST: False, END: False}
    assert all(t == 0 for t in m.scenario(END).exec_time.values())
    assert {k: v for k, v in m.scenario(NOMINAL).exec_time.items() if k != OUTPUT} == \
        dict(m.scenario(LOST).exec_time)
