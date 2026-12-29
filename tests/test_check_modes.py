"""The independent checker of designs with health scenarios
(docs/design.md#independent-checker).

- Designs of ``data/modes`` and ``data/library`` and the case study
  (``data/case_study``) pass, without an evaluation file and with the
  evaluation files of the exact analysis and of SDF3.
- Each class of mutation fails its matching record: a missing scenario or a
  node that changes slot (``scenarios``), a bound node that does not fire
  (``activation``), a wrong execution time (``wcet``), a wrong period of a
  mode or a broken bound of a service (``mode_period``), a wrong latency or
  a missed process safety time (``latency``).
- On random designs of two applications that share cards, with random fault
  units and loss reactions, the checker's composition, exact periods per mode
  and latencies equal those of the tool, and so do the violations.
- One check executes each scenario of a group once, and once more per
  application for its latencies.
- ``safesadf analyse`` reports the case study and its check.

All execution times of ``data/modes`` and ``data/library`` are illustrative;
those of the case study come from Medina et al. (data/case_study/README.md).
"""
from __future__ import annotations

import json
import math
import random
import shutil
from collections import Counter
from fractions import Fraction
from pathlib import Path

import pytest

from randdesigns import ExactBackend
from safesadf.check import maxplus
from safesadf.check.checker import check
from safesadf.cli import main
from safesadf.design import Design
from safesadf.evaluate.analysis import analyse
from safesadf.model import load_problem
from safesadf.patterns.modes import compose
from test_health_scenarios import B, D, DC_TWO_CORES, DOER_CHECKER, TWO_CORES, duplex, \
    make_design
from test_latency import _random_modal_draw

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CASE = DATA / "case_study"
MODES = DATA / "modes"


def evaluated(tmp: Path, problem_path: Path, design: Design, backend=None) -> tuple[Path, Path]:
    """The design file and the evaluation file of ``analyse``."""
    p = load_problem(problem_path)
    d_path, e_path = tmp / "design.json", tmp / "evaluation.json"
    design.save(d_path)
    analyse(p, design, backend or ExactBackend(), with_risk=False).save(e_path)
    return d_path, e_path


def failed_kinds(report) -> set[str]:
    """The kinds of the failed records, leaving out the figures that were not
    computed because another record failed."""
    return {r.kind for r in report.failed() if r.data.get("computed") is not False}


# ---------------------------------------------------------------------------
# Designs that pass
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("variant", ["hot", "warm", "cold"])
def test_duplex_designs_pass(tmp_path: Path, variant: str) -> None:
    p = load_problem(MODES / "duplex.yaml")
    d = make_design(p, duplex(variant), TWO_CORES)
    d_path, e_path = evaluated(tmp_path, MODES / "duplex.yaml", d)
    assert check(MODES / "duplex.yaml", d_path).ok
    r = check(MODES / "duplex.yaml", d_path, e_path)
    assert r.ok, [x.to_dict() for x in r.failed()]
    assert {x.subject for x in r.records_of("scenarios")} == {"design"}
    want = {"hot": {"nominal": 14, "post_f0": 14},
            "warm": {"nominal": 14, "takeover_f0": 29, "post_f0": 14},
            "cold": {"nominal": 14, "takeover_f0": 29, "post_f0": 14}}[variant]
    assert r.figures["mode_periods"]["duplex"] == want
    assert r.figures["latency"]["duplex"] == {"f0": 14 if variant == "hot" else 43}


def test_the_doer_checker_passes(tmp_path: Path) -> None:
    p = load_problem(MODES / "doer_checker.yaml")
    d = make_design(p, DOER_CHECKER, DC_TWO_CORES)
    d_path, e_path = evaluated(tmp_path, MODES / "doer_checker.yaml", d)
    r = check(MODES / "doer_checker.yaml", d_path, e_path)
    assert r.ok, [x.to_dict() for x in r.failed()]
    assert r.figures["mode_periods"]["doer_checker"] == {"nominal": 15, "post_f0": 5}
    assert r.figures["latency"]["doer_checker"] == {"f0": 20}


@pytest.mark.parametrize("pattern", ["duplex_standby", "doer_checker_failsafe",
                                     "tmr_two_of_three", "recovery_block",
                                     "dual_two_of_two_standby", "degraded_fallback"])
def test_library_designs_pass(tmp_path: Path, pattern: str) -> None:
    from test_library import CLAIMS, LIBRARY, build
    from safesadf.model.catalogue import load_catalogue
    variants = [v.id for v in load_catalogue(DATA / "patterns_modes.yaml")
                .pattern(pattern).all_variants]
    for variant in variants:
        b = build(pattern, variant, "cards")
        sil, faults = CLAIMS[pattern]
        problem = tmp_path / f"{pattern}_{variant}"
        problem.mkdir()
        for f in LIBRARY.iterdir():
            shutil.copy(f, problem / f.name)
        (problem / "safety.xml").write_text(
            f'<safety fault_model="{faults}" fault_unit="fcr"><default sil="0"/>'
            f'<actor name="P" sil="{sil}"/></safety>')
        text = (problem / "chain.yaml").read_text().replace("../", f"{DATA}/")
        (problem / "chain.yaml").write_text(text)
        d_path, e_path = evaluated(problem, problem / "chain.yaml", b.design)
        r = check(problem / "chain.yaml", d_path, e_path)
        assert r.ok, (pattern, variant, [x.to_dict() for x in r.failed()])


def test_the_case_study_passes(tmp_path: Path) -> None:
    d = Design.load(CASE / "uav.design.json")
    d_path, e_path = evaluated(tmp_path, CASE / "case_study.yaml", d)
    r = check(CASE / "case_study.yaml", d_path, e_path)
    assert r.ok, [x.to_dict() for x in r.failed()]
    assert check(CASE / "case_study.yaml", CASE / "uav.design.json").ok
    # every mode of the UAV keeps Medina's 50 ms; Log and Shar on card 2 are
    # dropped there, which loses the output of LO iterations
    assert r.figures["mode_periods"]["uav"] == {"nominal": 45, "post_f1": 45, "post_f2": 45,
                                               "post_f3": 45}
    assert r.figures["latency"]["uav"] == {"f1": 45, "f2": 90, "f3": 45}
    services = {x.data["mode"]: x.data["services"]["uav"]["service"]
                for x in r.records_of("mode_period") if "uav" in x.data["services"]}
    assert services == {"nominal": "nominal", "post_f1": "operational",
                        "post_f2": "degraded", "post_f3": "operational"}
    scenarios = r.records_of("scenarios")[0].data["composed"]
    assert len(scenarios) == 10 and "post_f0__hi" in scenarios


def test_a_check_executes_each_scenario_once(monkeypatch) -> None:
    executed: list[tuple] = []
    iteration = maxplus._iteration

    def counted(name, actors, channels, output=None):
        observed = frozenset(c.src for c in channels if c.dst == output)
        executed.append((name, frozenset(actors), output, observed))
        return iteration(name, actors, channels, output)

    monkeypatch.setattr(maxplus, "_iteration", counted)
    for _ in range(2):                  # nothing is kept for the next check
        executed.clear()
        assert check(CASE / "case_study.yaml", CASE / "uav.design.json").ok
        assert {x[0] for x in executed} >= {"nominal__hi", "post_f3__lo"}
        # the closing scenario has no output, so it is the same for both applications
        assert {x[0]: n for x, n in Counter(executed).items() if n > 1} == {"end": 2}


@pytest.mark.sdf3
def test_the_case_study_passes_with_sdf3_figures(tmp_path: Path, sdf3_backend) -> None:
    d = Design.load(CASE / "uav.design.json")
    d_path, e_path = evaluated(tmp_path, CASE / "case_study.yaml", d, sdf3_backend)
    r = check(CASE / "case_study.yaml", d_path, e_path)
    assert r.ok, [x.to_dict() for x in r.failed()]


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------
@pytest.fixture()
def case(tmp_path: Path) -> tuple[Path, dict, dict]:
    """A copy of the case study, its design and its exact evaluation as data."""
    work = tmp_path / "case"
    shutil.copytree(CASE, work)
    for f in ("case_study.yaml",):
        (work / f).write_text((work / f).read_text().replace("../", f"{DATA}/"))
    d = Design.load(work / "uav.design.json")
    p = load_problem(work / "case_study.yaml")
    doc = analyse(p, d, ExactBackend(), with_risk=False).to_dict()
    return work, json.loads(d.to_json()), doc


def run(work: Path, design: dict, evaluation: dict | None = None):
    (work / "d.json").write_text(json.dumps(design))
    if evaluation is None:
        return check(work / "case_study.yaml", work / "d.json")
    (work / "e.json").write_text(json.dumps(evaluation))
    return check(work / "case_study.yaml", work / "d.json", work / "e.json")


def test_the_unchanged_copy_passes(case) -> None:
    work, design, evaluation = case
    assert run(work, design, evaluation).ok


def test_a_missing_scenario_fails_scenarios(case) -> None:
    work, design, _ = case
    del design["scenarios"]["post_f3__hi"]
    assert failed_kinds(run(work, design)) == {"scenarios"}


def test_a_node_that_changes_slot_fails_scenarios(case) -> None:
    work, design, _ = case
    orders = design["scenarios"]["post_f1__lo"]
    src = next(o for o in orders if "uav.Log" in o["order"])
    dst = next(o for o in orders if o is not src)
    src["order"].remove("uav.Log")
    dst["order"].append("uav.Log")
    assert "scenarios" in failed_kinds(run(work, design))


def test_a_bound_node_that_does_not_fire_fails_activation(case) -> None:
    work, design, _ = case
    orders = design["scenarios"]["nominal__hi"]
    next(o for o in orders if o["slot"] == 2)["order"].append("uav.Log")
    assert "activation" in failed_kinds(run(work, design))


def test_a_wrong_time_fails_wcet(case) -> None:
    work, design, evaluation = case
    evaluation["execution_times"]["nominal__hi"]["uav.Nav"] = 10
    assert failed_kinds(run(work, design, evaluation)) == {"wcet"}


def test_a_wrong_mode_period_fails_mode_period(case) -> None:
    work, design, evaluation = case
    evaluation["mode_periods"]["uav"]["post_f2"] = 40.0
    assert failed_kinds(run(work, design, evaluation)) == {"mode_period"}


def test_a_wrong_latency_fails_latency(case) -> None:
    work, design, evaluation = case
    evaluation["latency"]["uav"]["f2"] = 45.0
    assert failed_kinds(run(work, design, evaluation)) == {"latency"}


def test_the_evaluation_states_the_reference_of_its_latencies(case) -> None:
    _, _, evaluation = case
    assert evaluation["latency_reference"] == {"uav": pytest.approx(45, rel=1e-11),
                                               "video": pytest.approx(45, rel=1e-11)}


# SDF3's period of 45 can read 45.00005 (six digits); raised by the back end's
# 1e-5 it gives a reference 1.1e-5 above the exact period. A latency measured
# against it carries the excess twice (docs/design.md#independent-checker).
REFERENCE = 45 * (1 + 1.1e-5)


def test_a_latency_that_carries_the_reference_twice_passes(case) -> None:
    work, design, evaluation = case
    evaluation["latency_reference"]["uav"] = REFERENCE
    # beyond the six-digit term alone (2e-5 * 45 = 0.0009), within the sum
    evaluation["latency"]["uav"]["f1"] = 45 + 2 * (REFERENCE - 45) + 0.0005
    assert run(work, design, evaluation).ok


def test_a_latency_beyond_twice_the_reference_fails_latency(case) -> None:
    work, design, evaluation = case
    evaluation["latency_reference"]["uav"] = REFERENCE
    evaluation["latency"]["uav"]["f1"] = 45 + 2 * (REFERENCE - 45) + 2e-5 * 45 + 1e-4
    r = run(work, design, evaluation)
    assert failed_kinds(r) == {"latency"}
    assert [x.subject for x in r.failed()] == ["uav on loss of f1"]


def test_a_reference_off_the_nominal_period_fails_latency(case) -> None:
    work, design, evaluation = case
    evaluation["latency_reference"]["uav"] = 45.01
    r = run(work, design, evaluation)
    assert failed_kinds(r) == {"latency"}
    assert {x.subject for x in r.failed()} == {f"uav on loss of {u}" for u in ("f1", "f2", "f3")}
    assert "against the period 45.01" in r.failed()[0].detail


def test_without_a_reference_the_largest_allowed_one_counts(case) -> None:
    # 2 * ((1 + 1e-5)^2 - 1) * 45 + 2e-5 * 45 = 0.0027
    work, design, evaluation = case
    del evaluation["latency_reference"]
    evaluation["latency"]["uav"]["f1"] = 45.0025
    assert run(work, design, evaluation).ok
    evaluation["latency"]["uav"]["f1"] = 45.003
    assert failed_kinds(run(work, design, evaluation)) == {"latency"}


def test_a_missed_process_safety_time_fails_latency(case) -> None:
    work, design, _ = case
    path = work / "desConst.xml"
    path.write_text(path.read_text().replace('process_safety_time="100"',
                                             'process_safety_time="60"'))
    r = run(work, design)
    assert failed_kinds(r) == {"latency"}
    assert [x.subject for x in r.failed()] == ["uav on loss of f2"]


def test_a_broken_degraded_bound_fails_mode_period(case) -> None:
    work, design, _ = case
    path = work / "desConst.xml"
    path.write_text(path.read_text().replace('period="50" process', 'period="50" '
                                             'degraded_period="40" process'))
    r = run(work, design)
    assert failed_kinds(r) == {"mode_period"}
    assert [x.data["mode"] for x in r.failed()] == ["post_f2"]


def test_an_unknown_variant_fails_pattern(case) -> None:
    work, design, _ = case
    design["patterns"]["uav.Stab"]["variant"] = "hot"
    assert "pattern" in failed_kinds(run(work, design))


# ---------------------------------------------------------------------------
# Random designs
# ---------------------------------------------------------------------------
def write_two_applications(where: Path, safety) -> Path:
    loss = "".join(f'<actor name="{a}" loss="{v}"/>' for a, v in sorted(safety.loss.items()))
    (where / "safety.xml").write_text(
        f'<safety fault_model="random_hw" fault_unit="{safety.fault_unit}">'
        f'<default sil="0"/><actor name="P" sil="2"/><actor name="Ctl" sil="2"/>{loss}'
        f'</safety>')
    (where / "two.yaml").write_text(
        f"name: two\napplications: [{MODES}/duplex.sdf.xml, {MODES}/doer_checker.sdf.xml]\n"
        f"platform: {MODES}/platform.xml\nwcet: {MODES}/WCETs.xml\n"
        f"constraints: {MODES}/desConst.xml\nsafety: safety.xml\n"
        f"patterns: {DATA}/patterns_modes.yaml\ncost_model: {DATA}/cost_model.xml\n")
    return where / "two.yaml"


def random_case(seed: int, where: Path) -> tuple[Path, Design] | None:
    rng = random.Random(seed)
    while True:
        p_mem, patterns, base = _random_modal_draw(rng)
        path = write_two_applications(where, p_mem.safety)
        p = load_problem(path)
        health = compose(p, patterns, {n: s for s, o in base.items() for n in o})
        fired = set().union(*(health.firing_copies(s) for s in health.names))
        if fired == {n for o in base.values() for n in o}:
            return path, make_design(p, patterns, base)


def test_random_designs_agree_with_the_tool(tmp_path: Path) -> None:
    compared = violated = 0
    for seed in range(30):
        where = tmp_path / f"s{seed}"
        where.mkdir()
        path, d = random_case(seed, where)
        p = load_problem(path)
        a = analyse(p, d, ExactBackend(), with_risk=False)
        d_path, e_path = where / "d.json", where / "e.json"
        d.save(d_path)
        a.save(e_path)
        r = check(path, d_path, e_path)
        t = a.timing
        composed = r.records_of("scenarios")[0].data["composed"]
        assert sorted(composed) == sorted(t.health.names), seed
        for app in ("duplex", "doer_checker"):
            if app in r.figures["period"]:
                assert float(r.figures["period"][app]) == pytest.approx(t.period(app), rel=1e-9)
            assert {k: float(v) for k, v in r.figures["mode_periods"].get(app, {}).items()} == \
                pytest.approx(t.mode_periods(app), rel=1e-9), (seed, app)
            assert {k: float(v) for k, v in r.figures["latency"].get(app, {}).items()} == \
                pytest.approx(t.latency(app), rel=1e-9), (seed, app)
            compared += 1
        # the checker fails exactly the bounds that the tool reports as broken
        assert failed_kinds(r) <= {"mode_period", "latency"}, (seed, failed_kinds(r))
        tool = {(v.kind == "latency", v.subject.split(" in ")[-1] if v.kind != "period"
                 else "nominal") for v in a.violations}
        mine = {(x.kind == "latency", x.data["mode"] if x.kind == "mode_period" else x.subject)
                for x in r.failed()}
        tool_modes = {m for is_lat, m in tool if not is_lat}
        mine_modes = {m for is_lat, m in mine if not is_lat}
        assert tool_modes == mine_modes, seed
        violated += bool(a.violations)
    assert compared == 60 and violated >= 1


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------
def test_safesadf_analyse_reports_the_case_study(tmp_path: Path, capsys) -> None:
    evaluation, report = tmp_path / "e.json", tmp_path / "r.json"
    status = main(["analyse", str(CASE / "case_study.yaml"), str(CASE / "uav.design.json"),
                   "--check", "--evaluation", str(evaluation), "--json", str(report)])
    out = capsys.readouterr().out
    assert status == 0, out
    assert "application uav: guaranteed period 45" in out
    assert "post_f2" in out and "degraded" in out and "checker: pass" in out
    doc = json.loads(report.read_text())
    assert doc["check"]["ok"] and doc["violations"] == []
    assert math.isclose(doc["risk"]["pfh"], sum(x["pfh"] for x in
                                                doc["risk"]["applications"].values()))
    assert json.loads(evaluation.read_text())["latency"]["uav"].keys() == {"f1", "f2", "f3"}


def test_safesadf_analyse_exit_status(tmp_path: Path, capsys) -> None:
    assert main(["analyse", str(tmp_path / "missing.yaml"), str(CASE / "uav.design.json")]) == 2
    work = tmp_path / "case"
    shutil.copytree(CASE, work)
    (work / "case_study.yaml").write_text(
        (work / "case_study.yaml").read_text().replace("../", f"{DATA}/"))
    path = work / "desConst.xml"
    path.write_text(path.read_text().replace('process_safety_time="100"',
                                             'process_safety_time="60"'))
    assert main(["analyse", str(work / "case_study.yaml"), str(work / "uav.design.json"),
                 "--no-risk"]) == 1
    assert "latency uav on loss of f2" in capsys.readouterr().out
