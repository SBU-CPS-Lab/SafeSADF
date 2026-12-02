"""The risk figure: a Markov chain over the health modes and the average
frequency of dangerous failure it gives (docs/design.md#risk-figure).

Exit criteria:

- Agreement with the closed forms of IEC 61508-6:2010 for 1oo2 (B.3.3.2.2)
  and 2oo3 (B.3.3.2.5), with the channel down time of B.3.3.2.1, over the
  parameter grid of Tables B.10 to B.13: lambda_D in {0.5E-07, 2.5E-07,
  0.5E-06, 2.5E-06, 0.5E-05, 2.5E-05} per hour, DC in {0, 60, 90, 99} %, beta
  in {2, 10, 20} % with beta_D = beta/2 (Note 2), proof-test interval T1 of
  1, 3, 6 and 12 months (730, 2190, 4380, 8760 h), MTTR = MRT = 8 h:
  288 points per architecture. The closed forms are first-order
  approximations, which B.3.1 states for PFH < 1E-05. Where
  lambda_D * T1 <= 0.01 the chain lies within 2 % of them (measured: at most
  0.38 % for 1oo2, 0.96 % for 2oo3); everywhere it lies at or below them
  (measured: up to 18 % and 29 % below where lambda_D * T1 = 0.22). The
  closed forms themselves reproduce every 1oo2 and 2oo3 entry of Table B.10
  to its two digits. 2oo3 is the library's triple modular redundancy; 1oo2
  is a record defined here (two identical channels and a voter that masks a
  faulty one, IEC 61508-6, Figure B.6), not part of the library.
- Two mappings of the cold duplex standby that differ only in the speed of
  the spare's core: its takeover latency is 43 in mode ``default`` and 78 in
  mode ``slow``, against a process safety time of 50. The units, rates and
  coverage are the same; the slow mapping turns the detected loss of the
  primary's card from a successful takeover into a dangerous failure, and
  its PFH is higher.

Besides: exact non-repairable forms (1oo1; Armoush, eq. 7.19 for TMR;
IEC 61508-6, Figure B.31 for a 1oo2 group with common cause), the rules of
the chain (latent and unsafe undetected failures, second failures, common
cause groups, a takeover that delays another application, repair and proof
tests), the figure of several applications, and the new inputs.

The rates, coverage and common-cause factors of ``data/risk`` are
illustrative; the values of the grid are those of IEC's tables. Execution
times are illustrative (``data/risk/WCETs.xml``, ``data/modes/WCETs.xml``).
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from randdesigns import ExactBackend
from safesadf.design import CoreConfig, Design, PatternChoice
from safesadf.evaluate.risk import (SAFE, UNSAFE, Chain, ccf_groups, drives_output, risk,
                                    risk_chain, unit_rates)
from safesadf.evaluate.timing import mode_timing
from safesadf.model import (InputError, Problem, RiskSpec, load_catalogue, load_problem,
                            parse_platform, parse_safety)
from safesadf.patterns.modes import compose, health_model, scenario_orders
from test_health_scenarios import (B, D, DC_TWO_CORES, DOER_CHECKER, TWO_CORES, duplex,
                                   two_applications)
from test_health_scenarios import problem as modes_problem
from test_latency import shared_core, with_pst

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RISK = DATA / "risk"

# ---------------------------------------------------------------------------
# IEC 61508-6:2010, Annex B
# ---------------------------------------------------------------------------
LAMBDA_D = (0.5e-7, 2.5e-7, 0.5e-6, 2.5e-6, 0.5e-5, 2.5e-5)     # per hour
DC = (0.0, 0.6, 0.9, 0.99)
BETA = (0.02, 0.10, 0.20)                                        # beta_D = beta / 2
T1 = (730.0, 2190.0, 4380.0, 8760.0)                             # Tables B.10 to B.13
MTTR = MRT = 8.0

# Table B.10 (T1 = 730 h, MTTR = 8 h): rows DC = 0, 60, 90, 99 %; per row
# lambda_D as above, each with beta = 2, 10, 20 %.
TABLE_B10 = {
    "1oo2": """
        1.0E-09 5.0E-09 1.0E-08 5.0E-09 2.5E-08 5.0E-08 1.0E-08 5.0E-08 1.0E-07
        5.4E-08 2.5E-07 5.0E-07 1.2E-07 5.2E-07 1.0E-06 9.5E-07 2.9E-06 5.3E-06
        4.0E-10 2.0E-09 4.0E-09 2.0E-09 1.0E-08 2.0E-08 4.0E-09 2.0E-08 4.0E-08
        2.1E-08 1.0E-07 2.0E-07 4.3E-08 2.0E-07 4.0E-07 2.7E-07 1.1E-06 2.1E-06
        1.0E-10 5.0E-10 1.0E-09 5.0E-10 2.5E-09 5.0E-09 1.0E-09 5.0E-09 1.0E-08
        5.1E-09 2.5E-08 5.0E-08 1.0E-08 5.0E-08 1.0E-07 5.5E-08 2.5E-07 5.0E-07
        1.0E-11 5.0E-11 1.0E-10 5.0E-11 2.5E-10 5.0E-10 1.0E-10 5.0E-10 1.0E-09
        5.0E-10 2.5E-09 5.0E-09 1.0E-09 5.0E-09 1.0E-08 5.1E-09 2.5E-08 5.0E-08""",
    "2oo3": """
        1.0E-09 5.0E-09 1.0E-08 5.1E-09 2.5E-08 5.0E-08 1.1E-08 5.0E-08 1.0E-07
        6.3E-08 2.6E-07 5.1E-07 1.5E-07 5.5E-07 1.0E-06 1.8E-06 3.6E-06 5.9E-06
        4.0E-10 2.0E-09 4.0E-09 2.0E-09 1.0E-08 2.0E-08 4.1E-09 2.0E-08 4.0E-08
        2.2E-08 1.0E-07 2.0E-07 4.9E-08 2.1E-07 4.1E-07 4.2E-07 1.2E-06 2.2E-06
        1.0E-10 5.0E-10 1.0E-09 5.0E-10 2.5E-09 5.0E-09 1.0E-09 5.0E-09 1.0E-08
        5.2E-09 2.5E-08 5.0E-08 1.1E-08 5.1E-08 1.0E-07 6.6E-08 2.6E-07 5.1E-07
        1.0E-11 5.0E-11 1.0E-10 5.0E-11 2.5E-10 5.0E-10 1.0E-10 5.0E-10 1.0E-09
        5.0E-10 2.5E-09 5.0E-09 1.0E-09 5.0E-09 1.0E-08 5.4E-09 2.5E-08 5.0E-08""",
}


def iec_pfh(arch: str, lam: float, dc: float, beta: float, t1: float) -> float:
    """PFH of a 1oo2 (B.3.3.2.2) or 2oo3 (B.3.3.2.5) group, with t_CE of
    B.3.3.2.1 and beta_D = beta / 2."""
    beta_d = beta / 2
    du, dd = lam * (1 - dc), lam * dc
    t_ce = du / lam * (t1 / 2 + MRT) + dd / lam * MTTR
    pairs = {"1oo2": 2, "2oo3": 6}[arch]
    return pairs * ((1 - beta_d) * dd + (1 - beta) * du) * (1 - beta) * du * t_ce + beta * du


def grid() -> list[tuple[float, float, float, float]]:
    return [(lam, dc, beta, t1) for t1 in T1 for lam in LAMBDA_D for dc in DC for beta in BETA]


# A 1oo2 group (IEC 61508-6, Figure B.6) as a pattern record: two identical
# channels and a voter that masks a faulty one. Defined for this test only.
ONE_OUT_OF_TWO = {
    "id": "one_out_of_two",
    "source": ["IEC 61508-6:2010, Annex B, Figure B.6 (1oo2 physical block diagram)"],
    "description": "Two identical channels; a voter masks a faulty one. Test only.",
    "components": [{"role": "replica", "sil_offset": 0, "wcet_type": "<owner>"},
                   {"role": "voter", "sil_offset": 0, "wcet_type": "voter_<owner>"}],
    "edges": [{"from": "owner", "to": "voter", "tokens": 0},
              {"from": "replica", "to": "voter", "tokens": 0}],
    "input_fanout": ["replica"],
    "output_from": "voter",
    "voter": "explicit",
    "placement": [{"relation": "DIFFERENT_FCR", "members": ["owner", "replica"],
                   "for": "random_hw"},
                  {"relation": "DIFFERENT_FCR", "members": ["owner", "voter"],
                   "for": "random_hw"}],
    "achieves_sil": [1, 2, 3],
    "covers_faults": ["random_hw"],
    "failure_mode": "masking",
    "recurring_cost_units": 3,
    "scenarios": [{"id": "SC1", "text": "A fault of one channel is masked by the other.",
                   "covers": "random_hw", "tactics": ["Voting"]}],
    "tactics": ["Voting"],
    "sdf_compatible": True,
    "detector": "voter",
    "variants": {"default": {"nominal": {}}},
    "reactions": [{"when_lost": ["owner"], "post": {"owner": "off"}, "outcome": "operational"},
                  {"when_lost": ["replica"], "post": {"replica": "off"},
                   "outcome": "operational"}],
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def with_rates(p: Problem, **rates: float | None) -> Problem:
    """``p`` with the failure rate of the card templates named."""
    templates = tuple(replace(t, failure_rate=rates.get(t.name, t.failure_rate))
                      for t in p.platform.templates)
    return replace(p, platform=replace(p.platform, templates=templates))


def with_risk(p: Problem, **params) -> Problem:
    """``p`` with risk parameters; keyword arguments replace fields."""
    base = p.safety.risk or RiskSpec(0.9, 0.02, 8760.0)
    if "beta" in params and "beta_detected" not in params:
        params["beta_detected"] = None
    return replace(p, safety=replace(p.safety, risk=replace(base, **params)))


def chain_problem(tmp_path_factory: pytest.TempPathFactory | None = None) -> Problem:
    """``data/risk/chain.yaml``, P at SIL 3 (the SIL of triple modular
    redundancy), with the 1oo2 record added to the catalogue when a
    temporary directory is given."""
    p = load_problem(RISK / "chain.yaml")
    p = replace(p, safety=replace(p.safety, sil={**p.safety.sil, "P": 3}))
    if tmp_path_factory is None:
        return p
    spec = yaml.safe_load((DATA / "patterns_modes.yaml").read_text())
    spec["patterns"].append(ONE_OUT_OF_TWO)
    path = tmp_path_factory.mktemp("catalogue") / "patterns.yaml"
    path.write_text(yaml.safe_dump(spec))
    return replace(p, catalogue=load_catalogue(path))


def make_design(p: Problem, patterns: Mapping[str, PatternChoice],
                base: Mapping[int, Sequence[str]], modes: Mapping[int, str] | None = None,
                sil: int = 3) -> Design:
    binding = {n: s for s, order in base.items() for n in order}
    health = compose(p, patterns, binding)
    return Design(patterns, {s: CoreConfig((modes or {}).get(s, "default"), sil) for s in base},
                  scenario_orders(health, base), problem=p.name)


def chain_patterns(pattern: str, variant: str = "default") -> dict[str, PatternChoice]:
    return {"chain.Src": PatternChoice("none"), "chain.P": PatternChoice(pattern, variant),
            "chain.K": PatternChoice("none")}


# The io card (slot 0) holds the source, the sink and the pattern's detector
# or voter; P and its channels each have a channel card (slots 1 to 3). The
# component slots P_c0, P_c1, ... are shared by the roles of all records with
# the same WCET key: in the duplex, P_c0 is the spare and P_c1 the detector;
# with the 1oo2 record added, P_c0 holds a replica of either record, P_c1
# TMR's third channel and P_c2 the voter of either.
DUPLEX_BASE = {0: ["chain.Src", "chain.P_c1", "chain.K"], 1: ["chain.P"], 2: ["chain.P_c0"]}
ONE_OUT_OF_TWO_BASE = {0: ["chain.Src", "chain.P_c2", "chain.K"], 1: ["chain.P"],
                       2: ["chain.P_c0"]}
TMR_BASE = {0: ["chain.Src", "chain.P_c2", "chain.K"], 1: ["chain.P"], 2: ["chain.P_c0"],
            3: ["chain.P_c1"]}
ARCHITECTURES = {"1oo2": ("one_out_of_two", ONE_OUT_OF_TWO_BASE),
                 "2oo3": ("tmr_two_of_three", TMR_BASE)}


@pytest.fixture(scope="module")
def channels(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[Problem, Design]]:
    """Per architecture: the problem and the design of IEC's comparison."""
    p = chain_problem(tmp_path_factory)
    return {arch: (p, make_design(p, chain_patterns(pattern), base))
            for arch, (pattern, base) in ARCHITECTURES.items()}


def iec_point(p: Problem, lam: float, dc: float, beta: float, t1: float) -> Problem:
    """IEC's parameters: the channel cards fail at lambda_D, the io card,
    which IEC's group does not contain, never; one proof-test interval."""
    p = with_rates(p, io=0.0, channel=lam)
    return with_risk(p, coverage=dc, beta=beta, beta_detected=beta / 2, mission_time=t1,
                     repair_time=MTTR, proof_test_interval=t1)


# ---------------------------------------------------------------------------
# Exit test: IEC 61508-6 closed forms
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("arch", TABLE_B10)
def test_the_closed_forms_reproduce_table_b10(arch: str) -> None:
    cells = TABLE_B10[arch].split()
    assert len(cells) == 72
    for k, cell in enumerate(cells):
        dc = DC[k // 18]
        lam, beta = LAMBDA_D[(k % 18) // 3], BETA[k % 3]
        assert f"{iec_pfh(arch, lam, dc, beta, 730.0):.1E}" == cell, (arch, dc, lam, beta)


@pytest.mark.parametrize("arch", ARCHITECTURES)
def test_the_chain_agrees_with_the_iec_closed_forms(arch: str, channels) -> None:
    p, d = channels[arch]
    # the voter keeps the output: no takeover misses the process safety time
    timing = mode_timing(p, d, ExactBackend())
    assert timing.feasible and timing.late("chain") == frozenset()
    points = grid()
    assert len(points) == 288
    worst_rare, worst_above, below = 0.0, -math.inf, 0.0
    for lam, dc, beta, t1 in points:
        found = risk(iec_point(p, lam, dc, beta, t1), d, timing).pfh
        closed = iec_pfh(arch, lam, dc, beta, t1)
        rel = (found - closed) / closed
        worst_above = max(worst_above, rel)
        below = min(below, rel)
        if lam * t1 <= 0.01:
            worst_rare = max(worst_rare, abs(rel))
    # where the closed forms hold (rare events), within 2 %
    assert worst_rare <= 0.02, worst_rare
    # elsewhere the first-order closed form is the upper bound
    assert worst_above <= 1e-6, worst_above
    # measured, so that a change of the model shows here
    assert worst_rare == pytest.approx({"1oo2": 0.0038, "2oo3": 0.0096}[arch], abs=5e-4)
    assert -below == pytest.approx({"1oo2": 0.178, "2oo3": 0.290}[arch], abs=5e-3)


def test_the_chain_of_the_comparison_is_iecs_markov_graph(channels) -> None:
    """The 2oo3 chain: first failures to post (detected) or latent
    (undetected), second failures to safe or unsafe, common cause from every
    state that still has two channels; repair from post and safe, proof
    tests from latent."""
    p, d = channels["2oo3"]
    q = iec_point(p, 1e-6, 0.9, 0.1, 730.0)
    a = risk(q, d, mode_timing(q, d, ExactBackend())).applications["chain"]
    c = a.chain
    assert c.states == ("nominal", "post_f1", "latent_f1", "post_f2", "latent_f2", "post_f3",
                        "latent_f3", SAFE, UNSAFE)
    lam, dc, beta, beta_d = 1e-6, 0.9, 0.1, 0.05
    for u in ("f1", "f2", "f3"):
        assert c.rate("nominal", f"post_{u}") == pytest.approx(dc * (1 - beta_d) * lam)
        assert c.rate("nominal", f"latent_{u}") == pytest.approx((1 - dc) * (1 - beta) * lam)
        for first in (f"post_{u}", f"latent_{u}"):
            assert c.rate(first, UNSAFE) == pytest.approx(
                2 * (1 - dc) * (1 - beta) * lam + beta * (1 - dc) * lam)
            assert c.rate(first, SAFE) == pytest.approx(
                2 * dc * (1 - beta_d) * lam + beta_d * dc * lam)
        assert c.rate(f"post_{u}", "nominal") == pytest.approx(1 / MTTR)
        assert c.tests[f"latent_{u}"] == f"post_{u}"
    assert c.rate("nominal", UNSAFE) == pytest.approx(beta * (1 - dc) * lam)
    assert c.rate("nominal", SAFE) == pytest.approx(beta_d * dc * lam)
    assert c.rate(SAFE, "nominal") == pytest.approx(1 / MTTR)
    assert c.test_interval == 730.0
    assert ccf_groups(q, health_model(q, d)) == (frozenset({"f1", "f2", "f3"}),)


def test_several_proof_test_intervals_stay_close_to_the_closed_form(channels) -> None:
    """Ten proof-test intervals: the multiphase chain renews at each test,
    and its average stays within the rare-event tolerance."""
    p, d = channels["1oo2"]
    timing = mode_timing(p, d, ExactBackend())
    for lam, dc, beta in ((5e-7, 0.6, 0.02), (2.5e-6, 0.9, 0.1)):
        q = with_risk(iec_point(p, lam, dc, beta, 730.0), mission_time=7300.0)
        one = risk(iec_point(p, lam, dc, beta, 730.0), d, timing).pfh
        ten = risk(q, d, timing).pfh
        assert ten == pytest.approx(iec_pfh("1oo2", lam, dc, beta, 730.0), rel=0.02)
        assert ten == pytest.approx(one, rel=0.01)
        # without proof tests the latent failures accumulate; the common
        # cause term, which no test reveals, dominates at these points
        untested = risk(with_risk(q, proof_test_interval=None), d, timing).pfh
        assert untested > ten


# ---------------------------------------------------------------------------
# Exit test: the mapping changes the risk
# ---------------------------------------------------------------------------
def duplex_pair() -> tuple[Problem, Design, Design]:
    """The cold duplex standby with its spare's core in mode ``default`` and
    in mode ``slow``; everything else equal."""
    p = load_problem(RISK / "chain.yaml")
    patterns = chain_patterns("duplex_standby", "cold")
    return (p, make_design(p, patterns, DUPLEX_BASE, sil=2),
            make_design(p, patterns, DUPLEX_BASE, {2: "slow"}, sil=2))


def test_two_mappings_that_differ_in_takeover_latency_differ_in_risk() -> None:
    p, fast, slow = duplex_pair()
    assert p.process_safety_time("chain") == 50
    t_fast, t_slow = (mode_timing(p, d, ExactBackend()) for d in (fast, slow))
    assert t_fast.latency("chain") == pytest.approx({"f1": 43}, rel=1e-9)
    assert t_slow.latency("chain") == pytest.approx({"f1": 78}, rel=1e-9)
    assert t_fast.late("chain") == frozenset() and t_slow.late("chain") == {"f1"}
    r_fast, r_slow = risk(p, fast, t_fast), risk(p, slow, t_slow)
    a, b = r_fast.applications["chain"].chain, r_slow.applications["chain"].chain
    # the same units, rates and coverage
    assert unit_rates(p, t_fast.health) == unit_rates(p, t_slow.health) == \
        {"f0": 5e-7, "f1": 5e-6, "f2": 5e-6}
    # the detected loss of the primary's card: a takeover in time, or too late
    takeover = a.rate("nominal", "post_f1")
    assert takeover == pytest.approx(0.9 * (1 - 0.01) * 5e-6)
    assert "post_f1" not in b.states
    assert b.rate("nominal", UNSAFE) == pytest.approx(a.rate("nominal", UNSAFE) + takeover)
    same = {k: v for k, v in a.rates.items() if "post_f1" not in k and k != ("nominal", UNSAFE)}
    assert same == {k: v for k, v in b.rates.items() if k != ("nominal", UNSAFE)}
    # measured over ten years with yearly proof tests and 8 h restoration
    assert r_fast.pfh == pytest.approx(5.369e-7, rel=1e-3)
    assert r_slow.pfh == pytest.approx(4.046e-6, rel=1e-3)
    assert r_slow.pfh > 7 * r_fast.pfh


@pytest.mark.sdf3
def test_sdf3_latencies_give_the_same_risk(sdf3_backend) -> None:
    p, fast, slow = duplex_pair()
    for d in (fast, slow):
        exact = risk(p, d, backend=ExactBackend())
        measured = risk(p, d, backend=sdf3_backend)
        assert measured.pfh == pytest.approx(exact.pfh, rel=1e-12)
    assert risk(p, slow, backend=sdf3_backend).pfh > risk(p, fast, backend=sdf3_backend).pfh


def test_without_a_process_safety_time_the_two_mappings_have_equal_risk() -> None:
    p, fast, slow = duplex_pair()
    q = with_pst(p, chain=None)
    r_fast, r_slow = risk(q, fast), risk(q, slow)          # no timing needed
    assert r_fast.applications["chain"].chain == r_slow.applications["chain"].chain
    assert r_fast.pfh == r_slow.pfh
    assert r_fast.pfh == pytest.approx(risk(p, fast, backend=ExactBackend()).pfh, rel=1e-12)


def test_a_takeover_that_delays_another_application_is_unsafe_for_it() -> None:
    """The cold duplex and the doer/checker share card 1: the duplex's
    takeover after the loss of card 0 delays the doer/checker to 34, and its
    own switch to the fail-safe mode after the loss of card 2 takes 38
    (tests/test_latency.py). With a process safety time of 30 both count as
    dangerous failures of the doer/checker, which has no node on card 0."""
    p, d = shared_core()
    p = with_risk(with_rates(p, card=1e-6), coverage=0.9, beta=0.1)
    q = with_pst(p, doer_checker=30)
    free = risk(p, d).applications["doer_checker"].chain
    bound = risk(q, d, backend=ExactBackend()).applications["doer_checker"].chain
    health = health_model(p, d)
    (card0,) = (u for u in health.units if u.name == "f0")
    assert not any(n.startswith("doer_checker.") for n in card0.members)
    f0 = 0.9 * (1 - 0.1) * 1e-6                   # card 0 holds a duplex channel
    f2 = 0.9 * 1e-6
    assert bound.rate("nominal", UNSAFE) == pytest.approx(free.rate("nominal", UNSAFE) + f0 + f2)
    assert bound.rate("nominal", SAFE) == pytest.approx(free.rate("nominal", SAFE) - f2)


# ---------------------------------------------------------------------------
# Exact non-repairable forms
# ---------------------------------------------------------------------------
def test_one_out_of_one_is_exponential() -> None:
    p = load_problem(RISK / "chain.yaml")
    p = replace(p, safety=replace(p.safety, sil={}))       # no pattern needed
    p = with_pst(with_rates(p, io=2e-5), chain=None)
    d = make_design(p, chain_patterns("none"), {0: ["chain.Src", "chain.P", "chain.K"]}, sil=0)
    for c, t in ((0.0, 1000.0), (0.6, 5e4), (0.99, 2e5)):
        a = risk(with_risk(p, coverage=c, mission_time=t, repair_time=None,
                           proof_test_interval=None), d).applications["chain"]
        lost = -math.expm1(-2e-5 * t)
        assert a.unsafe == pytest.approx((1 - c) * lost, rel=1e-9)
        assert a.safe == pytest.approx(c * lost, rel=1e-9)
        assert a.pfh == pytest.approx(a.unsafe / t, rel=1e-12)


def test_tmr_follows_armoush_7_19(channels) -> None:
    """Without common cause, repair or proof test the TMR fails once two
    channels have failed: 1 - (3R^2 - 2R^3) (Armoush, eq. 7.19), dangerous
    when the second failure is undetected."""
    p, d = channels["2oo3"]
    p = with_pst(with_rates(p, io=0.0, channel=1e-4), chain=None)
    for c, t in ((0.0, 3000.0), (0.6, 1e4), (0.9, 5e4)):
        a = risk(with_risk(p, coverage=c, beta=0.0, mission_time=t, repair_time=None,
                           proof_test_interval=None), d).applications["chain"]
        r = math.exp(-1e-4 * t)
        failed = 1 - (3 * r**2 - 2 * r**3)
        assert a.unsafe + a.safe == pytest.approx(failed, rel=1e-9)
        assert a.unsafe == pytest.approx((1 - c) * failed, rel=1e-9)


def test_one_out_of_two_with_common_cause_follows_figure_b31(channels) -> None:
    """Two channels, an independent failure rate (1 - beta) lambda each and a
    common cause at beta lambda (beta_D = beta): both fail by T with
    probability 1 - exp(-beta lambda T) (1 - (1 - exp(-(1 - beta) lambda T))^2)
    (IEC 61508-6, Figure B.31, without repair)."""
    p, d = channels["1oo2"]
    lam = 1e-4
    p = with_pst(with_rates(p, io=0.0, channel=lam), chain=None)
    for c, beta, t in ((0.0, 0.1, 2000.0), (0.6, 0.2, 1e4), (0.9, 0.02, 3e4)):
        a = risk(with_risk(p, coverage=c, beta=beta, mission_time=t, repair_time=None,
                           proof_test_interval=None), d).applications["chain"]
        both = 1 - math.exp(-beta * lam * t) * (1 - (-math.expm1(-(1 - beta) * lam * t))**2)
        assert a.unsafe + a.safe == pytest.approx(both, rel=1e-9)
        assert a.unsafe == pytest.approx((1 - c) * both, rel=1e-9)


# ---------------------------------------------------------------------------
# The rules of the chain
# ---------------------------------------------------------------------------
def library_duplex(variant: str) -> tuple[Problem, Design]:
    p = with_pst(load_problem(RISK / "chain.yaml"), chain=None)
    return p, make_design(p, chain_patterns("duplex_standby", variant), DUPLEX_BASE, sil=2)


@pytest.mark.parametrize("variant", ["hot", "cold"])
def test_an_undetected_failure_of_the_primary_is_unsafe_one_of_the_spare_latent(
        variant: str) -> None:
    p, d = library_duplex(variant)
    health = health_model(p, d)
    assert drives_output(p, health, "chain.P")                    # forwarded by the detector
    assert not drives_output(p, health, "chain.P_c0")             # the spare
    assert drives_output(p, health, "chain.P_c1")                 # the detector: the output
    assert drives_output(p, health, "chain.Src")                  # no pattern
    c = risk(p, d).applications["chain"].chain
    lam, io, cov, beta, beta_d = 5e-6, 5e-7, 0.9, 0.02, 0.01
    assert c.rate("nominal", UNSAFE) == pytest.approx(
        (1 - cov) * io + (1 - cov) * (1 - beta) * lam + beta * (1 - cov) * lam)
    assert c.rate("nominal", "latent_f2") == pytest.approx((1 - cov) * (1 - beta) * lam)
    assert "latent_f1" not in c.states
    # the detected loss of the spare's card has no reaction: the loss
    # reaction of P (fail_safe) stops the application
    assert c.rate("nominal", "post_f1") == pytest.approx(cov * (1 - beta_d) * lam)
    assert "post_f2" not in c.states and c.tests["latent_f2"] == SAFE
    assert c.rate("nominal", SAFE) == pytest.approx(
        cov * io + cov * (1 - beta_d) * lam + beta_d * cov * lam)


def test_a_second_failure_is_safe_when_detected_and_unsafe_otherwise() -> None:
    p, d = library_duplex("cold")
    c = risk(p, d).applications["chain"].chain
    lam, io, cov, beta, beta_d = 5e-6, 5e-7, 0.9, 0.02, 0.01
    # with the spare's card failed silently, the io card and the primary's
    # card still hold firing nodes; the common cause still takes the primary
    assert c.rate("latent_f2", UNSAFE) == pytest.approx(
        (1 - cov) * io + (1 - cov) * (1 - beta) * lam + beta * (1 - cov) * lam)
    assert c.rate("latent_f2", SAFE) == pytest.approx(
        cov * io + cov * (1 - beta_d) * lam + beta_d * cov * lam)
    # after the takeover the spare's card and the io card fire
    assert c.rate("post_f1", UNSAFE) == pytest.approx(
        (1 - cov) * io + (1 - cov) * (1 - beta) * lam + beta * (1 - cov) * lam)


def test_repair_and_proof_tests_are_optional() -> None:
    p, d = library_duplex("cold")
    c = risk(p, d).applications["chain"].chain
    assert c.rate(SAFE, "nominal") == c.rate("post_f1", "nominal") == pytest.approx(1 / 8)
    assert c.test_interval == 8760.0 and dict(c.tests) == {"latent_f2": SAFE}
    bare = risk(with_risk(p, repair_time=None, proof_test_interval=None), d)
    c = bare.applications["chain"].chain
    assert not [k for k in c.rates if k[0] in (SAFE, UNSAFE)]       # absorbing
    assert c.tests == {} and c.test_interval is None
    assert not [k for k in c.rates if k[1] == "nominal"]
    # without repair the safe stops accumulate and nothing leaves them
    assert bare.applications["chain"].safe > risk(p, d).applications["chain"].safe


def test_the_doer_checker_has_no_common_cause_group() -> None:
    """The checker is a different program (key checker_<owner>): no group.
    The detected loss of the doer leads to the fail-safe mode, the safe
    state; an undetected failure of the doer is unsafe (the pair fails
    active), one of the checker latent when it has a card of its own."""
    p = with_risk(with_rates(modes_problem("doer_checker"), card=1e-6), coverage=0.9)
    d = make_design(p, DOER_CHECKER, DC_TWO_CORES, sil=2)
    health = health_model(p, d)
    assert ccf_groups(p, health) == ()
    assert drives_output(p, health, "doer_checker.Ctl")
    assert not drives_output(p, health, "doer_checker.Ctl_c0")
    # card 0 holds the doer, card 1 the source, the checker and the sink
    c = risk(p, d).applications["doer_checker"].chain
    assert c.states == ("nominal", SAFE, UNSAFE)
    assert c.rate("nominal", SAFE) == pytest.approx(2 * 0.9 * 1e-6)
    assert c.rate("nominal", UNSAFE) == pytest.approx(2 * 0.1 * 1e-6)
    # the checker on a card of its own
    d = make_design(p, DOER_CHECKER, {0: ["doer_checker.Ctl"],
                                      1: ["doer_checker.Src", "doer_checker.K"],
                                      2: ["doer_checker.Ctl_c0"]}, sil=2)
    c = risk(p, d).applications["doer_checker"].chain
    assert c.states == ("nominal", "latent_f2", SAFE, UNSAFE)
    assert c.rate("nominal", "latent_f2") == pytest.approx(0.1 * 1e-6)
    assert c.rate("nominal", UNSAFE) == pytest.approx(2 * 0.1 * 1e-6)
    assert c.rate("nominal", SAFE) == pytest.approx(3 * 0.9 * 1e-6)


def test_a_design_sums_the_figures_of_its_applications() -> None:
    p, patterns, base = two_applications()
    p = with_risk(with_rates(p, card=2e-6), coverage=0.6, beta=0.1, mission_time=1e4)
    d = make_design(p, patterns, base, sil=2)
    r = risk(p, d)
    assert set(r.applications) == {"duplex", "doer_checker"}
    assert r.mission_time == 1e4
    assert r.pfh == pytest.approx(sum(a.pfh for a in r.applications.values()), rel=1e-15)
    for a in r.applications.values():
        assert a.pfh == pytest.approx(a.unsafe / 1e4, rel=1e-15)
        assert 0 < a.unsafe < 1 and 0 < a.safe < 1
    # the duplex's channels are on cards 0 and 1, the doer/checker's elsewhere
    assert ccf_groups(p, health_model(p, d)) == (frozenset({"f0", "f1"}),)
    assert "post_f0" in r.applications["duplex"].chain.states
    assert "post_f0" not in r.applications["doer_checker"].chain.states


def test_the_chain_checks_its_rates_and_states() -> None:
    with pytest.raises(ValueError, match="positive"):
        Chain(("a", "b"), {("a", "b"): -1.0}, "a")
    with pytest.raises(ValueError, match="distinct"):
        Chain(("a", "b"), {("a", "a"): 1.0}, "a")
    with pytest.raises(ValueError, match="initial"):
        Chain(("a",), {}, "x")
    with pytest.raises(ValueError, match="proof test"):
        Chain(("a",), {}, "a", {"a": "x"}, 10.0)
    c = Chain(("a", "b"), {("a", "b"): 0.5}, "a")
    assert c.distribution(2.0) == pytest.approx({"a": math.exp(-1), "b": -math.expm1(-1)})
    assert c.distribution(0.0) == {"a": 1.0, "b": 0.0}
    # proof tests move a state at every multiple of the interval
    c = Chain(("a", "b", "c"), {("a", "b"): 0.5}, "a", {"b": "c"}, 1.0)
    assert c.distribution(1.0)["c"] == pytest.approx(-math.expm1(-0.5))
    assert c.distribution(1.5)["b"] == pytest.approx(math.exp(-0.5) * -math.expm1(-0.25))


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def test_failure_rates_in_both_platform_dialects(tmp_path: Path) -> None:
    p = parse_platform(RISK / "platform.xml")
    assert {t.name: t.failure_rate for t in p.templates} == {"io": 5e-7, "channel": 5e-6}
    assert p.core_type("core").failure_rate is None
    flat = tmp_path / "flat.xml"
    flat.write_text('<platform><processor model="cpu" number="2" failure_rate="1e-6">'
                    '<mode name="default"/></processor></platform>')
    q = parse_platform(flat)
    assert q.core_type("cpu").failure_rate == 1e-6
    assert [q.template(q.fcrs[s.fcr].template).failure_rate for s in q.slots] == [1e-6, 1e-6]
    for bad, message in (("-1e-6", "at least 0"), ("abc", "not a number"),
                         ("inf", "not a finite number")):
        flat.write_text(f'<platform><processor model="cpu" number="1" failure_rate="{bad}"/>'
                        f'</platform>')
        with pytest.raises(InputError, match=message):
            parse_platform(flat)


def test_core_units_take_the_rate_of_the_core_type(tmp_path: Path) -> None:
    path = tmp_path / "flat.xml"
    path.write_text('<platform><processor model="core" number="3" failure_rate="3e-6">'
                    '<mode name="default"/></processor></platform>')
    p = modes_problem(fault_unit="core")
    p = with_risk(replace(p, platform=parse_platform(path)))
    d = make_design(p, duplex("cold"), TWO_CORES, sil=2)
    assert unit_rates(p, health_model(p, d)) == {"s0": 3e-6, "s1": 3e-6}


def test_risk_parameters_are_read_with_their_defaults(tmp_path: Path) -> None:
    s = parse_safety(RISK / "safety.xml")
    assert s.risk == RiskSpec(0.9, 0.02, 87600.0, 0.01, 8.0, 8760.0)
    path = tmp_path / "safety.xml"
    path.write_text('<safety><risk coverage="0.6" beta="0.1" mission_time="1e4"/></safety>')
    assert parse_safety(path).risk == RiskSpec(0.6, 0.1, 1e4, 0.1, None, None)
    path.write_text("<safety/>")
    assert parse_safety(path).risk is None


@pytest.mark.parametrize("risk_el, message", [
    ('<risk coverage="1.5" beta="0.1" mission_time="10"/>', "at most 1"),
    ('<risk coverage="0.9" beta="-0.1" mission_time="10"/>', "at least 0"),
    ('<risk coverage="0.9" beta="0.1" beta_detected="2" mission_time="10"/>', "at most 1"),
    ('<risk coverage="0.9" beta="0.1" mission_time="0"/>', "positive number of hours"),
    ('<risk coverage="0.9" beta="0.1"/>', "missing attribute 'mission_time'"),
    ('<risk beta="0.1" mission_time="10"/>', "missing attribute 'coverage'"),
    ('<risk coverage="0.9" beta="0.1" mission_time="10" repair_time="-8"/>', "positive"),
    ('<risk coverage="0.9" beta="0.1" mission_time="10" proof_test_interval="nan"/>',
     "not a finite number"),
    ('<risk coverage="0.9" beta="0.1" mission_time="10"/>'
     '<risk coverage="0.9" beta="0.1" mission_time="10"/>', "a second <risk>"),
])
def test_bad_risk_parameters_are_errors(tmp_path: Path, risk_el: str, message: str) -> None:
    path = tmp_path / "safety.xml"
    path.write_text(f"<safety>{risk_el}</safety>")
    with pytest.raises(InputError, match=message):
        parse_safety(path)


def test_a_missing_rate_or_parameter_names_what_is_missing() -> None:
    p = modes_problem()
    d = make_design(p, duplex("cold"), TWO_CORES, sil=2)
    with pytest.raises(InputError, match="no <risk> element"):
        risk(p, d)
    with pytest.raises(InputError, match="<fcr_template name='card'> states no failure_rate"):
        risk(with_risk(p), d)


def test_node_units_are_outside_the_probability_model() -> None:
    p = with_risk(with_rates(modes_problem(fault_unit="node"), card=1e-6))
    d = make_design(p, duplex("cold"), {0: ["duplex.Src", "duplex.P", B, D, "duplex.K"]}, sil=2)
    with pytest.raises(InputError, match="systematic faults"):
        risk(p, d)


def test_a_timing_without_latencies_is_refused_when_a_pst_needs_them() -> None:
    p, fast, _ = duplex_pair()
    with pytest.raises(ValueError, match="no takeover latencies"):
        risk(p, fast, mode_timing(p, fast, ExactBackend(), latency=False))
