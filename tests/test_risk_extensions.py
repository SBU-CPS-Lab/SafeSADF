"""The options of the risk figure (docs/design.md#risk-figure-options), in the
evaluator and in the independent checker.

Exit criteria:

- With every option at its default, stated or not, the evaluation file and
  the check log are the same to the last digit.
- Every option has a hand value, a closed form without the chain, which the
  evaluator meets within 1e-9 and the checker within 1e-12:

  - ``dormancy`` and ``startup_failure``: a standby pair whose spare fails at
    the fraction a of its rate while it is off and starts with probability
    1 - q: F(T) = 1 - e^{-lT} [1 + (1 - q)(1 - e^{-alT}) / a];
  - ``coverage`` per card and core type: a series system of two units,
    F(T) = (sum (1 - c_u) l_u / L)(1 - e^{-LT}) with L the sum of the rates;
    ``dormant_coverage``: the standby pair whose spare fails silently;
  - ``proof_test_coverage`` c: a pair whose spare is tested every T1,
    F(K T1) = sum_{k<K} e^{-l1 k T1} (1 - e^{-l1 T1}) (1 - c (1 - e^{-l2 k T1})),
    and, for rare failures, the 1oo2 formula of IEC 61508-6:2010, B.3.3.2.2,
    with the channel down time of B.3.2.5;
  - ``safe_state="false"``: 1 - e^{-LT} for one channel and
    1 - (3R^2 - 2R^3) for triple modular redundancy, whatever the coverage;
  - ``failed_spare="unsafe"``: the detected rate of the primary moves from
    ``safe`` to ``unsafe`` in the state with a silently failed spare;
  - ``service``: a repairable unit, up for the fraction m/(l+m) +
    l (1 - e^{-(l+m)T}) / ((l+m)^2 T) of the mission, with l times that many
    stops per hour; an application that goes on without an actor.
- The checker's figures equal the evaluator's with all options on: on the
  case study, every record of the pattern library, designs that recover on
  another card, and random designs of two applications.
- One mutation per input: an evaluation made with another value of the option
  fails the ``risk`` record and no other.

Besides: which nodes a reaction starts, the state of failures that no proof
test finds, planned stops, and the readers.

Failure rates, coverages and the values of the options are illustrative; they
are chosen large so that every term of a closed form counts. Execution times
are illustrative too (``data/risk``, ``data/library``, ``data/recovery``) or
Medina et al.'s (``data/case_study/README.md``).
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from randdesigns import ExactBackend
from safesadf.check.checker import check
from safesadf.check.files import FileFormatError, read_evaluation
from safesadf.check.inputs import CheckInputError, read_problem
from safesadf.check.inputs import read_platform as check_platform
from safesadf.check.inputs import read_safety as check_safety
from safesadf.check.__main__ import main as check_main
from safesadf.cli import main
from safesadf.design import Design
from safesadf.evaluate.risk import (SAFE, UNSAFE, Chain, Risk, risk_chain, starting,
                                    unit_rates)
from safesadf.evaluate.risk import risk as risk_figure
from safesadf.evaluate.timing import mode_timing
from safesadf.model import (ApplicationSpec, InputError, RiskSpec, load_problem, parse_platform,
                            parse_safety)
from safesadf.patterns.modes import health_model
from test_check_modes import failed_kinds, random_case
from test_check_risk import (CASE, DATA, RISK, copy_problem, evaluated,
                             library_with_rates, replace_in, with_rates_and_risk)
from test_library import VARIANTS, build
from test_recovery import example
from test_risk import (DUPLEX_BASE, ONE_OUT_OF_TWO, ONE_OUT_OF_TWO_BASE, TMR_BASE,
                       chain_patterns, make_design)

# the checker's PFH before the options existed
CASE_STUDY = {"uav": 5.389531307241601e-07, "video": 4.891909081416975e-07}
COLD_DUPLEX = 5.369381899816563e-07

NONE_BASE = {0: ["chain.Src", "chain.K"], 1: ["chain.P"]}
STANDARD = 'coverage="0.9" beta="0.02" beta_detected="0.01" mission_time="87600" ' \
           'repair_time="8" proof_test_interval="8760"'
ALL_ON = ('dormancy="0.1" dormant_coverage="0.6" startup_failure="0.01" '
          'proof_test_coverage="0.9" failed_spare="unsafe" service="true"')


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def chain_files(where: Path, risk: str, cards: Sequence[str], sil: int = 2, extra: str = "",
                loss: str = "", unit: str = "fcr", core: str = "") -> Path:
    """The chain of ``data/risk`` on one card of one core per entry of
    ``cards`` (the attributes of its ``<fcr_template>``: rate and coverage),
    without a process safety time."""
    where.mkdir(parents=True, exist_ok=True)
    (where / "platform.xml").write_text(
        '<platform name="cards">' + "".join(
            f'<fcr_template name="c{i}" max_instances="1" monetary="10" {attrs}>'
            f'<processor model="core" count="1" max_sil="4" mem="1000" {core}>'
            f'<mode name="default" monetary="5"/></processor></fcr_template>'
            for i, attrs in enumerate(cards)) + "</platform>")
    (where / "safety.xml").write_text(
        f'<safety fault_unit="{unit}"><default sil="0"/><actor name="P" sil="{sil}" {loss}/>'
        f'<risk {risk}/>{extra}</safety>')
    spec = yaml.safe_load((RISK / "chain.yaml").read_text())
    catalogue = yaml.safe_load((DATA / "patterns_modes.yaml").read_text())
    catalogue["patterns"].append(ONE_OUT_OF_TWO)
    (where / "patterns.yaml").write_text(yaml.safe_dump(catalogue))
    path = where / "chain.yaml"
    path.write_text(yaml.safe_dump({
        "applications": [str(RISK / a) for a in spec["applications"]],
        "platform": "platform.xml", "wcet": str(RISK / spec["wcet"]), "safety": "safety.xml",
        "patterns": "patterns.yaml", "cost_model": str(RISK / spec["cost_model"])}))
    return path


def rates(*per_card: float) -> list[str]:
    return [f'failure_rate="{x!r}"' for x in per_card]


def both(path: Path, design: Design, kinds: frozenset[str] = frozenset()
         ) -> tuple[Risk, Mapping[str, Mapping]]:
    """The evaluator's figure and the checker's, per application. The checker
    agrees with the evaluation file, and at most the records ``kinds`` fail,
    which are not about the figure."""
    d_path, e_path, a = evaluated(path, design, path.parent)
    r = check(path, d_path, e_path)
    assert all(x.ok for x in r.records_of("risk")), [x.to_dict() for x in r.failed()]
    assert failed_kinds(r) <= kinds, [x.to_dict() for x in r.failed()]
    mine = r.figures["risk"]
    assert mine["pfh"] == pytest.approx(a.risk.pfh, rel=1e-9)
    assert set(mine["applications"]) == set(a.risk.applications)
    for app, x in a.risk.applications.items():
        assert ("service" in mine["applications"][app]) == (x.service is not None)
        assert mine["applications"][app]["error_bound"] < 1e-30
    return a.risk, mine["applications"]


def meets(path: Path, design: Design, **exact: float) -> None:
    """The evaluator and the checker both give the hand value."""
    risk, mine = both(path, design)
    figure, checked = risk.applications["chain"], mine["chain"]
    for key, value in exact.items():
        if key in ("unsafe", "safe"):
            got, own = getattr(figure, key), checked[key]
        else:
            got, own = getattr(figure.service, key), checked["service"][key]
        assert got == pytest.approx(value, rel=1e-9, abs=1e-15), key
        assert own == pytest.approx(value, rel=1e-12, abs=1e-30), key


def chain_of(path: Path, design: Design) -> Chain:
    p = load_problem(path)
    h = health_model(p, design)
    return risk_chain(p, h, "chain", unit_rates(p, h))


def cold(path: Path, variant: str = "cold") -> Design:
    return make_design(load_problem(path), chain_patterns("duplex_standby", variant),
                       DUPLEX_BASE, sil=2)


def alone(path: Path) -> Design:
    """No pattern: P on card 1, the source and the sink on card 0."""
    return make_design(load_problem(path), chain_patterns("none"), NONE_BASE, sil=1)


# ---------------------------------------------------------------------------
# The defaults
# ---------------------------------------------------------------------------
def test_the_defaults_are_the_figure_without_options(tmp_path: Path) -> None:
    """Stating every default changes neither file by a digit."""
    stated = ('dormancy="1" startup_failure="0" proof_test_coverage="1" failed_spare="safe" '
              'service="false"')
    for name, src, problem, design in (
            ("risk", RISK, "chain.yaml", None),
            ("case", CASE, "case_study.yaml", CASE / "uav.design.json")):
        plain = copy_problem(src, tmp_path / name / "plain", problem)
        with_defaults = copy_problem(src, tmp_path / name / "stated", problem)
        replace_in(with_defaults.parent / "safety.xml", "<risk coverage",
                   f"<risk {stated} coverage")
        app = load_problem(plain).applications[0].name
        replace_in(with_defaults.parent / "safety.xml", "</safety>",
                   f'<application name="{app}" safe_state="true"/></safety>')
        logs = []
        for path in (plain, with_defaults):
            d = cold(path) if design is None else Design.load(design)
            d_path, e_path, _ = evaluated(path, d, path.parent)
            r = check(path, d_path, e_path)
            assert r.ok
            logs.append((e_path.read_text(), json.dumps([x.to_dict() for x in r.records]),
                         json.dumps(r.figures["risk"])))
        assert logs[0] == logs[1]
        assert "service" not in logs[0][0]


def test_the_documented_figures_have_not_moved(tmp_path: Path) -> None:
    """The checker's figure, whose decimal arithmetic gives the same digits
    everywhere, as it was before the options existed."""
    path = copy_problem(CASE, tmp_path / "case", "case_study.yaml")
    risk, mine = both(path, Design.load(CASE / "uav.design.json"))
    assert risk.pfh == pytest.approx(1.0281440388658576e-06, rel=1e-12)
    assert {a: x["pfh"] for a, x in mine.items()} == CASE_STUDY
    path = copy_problem(RISK, tmp_path / "risk", "chain.yaml")
    risk, mine = both(path, cold(path))
    assert mine["chain"]["pfh"] == COLD_DUPLEX


# ---------------------------------------------------------------------------
# Dormant units and nodes that fail to start
# ---------------------------------------------------------------------------
LAM, T = 2e-5, 5e4                                              # LAM * T = 1
ONLY_DETECTED = f'coverage="1" beta="0" mission_time="{T!r}"'
NO_SAFE_STATE = '<application name="chain" safe_state="false"/>'


def standby_unreliability(a: float, q: float, lt: float = LAM * T) -> float:
    """The probability that a standby pair has failed by T: the primary fails
    at l, the spare at a l until it takes over, which it does with
    probability 1 - q, and at l from then on."""
    waiting = lt if a == 0 else -math.expm1(-a * lt) / a
    return 1 - math.exp(-lt) * (1 + (1 - q) * waiting)


@pytest.mark.parametrize("a,q", [(1, 0), (0.3, 0), (0, 0), (1, 0.05), (0.3, 0.05), (0, 1)])
def test_a_standby_pair_meets_the_closed_form(tmp_path: Path, a: float, q: float) -> None:
    """The loss of the spare alone does not stop the application
    (``recover``: a spare that is off has nothing to move)."""
    path = chain_files(tmp_path, f'{ONLY_DETECTED} dormancy="{a}" startup_failure="{q}"',
                       rates(0, LAM, LAM), loss='loss="recover"',
                       extra=f'<recovery restart="0" transfer="0"/>{NO_SAFE_STATE}')
    meets(path, cold(path), unsafe=standby_unreliability(a, q), safe=0)


def test_a_dormant_unit_can_have_a_coverage_of_its_own(tmp_path: Path) -> None:
    """The failures of a spare that is off are never detected: they leave a
    latent failure instead of a known loss, and the pair fails with its
    primary all the same."""
    a = 0.3
    path = chain_files(tmp_path, f'{ONLY_DETECTED} dormancy="{a}" dormant_coverage="0"',
                       rates(0, LAM, LAM), extra=NO_SAFE_STATE)
    d = cold(path)
    c = chain_of(path, d)
    assert c.rate("nominal", "latent_f2") == pytest.approx(a * LAM)
    assert "post_f2" not in c.states
    meets(path, d, unsafe=standby_unreliability(a, 0), safe=0)
    # it replaces the coverage of the card while nothing fires on it
    own = chain_files(tmp_path / "own", 'coverage="0.9" beta="0" mission_time="1e4" '
                                        'dormant_coverage="0.25"',
                      ['failure_rate="0"', *['failure_rate="2e-5" coverage="0.5"'] * 2])
    c = chain_of(own, cold(own))
    assert c.rate("nominal", "latent_f2") == pytest.approx(0.75 * LAM)
    assert c.rate("post_f1", UNSAFE) == pytest.approx(0.5 * LAM)
    both(own, cold(own))


def test_a_unit_that_fires_is_not_dormant(tmp_path: Path) -> None:
    """Dormancy leaves the pairs whose spare runs, hot or warm, as they are;
    and so does a card on which another node fires."""
    for variant in ("hot", "warm"):
        found = []
        for a in ("1", "0"):
            path = chain_files(tmp_path / f"{variant}{a}", f'{STANDARD} dormancy="{a}"',
                               rates(5e-7, 5e-6, 5e-6))
            found.append(both(path, cold(path, variant))[0].pfh)
        assert found[0] == found[1]
    path = chain_files(tmp_path / "shared", f'{STANDARD} dormancy="0"', rates(5e-7, 5e-6, 5e-6))
    base = {0: ["chain.Src", "chain.P_c1"], 1: ["chain.P"], 2: ["chain.P_c0", "chain.K"]}
    d = make_design(load_problem(path), chain_patterns("duplex_standby", "cold"), base, sil=2)
    assert chain_of(path, d).rate("nominal", SAFE) > 0
    both(path, d)
    dormant = chain_of(path, cold(path))
    assert "latent_f2" in dormant.states and dormant.rate("nominal", "latent_f2") == 0


def test_common_cause_failures_count_a_dormant_channel_at_its_own_rate(tmp_path: Path) -> None:
    """The spare's card fails more often than the primary's; its share of the
    group rate is reduced while it is off, not after the takeover."""
    path = chain_files(tmp_path, 'coverage="0.9" beta="0.1" mission_time="1e4" dormancy="0.1"',
                       rates(0, 1e-5, 3e-5))
    c = chain_of(path, cold(path))
    # nominal: the primary's undetected failures, and the common cause at the
    # larger of 1e-5 and 0.1 * 3e-5
    assert c.rate("nominal", UNSAFE) == pytest.approx(0.1 * 0.9 * 1e-5 + 0.1 * 0.1 * 1e-5)
    # after the takeover the spare runs
    assert c.rate("post_f1", UNSAFE) == pytest.approx(0.1 * 0.9 * 3e-5 + 0.1 * 0.1 * 3e-5)
    both(path, cold(path))


def test_the_nodes_that_a_reaction_starts() -> None:
    """Per record and lost card, the nodes that must start, restore or move."""
    found = {}
    for pattern, variant in VARIANTS:
        b = build(pattern, variant, "cards")
        h = health_model(b.problem, b.design)
        for u in h.units:
            nodes = starting(h, "chain", u)
            if nodes:
                lost = {h.roles[n].role for n in u.members}
                found.setdefault((pattern, variant), []).append(
                    (*sorted(lost), "->", *sorted(h.roles[n].role for n in nodes)))
    assert found == {
        ("duplex_standby", "warm"): [("owner", "->", "backup")],
        ("duplex_standby", "cold"): [("owner", "->", "backup")],
        ("recovery_block", "default"): [("owner", "->", "alternate")],
        ("dual_two_of_two_standby", "cold"): [
            ("owner", "->", "standby_a", "standby_b"),
            ("primary_b", "->", "standby_a", "standby_b")],
        ("degraded_fallback", "cold"): [("owner", "->", "fallback")]}


def test_two_nodes_that_must_start_fail_more_often(tmp_path: Path) -> None:
    """The cold dual 2-of-2 pair starts both standby channels: with q = 0.01
    the takeover fails with probability 1 - 0.99^2 = 0.0199."""
    path = library_with_rates(tmp_path / "dual", "dual_two_of_two_standby", None)
    replace_in(path.parent / "safety.xml", "<risk ", '<risk startup_failure="0.01" ')
    d = build("dual_two_of_two_standby", "cold", "cards").design
    p = load_problem(path)
    h = health_model(p, d)
    owner = next(u.name for u in h.units if "chain.P" in u.members)
    r = unit_rates(p, h)
    c = risk_chain(p, h, "chain", r)
    never = risk_chain(p, h, "chain", r, params=replace(p.safety.risk, startup_failure=0.0))
    takeover = never.rate("nominal", f"post_{owner}")
    assert takeover == pytest.approx(0.9 * 0.99 * 5e-6)
    assert c.rate("nominal", f"post_{owner}") == pytest.approx(0.99**2 * takeover)
    assert c.rate("nominal", UNSAFE) - never.rate("nominal", UNSAFE) > 0.0199 * takeover * 0.999
    both(path, d)


def test_a_moved_node_can_fail_to_start(tmp_path: Path) -> None:
    """Without a pattern: the loss of card 0 moves two nodes, of card 1 one."""
    path = copy_problem(DATA / "recovery", tmp_path / "recovery", "chain.yaml")
    replace_in(path.parent / "safety.xml", 'mission_time="87600"',
               'mission_time="87600" startup_failure="0.1"')
    p = load_problem(path)
    d = example(p)
    h = health_model(p, d)
    assert {u.name: len(starting(h, "chain", u)) for u in h.units} == {"f0": 2, "f1": 1}
    c = risk_chain(p, h, "chain", {"f0": 1e-6, "f1": 1e-6})
    assert c.rate("nominal", "post_f0") == pytest.approx(0.81 * 0.9e-6)
    assert c.rate("nominal", "post_f1") == pytest.approx(0.9 * 0.9e-6)
    assert c.rate("nominal", UNSAFE) == pytest.approx(2 * 0.1e-6 + (0.19 + 0.1) * 0.9e-6)
    both(path, d)


# ---------------------------------------------------------------------------
# Coverage per unit
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("unit", ["fcr", "core"])
def test_a_series_of_units_with_coverages_of_their_own(tmp_path: Path, unit: str) -> None:
    """Every node drives the output: a failure of either unit ends the
    function, and is dangerous when it is not detected. A core type states
    one coverage for both cores."""
    l0, l1, mission = 3e-5, 1e-5, 4e4
    total = -math.expm1(-(l0 + l1) * mission)
    risk = f'coverage="0.9" beta="0" mission_time="{mission!r}"'
    if unit == "fcr":
        path = chain_files(tmp_path, risk, [f'failure_rate="{l0!r}" coverage="0.6"',
                                            f'failure_rate="{l1!r}"'], sil=1)
        missed = (0.4 * l0 + 0.1 * l1) / (l0 + l1)
    else:
        path = chain_files(tmp_path, risk, ["", ""], sil=1, unit="core",
                           core=f'failure_rate="{(l0 + l1) / 2!r}" coverage="0.99"')
        missed = 0.01
    meets(path, alone(path), unsafe=missed * total, safe=(1 - missed) * total)


def test_common_cause_failures_take_the_largest_rate_of_each_kind(tmp_path: Path) -> None:
    """The card that misses most and the card that detects most differ."""
    path = chain_files(tmp_path, 'coverage="0.9" beta="0.1" beta_detected="0.05" '
                                 'mission_time="1e4"',
                       ['failure_rate="0"', 'failure_rate="1e-5" coverage="0.5"',
                        'failure_rate="2e-5" coverage="0.9"', 'failure_rate="1e-6"'], sil=3)
    d = make_design(load_problem(path), chain_patterns("tmr_two_of_three"), TMR_BASE)
    c = chain_of(path, d)
    assert c.rate("nominal", UNSAFE) == pytest.approx(0.1 * 0.5 * 1e-5)
    assert c.rate("nominal", SAFE) == pytest.approx(0.05 * 0.9 * 2e-5)
    both(path, d)


# ---------------------------------------------------------------------------
# Proof tests that do not find everything
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("c", [1, 0.9, 0.25, 0])
def test_an_imperfect_proof_test_meets_the_exact_form(tmp_path: Path, c: float) -> None:
    """Every failure is undetected and the figure is that of the pair whose
    spare fails silently: in the interval k + 1 the primary fails, and it is
    dangerous unless a test has found the spare before and stopped the
    application."""
    l1, l2, t1, intervals = 5e-6, 8e-6, 8760.0, 10
    path = chain_files(tmp_path, f'coverage="0" beta="0" mission_time="{intervals * t1!r}" '
                                 f'proof_test_interval="{t1!r}" proof_test_coverage="{c}"',
                       rates(0, l1, l2))
    d = cold(path)
    exact = sum(math.exp(-l1 * k * t1) * -math.expm1(-l1 * t1)
                * (1 - c * -math.expm1(-l2 * k * t1)) for k in range(intervals))
    meets(path, d, unsafe=exact)
    chain = chain_of(path, d)
    assert ("latent_f2" in chain.states, "hidden_f2" in chain.states) == (c > 0, c < 1)
    assert "hidden_f2" not in chain.tests


def test_without_a_proof_test_its_coverage_means_nothing(tmp_path: Path) -> None:
    risk = 'coverage="0.9" beta="0.02" mission_time="87600"'
    found = []
    for name, more in (("plain", ""), ("with", ' proof_test_coverage="0.3"')):
        path = chain_files(tmp_path / name, risk + more, rates(5e-7, 5e-6, 5e-6))
        assert "hidden_f2" not in chain_of(path, cold(path)).states
        found.append(both(path, cold(path))[0].pfh)
    assert found[0] == found[1]


@pytest.mark.parametrize("dc", [0.0, 0.6, 0.9])
def test_an_imperfect_proof_test_of_a_1oo2_group_agrees_with_iec(tmp_path: Path,
                                                                 dc: float) -> None:
    """IEC 61508-6:2010 gives the PFH of a 1oo2 group from the down time of a
    channel (B.3.3.2.2), and that down time when a proof test every T1 finds
    the fraction PTC and the rest stays until T2 (B.3.2.5), here the mission
    time. First-order forms: for rare failures the chain agrees within 2 %."""
    lam, beta, beta_d, t1, t2, ptc, mrt = 5e-8, 0.02, 0.01, 8760.0, 87600.0, 0.9, 8.0
    du, dd = lam * (1 - dc), lam * dc
    down = (du * ptc / lam * (t1 / 2 + mrt) + du * (1 - ptc) / lam * (t2 / 2 + mrt)
            + dd / lam * mrt)
    closed = 2 * ((1 - beta_d) * dd + (1 - beta) * du) * (1 - beta) * du * down + beta * du
    path = chain_files(tmp_path, f'coverage="{dc}" beta="{beta}" beta_detected="{beta_d}" '
                                 f'mission_time="{t2!r}" repair_time="{mrt!r}" '
                                 f'proof_test_interval="{t1!r}" proof_test_coverage="{ptc}"',
                       rates(0, lam, lam), sil=3)
    d = make_design(load_problem(path), chain_patterns("one_out_of_two"), ONE_OUT_OF_TWO_BASE)
    risk, _ = both(path, d)
    # compare the part that the proof test matters for, besides the common cause
    assert risk.pfh - beta * du == pytest.approx(closed - beta * du, rel=0.02)


# ---------------------------------------------------------------------------
# Applications without a safe stopped state
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("coverage", ["0", "0.9", "1"])
def test_without_a_safe_state_every_loss_of_the_function_is_dangerous(tmp_path: Path,
                                                                      coverage: str) -> None:
    risk = f'coverage="{coverage}" beta="0" mission_time="{T!r}"'
    path = chain_files(tmp_path / "1oo1", risk, rates(LAM / 2, LAM / 2), sil=1,
                       extra=NO_SAFE_STATE)
    meets(path, alone(path), unsafe=-math.expm1(-LAM * T), safe=0)
    path = chain_files(tmp_path / "tmr", risk, rates(0, LAM, LAM, LAM), sil=3,
                       extra=NO_SAFE_STATE)
    d = make_design(load_problem(path), chain_patterns("tmr_two_of_three"), TMR_BASE)
    r = math.exp(-LAM * T)
    meets(path, d, unsafe=1 - (3 * r**2 - 2 * r**3), safe=0)


def test_a_planned_stop_after_a_proof_test_stays_safe(tmp_path: Path) -> None:
    risk = 'coverage="0" beta="0" mission_time="87600" proof_test_interval="8760" service="true"'
    found = {}
    for name, extra in (("with", ""), ("without", NO_SAFE_STATE)):
        path = chain_files(tmp_path / name, risk, rates(0, 5e-6, 8e-6), extra=extra)
        found[name] = both(path, cold(path))[0].applications["chain"]
    # no failure is detected, so only a proof test can stop the application
    assert found["with"].safe == found["without"].safe > 0.1
    assert found["with"].unsafe == found["without"].unsafe
    assert found["with"].service.stop_rate == 0


def test_a_fail_safe_mode_counts_as_a_stop(tmp_path: Path) -> None:
    """The checker keeps the safe value after the loss of the doer; that is
    no safe state for an application that must go on."""
    figures = {}
    for name, extra in (("with", ""), ("without", NO_SAFE_STATE)):
        path = library_with_rates(tmp_path / name, "doer_checker_failsafe", None)
        replace_in(path.parent / "safety.xml", "</safety>", f"{extra}</safety>")
        d = build("doer_checker_failsafe", "default", "cards").design
        figures[name] = both(path, d)[0].applications["chain"]
    assert figures["with"].chain.rate("nominal", SAFE) > 0
    assert figures["without"].chain.rate("nominal", SAFE) == 0
    assert figures["without"].unsafe > 5 * figures["with"].unsafe


# ---------------------------------------------------------------------------
# A takeover onto a unit that failed silently
# ---------------------------------------------------------------------------
def test_a_takeover_onto_a_silently_failed_spare(tmp_path: Path) -> None:
    chains = {}
    for name in ("safe", "unsafe"):
        path = chain_files(tmp_path / name, f'{STANDARD} failed_spare="{name}"',
                           rates(5e-7, 5e-6, 5e-6))
        chains[name] = chain_of(path, cold(path))
        both(path, cold(path))
    a, b = chains["safe"], chains["unsafe"]
    detected = 0.9 * 0.99 * 5e-6                    # c (1 - beta_D) lambda of card 1
    assert b.rate("latent_f2", UNSAFE) - a.rate("latent_f2", UNSAFE) == pytest.approx(detected)
    assert a.rate("latent_f2", SAFE) - b.rate("latent_f2", SAFE) == pytest.approx(detected)
    same = {k for k in a.rates if k[0] != "latent_f2"}
    assert {k: a.rates[k] for k in same} == {k: b.rates[k] for k in b.rates
                                             if k[0] != "latent_f2"}


def test_a_majority_does_not_rely_on_a_silently_failed_channel(tmp_path: Path) -> None:
    """Two channels that remain are compared, so the wrong one is noticed."""
    found = []
    for name in ("safe", "unsafe"):
        path = chain_files(tmp_path / name, f'{STANDARD} failed_spare="{name}"',
                           rates(5e-7, 5e-6, 5e-6, 5e-6), sil=3)
        d = make_design(load_problem(path), chain_patterns("tmr_two_of_three"), TMR_BASE)
        found.append(both(path, d)[0].pfh)
    assert found[0] == found[1]


def test_a_recovery_onto_a_silently_failed_card(tmp_path: Path) -> None:
    """P recovers on card 2, which holds nothing before and fails silently."""
    path = copy_problem(DATA / "recovery", tmp_path / "recovery", "chain.yaml")
    replace_in(path.parent / "safety.xml", 'mission_time="87600"',
               'mission_time="87600" failed_spare="unsafe"')
    p = load_problem(path)
    d = example(p, to={"chain.P": 2})
    h = health_model(p, d)
    c = risk_chain(p, h, "chain", {"f0": 1e-6, "f1": 1e-6, "f2": 1e-6})
    # f1: P moves to the failed card; f0: Src and K move to card 1
    assert c.rate("latent_f2", UNSAFE) == pytest.approx(0.1e-6 + 1e-6)
    assert c.rate("latent_f2", SAFE) == pytest.approx(0.9e-6)
    both(path, d)


# ---------------------------------------------------------------------------
# The service measure
# ---------------------------------------------------------------------------
def test_the_service_of_a_repairable_unit(tmp_path: Path) -> None:
    lam, mu, mission = 1e-3, 1 / 8, 5e3
    path = chain_files(tmp_path, f'coverage="1" beta="0" mission_time="{mission!r}" '
                                 f'repair_time="8" service="true"', rates(lam / 2, lam / 2), sil=1)
    s = lam + mu
    up = mu / s + lam / s**2 * -math.expm1(-s * mission) / mission
    meets(path, alone(path), operational=up, degraded=0, stop_rate=lam * up)


def test_the_service_of_an_application_that_drops_an_actor(tmp_path: Path) -> None:
    """The loss of card 1 drops P, that of card 0 stops the application."""
    l0, l1, mission = 2e-5, 3e-5, 4e4
    path = chain_files(tmp_path, f'coverage="1" beta="0" mission_time="{mission!r}" '
                                 f'service="true"', rates(l0, l1), sil=1, loss='loss="drop"')
    full = -math.expm1(-(l0 + l1) * mission) / ((l0 + l1) * mission)
    runs = -math.expm1(-l0 * mission) / (l0 * mission)
    stopped = -math.expm1(-l0 * mission)
    meets(path, alone(path), operational=full, degraded=runs - full, stop_rate=stopped / mission,
          safe=stopped, unsafe=0)


def test_without_repair_the_stops_are_those_of_the_safe_state(tmp_path: Path) -> None:
    path = copy_problem(CASE, tmp_path / "case", "case_study.yaml")
    safety = path.parent / "safety.xml"
    text = safety.read_text()
    start = text.index("<risk ")
    safety.write_text(text[:start] + '<risk coverage="0.9" beta="0.02" mission_time="87600" '
                      'service="true"/>' + text[text.index("/>", start) + 2:])
    risk, _ = both(path, Design.load(CASE / "uav.design.json"))
    for app, x in risk.applications.items():
        assert x.service.stop_rate == pytest.approx(x.safe / 87600, rel=1e-9), app
        assert 0 < x.service.operational + x.service.degraded < 1


def test_the_occupancy_is_the_mean_of_the_distribution() -> None:
    """Against a fine midpoint rule, with proof tests and a last partial
    interval."""
    c = Chain(("a", "b", "c"), {("a", "b"): 1e-3, ("b", "c"): 2e-3, ("c", "a"): 5e-4}, "a",
              {"b": "a"}, 300.0)
    n, t = 4000, 1000.0
    mean = dict.fromkeys(c.states, 0.0)
    for i in range(n):
        for s, x in c.distribution((i + 0.5) * t / n).items():
            mean[s] += x / n
    found = c.occupancy(t)
    assert found == pytest.approx(mean, rel=1e-6)
    assert sum(found.values()) == pytest.approx(1, rel=1e-12)
    with pytest.raises(ValueError):
        c.occupancy(0)


# ---------------------------------------------------------------------------
# Agreement with every option on
# ---------------------------------------------------------------------------
def switch_on(path: Path, *apps: str) -> None:
    """Every option on, for the problem at ``path``; ``apps`` have no safe
    stopped state."""
    replace_in(path.parent / "safety.xml", "<risk ", f"<risk {ALL_ON} ")
    replace_in(path.parent / "safety.xml", "</safety>", "".join(
        f'<application name="{a}" safe_state="false"/>' for a in apps) + "</safety>")


def test_the_case_study_with_every_option(tmp_path: Path) -> None:
    path = copy_problem(CASE, tmp_path / "case", "case_study.yaml")
    d = Design.load(CASE / "uav.design.json")
    before = both(path, d)[0]
    switch_on(path, "uav")
    after = both(path, d)[0]
    # an aircraft that must stay in the air: a stop is a dangerous failure
    assert after.applications["uav"].pfh > 1.5 * before.applications["uav"].pfh
    assert after.applications["video"].safe > 0


def test_the_documented_example_with_every_option() -> None:
    path = RISK / "chain_options.yaml"
    d = cold(path)
    p = load_problem(path)
    r = risk_figure(p, d, mode_timing(p, d, ExactBackend()))
    assert r.pfh == pytest.approx(1.311e-06, rel=1e-3)
    assert r.applications["chain"].service.operational == pytest.approx(0.9414, rel=1e-3)
    assert "hidden_f2" in r.applications["chain"].chain.states


@pytest.mark.parametrize("part", range(3))
def test_every_library_record_with_every_option(tmp_path: Path, part: int) -> None:
    for i, (pattern, variant) in enumerate(VARIANTS):
        if i % 3 != part:
            continue
        for apps in ((), ("chain",)):
            path = library_with_rates(tmp_path / f"{pattern}_{variant}_{len(apps)}", pattern, 30)
            switch_on(path, *apps)
            both(path, build(pattern, variant, "cards").design, frozenset({"latency"}))


def test_recoveries_with_every_option(tmp_path: Path) -> None:
    for name, to in (("shared", {}), ("own", {"chain.P": 2})):
        path = copy_problem(DATA / "recovery", tmp_path / name, "chain.yaml")
        switch_on(path)
        risk, _ = both(path, example(load_problem(path), to=to))
        assert any(s.startswith("hidden_") for s in risk.applications["chain"].chain.states) \
            == (name == "own")


@pytest.mark.parametrize("part", range(3))
def test_random_designs_with_every_option(tmp_path: Path, part: int) -> None:
    """Two applications that share cards; the options leave no figure as it
    was in most designs."""
    compared = 0
    for seed in range(part, 30, 3):
        where = tmp_path / f"s{seed}"
        where.mkdir()
        path, d = random_case(seed, where)
        with_rates_and_risk(where, path)
        if load_problem(path).safety.fault_unit == "node":
            continue
        switch_on(path, *(("duplex",) if seed % 2 else ("doer_checker",)))
        both(path, d, frozenset({"mode_period", "latency"}))
        compared += 1
    assert compared >= 4


# ---------------------------------------------------------------------------
# Mutations: the checker notices a figure made with another input
# ---------------------------------------------------------------------------
MUTATIONS = {
    "dormancy": ("safety.xml", 'dormancy="0.1"', 'dormancy="0.5"'),
    "dormant coverage": ("safety.xml", 'dormant_coverage="0.6"', 'dormant_coverage="0.7"'),
    "start-up failure": ("safety.xml", 'startup_failure="0.01"', 'startup_failure="0.02"'),
    "proof-test coverage": ("safety.xml", 'proof_test_coverage="0.9"',
                            'proof_test_coverage="0.8"'),
    "failed spare": ("safety.xml", 'failed_spare="unsafe"', 'failed_spare="safe"'),
    "service switched off": ("safety.xml", 'service="true"', 'service="false"'),
    "safe state": ("safety.xml", "</safety>", f"{NO_SAFE_STATE}</safety>"),
    "coverage of a card": ("platform.xml", 'failure_rate="5e-6"',
                           'failure_rate="5e-6" coverage="0.95"'),
}


@pytest.fixture()
def reported(tmp_path: Path) -> tuple[Path, Path, Path]:
    """The cold duplex of ``data/risk`` with every option on, and its files."""
    path = copy_problem(RISK, tmp_path / "risk", "chain.yaml")
    switch_on(path)
    d_path, e_path, _ = evaluated(path, cold(path), path.parent)
    assert check(path, d_path, e_path).ok
    return path, d_path, e_path


@pytest.mark.parametrize("name", MUTATIONS)
def test_an_input_changed_after_the_evaluation_is_noticed(name: str, reported) -> None:
    path, d_path, e_path = reported
    file, old, new = MUTATIONS[name]
    replace_in(path.parent / file, old, new)
    r = check(path, d_path, e_path)
    assert not r.ok and {x.kind for x in r.failed()} == {"risk"}


@pytest.mark.parametrize("key,factor", [("operational", 1 - 1e-6), ("degraded", None),
                                        ("stop_rate", 1 + 1e-6)])
def test_a_misreported_service_is_noticed(key: str, factor: float | None, reported) -> None:
    path, d_path, e_path = reported
    doc = json.loads(e_path.read_text())
    s = doc["risk"]["applications"]["chain"]["service"]
    s[key] = 1e-6 if factor is None else s[key] * factor
    e_path.write_text(json.dumps(doc))
    r = check(path, d_path, e_path)
    assert [(x.kind, x.subject) for x in r.failed()] == [("risk", "chain")]
    assert key in r.failed()[0].detail
    del doc["risk"]["applications"]["chain"]["service"]
    e_path.write_text(json.dumps(doc))
    r = check(path, d_path, e_path)
    assert [(x.kind, x.subject) for x in r.failed()] == [("risk", "chain")]
    assert "no service measure" in r.failed()[0].detail


def test_the_evaluation_file_reads_a_service_strictly(reported) -> None:
    _, _, e_path = reported
    doc = json.loads(e_path.read_text())
    s = doc["risk"]["applications"]["chain"]["service"]
    assert read_evaluation(e_path).risk.service["chain"] == s
    for bad in ({**s, "more": 1}, {k: v for k, v in s.items() if k != "degraded"},
                {**s, "operational": 1.1}, {**s, "stop_rate": -1}):
        doc["risk"]["applications"]["chain"]["service"] = bad
        e_path.write_text(json.dumps(doc))
        with pytest.raises(FileFormatError):
            read_evaluation(e_path)


# ---------------------------------------------------------------------------
# Reports and readers
# ---------------------------------------------------------------------------
def test_the_commands_print_the_service(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setattr("safesadf.evaluate.sdf3_backend.Sdf3Backend", ExactBackend)
    path = copy_problem(RISK, tmp_path / "risk", "chain.yaml")
    d_path, e_path = tmp_path / "d.json", tmp_path / "e.json"
    cold(path).save(d_path)
    assert main(["analyse", str(path), str(d_path)]) == 0
    assert "service" not in capsys.readouterr().out
    switch_on(path)
    assert main(["analyse", str(path), str(d_path), "--evaluation", str(e_path), "--check"]) == 0
    out = capsys.readouterr().out
    assert "service chain: operational 0." in out and "checker: pass" in out
    assert check_main(["--problem", str(path), "--design", str(d_path),
                       "--evaluation", str(e_path)]) == 0
    assert "service chain: operational 0." in capsys.readouterr().out


def test_the_options_read_alike(tmp_path: Path) -> None:
    path = copy_problem(RISK, tmp_path / "risk", "chain.yaml")
    a, b = load_problem(path).safety, read_problem(path).safety
    assert a.risk == RiskSpec(0.9, 0.02, 87600, 0.01, 8, 8760, 1.0, None, 0.0, 1.0, "safe", False)
    assert (a.applications, b.no_safe_state) == ({}, frozenset())
    switch_on(path, "chain")
    a, b = load_problem(path).safety, read_problem(path).safety
    assert (a.risk.dormancy, a.risk.dormant_coverage, a.risk.startup_failure,
            a.risk.proof_test_coverage, a.risk.failed_spare, a.risk.service) == \
        (0.1, 0.6, 0.01, 0.9, "unsafe", True)
    assert (float(b.risk.dormancy), float(b.risk.dormant_coverage), float(b.risk.startup),
            float(b.risk.findable), b.risk.spare_unsafe, b.risk.service) == \
        (0.1, 0.6, 0.01, 0.9, True, True)
    assert a.application("chain") == ApplicationSpec(safe_state=False)
    assert a.application("other") == ApplicationSpec() and b.no_safe_state == {"chain"}


BASE_RISK = 'coverage="0.9" beta="0.1" mission_time="10"'


@pytest.mark.parametrize("body", [
    f'<risk {BASE_RISK} dormancy="1.5"/>', f'<risk {BASE_RISK} dormancy="-0.1"/>',
    f'<risk {BASE_RISK} dormant_coverage="2"/>', f'<risk {BASE_RISK} startup_failure="x"/>',
    f'<risk {BASE_RISK} proof_test_coverage="nan"/>', f'<risk {BASE_RISK} failed_spare="yes"/>',
    f'<risk {BASE_RISK} service="1"/>', f'<risk {BASE_RISK} dormency="0.1"/>',
    '<application safe_state="false"/>', '<application name="a" safe_state="no"/>',
    '<application name="a" safestate="false"/>',
    '<application name="a"/><application name="a"/>'])
def test_both_readers_reject(tmp_path: Path, body: str) -> None:
    path = tmp_path / "safety.xml"
    path.write_text(f"<safety>{body}</safety>")
    with pytest.raises(InputError, match="safety.xml"):
        parse_safety(path)
    with pytest.raises(CheckInputError, match="safety.xml"):
        check_safety(str(path))


def test_an_unknown_application_is_an_error(tmp_path: Path) -> None:
    path = copy_problem(RISK, tmp_path / "risk", "chain.yaml")
    replace_in(path.parent / "safety.xml", "</safety>",
               '<application name="chian" safe_state="false"/></safety>')
    with pytest.raises(InputError, match="chian"):
        load_problem(path)
    with pytest.raises(CheckInputError, match="chian"):
        read_problem(path)


def test_the_coverage_of_a_card_and_of_a_core_type(tmp_path: Path) -> None:
    path = tmp_path / "platform.xml"
    path.write_text('<platform><fcr_template name="a" max_instances="2" coverage="0.6">'
                    '<processor model="cpu" coverage="0.99"/></fcr_template>'
                    '<fcr_template name="b"><processor model="cpu" coverage="0.99"/>'
                    '</fcr_template></platform>')
    p, q = parse_platform(path), check_platform(str(path))
    assert [t.coverage for t in p.templates] == [0.6, None]
    assert [None if c is None else float(c) for c in q.card_coverages] == [0.6, 0.6, None]
    assert p.core_type("cpu").coverage == 0.99 and float(q.slots[0].core.coverage) == 0.99
    # the flat dialect: a processor is a card of its own
    path.write_text('<platform><processor model="cpu" number="2" coverage="0.7"/></platform>')
    p, q = parse_platform(path), check_platform(str(path))
    assert [t.coverage for t in p.templates] == [0.7]
    assert [float(c) for c in q.card_coverages] == [0.7, 0.7]
    path.write_text('<platform><processor model="cpu" coverage="1.1"/></platform>')
    with pytest.raises(InputError, match="coverage"):
        parse_platform(path)
    with pytest.raises(CheckInputError, match="coverage"):
        check_platform(str(path))
