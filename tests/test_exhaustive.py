"""Variants as alleles, health scenarios in the search, the cache of analysis
results and the exhaustive reference (docs/design.md#exhaustive-reference).

Exit test: on a tiny problem whose designs have health scenarios
(``data/tiny/duplex.yaml``) and on a static one (``data/tiny/static.yaml``) the
search front equals the front over every design, for (total_cost, period) and,
with health scenarios, for (total_cost, period, pfh); the cache of analysis
results changes nothing; the independent checker accepts every reported
design, its risk figure included.

The enumeration itself is checked against the decoder: genomes drawn at random
reach every enumerated design and no other. All values of ``data/tiny`` are
illustrative.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from randdesigns import ExactBackend
from safesadf.check.checker import check
from safesadf.cli import main
from safesadf.decode import Decoder
from safesadf.decode.decoder import Decoded
from safesadf.design import CoreConfig, Design, DesignError, DesignMismatch, PatternChoice
from safesadf.evaluate.analysis import analyse
from safesadf.evaluate.backend import ScenarioSequence
from safesadf.evaluate.cache import CachingBackend, canonical
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model import InputError, load_problem
from safesadf.model.fsmsadf import Channel, FsmSadf, Scenario, State
from safesadf.patterns.modes import health_model
from safesadf.search import (CONSTRAINTS, LimitExceeded, Settings, Worker, enumerate_designs,
                             exhaustive, run)
from safesadf.search.objectives import digest

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DUPLEX = DATA / "tiny" / "duplex.yaml"
STATIC = DATA / "tiny" / "static.yaml"
WORKERS = min(8, os.cpu_count() or 1)
COST = ("total_cost", "period")
RISK = ("total_cost", "period", "pfh")
BUDGET, POP, SEEDS = 3000, 50, (1, 2)


@pytest.fixture(scope="module")
def duplex() -> Decoder:
    return Decoder(load_problem(DUPLEX))


@pytest.fixture(scope="module")
def everything(tmp_path_factory):
    """Every design of the duplex problem, evaluated and checked."""
    return exhaustive(DUPLEX, RISK, tmp_path_factory.mktemp("all") / "out", keep="all",
                      workers=WORKERS)


def tiny_copy(where: Path, *edits: tuple[str, str, str]) -> Path:
    """A copy of the data with (file, old, new) replacements; its duplex problem."""
    shutil.copytree(DATA, where / "data")
    for file, old, new in edits:
        f = where / "data" / file
        text = f.read_text()
        assert old in text, (file, old)
        f.write_text(text.replace(old, new))
    return where / "data" / "tiny" / "duplex.yaml"


# ---------------------------------------------------------------------------
# Exit test
# ---------------------------------------------------------------------------
@pytest.mark.sdf3
@pytest.mark.parametrize("path, objectives, size", [
    (DUPLEX, COST, 4), (DUPLEX, RISK, 9), (STATIC, COST, 1),
    (STATIC, ("hardware_cost", "development_cost", "period"), None)])
def test_the_search_front_is_the_exhaustive_front(path: Path, objectives: tuple[str, ...],
                                                  size: int | None, tmp_path: Path) -> None:
    exact = exhaustive(path, objectives, workers=WORKERS)
    assert exact.members and exact.checked
    assert size is None or len(exact.front) == size
    for seed in SEEDS:
        out = tmp_path / f"seed-{seed}"
        r = run(path, Settings(evaluations=BUDGET, pop_size=POP, seed=seed,
                               objectives=objectives, workers=WORKERS), out)
        assert tuple(m.objectives for m in r.front) == exact.front
        assert r.checked
        if path == DUPLEX:
            latencies = 0                   # a front design may survive no fault
            for m in r.front:               # the checker recomputed the risk figure
                log = json.loads((out / "front" / f"{m.rank}.check.json").read_text())
                kinds = Counter(c["kind"] for c in log["checks"] if c["ok"])
                assert kinds["risk"] == 2 and kinds["mode_period"]
                latencies += kinds["latency"]
            assert latencies


@pytest.mark.sdf3
def test_the_cache_does_not_change_results(everything, tmp_path: Path) -> None:
    plain = exhaustive(DUPLEX, RISK, keep="all", workers=WORKERS, check=False,
                       analysis_cache=False)
    assert [(m.digest, m.outcome) for m in plain.members] == \
        [(m.digest, m.outcome) for m in everything.members]
    texts = []
    for cached, workers in ((True, 1), (True, WORKERS), (False, WORKERS)):
        out = tmp_path / f"{cached}-{workers}"
        run(DUPLEX, Settings(evaluations=300, pop_size=30, seed=3, objectives=RISK,
                             workers=workers, analysis_cache=cached), out)
        texts.append([(out / f).read_text() for f in ("evaluations.csv", "front.csv")]
                     + [f.read_text() for f in sorted(out.glob("front/*.evaluation.json"))])
    assert texts[0] == texts[1] == texts[2]


@pytest.mark.sdf3
def test_the_checker_judges_every_design_as_the_search_does(everything) -> None:
    assert (everything.designs, everything.feasible) == (600, 500)
    assert Counter((m.outcome.feasible, m.check_ok) for m in everything.members) == \
        {(True, True): 500, (False, False): 100}
    late = [m for m in everything.members if not m.outcome.feasible]
    k = CONSTRAINTS.index("latency")
    for m in late:
        assert {v.kind for v in m.outcome.violations} == {"latency"}
        worst = sum(max(0.0, v - 50) for v in m.figures.timing.latency("chain").values())
        assert m.outcome.constraints[k] == pytest.approx(worst / 50)
    assert any(m.design.idle for m in everything.members)


# ---------------------------------------------------------------------------
# The enumeration and its result files
# ---------------------------------------------------------------------------
def test_genomes_reach_every_enumerated_design_and_no_other(duplex: Decoder) -> None:
    designs = [digest(d) for d in enumerate_designs(duplex, symmetry=False)]
    assert len(designs) == len(set(designs)) == 1200
    reached = set()
    for genome in np.random.default_rng(1).random((20_000, duplex.layout.size)):
        decoded = duplex.decode(genome)
        assert decoded.violations == ()
        reached.add(digest(decoded.design))
    assert reached == set(designs)


def test_random_static_designs_are_enumerated() -> None:
    decoder = Decoder(load_problem(STATIC))
    designs = {digest(d) for d in enumerate_designs(decoder, symmetry=False)}
    assert len(designs) == 2760
    for genome in np.random.default_rng(2).random((3000, decoder.layout.size)):
        decoded = decoder.decode(genome)
        assert decoded.violations or digest(decoded.design) in designs


@pytest.mark.parametrize("path, classes", [(DUPLEX, 600), (STATIC, 1380)])
def test_symmetry_keeps_one_design_per_renumbering(path: Path, classes: int) -> None:
    """The channel cards 1 and 2 are interchangeable: exchanging them maps the
    enumerated designs onto the ones left out."""
    decoder = Decoder(load_problem(path))
    swap = {0: 0, 1: 2, 2: 1}

    def swapped(d: Design) -> Design:
        return Design(d.patterns, {swap[s]: c for s, c in d.cores.items()},
                      {n: {swap[s]: o for s, o in per.items()} for n, per in d.scenarios.items()},
                      problem=d.problem, idle={swap[s]: n for s, n in d.idle.items()})

    def shape(d: Design) -> str:
        """The design without the names of its health scenarios, which carry
        card numbers."""
        doc = d.to_dict()
        doc["scenarios"] = sorted(map(repr, doc["scenarios"].values()))
        return repr(doc)

    kept = list(enumerate_designs(decoder))
    every = {shape(d) for d in enumerate_designs(decoder, symmetry=False)}
    assert len(kept) == classes
    assert {shape(d) for d in kept} | {shape(swapped(d)) for d in kept} == every


def test_the_enumeration_is_bounded(tmp_path: Path) -> None:
    with pytest.raises(LimitExceeded, match="more than 100 designs"):
        exhaustive(DUPLEX, limit=100, backend=ExactBackend)
    with pytest.raises(ValueError, match="keep"):
        exhaustive(DUPLEX, keep="some")
    (tmp_path / "x").write_text("")
    with pytest.raises(FileExistsError):
        exhaustive(DUPLEX, out=tmp_path)


@pytest.mark.sdf3
def test_result_files_are_stable(everything, tmp_path: Path) -> None:
    texts = []
    for workers in (1, WORKERS):
        out = tmp_path / str(workers)
        r = exhaustive(DUPLEX, COST, out, workers=workers)
        files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
        assert files == sorted(["designs.csv", "exhaustive.json"] + [
            f"designs/{m.rank}.{k}.json" for m in r.members
            for k in ("design", "evaluation", "check")])
        texts.append([(out / f).read_text() for f in files if not f.endswith("check.json")])
    assert texts[0] == texts[1]
    doc = json.loads((out / "exhaustive.json").read_text())
    assert doc["designs"] == 600 and doc["feasible"] == 500 and doc["keep"] == "front"
    assert [tuple(p) for p in doc["front"]] == list(r.front)
    with (out / "designs.csv").open() as f:
        rows = list(csv.DictReader(f))
    for row, m in zip(rows, r.members, strict=True):
        assert tuple(float(row[o]) for o in COST) == m.objectives
        assert row["check"] == "ok" and row["digest"] == digest(Design.load(out / row["design"]))
        same = [x for x in everything.members
                if x.outcome.feasible and x.objectives[:2] == m.objectives]
        assert int(row["equal"]) == len(same)
        assert row["digest"] == min(x.digest for x in same)
    # the front over all designs, three objectives, is the front of its own run
    assert everything.front == exhaustive(DUPLEX, RISK, workers=WORKERS, check=False).front


# ---------------------------------------------------------------------------
# Variants as alleles
# ---------------------------------------------------------------------------
def test_the_pattern_gene_covers_the_variants(duplex: Decoder) -> None:
    (gene,) = duplex.layout.patterns
    assert gene.actor == "chain.P"
    assert gene.options == tuple(PatternChoice("duplex_standby", v)
                                 for v in ("hot", "warm", "cold"))
    for key, allele in ((0.1, 0), (0.5, 1), (0.9, 2)):
        d = duplex.decode([key] + [0.5] * (duplex.layout.size - 1)).design
        assert d.patterns["chain.P"] == gene.options[allele]
    assert duplex.layout.notes == ()


def test_a_variant_without_execution_times_is_no_allele(tmp_path: Path) -> None:
    """The warm spare idles with the key ``standby_P``. Here only the
    input/output core has a time for it, and that core cannot reach SIL 2, so
    the variant has no place, while hot and cold standby have."""
    path = tiny_copy(tmp_path, (
        "risk/WCETs.xml", """<mapping task_type="standby_P">
    <wcet processor="default" mode="default" wcet="3"/>
    <wcet processor="default" mode="slow" wcet="6"/>""", """<mapping task_type="standby_P">
    <wcet processor="io_core" mode="default" wcet="3"/>"""), (
        "tiny/platform.xml", 'model="io_core" count="1" max_sil="4"',
        'model="io_core" count="1" max_sil="1"'))
    layout = Decoder(load_problem(path)).layout
    assert [c.variant for c in layout.patterns[0].options] == ["hot", "cold"]
    (note,) = layout.notes
    assert "'warm'" in note and "'standby_P'" in note


def test_a_spare_goes_only_where_all_its_modes_can_run(tmp_path: Path) -> None:
    """Without a time for ``takeover_P`` in mode ``slow`` the cold spare never
    lands on a slow core; the hot spare, which has no takeover mode, does."""
    path = tiny_copy(tmp_path, ("risk/WCETs.xml",
                                '<wcet processor="default" mode="slow" wcet="50"/>', ""))
    decoder = Decoder(load_problem(path))
    modes = {"hot": set(), "cold": set()}
    for d in enumerate_designs(decoder):
        variant = d.patterns["chain.P"].variant
        slot = {**health_binding(d), **d.idle_binding}["chain.P_c0"]
        if variant in modes:
            modes[variant].add(d.cores[slot].mode)
    assert modes == {"hot": {"default", "slow"}, "cold": {"default"}}


def health_binding(d: Design) -> dict[str, int]:
    return {n: s for name in d.scenarios for n, s in d.binding(name).items()}


# ---------------------------------------------------------------------------
# Constraints and objectives
# ---------------------------------------------------------------------------
def test_mode_periods_are_constraints(tmp_path: Path) -> None:
    """A period bound of 13 that the chain meets before some faults and not
    after them: the excess over the bound of each mode is summed."""
    path = tiny_copy(tmp_path, ("risk/desConst.xml", 'period="40"', 'period="13"'))
    w = Worker(load_problem(path), backend=ExactBackend)
    k = CONSTRAINTS.index("mode_period")
    broken = 0
    for d in list(enumerate_designs(w.decoder))[::7]:
        a = w.evaluate(Decoded(d))
        o = w.judge(Decoded(d), a)
        excess = sum(max(0.0, float(p) - 13) for m, p in a.timing.mode_periods("chain").items()
                     if m.startswith("post_"))
        assert o.constraints[k] == pytest.approx(excess / 13, abs=1e-9)
        broken += excess > 0
    assert broken


@pytest.mark.parametrize("file, old, new, message", [
    ("risk/safety.xml", '<risk coverage="0.9" beta="0.02" beta_detected="0.01" '
     'mission_time="87600"\n        repair_time="8" proof_test_interval="8760"/>', "", "<risk>"),
    ("tiny/platform.xml", ' failure_rate="5e-6"', "", "failure_rate"),
    ("risk/safety.xml", 'fault_unit="fcr"', 'fault_unit="node"', "fault units"),
    ("tiny/duplex.yaml", "../patterns_modes.yaml", "../patterns.yaml", "health scenarios")])
def test_the_risk_objective_needs_its_inputs(tmp_path: Path, file: str, old: str, new: str,
                                             message: str) -> None:
    path = tiny_copy(tmp_path, (file, old, new))
    with pytest.raises(InputError, match=message):
        Worker(load_problem(path), RISK)


def test_cost_objectives_need_a_cost_model(tmp_path: Path, capsys) -> None:
    path = tiny_copy(tmp_path, ("tiny/duplex.yaml", "cost_model: ../cost_model.xml\n", ""))
    assert main(["search", str(path), "--out", str(tmp_path / "out")]) == 2
    assert "cost_model" in capsys.readouterr().err


@pytest.mark.sdf3
def test_the_search_command_reports_the_risk_objective(tmp_path: Path, capsys) -> None:
    out = tmp_path / "out"
    assert main(["search", str(DUPLEX), "--out", str(out), "--objectives", ",".join(RISK),
                 "--evaluations", "200", "--pop-size", "20", "--no-analysis-cache"]) == 0
    assert "best total_cost" in capsys.readouterr().out
    assert json.loads((out / "run.json").read_text())["settings"]["analysis_cache"] is False
    with (out / "front.csv").open() as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        ev = json.loads((out / "front" / f"{row['rank']}.evaluation.json").read_text())
        assert float(row["pfh"]) == ev["risk"]["pfh"]


# ---------------------------------------------------------------------------
# Idle nodes
# ---------------------------------------------------------------------------
def idle_design(decoder: Decoder) -> Design:
    """A cold spare whose owner shares its card with the unprotected actors:
    the loss of that card stops the application, so the spare never fires."""
    return next(d for d in enumerate_designs(decoder) if d.idle
                and d.patterns["chain.P"].variant == "cold")


def test_idle_nodes_are_recorded_priced_and_checked(duplex: Decoder, tmp_path: Path) -> None:
    d = idle_design(duplex)
    ((slot, (spare,)),) = d.idle.items()
    assert spare == "chain.P_c0" and slot in d.used_slots()
    assert spare not in health_binding(d)
    assert Design.from_json(d.to_json()) == d
    # its card is a fault unit, and it costs what a node on that core costs
    units = health_model(duplex.problem, d).units
    assert any(slot in u.slots and spare in u.members for u in units)
    a = analyse(duplex.problem, d, ExactBackend())
    assert slot in a.memory and a.costs.hardware >= 15 * len(d.used_slots()) - 2 * 2
    paths = tmp_path / "d.json", tmp_path / "e.json"
    d.save(paths[0]), a.save(paths[1])
    report = check(DUPLEX, *paths)
    assert report.ok, [r.to_dict() for r in report.failed()]
    assert [r.subject for r in report.records_of("idle")] == [spare]


def test_the_checker_rejects_wrong_idle_nodes(duplex: Decoder, tmp_path: Path) -> None:
    d = idle_design(duplex)
    ((slot, (spare,)),) = d.idle.items()
    path = tmp_path / "d.json"

    def failed(**changes) -> set[str]:
        doc = {**d.to_dict(), **changes}
        path.write_text(json.dumps(doc))
        return {r.kind for r in check(DUPLEX, path).failed()}

    assert failed() == set()
    assert "idle" in failed(idle=[{"slot": slot, "nodes": [spare, "chain.nothing"]}])
    # a node that fires in some scenario but is only listed as idle
    doc = json.loads(d.to_json())
    scenarios = {n: [{**e, "order": [x for x in e["order"] if x != "chain.K"]} for e in per]
                 for n, per in doc["scenarios"].items()}
    scenarios = {n: [e for e in per if e["order"]] for n, per in scenarios.items()}
    assert "idle" in failed(scenarios=scenarios,
                            idle=[{"slot": slot, "nodes": sorted([spare, "chain.K"])}])
    assert "design" in failed(idle=[{"slot": slot, "nodes": [spare, "chain.K"]}])


def test_a_malformed_idle_binding_is_an_error() -> None:
    base = dict(patterns={"a.x": PatternChoice("none")}, scenarios={"s": {0: ("a.x",)}})
    one, two = {0: CoreConfig("m", 0)}, {0: CoreConfig("m", 0), 1: CoreConfig("m", 0)}
    assert Design(cores=two, idle={1: ("a.y",)}, **base).idle_binding == {"a.y": 1}
    for cores, idle, message in ((one, {1: ("a.y",)}, "no entry in cores"),
                                 (two, {1: ()}, "no node"), (one, {0: ("a.x",)}, "not idle"),
                                 (two, {0: ("a.y",), 1: ("a.y",)}, "already bound"),
                                 (one, {0: ("b.y",)}, "application 'b'")):
        with pytest.raises(DesignError, match=message):
            Design(cores=cores, idle=idle, **base)
    assert "idle" not in Design(cores=one, **base).to_dict()


def test_a_static_design_has_no_idle_node() -> None:
    problem = load_problem(STATIC)
    decoder = Decoder(problem)
    d = decoder.decode([0.0] * decoder.layout.size).design
    slot = min(d.used_slots())
    odd = Design(d.patterns, d.cores, d.scenarios, d.problem, idle={slot: ("chain.extra",)})
    with pytest.raises(DesignMismatch, match="idle"):
        Evaluator(ExactBackend()).evaluate(problem, odd)


# ---------------------------------------------------------------------------
# Cache of analysis results
# ---------------------------------------------------------------------------
class Counting(ExactBackend):
    asked = 0

    def throughput(self, model):
        type(self).asked += 1
        return super().throughput(model)


def ring(token: str, scenario: str, time: int, parked: tuple[str, ...] = ()) -> Scenario:
    return Scenario(scenario, {"a": time, "b": 2, **{f"_park__{t}": 0 for t in parked}},
                    (Channel(f"x{token}", "b", "a", tokens=(token,)), Channel("ab", "a", "b"),
                     *(Channel(f"p{t}", f"_park__{t}", f"_park__{t}", tokens=(t,))
                       for t in parked)))


def test_the_cache_answers_a_renamed_model() -> None:
    Counting.asked = 0
    cache = CachingBackend(Counting())
    loop = (State("q", "s", ("q",)),)
    first = cache.throughput(FsmSadf("m", (ring("t", "s", 3),), loop, "q"))
    same = cache.throughput(FsmSadf(
        "other", (ring("core7", "fault", 3, ("z",)),), (State("r", "fault", ("r",)),), "r"))
    slower = cache.throughput(FsmSadf("m", (ring("t", "s", 4),), loop, "q"))
    assert (first, same) == (pytest.approx(1 / 5), first) and slower == pytest.approx(1 / 6)
    assert (cache.hits, cache.misses, Counting.asked) == (1, 2, 2)
    assert cache.rel_tol == cache.backend.rel_tol


def test_the_canonical_model_has_the_same_figures(duplex: Decoder) -> None:
    """On the scenario models of the tiny problem's designs, latencies included."""
    exact = ExactBackend()
    designs = list(enumerate_designs(duplex))[::60]
    asked = []

    class Recording(ExactBackend):
        def throughput(self, model):
            asked.append((model, None))
            return super().throughput(model)

        def latency(self, model, *question):
            asked.append((model, question))
            return super().latency(model, *question)

    for d in designs:
        analyse(duplex.problem, d, Recording())
    assert any(q is None for _, q in asked) and any(q is not None for _, q in asked)
    for model, question in asked:
        m, names = canonical(model)
        if question is None:
            assert exact.throughput(m) == exact.throughput(model)
        else:
            seq, period, output = question

            def new(e):
                return names[e] if isinstance(e, str) else tuple(names[x] for x in e)
            renamed = ScenarioSequence(None if seq.repeat is None else new(seq.repeat),
                                       tuple(map(new, seq.then)), new(seq.forever))
            assert exact.latency(m, renamed, period, output) == \
                exact.latency(model, seq, period, output)
