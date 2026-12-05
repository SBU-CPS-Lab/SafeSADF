"""The independent checker of the risk figure (docs/design.md#independent-checker,
docs/design.md#risk-figure).

Exit criteria:

- The checker's PFH equals the evaluator's within the checker's tolerance
  (relative 1e-9) on the case study (1.028e-06 per hour), on the cold duplex
  standby of ``data/risk`` with its spare's core in mode ``default``
  (5.369e-07) and ``slow`` (4.046e-06, through the latency coupling), and on
  every record of the pattern library with failure rates, with and without a
  process safety time that some takeovers miss.
- It reproduces the comparison of ``tests/test_risk.py`` with the closed
  forms of IEC 61508-6:2010 (B.3.3.2.2 for 1oo2, B.3.3.2.5 for 2oo3) on a
  subset of the grid of Tables B.10 to B.13: T1 of 730 and 8760 h, the six
  values of lambda_D, the four of DC, beta 10 %.
- Each mutation fails the ``risk`` record and no other: a misreported PFH,
  probability of ``unsafe`` or of ``safe``; a failure rate, the coverage or
  beta changed after the evaluation was made; the latency coupling flipped
  (the evaluation made against another process safety time).

Besides: the uniformisation against closed forms within its stated bound, an
evaluation file without a risk figure, problems without ``<risk>`` or rates,
``node`` units, static designs, random designs of two applications that share
cards, the readers, and ``safesadf analyse``.

Every failure rate, coverage and common-cause factor here is illustrative:
those of ``data/risk`` and ``data/case_study`` and the parameter columns of
IEC 61508-6, Tables B.10 to B.13. Execution times are illustrative too
(``data/risk``, ``data/modes``, ``data/library``) or Medina et al.'s
(``data/case_study/README.md``).
"""
from __future__ import annotations

import json
import math
import shutil
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from randdesigns import ExactBackend
from safesadf.check.checker import check
from safesadf.check.files import FileFormatError, read_evaluation
from safesadf.check.inputs import CheckInputError, read_platform, read_problem, read_safety
from safesadf.check.risk import Chain, solve
from safesadf.cli import main
from safesadf.design import Design
from safesadf.evaluate.analysis import analyse
from safesadf.evaluate.evaluator import Evaluator
from safesadf.evaluate.risk import risk
from safesadf.evaluate.timing import mode_timing
from safesadf.model import load_problem
from test_check_modes import failed_kinds, random_case
from test_health_scenarios import TWO_CORES, duplex, make_design as modes_design
from test_library import CLAIMS, LIBRARY, VARIANTS, build
from test_risk import (ARCHITECTURES, DC, DUPLEX_BASE, LAMBDA_D, ONE_OUT_OF_TWO, chain_patterns,
                       chain_problem, duplex_pair, iec_pfh, iec_point, make_design)

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CASE = DATA / "case_study"
RISK = DATA / "risk"
MODES = DATA / "modes"

# the <risk> element of data/risk/safety.xml (illustrative: IEC 61508-6,
# Tables B.10 to B.13)
RISK_ELEMENT = ('<risk coverage="0.9" beta="0.02" beta_detected="0.01" mission_time="87600" '
                'repair_time="8" proof_test_interval="8760"/>')
REL = 1e-9


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def copy_problem(src: Path, dst: Path, problem: str) -> Path:
    """A copy of a data directory whose problem file names the shared files
    by absolute paths."""
    shutil.copytree(src, dst)
    path = dst / problem
    path.write_text(path.read_text().replace("../", f"{DATA}/"))
    return path


def replace_in(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert text.count(old) == 1, (path, old)
    path.write_text(text.replace(old, new))


def evaluated(problem: Path, design: Design, where: Path, **kw) -> tuple[Path, Path, object]:
    """The design file and the evaluation file of ``analyse`` (exact
    analysis, with the risk figure unless ``with_risk=False``)."""
    a = analyse(load_problem(problem), design, ExactBackend(), **kw)
    d_path, e_path = where / "design.json", where / "evaluation.json"
    design.save(d_path)
    a.save(e_path)
    return d_path, e_path, a


def risk_records(report) -> dict:
    return {r.subject: r for r in report.records_of("risk")}


def assert_agrees(report, figure) -> None:
    """The checker's figures equal those of the evaluator's ``Risk``."""
    mine = report.figures["risk"]
    assert mine["pfh"] == pytest.approx(figure.pfh, rel=REL)
    for app, x in figure.applications.items():
        got = mine["applications"][app]
        for key in ("pfh", "unsafe", "safe"):
            assert got[key] == pytest.approx(getattr(x, key), rel=REL, abs=1e-15), (app, key)
        assert got["error_bound"] < 1e-30


def run(problem: Path, design: dict, evaluation: dict | None = None):
    where = problem.parent
    (where / "d.json").write_text(json.dumps(design))
    if evaluation is None:
        return check(problem, where / "d.json")
    (where / "e.json").write_text(json.dumps(evaluation))
    return check(problem, where / "d.json", where / "e.json")


# ---------------------------------------------------------------------------
# Exit test: the checker's figure equals the evaluator's
# ---------------------------------------------------------------------------
def test_the_case_study_figure_is_recomputed(tmp_path: Path) -> None:
    problem = CASE / "case_study.yaml"
    d = Design.load(CASE / "uav.design.json")
    d_path, e_path, a = evaluated(problem, d, tmp_path)
    r = check(problem, d_path, e_path)
    assert r.ok, [x.to_dict() for x in r.failed()]
    records = risk_records(r)
    assert set(records) == {"uav", "video", "design"}
    assert all(x.data["computed"] for x in records.values())
    assert_agrees(r, a.risk)
    assert r.figures["risk"]["pfh"] == pytest.approx(1.028e-06, rel=1e-3)
    # the TMR channels of Avoid and Stab share the cards f1 to f3
    assert records["uav"].data["groups"] == [["f1", "f2", "f3"]]
    assert records["uav"].data["late"] == []
    # without the evaluation file: the same figure, from the checker alone
    alone = check(problem, CASE / "uav.design.json")
    assert alone.ok and alone.figures["risk"] == r.figures["risk"]


@pytest.mark.parametrize("mapping, pfh, late", [("fast", 5.369e-07, []),
                                                ("slow", 4.046e-06, ["f1"])])
def test_the_mapping_pair_is_recomputed(tmp_path: Path, mapping: str, pfh: float,
                                        late: list[str]) -> None:
    """The cold duplex of data/risk: the spare's core in mode ``slow`` takes
    over in 78 > 50, and the checker's own latency turns the detected loss of
    the primary's card into a dangerous failure, as the evaluator's does."""
    p, fast, slow = duplex_pair()
    d = {"fast": fast, "slow": slow}[mapping]
    d_path, e_path, a = evaluated(RISK / "chain.yaml", d, tmp_path)
    r = check(RISK / "chain.yaml", d_path, e_path)
    records = risk_records(r)
    assert all(x.ok for x in records.values()), [x.to_dict() for x in records.values()]
    assert_agrees(r, a.risk)
    assert r.figures["risk"]["pfh"] == pytest.approx(pfh, rel=1e-3)
    assert records["chain"].data["late"] == late
    # the slow mapping misses the process safety time, which fails latency
    assert failed_kinds(r) == ({"latency"} if late else set())


def library_with_rates(where: Path, pattern: str, pst: int | None) -> Path:
    """The reference chain of the pattern library on cards of rate 5e-6 per
    hour (illustrative, as data/risk), with the <risk> of data/risk and,
    optionally, a process safety time."""
    where.mkdir()
    for f in LIBRARY.iterdir():
        shutil.copy(f, where / f.name)
    platform = (MODES / "platform.xml").read_text()
    (where / "platform.xml").write_text(platform.replace(
        'max_instances="8" monetary="10"', 'max_instances="8" monetary="10" failure_rate="5e-6"'))
    sil, faults = CLAIMS[pattern]
    (where / "safety.xml").write_text(
        f'<safety fault_model="{faults}" fault_unit="fcr"><default sil="0"/>'
        f'<actor name="P" sil="{sil}"/>{RISK_ELEMENT}</safety>')
    if pst is not None:
        replace_in(where / "desConst.xml", 'degraded_period="40"',
                   f'degraded_period="40" process_safety_time="{pst}"')
    path = where / "chain.yaml"
    path.write_text(path.read_text().replace("../modes/platform.xml", "platform.xml")
                    .replace("../", f"{DATA}/"))
    return path


@pytest.mark.parametrize("pst", [None, 30])
def test_every_library_record_with_rates_is_recomputed(tmp_path: Path, pst: int | None) -> None:
    """Every record and variant of the library on cards. With a process
    safety time of 30, the warm and cold duplex (43), the recovery block (36)
    and the cold dual 2-of-2 (63) miss it."""
    late = []
    for pattern, variant in VARIANTS:
        b = build(pattern, variant, "cards")
        where = tmp_path / f"{pattern}_{variant}"
        problem = library_with_rates(where, pattern, pst)
        d_path, e_path, a = evaluated(problem, b.design, where)
        r = check(problem, d_path, e_path)
        records = risk_records(r)
        assert set(records) == {"chain", "design"}
        assert all(x.ok for x in records.values()), (pattern, variant,
                                                     [x.to_dict() for x in r.failed()])
        assert_agrees(r, a.risk)
        assert failed_kinds(r) <= {"latency"}
        if records["chain"].data["late"]:
            late.append((pattern, variant))
    assert late == ([] if pst is None else [("duplex_standby", "warm"), ("duplex_standby", "cold"),
                                            ("recovery_block", "default"),
                                            ("dual_two_of_two_standby", "cold")])


# ---------------------------------------------------------------------------
# Exit test: the IEC 61508-6 comparison
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def iec(tmp_path_factory: pytest.TempPathFactory):
    """data/risk with P at SIL 3 and the 1oo2 record of tests/test_risk.py in
    the catalogue, as files for the checker and as the evaluator's problem;
    the design of each architecture."""
    p = chain_problem(tmp_path_factory)
    where = tmp_path_factory.mktemp("iec")
    for f in RISK.iterdir():
        shutil.copy(f, where / f.name)
    spec = yaml.safe_load((DATA / "patterns_modes.yaml").read_text())
    spec["patterns"].append(ONE_OUT_OF_TWO)
    (where / "patterns.yaml").write_text(yaml.safe_dump(spec))
    path = where / "chain.yaml"
    path.write_text(path.read_text().replace("../patterns_modes.yaml", "patterns.yaml")
                    .replace("../", f"{DATA}/"))
    replace_in(where / "safety.xml", '<actor name="P" sil="2"/>', '<actor name="P" sil="3"/>')
    designs = {}
    for arch, (pattern, base) in ARCHITECTURES.items():
        designs[arch] = make_design(p, chain_patterns(pattern), base)
        designs[arch].save(where / f"{arch}.json")
    return p, where, designs


def write_point(where: Path, lam: float, dc: float, beta: float, t1: float) -> None:
    """IEC's parameters as files: the channel cards fail at lambda_D, the io
    card never; beta_D = beta / 2; one proof-test interval, MTTR 8 h."""
    platform = (RISK / "platform.xml").read_text()
    (where / "platform.xml").write_text(platform.replace('failure_rate="5e-7"', 'failure_rate="0"')
                                        .replace('failure_rate="5e-6"', f'failure_rate="{lam!r}"'))
    safety = (where / "safety.xml").read_text()
    start = safety.index("<risk ")
    end = safety.index("/>", start) + 2
    (where / "safety.xml").write_text(
        safety[:start] + f'<risk coverage="{dc!r}" beta="{beta!r}" beta_detected="{beta / 2!r}" '
        f'mission_time="{t1!r}" repair_time="8" proof_test_interval="{t1!r}"/>' + safety[end:])


@pytest.mark.parametrize("arch", ARCHITECTURES)
def test_the_checker_reproduces_the_iec_comparison(arch: str, iec) -> None:
    p, where, designs = iec
    d = designs[arch]
    timing = mode_timing(p, d, ExactBackend())
    beta = 0.10
    worst_rare, worst_above, points = 0.0, -math.inf, 0
    for t1 in (730.0, 8760.0):
        for lam in LAMBDA_D:
            for dc in DC:
                write_point(where, lam, dc, beta, t1)
                r = check(where / "chain.yaml", where / f"{arch}.json")
                assert r.ok, [x.to_dict() for x in r.failed()]
                mine = r.figures["risk"]["pfh"]
                theirs = risk(iec_point(p, lam, dc, beta, t1), d, timing).pfh
                assert mine == pytest.approx(theirs, rel=REL), (lam, dc, t1)
                closed = iec_pfh(arch, lam, dc, beta, t1)
                rel = (mine - closed) / closed
                worst_above = max(worst_above, rel)
                if lam * t1 <= 0.01:
                    worst_rare = max(worst_rare, abs(rel))
                points += 1
    assert points == 48
    # the tolerances of tests/test_risk.py: 2 % where the closed forms hold,
    # and the first-order closed form as an upper bound everywhere
    assert worst_rare <= 0.02, worst_rare
    assert worst_above <= 1e-6, worst_above


# ---------------------------------------------------------------------------
# Exit test: mutations
# ---------------------------------------------------------------------------
@pytest.fixture()
def case(tmp_path: Path) -> tuple[Path, dict, dict]:
    """A copy of the case study, its design and its exact evaluation (with
    the risk figure) as data."""
    problem = copy_problem(CASE, tmp_path / "case", "case_study.yaml")
    d = Design.load(problem.parent / "uav.design.json")
    doc = analyse(load_problem(problem), d, ExactBackend()).to_dict()
    return problem, json.loads(d.to_json()), doc


def test_the_unchanged_copy_passes(case) -> None:
    problem, design, evaluation = case
    r = run(problem, design, evaluation)
    assert r.ok and len(risk_records(r)) == 3


@pytest.mark.parametrize("keys, subject", [(("pfh",), "design"),
                                           (("applications", "uav", "pfh"), "uav"),
                                           (("applications", "uav", "unsafe"), "uav"),
                                           (("applications", "video", "safe"), "video")])
def test_a_misreported_figure_fails_risk(case, keys: tuple[str, ...], subject: str) -> None:
    problem, design, evaluation = case
    where = evaluation["risk"]
    for k in keys[:-1]:
        where = where[k]
    where[keys[-1]] *= 1.001
    r = run(problem, design, evaluation)
    assert failed_kinds(r) == {"risk"}
    assert [x.subject for x in r.failed()] == [subject]


@pytest.mark.parametrize("file, old, new", [
    ("platform.xml", 'failure_rate="5e-6"', 'failure_rate="6e-6"'),     # the channel cards
    ("platform.xml", 'failure_rate="5e-7"', 'failure_rate="6e-7"'),     # the io card
    ("safety.xml", 'coverage="0.9"', 'coverage="0.8"'),
    ("safety.xml", 'beta="0.02"', 'beta="0.03"'),
    ("safety.xml", 'beta_detected="0.01"', 'beta_detected="0.02"'),
])
def test_an_input_changed_after_the_evaluation_fails_risk(case, file: str, old: str,
                                                          new: str) -> None:
    problem, design, evaluation = case
    replace_in(problem.parent / file, old, new)
    r = run(problem, design, evaluation)
    assert failed_kinds(r) == {"risk"}, [x.to_dict() for x in r.failed()]


def test_a_flipped_latency_coupling_fails_risk(case) -> None:
    """The UAV's latency on the loss of card 2 is 90. An evaluation made
    against a process safety time of 80 counts that loss as dangerous; the
    checker, against the problem's 100, does not. The other way round, the
    checker's process safety time of 80 also fails the latency itself."""
    problem, design, evaluation = case
    constraints = problem.parent / "desConst.xml"
    d = Design.from_json(json.dumps(design))
    replace_in(constraints, 'process_safety_time="100"', 'process_safety_time="80"')
    stale = analyse(load_problem(problem), d, ExactBackend()).to_dict()
    assert stale["risk"]["pfh"] > evaluation["risk"]["pfh"]
    replace_in(constraints, 'process_safety_time="80"', 'process_safety_time="100"')
    r = run(problem, design, stale)
    assert failed_kinds(r) == {"risk"}
    assert [x.subject for x in r.failed()] == ["uav", "design"]
    assert risk_records(r)["uav"].data["late"] == []

    replace_in(constraints, 'process_safety_time="100"', 'process_safety_time="80"')
    r = run(problem, design, evaluation)
    assert failed_kinds(r) == {"latency", "risk"}
    assert risk_records(r)["uav"].data["late"] == ["f2"]


# ---------------------------------------------------------------------------
# What is recorded when
# ---------------------------------------------------------------------------
def test_an_evaluation_without_a_risk_figure_gets_the_checkers(case) -> None:
    problem, design, evaluation = case
    del evaluation["risk"]
    r = run(problem, design, evaluation)
    assert r.ok
    records = risk_records(r)
    assert len(records) == 3
    assert all("not reported in the evaluation file" in x.detail for x in records.values())
    assert r.figures["risk"]["pfh"] == pytest.approx(1.028e-06, rel=1e-3)


def test_a_problem_without_risk_parameters_has_no_risk_record(tmp_path: Path) -> None:
    problem = MODES / "duplex.yaml"
    d = modes_design(load_problem(problem), duplex("cold"), TWO_CORES)
    d_path, e_path, _ = evaluated(problem, d, tmp_path, with_risk=False)
    r = check(problem, d_path, e_path)
    assert r.ok and not r.records_of("risk") and "risk" not in r.figures
    # a reported figure that the checker cannot recompute fails
    doc = json.loads(e_path.read_text())
    doc["risk"] = {"pfh": 1e-7, "mission_time": 87600.0,
                   "applications": {"duplex": {"pfh": 1e-7, "unsafe": 0.00876, "safe": 0.0}}}
    e_path.write_text(json.dumps(doc))
    r = check(problem, d_path, e_path)
    assert [x.kind for x in r.failed()] == ["risk"]
    assert "no <risk> element" in r.failed()[0].detail


def test_without_failure_rates_there_is_no_risk_record(case) -> None:
    problem, design, evaluation = case
    for rate in ('failure_rate="5e-6"', 'failure_rate="5e-7"'):
        replace_in(problem.parent / "platform.xml", rate, "")
    reported = evaluation.pop("risk")
    r = run(problem, design, evaluation)
    assert r.ok and not r.records_of("risk")
    evaluation["risk"] = reported
    r = run(problem, design, evaluation)
    assert [x.kind for x in r.failed()] == ["risk"]
    assert "states no failure_rate" in r.failed()[0].detail


def test_node_units_have_no_risk_record(tmp_path: Path) -> None:
    """The loss of one software channel models a systematic fault, which a
    rate per hour does not describe."""
    problem = copy_problem(RISK, tmp_path / "risk", "chain.yaml")
    replace_in(problem.parent / "safety.xml", 'fault_unit="fcr"', 'fault_unit="node"')
    p = load_problem(problem)
    d = make_design(p, chain_patterns("duplex_standby", "cold"), DUPLEX_BASE, sil=2)
    d_path, e_path, _ = evaluated(problem, d, tmp_path, with_risk=False)
    r = check(problem, d_path, e_path)
    assert r.ok and not r.records_of("risk")


def test_a_static_design_with_a_reported_risk_figure_fails(tmp_path: Path) -> None:
    problem = DATA / "problems" / "rasta_fm_both3.yaml"
    design = ROOT / "tests" / "designs" / "f_both3.design.json"
    doc = Evaluator(ExactBackend()).evaluate(load_problem(problem), Design.load(design)).to_dict()
    e_path = tmp_path / "e.json"
    e_path.write_text(json.dumps(doc))
    assert check(problem, design, e_path).ok
    doc["risk"] = {"pfh": 1e-7, "mission_time": 87600.0,
                   "applications": {"c_rasta": {"pfh": 1e-7, "unsafe": 0.00876, "safe": 0.0}}}
    e_path.write_text(json.dumps(doc))
    r = check(problem, design, e_path)
    assert [x.kind for x in r.failed()] == ["risk"]
    assert "designs with health scenarios only" in r.failed()[0].detail


def test_a_figure_whose_latencies_are_missing_is_not_computed(case) -> None:
    """The UAV has a process safety time: without its latencies (a missing
    scenario blocks the timing) its risk is not computed; the video, which
    has none, still is."""
    problem, design, _ = case
    del design["scenarios"]["post_f3__hi"]
    r = run(problem, design)
    records = risk_records(r)
    assert records["uav"].data["computed"] is False and not records["uav"].ok
    assert records["uav"].data["blocked_by"] == ["scenarios"]
    assert records["video"].ok and records["video"].data["computed"]
    assert records["design"].data["computed"] is False


# ---------------------------------------------------------------------------
# The solution method
# ---------------------------------------------------------------------------
def exp(x: Fraction) -> Decimal:
    return (Decimal(x.numerator) / Decimal(x.denominator)).exp()


def dec(x: Fraction) -> Decimal:
    return Decimal(x.numerator) / Decimal(x.denominator)


def test_uniformisation_meets_closed_forms_within_its_bound() -> None:
    lam, c, mu = Fraction("5e-6"), Fraction("0.9"), Fraction(1, 8)
    t = Fraction(87600)
    with localcontext() as ctx:
        ctx.prec = 80
        # 1oo1 without repair: (1 - c)(1 - e^{-lam t}) unsafe, c(1 - e^{-lam t}) safe
        one = Chain(("nominal", "safe", "unsafe"), {("nominal", "unsafe"): (1 - c) * lam,
                                                     ("nominal", "safe"): c * lam})
        s = solve(one, t)
        gone = 1 - exp(-lam * t)
        assert abs(s.probability["unsafe"] - dec(1 - c) * gone) <= s.bound
        assert abs(s.probability["safe"] - dec(c) * gone) <= s.bound
        # a stiff repairable pair: lam / (lam + mu) (1 - e^{-(lam + mu) t}),
        # over about 11,000 expected repair events
        pair = Chain(("nominal", "safe"), {("nominal", "safe"): lam, ("safe", "nominal"): mu})
        s = solve(pair, t)
        exact = dec(lam / (lam + mu)) * (1 - exp(-(lam + mu) * t))
        assert abs(s.probability["safe"] - exact) <= s.bound
        # proof tests: a latent failure, found at every test; at 10 intervals
        # and 100 h, only the last 100 h count: 1 - e^{-a 100}
        a = Fraction("1e-4")
        latent = Chain(("nominal", "latent"), {("nominal", "latent"): a}, {"latent": "nominal"})
        s = solve(latent, Fraction(87700), Fraction(8760))
        assert abs(s.probability["latent"] - (1 - exp(-a * 100))) <= s.bound
        # a test at the mission time itself is applied
        s = solve(latent, Fraction(87600), Fraction(8760))
        assert s.probability["latent"] == 0 and s.probability["nominal"] == pytest.approx(1)
    assert s.bound < Decimal("1e-30")


# ---------------------------------------------------------------------------
# Random designs
# ---------------------------------------------------------------------------
def with_rates_and_risk(where: Path, path: Path) -> None:
    """The problem of ``random_case`` with failure rates (cards 5e-6, cores
    2e-6 per hour, illustrative), the <risk> of data/risk and process safety
    times (duplex 40, doer/checker 25, illustrative) that some takeovers
    miss."""
    platform = (MODES / "platform.xml").read_text()
    (where / "platform.xml").write_text(
        platform.replace('max_instances="8" monetary="10"',
                         'max_instances="8" monetary="10" failure_rate="5e-6"')
        .replace('<processor model="core"', '<processor model="core" failure_rate="2e-6"'))
    constraints = (MODES / "desConst.xml").read_text()
    (where / "desConst.xml").write_text(
        constraints.replace('period="30"', 'period="30" process_safety_time="40"')
        .replace('fail_safe_period="10"', 'fail_safe_period="10" process_safety_time="25"'))
    replace_in(where / "safety.xml", "</safety>", f"{RISK_ELEMENT}</safety>")
    replace_in(path, f"{MODES}/platform.xml", "platform.xml")
    replace_in(path, f"{MODES}/desConst.xml", "desConst.xml")


def test_random_designs_agree_with_the_evaluator(tmp_path: Path) -> None:
    """Two applications that share cards, random fault units and loss
    reactions: the checker's figures equal the evaluator's."""
    compared = late = nodes = 0
    for seed in range(20):
        where = tmp_path / f"s{seed}"
        where.mkdir()
        path, d = random_case(seed, where)
        with_rates_and_risk(where, path)
        p = load_problem(path)
        node = p.safety.fault_unit == "node"
        d_path, e_path, a = evaluated(path, d, where, with_risk=not node)
        r = check(path, d_path, e_path)
        if node:
            assert not r.records_of("risk")
            nodes += 1
            continue
        records = risk_records(r)
        assert set(records) == {"duplex", "doer_checker", "design"}
        assert all(x.ok for x in records.values()), (seed, [x.to_dict() for x in r.failed()])
        assert_agrees(r, a.risk)
        assert failed_kinds(r) <= {"mode_period", "latency"}, (seed, failed_kinds(r))
        late += sum(bool(records[app].data["late"]) for app in ("duplex", "doer_checker"))
        compared += 1
    assert compared >= 10 and late >= 1 and nodes >= 1, (compared, late, nodes)


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", [RISK / "chain.yaml", CASE / "case_study.yaml"],
                         ids=["risk", "case_study"])
def test_rates_and_risk_parameters_read_alike(path: Path) -> None:
    mine, theirs = read_problem(path), load_problem(path)
    pf = theirs.platform
    assert [None if r is None else float(r) for r in mine.platform.card_rates] == \
        [pf.template(f.template).failure_rate for f in pf.fcrs]
    assert [None if s.core.rate is None else float(s.core.rate) for s in mine.platform.slots] == \
        [s.core_type.failure_rate for s in pf.slots]
    r, q = mine.safety.risk, theirs.safety.risk
    assert (float(r.coverage), float(r.beta), float(r.beta_detected), float(r.mission),
            float(r.repair), float(r.interval)) == \
        (q.coverage, q.beta, q.beta_detected, q.mission_time, q.repair_time, q.proof_test_interval)
    assert [p.failure_mode for p in mine.catalogue] == \
        [p.failure_mode for p in theirs.catalogue.patterns]


def test_the_flat_dialect_gives_each_card_its_processors_rate(tmp_path: Path) -> None:
    path = tmp_path / "flat.xml"
    path.write_text('<platform><processor model="cpu" number="2" failure_rate="1e-6">'
                    '<mode name="default" monetary="1"/></processor>'
                    '<processor model="dsp" number="1"><mode name="default" monetary="1"/>'
                    '</processor></platform>')
    p = read_platform(str(path))
    assert p.card_rates == (Fraction(1, 10**6), Fraction(1, 10**6), None)


@pytest.mark.parametrize("element, message", [
    ('<risk coverage="1.5" beta="0.1" mission_time="1"/>', "out of range"),
    ('<risk coverage="0.9" beta="-0.1" mission_time="1"/>', "out of range"),
    ('<risk coverage="0.9" beta="0.1" mission_time="0"/>', "out of range"),
    ('<risk coverage="0.9" beta="0.1" mission_time="1" repair_time="inf"/>', "not a finite"),
    ('<risk coverage="0.9" beta="0.1"/>', "missing attribute 'mission_time'"),
    ('<risk coverage="x" beta="0.1" mission_time="1"/>', "not a finite"),
    ('<risk coverage="0.9" beta="0.1" mission_time="1"/>'
     '<risk coverage="0.9" beta="0.1" mission_time="1"/>', "a second <risk>"),
])
def test_bad_risk_parameters_are_errors(tmp_path: Path, element: str, message: str) -> None:
    path = tmp_path / "safety.xml"
    path.write_text(f'<safety><default sil="0"/>{element}</safety>')
    with pytest.raises(CheckInputError, match=message):
        read_safety(str(path))


def test_the_risk_parameters_have_their_defaults(tmp_path: Path) -> None:
    path = tmp_path / "safety.xml"
    path.write_text('<safety><risk coverage="0.6" beta="0.1" mission_time="8760"/></safety>')
    r = read_safety(str(path)).risk
    assert (r.coverage, r.beta, r.beta_detected, r.mission, r.repair, r.interval) == \
        (Fraction(3, 5), Fraction(1, 10), Fraction(1, 10), 8760, None, None)


@pytest.mark.parametrize("platform, message", [
    ('<platform><fcr_template name="c" failure_rate="nan"><processor model="p"/></fcr_template>'
     '</platform>', "not a finite"),
    ('<platform><fcr_template name="c" failure_rate="-1e-6"><processor model="p"/>'
     '</fcr_template></platform>', "out of range"),
    ('<platform><processor model="p" failure_rate="1e-6"/><processor model="p" '
     'failure_rate="2e-6"/></platform>', "declared before with other attributes"),
])
def test_bad_failure_rates_are_errors(tmp_path: Path, platform: str, message: str) -> None:
    path = tmp_path / "platform.xml"
    path.write_text(platform)
    with pytest.raises(CheckInputError, match=message):
        read_platform(str(path))


@pytest.mark.parametrize("risk_entry, message", [
    ({"pfh": 1e-7, "applications": {}}, "missing key 'mission_time'"),
    ({"pfh": 1e-7, "mission_time": 1.0, "applications": {}, "x": 1}, "unknown key 'x'"),
    ({"pfh": -1e-7, "mission_time": 1.0, "applications": {}}, "risk.pfh"),
    ({"pfh": 1e-7, "mission_time": 0, "applications": {}}, "risk.mission_time"),
    ({"pfh": 1e-7, "mission_time": 1.0,
      "applications": {"a": {"pfh": 1e-7, "unsafe": 1.5, "safe": 0.0}}}, "unsafe"),
    ({"pfh": 1e-7, "mission_time": 1.0,
      "applications": {"a": {"pfh": 1e-7, "unsafe": 0.1}}}, "missing key 'safe'"),
    ({"pfh": True, "mission_time": 1.0, "applications": {}}, "risk.pfh"),
])
def test_a_malformed_risk_entry_is_a_reading_error(tmp_path: Path, risk_entry: dict,
                                                   message: str) -> None:
    doc = {"format": "safesadf-evaluation", "version": 1, "period": {"a": 1.0}, "memory": [],
           "execution_times": {}, "risk": risk_entry}
    path = tmp_path / "e.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(FileFormatError, match=message):
        read_evaluation(path)


@pytest.mark.parametrize("reference, message", [
    ([45.0], "latency_reference must be an object"),
    ({"a": 0}, r"latency_reference\['a'\]"),
    ({"a": -45.0}, r"latency_reference\['a'\]"),
    ({"a": "45"}, r"latency_reference\['a'\]"),
])
def test_a_malformed_latency_reference_is_a_reading_error(tmp_path: Path, reference: object,
                                                          message: str) -> None:
    doc = {"format": "safesadf-evaluation", "version": 1, "period": {"a": 1.0}, "memory": [],
           "execution_times": {}, "latency_reference": reference}
    path = tmp_path / "e.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(FileFormatError, match=message):
        read_evaluation(path)


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
def test_safesadf_analyse_checks_the_risk_figure(tmp_path: Path, capsys) -> None:
    evaluation, report = tmp_path / "e.json", tmp_path / "r.json"
    status = main(["analyse", str(CASE / "case_study.yaml"), str(CASE / "uav.design.json"),
                   "--check", "--evaluation", str(evaluation), "--json", str(report)])
    out = capsys.readouterr().out
    assert status == 0, out
    assert "checker: pass" in out
    written = json.loads(evaluation.read_text())
    doc = json.loads(report.read_text())
    assert written["risk"] == doc["risk"] == doc["evaluation"]["risk"]
    assert written["risk"]["pfh"] == pytest.approx(1.028e-06, rel=1e-3)
    assert doc["check"]["ok"]


def test_the_checkers_command_prints_its_risk_figure(capsys) -> None:
    from safesadf.check.__main__ import main as check_main
    status = check_main(["--problem", str(CASE / "case_study.yaml"),
                         "--design", str(CASE / "uav.design.json")])
    out = capsys.readouterr().out
    assert status == 0
    assert "risk: PFH 1.02814e-06 per hour over 87600 h (uav 5.38953e-07, video 4.89191e-07)" in out
