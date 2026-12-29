"""The search: NSGA-II over the decoder's genome, result files, ``safesadf search``.

Exit test: on two SafeDSE instances (RASTA under both fault classes on three
core types, and under random hardware faults without isolation), the search
finds SafeDSE's total-cost optimum (3406 and 3349, ``tests/designs/README.md``)
within the documented budget of evaluations in at least 8 of 10 seeds, and the
independent checker accepts every reported design. The budget and the
population are those of docs/design.md#search. ``SAFESADF_SEARCH_SEEDS``
lowers the number of seeds for routine runs (the criterion then becomes 80%
of them, rounded up).

The other tests check the operators, the constraint vector, the cache, the
reproducibility of a seeded run whatever the number of worker processes, the
result files and the command line. Execution times, prices and SILs of the
in-memory problem are illustrative.
"""
from __future__ import annotations

import ast
import csv
import json
import math
import os
from pathlib import Path

import numpy as np
import pytest

from randdesigns import ExactBackend
from safesadf.cli import main
from safesadf.decode import Decoder
from safesadf.design import Violation
from safesadf.evaluate.cost import Costs
from safesadf.evaluate.evaluator import Evaluation
from safesadf.model import Problem, SafetySpec, SdfActor, SdfChannel, SdfGraph, WcetTable
from safesadf.model import load_problem
from safesadf.model.cost import CostModel, CostProfile
from safesadf.model.platform import CoreType, Fcr, FcrTemplate, Mode, Platform, Slot
from safesadf.search import (CONSTRAINTS, BlockCrossover, BlockMutation, DesignDuplicates,
                             SearchProblem, Settings, Worker, crossover_units, non_dominated,
                             run)
from safesadf.search.objectives import constraint_vector

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "safesadf"
PROBLEMS = ROOT / "data" / "problems"

# SafeDSE's total-cost optima, which its verifier accepted (tests/designs/README.md)
OPTIMA = {"rasta_fm_both3": 3406, "rasta_fm_random_hw": 3349}
BUDGET = 30_000
POP = 50
# the operator settings were chosen on seeds 1 to 5 (docs/design.md#reference-runs)
FIRST_SEED = 101
SEEDS = int(os.environ.get("SAFESADF_SEARCH_SEEDS", "10"))
WORKERS = min(8, os.cpu_count() or 1)
SMALL = PROBLEMS / "rasta_mixed.yaml"


# ---------------------------------------------------------------------------
# Exit test
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
@pytest.mark.parametrize("name", OPTIMA)
def test_search_finds_the_safedse_optimum(name: str, tmp_path: Path) -> None:
    best = {}
    for seed in range(FIRST_SEED, FIRST_SEED + SEEDS):
        r = run(PROBLEMS / f"{name}.yaml",
                Settings(evaluations=BUDGET, pop_size=POP, seed=seed, workers=WORKERS),
                out=tmp_path / f"seed-{seed}")
        assert r.evaluations == BUDGET
        assert r.front, f"seed {seed}: no feasible design"
        assert r.checked, f"seed {seed}: a reported design fails the checker"
        best[seed] = r.best("total_cost")
        # nothing is cheaper than a proven optimum
        assert best[seed] >= OPTIMA[name], (seed, best[seed])
    hits = [s for s, b in best.items() if b == OPTIMA[name]]
    print(f"{name}: optimum {OPTIMA[name]} found in {len(hits)} of {SEEDS} seeds; best per "
          f"seed {best}")
    assert len(hits) >= math.ceil(0.8 * SEEDS), best


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def both3() -> Decoder:
    return Decoder(load_problem(PROBLEMS / "rasta_fm_both3.yaml"))


def test_crossover_units_partition_the_genome_and_keep_each_actor_together(both3) -> None:
    layout = both3.layout
    units = crossover_units(layout)
    genes = sorted(k for u in units for k in u)
    assert genes == list(range(layout.size))
    blocks = layout.blocks
    actor_units = units[:len(layout.actors)]
    for actor, unit in zip(layout.actors, actor_units):
        names = {layout.names[k] for k in unit}
        nodes = {f"binding[{n.name}]" for n in layout.nodes if n.owner == actor}
        pattern = {f"pattern[{g.actor}]" for g in layout.patterns if g.actor == actor}
        assert names == nodes | pattern
    rest = units[len(layout.actors):]
    assert all(len(u) == 1 for u in rest)
    assert {u[0] for u in rest} == set(range(blocks["priority"].start, layout.size))


def test_block_crossover_takes_each_unit_from_one_parent(both3) -> None:
    layout = both3.layout
    op = BlockCrossover(layout)
    rng = np.random.default_rng(3)
    X = np.stack([np.zeros((50, layout.size)), np.ones((50, layout.size))])
    Y = op._do(None, X, random_state=rng)
    assert Y.shape == (2, 50, layout.size)
    assert np.array_equal(Y[0] + Y[1], np.ones((50, layout.size)))      # complementary
    for unit in crossover_units(layout):
        part = Y[0][:, unit]
        assert np.all((part == part[:, :1]))                            # one parent per unit
    assert 0.3 < Y[0].mean() < 0.7


def test_block_mutation_per_block(both3) -> None:
    layout = both3.layout
    rng = np.random.default_rng(5)
    X = np.full((4000, layout.size), 0.5)
    none = BlockMutation(layout, {b: 0.0 for b in ("pattern", "binding", "priority", "mode")})
    assert np.array_equal(none._do(None, X, random_state=rng), X)
    op = BlockMutation(layout, {"pattern": 2.0, "binding": 1.0, "priority": 3.0, "mode": 0.5},
                       sigma=0.05, join=0.0)
    Y = op._do(None, X, random_state=rng)
    assert np.all((0 <= Y) & (Y <= 1))
    changed = Y != X
    for block, rate in (("pattern", 2.0), ("binding", 1.0), ("priority", 3.0), ("mode", 0.5)):
        per_offspring = changed[:, layout.blocks[block]].sum(axis=1).mean()
        assert per_offspring == pytest.approx(rate, rel=0.1), block
    pri = layout.blocks["priority"]
    steps = np.abs(Y[:, pri] - X[:, pri])[changed[:, pri]]
    assert steps.max() < 0.5 and steps.mean() == pytest.approx(0.05 * math.sqrt(2 / math.pi),
                                                               rel=0.1)
    with pytest.raises(ValueError):
        BlockMutation(layout, {"genes": 1.0})


def test_join_copies_the_key_of_another_binding_gene(both3) -> None:
    layout = both3.layout
    b = layout.blocks["binding"]
    rng = np.random.default_rng(6)
    X = rng.random((300, layout.size))
    only_binding = {"pattern": 0.0, "binding": float(b.stop - b.start), "priority": 0.0,
                    "mode": 0.0}
    Y = BlockMutation(layout, only_binding, join=1.0)._do(None, X, random_state=rng)
    assert np.array_equal(np.delete(Y, np.s_[b], axis=1), np.delete(X, np.s_[b], axis=1))
    for x, y in zip(X, Y):
        for k in range(b.start, b.stop):
            others = set(np.delete(x[b], k - b.start))
            assert y[k] in others
    Y = BlockMutation(layout, only_binding, join=0.0)._do(None, X, random_state=rng)
    assert not np.isin(Y[:, b], X[:, b]).any()                    # all drawn anew
    # equal keys on equal candidate lists give the same core: the four SIL-1
    # actors of f_both3 (pattern none) share their candidates
    genome = np.full(layout.size, 0.5)
    genome[layout.blocks["pattern"]] = 0.0                         # pattern none everywhere
    decoded = both3.decode(genome)
    binding = decoded.design.binding("nominal")
    sil1 = [n.name for n in layout.nodes if n.required == 1 and n.patterns is None]
    assert len(sil1) == 4 and len({binding[n] for n in sil1}) == 1
    with pytest.raises(ValueError):
        BlockMutation(layout, join=1.5)


def test_duplicates_are_genomes_that_decode_to_the_same_design(both3) -> None:
    layout = both3.layout
    from pymoo.core.population import Population

    def keys(X):
        return [both3.decode(x).design.to_json() for x in X]

    rng = np.random.default_rng(1)
    x = rng.random(layout.size)
    y = x.copy()
    # change the binding key of a node that does not fire: the same design
    chosen = {**layout.fixed, **{g.actor: g.options[min(int(x[k] * len(g.options)),
                                                        len(g.options) - 1)]
                                 for k, g in enumerate(layout.patterns)}}
    choice = {actor: c.pattern for actor, c in chosen.items()}
    inactive = [i for i, n in enumerate(layout.nodes) if not n.active(choice)]
    assert inactive
    k = layout.blocks["binding"].start + inactive[0]
    y[k] = 1.0 - y[k]
    z = rng.random(layout.size)
    kept = DesignDuplicates(keys).do(Population.new("X", np.stack([x, y, z])))
    assert [list(p) for p in kept.get("X")] == [list(x), list(z)]
    kept = DesignDuplicates(keys).do(Population.new("X", np.stack([z])),
                                     Population.new("X", np.stack([x, z])))
    assert len(kept) == 0


def test_non_dominated() -> None:
    pts = [(3, 1), (1, 3), (2, 2), (2, 2), (3, 3), (1, 4), (4, 0.5)]
    assert non_dominated(pts) == [1, 2, 0, 6]
    assert non_dominated([]) == []


# ---------------------------------------------------------------------------
# Constraints, outcomes, cache
# ---------------------------------------------------------------------------
def test_constraint_vector_normalises_the_excess() -> None:
    problem = load_problem(PROBLEMS / "rosvall_sobel.yaml")
    bound = problem.period_bound("a_sobel")
    assert bound is not None
    ev = Evaluation(period={"a_sobel": 1.5 * bound}, groups=(("a_sobel",),),
                    costs=Costs(0, 0, 0, 0, 0), memory={3: (150, 100)},
                    violations=(Violation("period", "a_sobel", 0.5 * bound),
                                Violation("memory", "slot 3", 50)))
    assert constraint_vector(problem, (), ev) == (0.0, 0.0, 0.0, 0.5, 0.5, 0.0, 0.0, 0.0)
    decoder = (Violation("placement", "x", 2.0), Violation("wcet", "y", 1.0),
               Violation("placement", "z", 1.0))
    assert constraint_vector(problem, decoder, None) == (3.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    assert constraint_vector(problem, (Violation("sil", "x", 1.0),), None)[-1] == 1.0
    assert CONSTRAINTS == ("placement", "promotion", "wcet", "period", "memory",
                           "mode_period", "latency", "sil")


def _forbidden_promotion() -> Problem:
    """Two actors of SIL 2 and 0 and one unpartitionable core: every design
    breaks the promotion rule (illustrative values)."""
    ct = CoreType("c", (Mode("m", monetary=10),), max_sil=4, partitionable=False,
                  partition_cost=1)
    card = FcrTemplate("card", 1, 100, ((ct, 1),))
    platform = Platform("p", (card,), (Fcr(0, "card#0", "card", 100),), (Slot(0, ct, 0, 0),),
                        (ct,))
    app = SdfGraph("app", (SdfActor("x", "tx"), SdfActor("y", "ty")),
                   (SdfChannel("xy", "x", "y"),))
    return Problem("t", (app,), platform, WcetTable({("tx", "c", "m"): 3, ("ty", "c", "m"): 2}),
                   safety=SafetySpec(allow_promotion=False, sil={"x": 2, "y": 0}),
                   cost_model=CostModel({"p": CostProfile("p", (100, 110, 200, 400, 800))},
                                        "p", 100, {}))


def test_a_design_with_decoder_violations_is_not_evaluated() -> None:
    w = Worker(_forbidden_promotion(), backend=ExactBackend)
    o = w.outcome([0.5] * w.decoder.layout.size)
    assert not o.evaluated and not o.feasible
    assert o.objectives == (math.inf, math.inf)
    assert o.constraints == (0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    assert o.violations == (Violation("promotion", "app.y", 1.0),)
    with SearchProblem(_forbidden_promotion(), backend=ExactBackend) as sp:
        out = sp.evaluate(np.full((3, sp.n_var), 0.5), return_as_dictionary=True)
        assert np.all(np.isinf(out["F"])) and np.all(out["G"][:, 1] == 1.0)


def test_the_cache_evaluates_each_design_once() -> None:
    with SearchProblem(load_problem(SMALL), backend=ExactBackend) as sp:
        rng = np.random.default_rng(2)
        X = rng.random((6, sp.n_var))
        X[3] = X[0]
        X[4] = X[1]
        X[4, sp.worker.decoder.layout.blocks["priority"]] += 1e-9   # same order, same design
        out = sp.evaluate(X, return_as_dictionary=True)
        assert len(sp.cache) == 4
        assert [e.cached for e in sp.log] == [False, False, False, True, True, False]
        assert np.array_equal(out["F"][3], out["F"][0]) and np.array_equal(out["F"][4], out["F"][1])
        sp.evaluate(X[:2], return_as_dictionary=True)
        assert len(sp.cache) == 4 and [e.cached for e in sp.log[-2:]] == [True, True]
        assert [e.generation for e in sp.log] == [0] * 6 + [1] * 2
        assert out["G"].shape == (6, len(CONSTRAINTS)) and not out["G"].any()
        # the objectives are the evaluator's
        d = sp.log[0].digest
        ev = sp.worker.evaluate(sp.worker.decode(sp.genome[d]))
        assert sp.cache[d].objectives == (ev.costs.total, ev.worst_period)


def test_settings_are_checked() -> None:
    for bad in ({"objectives": ()}, {"objectives": ("speed",)},
                {"objectives": ("period", "period")}, {"pop_size": 1},
                {"evaluations": 50, "pop_size": 100}, {"workers": 0}, {"crossover": 1.5}):
        with pytest.raises(ValueError):
            Settings(**bad)
    with pytest.raises(ValueError):
        SearchProblem(load_problem(SMALL), workers=2)       # pools need the problem file


# ---------------------------------------------------------------------------
# Runs and result files
# ---------------------------------------------------------------------------
def _rows(path: Path) -> list[dict[str, str]]:
    with path.open() as f:
        return list(csv.DictReader(f))


@pytest.mark.sdf3
def test_a_seeded_run_does_not_depend_on_the_number_of_workers(tmp_path: Path) -> None:
    files = []
    for workers in (1, 3):
        out = tmp_path / f"w{workers}"
        r = run(SMALL, Settings(evaluations=400, pop_size=40, seed=7, workers=workers), out)
        assert r.evaluations == 400 and r.checked
        files.append(((out / "evaluations.csv").read_text(), (out / "front.csv").read_text()))
    assert files[0] == files[1]
    other = run(SMALL, Settings(evaluations=400, pop_size=40, seed=8), check=False)
    assert other.front != r.front or other.analysed != r.analysed


@pytest.mark.sdf3
def test_result_files(tmp_path: Path) -> None:
    s = Settings(evaluations=600, pop_size=40, seed=3, workers=2)
    r = run(PROBLEMS / "rasta_fm_both3.yaml", s, tmp_path / "out")
    out = tmp_path / "out"
    assert sorted(p.name for p in out.iterdir()) == ["evaluations.csv", "front", "front.csv",
                                                      "run.json"]
    rows = _rows(out / "evaluations.csv")
    assert [int(e["evaluation"]) for e in rows] == list(range(1, 601))
    assert int(rows[-1]["generation"]) == 600 // 40 - 1
    distinct = {e["digest"] for e in rows}
    assert len(distinct) == r.analysed
    assert sum(e["cached"] == "0" for e in rows) == r.analysed
    # the front is the non-dominated set of the feasible evaluations
    feasible = {}
    for e in rows:
        if e["feasible"] == "1":
            feasible.setdefault((float(e["total_cost"]), float(e["period"])), int(e["evaluation"]))
    pts = sorted(feasible, key=feasible.__getitem__)
    expected = [pts[i] for i in non_dominated(pts)]
    front = _rows(out / "front.csv")
    assert [(float(m["total_cost"]), float(m["period"])) for m in front] == expected
    assert [int(m["evaluation"]) for m in front] == [feasible[p] for p in expected]
    assert all(m["check"] == "ok" for m in front)
    for m in front:
        k = m["rank"]
        assert (out / m["design"]).exists()
        figures = json.loads((out / "front" / f"{k}.evaluation.json").read_text())
        assert figures["costs"]["total"] == float(m["total_cost"])
        report = json.loads((out / "front" / f"{k}.check.json").read_text())
        assert report["ok"] is True
    doc = json.loads((out / "run.json").read_text())
    assert doc["format"] == "safesadf-search-run" and doc["version"] == 1
    assert doc["evaluations"] == 600 and doc["designs_analysed"] == r.analysed
    assert doc["settings"]["seed"] == 3 and doc["settings"]["objectives"] == ["total_cost",
                                                                              "period"]
    assert doc["front"] == len(front) and doc["checked"] == [True] * len(front)
    assert doc["best"]["total_cost"] == r.best("total_cost")
    assert doc["backend"].endswith("Sdf3Backend")
    with pytest.raises(FileExistsError):
        run(SMALL, Settings(evaluations=40, pop_size=20), out)


@pytest.mark.sdf3
def test_other_objectives(tmp_path: Path) -> None:
    r = run(SMALL, Settings(evaluations=200, pop_size=20, objectives=("hardware_cost", "cores",
                                                                      "period")), check=False)
    assert r.front and all(len(m.objectives) == 3 for m in r.front)
    for m in r.front:
        assert m.objectives == (m.figures.costs.hardware, len(m.design.used_slots()),
                                m.figures.worst_period)


@pytest.mark.sdf3
def test_period_bounds_are_constraints() -> None:
    """rosvall_sobel bounds the period; every reported design meets the bound,
    and evaluations that exceed it are infeasible by their relative excess."""
    problem = load_problem(PROBLEMS / "rosvall_sobel.yaml")
    bound = problem.period_bound("a_sobel")
    with SearchProblem(PROBLEMS / "rosvall_sobel.yaml") as sp:
        rng = np.random.default_rng(4)
        sp.evaluate(rng.random((60, sp.n_var)), return_as_dictionary=True)
        period = CONSTRAINTS.index("period")
        for o in sp.cache.values():
            p = o.objectives[1]
            excess = max(0.0, p - bound) / bound if p > bound * (1 + 1e-6) else 0.0
            assert o.constraints[period] == pytest.approx(excess)
    r = run(PROBLEMS / "rosvall_sobel.yaml", Settings(evaluations=300, pop_size=30))
    assert r.front and r.checked
    assert all(m.figures.worst_period <= bound * (1 + 1e-6) for m in r.front)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
def test_command_line(tmp_path: Path, capsys) -> None:
    out = tmp_path / "runs"
    status = main(["search", str(SMALL), "--out", str(out), "--seeds", "1-2",
                   "--evaluations", "100", "--pop-size", "20", "--workers", "2",
                   "--mutation", "binding=2", "--mutation", "mode=0.5"])
    assert status == 0
    printed = capsys.readouterr().out.splitlines()
    assert len(printed) == 2 and printed[0].startswith("seed 1: 100 evaluations")
    assert "pass the checker" in printed[0]
    for k in (1, 2):
        doc = json.loads((out / f"seed-{k}" / "run.json").read_text())
        assert doc["settings"]["seed"] == k
        assert doc["settings"]["mutation"] == {"pattern": 1.0, "binding": 2.0,
                                               "priority": 1.0, "mode": 0.5, "recovery": 1.0}
        assert doc["settings"]["recovery"] == "genes"
    # a second run into the same directory, bad arguments
    assert main(["search", str(SMALL), "--out", str(out / "seed-1"), "--evaluations", "20",
                 "--pop-size", "20", "--quiet"]) == 2
    assert main(["search", str(SMALL), "--out", str(tmp_path / "x"),
                 "--objectives", "speed"]) == 2
    assert main(["search", str(tmp_path / "missing.yaml"), "--out", str(tmp_path / "y")]) == 2
    for bad in (["--seeds", "3-x"], ["--mutation", "genes=1"], ["--mutation", "binding"]):
        with pytest.raises(SystemExit) as e:
            main(["search", str(SMALL), "--out", str(tmp_path / "z"), *bad])
        assert e.value.code == 2


# ---------------------------------------------------------------------------
# Import rule
# ---------------------------------------------------------------------------
def _imported(package: str) -> set[str]:
    found = set()
    for path in (SRC / package).glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                continue
            found.update(n.split(".")[1] for n in names
                         if n.startswith("safesadf.") and n.count(".") >= 1)
    return found


def test_search_sits_on_top() -> None:
    """model <- patterns <- decode, evaluate <- search; search uses the checker
    to re-validate what it reports, and nothing below imports search
    (docs/architecture.md#import-rule)."""
    assert {"decode", "evaluate", "model", "design", "check"} <= _imported("search") <= \
        {"model", "patterns", "decode", "evaluate", "design", "check", "search"}
    for package in ("model", "patterns", "decode", "evaluate", "check"):
        assert "search" not in _imported(package), package
