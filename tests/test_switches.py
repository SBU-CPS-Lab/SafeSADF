"""The switches of the search: constraint handling, algorithm, always-firing
baseline and symmetry reduction, and the quality indicators.

Exit test: a short run of every combination of the switches completes and the
independent checker accepts every design it reports; with ``--symmetry none``
the result files equal those of the default settings.

The other tests check what the switches mean: penalty and repair against the
checker and against bindings computed by hand, the symmetry reduction against
the exhaustive enumeration, the algorithms' reproducibility and the indicators
against hand values. The problems are variants of ``data/tiny``, whose values
are illustrative, and of the SafeDSE problems of ``data/problems``.
"""
from __future__ import annotations

import csv
import itertools
import json
import math
import random
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pytest
import yaml
from pymoo.core.population import Population
from pymoo.core.problem import Problem as PymooProblem

from safesadf.check.checker import Checker
from safesadf.cli import main
from safesadf.decode import Decoder, key_index
from safesadf.decode.layout import CONSTRAINT_HANDLING, SYMMETRY_CHOICES
from safesadf.model import load_problem
from safesadf.search import (ALGORITHMS, Settings, enumerate_designs, hypervolume, igd_plus,
                             read_front, reference_front, run)
from safesadf.search.algorithms import build_algorithm, partitions
from safesadf.search.objectives import digest
from test_recovery import BOUNDED, PROBLEMS as RECOVERING, specification

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DUPLEX = DATA / "tiny" / "duplex.yaml"
STATIC = DATA / "tiny" / "static.yaml"


def variant_of(where: Path, base: Path, **replaced: str) -> Path:
    """The problem file ``base``, its paths made absolute, with other values
    under the keys ``replaced``."""
    where.mkdir(parents=True, exist_ok=True)
    doc = yaml.safe_load(base.read_text())
    for key, value in doc.items():
        if key != "name":
            doc[key] = [str(base.parent / v) for v in value] if isinstance(value, list) \
                else str(base.parent / value)
    doc.update(replaced)
    path = where / "problem.yaml"
    path.write_text(yaml.safe_dump(doc))
    return path


@pytest.fixture(scope="module")
def two_core_cards(tmp_path_factory) -> Path:
    """``data/tiny/duplex.yaml`` on three channel cards of two cores each, so
    that both symmetry reductions merge slots."""
    where = tmp_path_factory.mktemp("cards")
    platform = (DATA / "tiny" / "platform.xml").read_text()
    for old, new in (('name="channel" max_instances="2"', 'name="channel" max_instances="3"'),
                     ('model="core" count="1"', 'model="core" count="2"')):
        assert platform.count(old) == 1
        platform = platform.replace(old, new)
    (where / "platform.xml").write_text(platform)
    return variant_of(where, DUPLEX, platform=str(where / "platform.xml"))


def results(out: Path) -> dict[str, bytes]:
    """The result files of a run that depend on the search alone: the tables,
    the designs and their evaluations."""
    files = [out / "evaluations.csv", out / "front.csv", *out.glob("front/*.design.json"),
             *out.glob("front/*.evaluation.json")]
    return {str(f.relative_to(out)): f.read_bytes() for f in files}


# ---------------------------------------------------------------------------
# Exit test
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
@pytest.mark.parametrize("always_firing", [False, True])
@pytest.mark.parametrize("symmetry", SYMMETRY_CHOICES)
@pytest.mark.parametrize("algorithm", ALGORITHMS)
@pytest.mark.parametrize("handling", CONSTRAINT_HANDLING)
def test_every_combination_of_switches_runs_and_passes_the_checker(
        two_core_cards, tmp_path, handling, algorithm, symmetry, always_firing) -> None:
    settings = Settings(evaluations=120, pop_size=20, seed=3, constraint_handling=handling,
                        algorithm=algorithm, symmetry=symmetry, always_firing=always_firing)
    r = run(two_core_cards, settings, out=tmp_path / "out")
    assert r.evaluations >= 120 and r.front, "no feasible design"
    assert r.checked, "a reported design fails the checker"
    doc = json.loads((tmp_path / "out" / "run.json").read_text())
    assert doc["algorithm"] == ALGORITHMS[algorithm]
    assert {k: doc["settings"][k] for k in ("constraint_handling", "algorithm", "symmetry",
                                            "always_firing")} == \
        {"constraint_handling": handling, "algorithm": algorithm, "symmetry": symmetry,
         "always_firing": always_firing}
    if always_firing:
        assert {m.design.patterns["chain.P"].variant for m in r.front} == {"hot"}


@pytest.mark.sdf3
def test_no_symmetry_reduction_gives_the_files_of_the_defaults(two_core_cards, tmp_path) -> None:
    common = ["search", str(two_core_cards), "--evaluations", "200", "--pop-size", "20",
              "--seeds", "2", "--quiet"]
    assert main([*common, "--out", str(tmp_path / "default")]) == 0
    assert main([*common, "--out", str(tmp_path / "none"), "--symmetry", "none"]) == 0
    assert main([*common, "--out", str(tmp_path / "stated"), "--symmetry", "none",
                 "--algorithm", "nsga2", "--constraint-handling", "decoder"]) == 0
    default = results(tmp_path / "default")
    assert len(default) > 2
    assert results(tmp_path / "none") == default
    assert results(tmp_path / "stated") == default


@pytest.mark.sdf3
@pytest.mark.parametrize("handling", ["repair", "penalty"])
def test_the_other_handlings_recover_too(tmp_path, handling) -> None:
    r = run(DATA / "recovery" / "chain.yaml",
            Settings(evaluations=300, pop_size=20, constraint_handling=handling), out=tmp_path)
    assert r.front and r.checked
    assert any(m.figures.timing.health.moves for m in r.front)


@pytest.mark.sdf3
@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_three_objectives(two_core_cards, algorithm) -> None:
    r = run(two_core_cards, Settings(evaluations=120, pop_size=20, algorithm=algorithm,
                                     objectives=("total_cost", "period", "pfh")))
    assert r.front and r.checked and len(r.front[0].objectives) == 3


# ---------------------------------------------------------------------------
# Reproducibility
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
@pytest.mark.parametrize("algorithm", ALGORITHMS)
def test_a_seeded_run_repeats(two_core_cards, tmp_path, algorithm) -> None:
    # with penalty many designs tie on their violation, which the tournaments
    # decide at random: from the run's generator or not at all reproducibly
    settings = Settings(evaluations=200, pop_size=20, seed=5, algorithm=algorithm,
                        constraint_handling="penalty")
    for name in ("a", "b"):
        run(two_core_cards, settings, out=tmp_path / name, check=False)
    assert results(tmp_path / "a") == results(tmp_path / "b")


@pytest.mark.sdf3
def test_repair_does_not_depend_on_the_workers(two_core_cards, tmp_path) -> None:
    for workers in (1, 3):
        run(two_core_cards, Settings(evaluations=200, pop_size=20, workers=workers,
                                     constraint_handling="repair"),
            out=tmp_path / str(workers), check=False)
    assert results(tmp_path / "1") == results(tmp_path / "3")


# ---------------------------------------------------------------------------
# Penalty and repair
# ---------------------------------------------------------------------------
def judge(job: tuple[str, Path, str, str, bool, int]) -> tuple[list[str], Counter]:
    """Decode random genomes and compare the decoder's verdict with the
    checker's, timing bounds aside; returns what differs and the violations
    seen."""
    name, path, handling, symmetry, always_firing, count = job
    decoder = Decoder(load_problem(path), constraint_handling=handling, symmetry=symmetry,
                      always_firing=always_firing)
    checker = Checker(path)
    wrong: list[str] = []
    seen: Counter = Counter()
    for i in range(count):
        rng = random.Random(f"switches:{name}:{i}")
        x = [rng.random() for _ in range(decoder.layout.size)]
        found = decoder.decode(x)
        seen.update(v.kind for v in found.violations)
        seen["valid"] += not found.violations
        if handling == "repair":
            again = decoder.decode(found.genome)
            if again != found:
                wrong.append(f"genome {i}: the repaired genome gives another result")
            changed = [decoder.layout.names[k].partition("[")[0]
                       for k, (a, b) in enumerate(zip(x, found.genome)) if a != b]
            if set(changed) - {"binding", "recovery"}:
                wrong.append(f"genome {i}: repair changed {changed}")
        else:
            assert found.genome is None
        with tempfile.TemporaryDirectory(prefix="safesadf-test-") as tmp:
            found.design.save(Path(tmp) / "design.json")
            report = checker.check(Path(tmp) / "design.json")
        broken = [r for r in report.failed()
                  if not (r.kind in BOUNDED and r.data.get("computed") is True)]
        if bool(broken) != bool(found.violations):
            wrong.append(f"genome {i}: the decoder finds {found.violations}, the checker "
                         f"{[r.detail for r in broken]}")
    return [f"{name}, {handling}, {symmetry}: {w}" for w in wrong[:3]], seen


@pytest.fixture(scope="module")
def judged_problems(tmp_path_factory) -> dict[str, Path]:
    problems = {"duplex": DUPLEX, "static": STATIC,
                "rasta": DATA / "problems" / "rasta_fm_both3.yaml"}
    for name in ("protected", "case_study", "one_sil"):
        problems[name] = RECOVERING[name](tmp_path_factory.mktemp(name))
    return problems


def test_the_verdicts_of_all_switches_agree_with_the_checker(judged_problems) -> None:
    jobs = [(name, path, handling, symmetry, False, 40)
            for (name, path), handling, symmetry in itertools.product(
                judged_problems.items(), CONSTRAINT_HANDLING, SYMMETRY_CHOICES)]
    jobs += [(name, judged_problems[name], handling, "none", True, 40)
             for name in ("duplex", "case_study") for handling in CONSTRAINT_HANDLING]
    seen: dict[str, Counter] = {h: Counter() for h in CONSTRAINT_HANDLING}
    with ProcessPoolExecutor() as pool:
        for job, (wrong, counts) in zip(jobs, pool.map(judge, jobs)):
            assert not wrong, wrong
            seen[job[2]] += counts
    # penalty meets every kind of broken rule; the others (almost) none
    assert all(seen["penalty"][k] for k in ("placement", "promotion", "wcet", "sil", "valid"))
    for handling in ("decoder", "repair"):
        assert not seen[handling]["sil"]
        assert seen[handling]["valid"] > 10 * sum(
            n for k, n in seen[handling].items() if k != "valid")


def _genome(decoder: Decoder, patterns: dict[str, str], binding: dict[str, int],
            slots: int = 3) -> list[float]:
    """A genome of ``data/tiny`` with the named alleles (``pattern/variant``)
    and the binding genes picking the given ones of ``slots`` slots; every
    other gene is 0.5."""
    layout = decoder.layout
    x = [0.5] * layout.size
    for i, gene in enumerate(layout.patterns):
        options = [f"{c.pattern}/{c.variant}" for c in gene.options]
        x[layout.blocks["pattern"].start + i] = \
            (options.index(patterns[gene.actor]) + 0.5) / len(options)
    nodes = [n.name for n in layout.nodes]
    for node, slot in binding.items():
        x[layout.blocks["binding"].start + nodes.index(node)] = (slot + 0.5) / slots
    return x


def _picked(decoder: Decoder, x) -> dict[str, int]:
    block = decoder.layout.blocks["binding"]
    return {n.name: key_index(x[block.start + i], 3) for i, n in enumerate(decoder.layout.nodes)}


def test_penalty_binds_where_the_gene_points_and_repair_moves_to_the_nearest() -> None:
    # data/tiny: slot 0 on the io card, slots 1 and 2 on two channel cards; the
    # spare and the detector of P need another card than P
    problem = load_problem(DUPLEX)
    penalty = Decoder(problem, constraint_handling="penalty")
    repair = Decoder(problem, constraint_handling="repair")
    nodes = [n.name for n in penalty.layout.nodes]
    spare = next(n for n in nodes if n.startswith("chain.P_c") and "standby" not in n)
    others = [n for n in nodes if n.startswith("chain.P_c") and n != spare]
    assert len(others) == 1
    patterns = {"chain.P": "duplex_standby/hot"}
    for wanted, repaired in ((1, 0), (2, 1), (0, 0)):
        # P, then everything else, on slot `wanted`
        binding = {n: wanted for n in nodes}
        x = _genome(penalty, patterns, binding)
        found = penalty.decode(x)
        assert {n: s for n, s in found.design.binding("nominal").items() if n in binding} \
            == {n: wanted for n in found.design.binding("nominal")}
        assert [(v.kind, v.amount) for v in found.violations] == [("placement", 1.0)] * 2
        fixed = repair.decode(x)
        assert not fixed.violations
        slots = _picked(repair, fixed.genome)
        assert slots["chain.P"] == wanted
        # both nodes that may not share P's card move to the nearest other slot,
        # the lower one when two are as near
        assert slots[spare] == slots[others[0]] == repaired if wanted else \
            slots[spare] == slots[others[0]] == 1
        for name in ("chain.Src", "chain.K"):
            assert slots[name] == wanted
    # a genome that breaks nothing is left as it is
    good = _genome(penalty, patterns, {n: 1 for n in nodes} | {spare: 2, others[0]: 2})
    assert not penalty.decode(good).violations
    assert repair.decode(good).genome == tuple(good)
    assert repair.decode(good).design == penalty.decode(good).design


def test_repair_keeps_the_kind_of_core_that_an_admissible_gene_picks() -> None:
    """With a symmetry reduction, a gene that picks an unused core which is not
    the one offered for its class gets that one, however near a core of another
    class is."""
    problem = load_problem(DATA / "problems" / "rasta_fm_both3.yaml")
    decoder = Decoder(problem, constraint_handling="repair", symmetry="template_type")
    slots = problem.platform.slots
    first = decoder.layout.nodes[0]
    kinds = [s.core_type.model for s in slots]
    last = max(i for i, k in enumerate(kinds) if k == kinds[0])     # of the first type
    assert last > 2 and kinds[last + 1] != kinds[0]
    assert first.required <= slots[last + 1].core_type.max_sil          # both could host it
    x = [0.0] * decoder.layout.size
    x[decoder.layout.blocks["binding"].start] = (last + 0.5) / len(slots)
    found = decoder.decode(x)
    assert found.design.binding("nominal")[first.name] == 0
    assert key_index(found.genome[decoder.layout.blocks["binding"].start], len(slots)) == 0


# ---------------------------------------------------------------------------
# Symmetry reduction
# ---------------------------------------------------------------------------
def test_template_type_reaches_one_design_of_each_class() -> None:
    """The enumeration opens cards and cores in index order, one design per
    renumbering; with one WCET table for both modes, the decoder with
    ``template_type`` gives exactly those, and without reduction all of them."""
    problem = load_problem(DUPLEX)
    canonical = {digest(d) for d in enumerate_designs(problem)}
    every = {digest(d) for d in enumerate_designs(problem, symmetry=False)}
    assert (len(canonical), len(every)) == (600, 1200)
    for symmetry, expected in (("template_type", canonical), ("none", every)):
        decoder = Decoder(problem, symmetry=symmetry)
        rng = random.Random(1)
        seen = {digest(decoder.decode([rng.random() for _ in range(decoder.layout.size)]).design)
                for _ in range(20_000)}
        assert seen == expected, symmetry


@pytest.mark.parametrize("symmetry", SYMMETRY_CHOICES)
def test_interchangeable_cores_are_opened_in_index_order(symmetry) -> None:
    """With every core in its first mode: on a card, a core is used only if
    those of its type before it are; with ``template_type`` the same holds for
    the cards of a template."""
    problem = load_problem(DATA / "problems" / "rasta_fm_both3.yaml")
    decoder = Decoder(problem, symmetry=symmetry)
    platform = problem.platform
    modes = decoder.layout.blocks["mode"]
    skipped_cores = skipped_cards = used_cores = 0
    for i in range(300):
        rng = random.Random(f"order:{i}")
        x = [rng.random() for _ in range(decoder.layout.size)]
        x[modes] = [0.0] * (modes.stop - modes.start)
        used = set(decoder.decode(x).design.cores)
        used_cores += len(used)
        for s in used:
            here = platform.slots[s]
            skipped_cores += any(o.index not in used and o.index < s and o.fcr == here.fcr
                                 and o.core_type.model == here.core_type.model
                                 for o in platform.slots)
        cards = {platform.slots[s].fcr for s in used}
        for c in cards:
            skipped_cards += any(f.index not in cards and f.index < c
                                 and f.template == platform.fcrs[c].template
                                 for f in platform.fcrs)
    assert [f.index for f in platform.fcrs] == list(range(len(platform.fcrs)))
    if symmetry == "none":
        assert skipped_cores and skipped_cards
    else:
        assert not skipped_cores
        assert bool(skipped_cards) == (symmetry == "card_type")
    assert used_cores


# ---------------------------------------------------------------------------
# Always-firing baseline
# ---------------------------------------------------------------------------
def test_the_baseline_keeps_the_variants_without_a_standby_role(tmp_path) -> None:
    problem = load_problem(DATA / "case_study" / "case_study.yaml")
    library = load_problem(DATA / "library" / "chain.yaml")
    # under software faults the recovery block is admissible
    safety = tmp_path / "safety.xml"
    safety.write_text('<safety fault_model="systematic_sw"><default sil="0"/>'
                      '<actor name="P" sil="2"/></safety>')
    software = load_problem(variant_of(tmp_path, DATA / "library" / "chain.yaml",
                                       safety=str(safety)))
    for p in (problem, library, software, load_problem(DUPLEX)):
        every = Decoder(p).layout.alleles()
        forced = Decoder(p, always_firing=True).layout.alleles()
        for actor, options in every.items():
            kept = {(c.pattern, c.variant) for c in forced[actor]}
            # the same patterns, so the same coverage
            assert {c.pattern for c in forced[actor]} == {c.pattern for c in options}
            assert kept == {(c.pattern, c.variant) for c in options
                            if c.variant in ("default", "hot")}
    protected = Decoder(library, always_firing=True).layout.alleles()["chain.P"]
    assert ("duplex_standby", "hot") in {(c.pattern, c.variant) for c in protected}
    protected = Decoder(software, always_firing=True).layout.alleles()["chain.P"]
    names = {(c.pattern, c.variant) for c in protected}
    # its alternate does not run before a fault, and it has no other variant
    assert ("recovery_block", "default") in names


# ---------------------------------------------------------------------------
# Algorithms
# ---------------------------------------------------------------------------
def test_reference_directions() -> None:
    assert partitions(2, 50) == 49                  # 50 directions
    assert partitions(3, 50) == 8                   # 45 directions; 9 would give 55
    assert partitions(3, 2) == 1


def test_sms_emoa_is_not_misled_by_designs_without_objectives() -> None:
    """A design that was not evaluated has infinite objectives. Normalised by
    bounds that include it, every feasible design would map to 0 and the
    survival would drop the first ones, an end of the front among them."""
    class Two(PymooProblem):
        def __init__(self):
            super().__init__(n_var=1, n_obj=2, n_ieq_constr=1, xl=0.0, xu=1.0)

    algorithm = build_algorithm("sms-emoa", 2, 3)
    algorithm.setup(Two(), seed=1, termination=("n_eval", 10))
    F = [(0.0, 10.0), (1.0, 9.0), (5.0, 5.0), (10.0, 0.0), (math.inf, math.inf)]
    pop = Population.new(X=np.zeros((len(F), 1)), F=np.array(F),
                         G=np.array([[0.0]] * 4 + [[1.0]]))
    algorithm.pop = pop[[0, 4]]
    algorithm._advance(infills=pop[[1, 2, 3]])
    kept = {tuple(f) for f in algorithm.pop.get("F")}
    assert len(kept) == 3 and {(0.0, 10.0), (10.0, 0.0)} <= kept


@pytest.mark.parametrize("bad", [dict(algorithm="nsga4"), dict(constraint_handling="modulo"),
                                 dict(symmetry="card"),
                                 dict(algorithm="nsga3", objectives=("period",)),
                                 dict(algorithm="sms-emoa", objectives=("period",))])
def test_settings_are_checked(bad) -> None:
    with pytest.raises(ValueError):
        Settings(**bad)


def test_the_command_line_takes_the_switches(tmp_path, capsys) -> None:
    assert main(["search", str(DUPLEX), "--out", str(tmp_path / "out"), "--algorithm", "nsga3",
                 "--objectives", "period"]) == 2
    assert "two objectives" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["search", str(DUPLEX), "--out", str(tmp_path / "out"), "--symmetry", "cards"])


# ---------------------------------------------------------------------------
# Quality indicators
# ---------------------------------------------------------------------------
def test_indicators_against_hand_values() -> None:
    reference = [(100.0, 30.0), (300.0, 10.0)]          # normalised: (0, 1) and (1, 0)
    # up to (1.1, 1.1): 1.1 x 0.1 for the first point, 0.1 x 1 more for the second
    assert hypervolume(reference, reference) == pytest.approx(0.21)
    assert igd_plus(reference, reference) == 0.0
    one = [(100.0, 30.0)]
    assert hypervolume(one, reference) == pytest.approx(0.11)
    # short of (1, 0) by 1 in the second objective only; the mean over two points
    assert igd_plus(one, reference) == pytest.approx(0.5)
    assert hypervolume([(500.0, 50.0)], reference) == 0.0      # beyond the reference point
    assert hypervolume([], reference) == 0.0
    assert igd_plus([], reference) == math.inf
    with pytest.raises(ValueError):
        hypervolume(one, [])
    # an objective with one value on the reference front is measured relative to it
    assert igd_plus([(7.5, 1.0)], [(5.0, 1.0)]) == pytest.approx(0.5)
    assert reference_front([[(2, 2), (1, 3)], [(1, 2), (3, 1)]]) == ((1, 2), (3, 1))


@pytest.mark.sdf3
def test_the_front_of_a_run_at_a_budget(two_core_cards, tmp_path) -> None:
    r = run(two_core_cards, Settings(evaluations=200, pop_size=20), out=tmp_path, check=False)
    names, front = read_front(tmp_path)
    assert names == ("total_cost", "period")
    assert front == tuple(m.objectives for m in r.front)
    with (tmp_path / "evaluations.csv").open() as f:
        rows = [row for row in csv.DictReader(f) if int(row["evaluation"]) <= 50]
    feasible = [(float(row["total_cost"]), float(row["period"])) for row in rows
                if row["feasible"] == "1"]
    assert read_front(tmp_path, 50)[1] == reference_front([feasible])
    assert hypervolume(read_front(tmp_path, 50)[1], front) <= hypervolume(front, front)
