"""Static evaluation against SafeDSE's verified total-cost optima.

Three designs that SafeDSE found optimal for total cost, and that its
independent verifier accepted, are pinned in ``tests/designs/``
(``tests/designs/README.md``). Evaluated by SafeSADF they must reproduce
SafeDSE's period and every cost term. SafeDSE's period is an integer variable,
the least integer at or above the maximum cycle mean; SafeSADF's exact period
must round up to it, and SDF3's must agree with the exact one within its six
digits.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from randmodels import to_plain
from safedse_designs import convert
from safesadf.check import maxplus as mp
from safesadf.design import Design
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model.problem import load_problem

ROOT = Path(__file__).resolve().parent.parent
DESIGNS = ROOT / "tests" / "designs"
PROBLEMS = ROOT / "data" / "problems"
SAFEDSE = os.environ.get("SAFEDSE")


@dataclass(frozen=True)
class Reference:
    """SafeDSE's reported figures (``out/<instance>.sol.json``)."""
    problem: str
    mu: int
    hw_cost: int
    dev_cost: int
    partition_total: int
    pattern_cost: int
    total_cost: int
    promotion_cost: int


OPTIMA = {
    "f_both3": Reference("rasta_fm_both3", 1130, 426, 2974, 0, 6, 3406, 0),
    "f_random_hw": Reference("rasta_fm_random_hw", 1079, 369, 2974, 0, 6, 3349, 0),
    "v_nvp": Reference("rasta_nvp", 1185, 624, 5046, 0, 10, 5680, 0),
}


class _NoAnalysis:
    """A back end for tests that only build models."""
    rel_tol = 0.0

    def throughput(self, model):
        raise AssertionError("no analysis expected")


def _load(name: str):
    ref = OPTIMA[name]
    problem = load_problem(PROBLEMS / f"{ref.problem}.yaml")
    return ref, problem, Design.load(DESIGNS / f"{name}.design.json")


@pytest.mark.parametrize("name", sorted(OPTIMA))
def test_exact_period_rounds_up_to_safedse(name: str) -> None:
    ref, problem, design = _load(name)
    groups = Evaluator(_NoAnalysis()).models(problem, design)
    assert [g.applications for g in groups] == [("c_rasta",)]
    period = mp.guaranteed_period(to_plain(groups[0].model))
    assert math.ceil(period) == ref.mu


@pytest.mark.sdf3
@pytest.mark.parametrize("name", sorted(OPTIMA))
def test_evaluation_reproduces_safedse(evaluator: Evaluator, name: str) -> None:
    ref, problem, design = _load(name)
    e = evaluator.evaluate(problem, design)
    exact = mp.guaranteed_period(to_plain(evaluator.models(problem, design)[0].model))

    assert e.groups == (("c_rasta",),)
    assert math.isclose(e.period["c_rasta"], exact, rel_tol=evaluator.rel_tol)
    assert math.ceil(exact) == ref.mu
    c = e.costs
    assert (c.hardware, c.development, c.partitioning, c.patterns, c.total, c.promotion) == \
        (ref.hw_cost, ref.dev_cost, ref.partition_total, ref.pattern_cost, ref.total_cost,
         ref.promotion_cost)
    assert e.objectives == (ref.total_cost, e.period["c_rasta"])
    assert e.violations == ()
    assert e.feasible


@pytest.mark.parametrize("name", sorted(OPTIMA))
def test_pinned_design_names_its_problem(name: str) -> None:
    ref, problem, design = _load(name)
    assert design.problem == problem.name == ref.problem


@pytest.mark.skipif(not SAFEDSE, reason="SAFEDSE does not point to a SafeDSE checkout")
@pytest.mark.parametrize("name", sorted(OPTIMA))
def test_pinned_design_equals_safedse_solution(name: str) -> None:
    """The pinned file is the conversion of SafeDSE's instance and solution."""
    ref, problem, design = _load(name)
    out = Path(SAFEDSE) / "out"
    again = convert(out / f"{name}.dzn", out / f"{name}.sol.json", problem, problem.name)
    assert again.to_json() == design.to_json()


@pytest.mark.skipif(not SAFEDSE, reason="SAFEDSE does not point to a SafeDSE checkout")
@pytest.mark.parametrize("name", sorted(OPTIMA))
def test_reference_figures_equal_safedse_solution(name: str) -> None:
    """The pinned figures are those of SafeDSE's solution file."""
    import json
    sol = json.loads((Path(SAFEDSE) / "out" / f"{name}.sol.json").read_text())
    ref = OPTIMA[name]
    assert sol["mu_worst"] == ref.mu
    for key in ("hw_cost", "dev_cost", "partition_total", "pattern_cost", "total_cost",
                "promotion_cost"):
        assert sol[key] == getattr(ref, key), key
