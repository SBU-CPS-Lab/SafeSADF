"""Genome layout and decoder.

Exit test: on each of three SafeDSE instances (RASTA under both fault classes
on three core types, under random hardware faults without isolation, and with
the explicit-voter catalogue on four core types), 10,000 seeded random
genomes decode deterministically, and the independent checker accepts every
decoded design. The environment variable ``SAFESADF_DECODER_GENOMES`` lowers
the count for routine runs.

The other tests check:

* the layout;
* the meaning of each gene, by recomputing bindings and static orders from
  the genome with code of their own;
* locality;
* provisioning;
* that decoding gives the same designs in other processes;
* the violations and errors of the decoder on small problems built in memory.

All execution times, prices and SILs of the in-memory problems are
illustrative.
"""
from __future__ import annotations

import ast
import hashlib
import heapq
import math
import os
import random
import subprocess
import sys
from functools import cache
from pathlib import Path

import pytest

from randdesigns import ExactBackend
from safesadf.check.checker import Checker, Report
from safesadf.decode import SCENARIO, Decoder, build_layout, decode, key_index, provision
from safesadf.design import CoreConfig, PatternChoice, Violation, split_node
from safesadf.evaluate.cost import NodeDemand, costs
from safesadf.evaluate.evaluator import Evaluator
from safesadf.model import (InputError, Problem, SafetySpec, SdfActor, SdfChannel, SdfGraph,
                            WcetTable, load_catalogue, load_problem)
from safesadf.model.cost import CostModel, CostProfile
from safesadf.model.hsdf import unfold
from safesadf.model.platform import CoreType, Fcr, FcrTemplate, Mode, Platform, Slot
from safesadf.patterns import relation_holds, superpose

SRC = Path(__file__).resolve().parent.parent / "src" / "safesadf"
DATA = Path(__file__).resolve().parent.parent / "data"
PROBLEMS = DATA / "problems"
EXIT_INSTANCES = ("rasta_fm_both3", "rasta_fm_random_hw", "rasta_nvp")
OTHER_INSTANCES = ("rasta_patterns", "rasta_mixed", "jpeg_sdf_mixed", "rosvall_all")
GENOMES = int(os.environ.get("SAFESADF_DECODER_GENOMES", "10000"))
STRUCTURAL = ("input", "design", "pattern", "core", "activation", "order", "wcet",
              "placement", "sil", "isolation")


@cache
def instance(name: str) -> tuple[Problem, Decoder, Checker]:
    path = PROBLEMS / f"{name}.yaml"
    problem = load_problem(path)
    return problem, Decoder(problem), Checker(path)


def genomes(size: int, count: int, seed: str):
    """The genomes of all zeros, all ones and all halves, then ``count``
    uniform random ones."""
    yield [0.0] * size
    yield [1.0] * size
    yield [0.5] * size
    rng = random.Random(seed)
    for _ in range(count):
        yield [rng.random() for _ in range(size)]


def unexpected(report: Report) -> list[str]:
    """Failed records other than a period or memory bound being exceeded.

    No evaluation file is given, so a computed period or memory record fails
    only because the design exceeds a bound; a structural record, or a figure
    that could not be computed, must not fail."""
    return [f"{r.kind} {r.subject}: {r.detail}" for r in report.failed()
            if not (r.kind in ("period", "memory") and r.data.get("computed") is True)]


def check_design(checker: Checker, design, path: Path) -> Report:
    design.save(path)
    report = checker.check(path)
    assert not unexpected(report), unexpected(report)
    assert all(r.data.get("computed") is True for r in report.records_of("period"))
    return report


# ---------------------------------------------------------------------------
# Exit test
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", EXIT_INSTANCES)
def test_random_genomes_decode_to_designs_that_pass_the_checker(name: str, tmp_path: Path) -> None:
    problem, decoder, checker = instance(name)
    path = tmp_path / "design.json"
    chosen: set[tuple[str, str]] = set()
    count = 0
    for genome in genomes(decoder.layout.size, GENOMES, f"exit:{name}"):
        decoded = decoder.decode(genome)
        assert decoded.violations == ()
        text = decoded.design.to_json()
        assert decoder.decode(genome).design.to_json() == text        # deterministic
        report = check_design(checker, decoded.design, path)
        assert report.ok              # these instances bound no period; memory is ample
        chosen.update((a, c.pattern) for a, c in decoded.design.patterns.items())
        count += 1
    assert count == GENOMES + 3
    # every admissible pattern of every actor was decoded at least once
    sup = decoder.superposition
    assert chosen == {(f"{a.name}.{x}", p) for a in sup.applications
                      for x, ps in a.applicable.items() for p in ps}


DIGEST_SCRIPT = """
import hashlib, random, sys
from safesadf.decode import Decoder
from safesadf.model import load_problem
for path in sys.argv[2:]:
    decoder = Decoder(load_problem(path))
    rng = random.Random("hashseed:" + path.rsplit("/", 1)[-1])
    h = hashlib.sha256()
    for _ in range(int(sys.argv[1])):
        g = [rng.random() for _ in range(decoder.layout.size)]
        h.update(decoder.decode(g).design.to_json().encode())
    print(h.hexdigest())
"""


def test_decoding_is_the_same_in_other_processes() -> None:
    paths = [str(PROBLEMS / f"{n}.yaml") for n in EXIT_INSTANCES]
    digests = set()
    for seed in ("0", "4242"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        out = subprocess.run([sys.executable, "-c", DIGEST_SCRIPT, "300", *paths],
                             capture_output=True, text=True, env=env, check=True)
        digests.add(out.stdout)
    here = []
    for path in paths:
        decoder = Decoder(load_problem(path))
        rng = random.Random("hashseed:" + path.rsplit("/", 1)[-1])
        h = hashlib.sha256()
        for _ in range(300):
            h.update(decoder.decode([rng.random() for _ in range(decoder.layout.size)])
                     .design.to_json().encode())
        here.append(h.hexdigest())
    assert digests == {"".join(f"{d}\n" for d in here)}


@pytest.mark.parametrize("name", EXIT_INSTANCES + OTHER_INSTANCES)
def test_decoded_designs_pass_the_checker_and_the_evaluator(name: str, tmp_path: Path) -> None:
    problem, decoder, checker = instance(name)
    evaluator = Evaluator(ExactBackend())
    path = tmp_path / "design.json"
    for genome in genomes(decoder.layout.size, 300, f"other:{name}"):
        decoded = decoder.decode(genome)
        assert decoded.violations == ()
        report = check_design(checker, decoded.design, path)
        evaluation = evaluator.evaluate(problem, decoded.design, decoder.superposition)
        for app, period in report.figures["period"].items():
            assert math.isclose(evaluation.period[app], float(period), rel_tol=1e-9)
        c = evaluation.costs
        assert report.figures["costs"] == {
            "hardware": c.hardware, "development": c.development,
            "partitioning": c.partitioning, "patterns": c.patterns,
            "promotion": c.promotion, "total": c.total}
        assert {v.kind for v in evaluation.violations} <= {"period", "memory"}


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name, sizes", [("rasta_fm_both3", (6, 18, 22)),
                                         ("rasta_fm_random_hw", (7, 26, 22)),
                                         ("rasta_nvp", (4, 18, 22)),
                                         ("rosvall_all", (0, 32, 8)),
                                         ("jpeg_sdf_mixed", (0, 16, 22))])
def test_layout_blocks(name: str, sizes: tuple[int, int, int]) -> None:
    problem, decoder, _ = instance(name)
    layout = decoder.layout
    p, n, m = sizes
    assert (len(layout.patterns), len(layout.nodes), len(layout.modes)) == sizes
    assert layout.size == p + 2 * n + m == len(layout.names) == len(set(layout.names))
    assert layout.lower == (0.0,) * layout.size and layout.upper == (1.0,) * layout.size
    b = layout.blocks
    assert [(b[k].start, b[k].stop) for k in ("pattern", "binding", "priority", "mode")] == \
        [(0, p), (p, p + n), (p + n, p + 2 * n), (p + 2 * n, layout.size)]
    # a pattern gene exactly for the actors with a choice, a mode gene exactly
    # for the slots of multi-mode types
    sup = decoder.superposition
    choices = {} if sup is None else {f"{a.name}.{x}": ps for a in sup.applications
                                      for x, ps in a.applicable.items()}
    assert {g.actor: tuple(c.pattern for c in g.options) for g in layout.patterns} == \
        {a: ps for a, ps in choices.items() if len(ps) > 1}
    assert [g.slot for g in layout.modes] == [s.index for s in problem.platform.slots
                                              if len(s.core_type.modes) > 1]
    # one binding and one priority gene per node of the unfolded superposed graph
    graphs = [unfold(sup.application(g.name).graph) if sup else unfold(g)
              for g in problem.applications]
    assert sorted(x.name for x in layout.nodes) == sorted(
        f"{h.name}.{v.name}" for h in graphs for v in h.nodes)


@pytest.mark.parametrize("name", ["rasta_fm_random_hw", "jpeg_sdf_mixed", "rosvall_all"])
def test_layout_order_groups_each_actor_copy_with_its_components(name: str) -> None:
    problem, decoder, _ = instance(name)
    nodes = decoder.layout.nodes
    expected = []
    for g in problem.applications:
        for a in g.actors:
            for k in range(g.repetition_vector()[a.name]):
                expected.append((f"{g.name}.{a.name}", k))
    groups: list[list] = []
    for n in nodes:
        if not groups or groups[-1][0].group != n.group:
            groups.append([])
        groups[-1].append(n)
    assert [(grp[0].owner, grp[0].copy) for grp in groups] == expected
    for grp in groups:
        head, *components = grp
        assert head.patterns is None and head.parent == split_node(head.owner)[1]
        assert all(c.patterns and c.owner == head.owner and c.copy == head.copy
                   for c in components)
        assert [c.parent for c in components] == sorted(
            (c.parent for c in components), key=lambda s: int(s.rsplit("_c", 1)[1]))
    if name == "jpeg_sdf_mixed":
        dct = [n.name for n in nodes if n.parent == "DCT"]
        assert dct == [f"d_jpegEnc1.DCT__{k}" for k in range(6)]


def test_layout_without_catalogue_fixes_every_pattern_to_none() -> None:
    problem, decoder, _ = instance("rosvall_all")
    assert decoder.layout.patterns == ()
    assert set(decoder.layout.fixed.values()) == {PatternChoice("none")}
    assert len(decoder.layout.fixed) == sum(len(g.actors) for g in problem.applications)
    with pytest.raises(ValueError, match="superposition"):
        build_layout(instance("rasta_nvp")[0])


# ---------------------------------------------------------------------------
# Meaning of the genes
# ---------------------------------------------------------------------------
def test_key_index() -> None:
    assert [key_index(k, 4) for k in (0.0, 0.2499, 0.25, 0.5, 0.75, 0.9999, 1.0)] == \
        [0, 0, 1, 2, 3, 3, 3]
    assert key_index(1.0, 1) == key_index(0.0, 1) == 0
    with pytest.raises(ValueError):
        key_index(0.5, 0)


@pytest.mark.parametrize("name", EXIT_INSTANCES)
def test_pattern_genes_pick_by_position(name: str) -> None:
    _, decoder, _ = instance(name)
    layout = decoder.layout
    rng = random.Random(f"patterns:{name}")
    start = layout.blocks["pattern"].start
    for k, gene in enumerate(layout.patterns):
        n = len(gene.options)
        for i in range(n):
            for key in ((i + 0.5) / n, i / n + 1e-9, (i + 1) / n - 1e-9) + ((1.0,) if i == n - 1
                                                                          else ()):
                genome = [rng.random() for _ in range(layout.size)]
                genome[start + k] = key
                assert decoder.decode(genome).design.patterns[gene.actor] == \
                    gene.options[i]


@pytest.mark.parametrize("name", ["rasta_fm_both3", "rosvall_all"])
def test_mode_genes_set_the_mode_of_used_slots(name: str) -> None:
    _, decoder, _ = instance(name)
    layout = decoder.layout
    start = layout.blocks["mode"].start
    rng = random.Random(f"modes:{name}")
    seen = set()
    for _ in range(200):
        genome = [rng.random() for _ in range(layout.size)]
        design = decoder.decode(genome).design
        for k, gene in enumerate(layout.modes):
            if gene.slot in design.cores:
                mode = gene.modes[key_index(genome[start + k], len(gene.modes))]
                assert design.cores[gene.slot].mode == mode
                seen.add(mode)
    assert seen == {m for g in layout.modes for m in g.modes}


def reference_bindings(problem: Problem, decoder: Decoder, genome: list[float]) -> dict[str, int]:
    """The binding of every firing node, recomputed from the genome by the
    documented rule (promotion allowed): candidates in slot order whose type
    can be certified to the node's SIL and has a WCET entry in the slot's
    mode, that meet the placement relations with the partners placed before,
    and after which the rest of the group can still be placed if that is
    possible for some candidate."""
    assert problem.safety.allow_promotion
    layout = decoder.layout
    b = layout.blocks
    choice = {a: c.pattern for a, c in layout.fixed.items()}
    for g, k in zip(layout.patterns, genome[b["pattern"]]):
        choice[g.actor] = g.options[key_index(k, len(g.options))].pattern
    slots = problem.platform.slots
    mode = {s.index: s.core_type.modes[0].name for s in slots}
    for g, k in zip(layout.modes, genome[b["mode"]]):
        mode[g.slot] = g.modes[key_index(k, len(g.modes))]
    pairs: list[tuple[str, str, str]] = []
    sup = decoder.superposition
    for app in (sup.applications if sup else ()):
        h = unfold(app.graph)
        for cp in app.copy_placements():
            if choice[f"{app.name}.{cp.owner}"] in cp.patterns:
                pairs.append((f"{app.name}.{h.copies(cp.u)[cp.copy].name}",
                              f"{app.name}.{h.copies(cp.v)[cp.copy].name}", cp.relation))
    node = {n.name: n for n in layout.nodes}

    def fits(name: str, s: Slot, placed: dict[str, int]) -> bool:
        n = node[name]
        ct = s.core_type
        (key,) = n.keys
        if ct.max_sil < n.required or problem.wcet.get(key, ct.model, mode[s.index]) is None:
            return False
        for u, v, rel in pairs:
            other = v if u == name else u if v == name else None
            if other in placed and not relation_holds(rel, s, slots[placed[other]]):
                return False
        return True

    def extends(rest: list[str], placed: dict[str, int]) -> bool:
        return not rest or any(extends(rest[1:], {**placed, rest[0]: s.index})
                               for s in slots if fits(rest[0], s, placed))

    keys = dict(zip((n.name for n in layout.nodes), genome[b["binding"]]))
    placed: dict[str, int] = {}
    groups: dict[int, list[str]] = {}
    for n in layout.nodes:
        if n.active(choice):
            groups.setdefault(n.group, []).append(n.name)
    for members in groups.values():
        for pos, name in enumerate(members):
            cands = [s.index for s in slots if fits(name, s, placed)]
            rest = members[pos + 1:]
            full = [s for s in cands if extends(rest, {**placed, name: s})]
            cands = full or cands
            placed[name] = cands[key_index(keys[name], len(cands))]
    return placed


@pytest.mark.parametrize("name", EXIT_INSTANCES + ("rasta_mixed", "jpeg_sdf_mixed"))
def test_bindings_follow_the_documented_rule(name: str) -> None:
    problem, decoder, _ = instance(name)
    rng = random.Random(f"bindings:{name}")
    for _ in range(150):
        genome = [rng.random() for _ in range(decoder.layout.size)]
        design = decoder.decode(genome).design
        assert dict(design.binding(SCENARIO)) == reference_bindings(problem, decoder, genome)


@pytest.mark.parametrize("name", EXIT_INSTANCES)
def test_static_orders_follow_list_scheduling(name: str) -> None:
    """Recomputed from the unfolded active graph of the chosen patterns: of
    the nodes whose predecessors without initial tokens are scheduled, the
    lowest priority key (then the lowest layout index) goes next."""
    problem, decoder, _ = instance(name)
    layout = decoder.layout
    position = {n.name: i for i, n in enumerate(layout.nodes)}
    rng = random.Random(f"orders:{name}")
    for _ in range(150):
        genome = [rng.random() for _ in range(layout.size)]
        design = decoder.decode(genome).design
        priority = dict(zip((n.name for n in layout.nodes), genome[layout.blocks["priority"]]))
        succ: dict[str, list[str]] = {}
        indegree: dict[str, int] = {}
        for g in problem.applications:
            choice = {split_node(a)[1]: c.pattern for a, c in design.patterns.items()
                      if split_node(a)[0] == g.name}
            h = unfold(decoder.superposition.application(g.name).active_graph(choice))
            for v in h.nodes:
                succ[f"{g.name}.{v.name}"] = []
                indegree.setdefault(f"{g.name}.{v.name}", 0)
            for e in h.edges:
                if e.tokens == 0:
                    succ[f"{g.name}.{e.src}"].append(f"{g.name}.{e.dst}")
                    indegree[f"{g.name}.{e.dst}"] += 1
        ready = [(priority[v], position[v], v) for v, d in indegree.items() if d == 0]
        heapq.heapify(ready)
        order = []
        while ready:
            *_, v = heapq.heappop(ready)
            order.append(v)
            for w in succ[v]:
                indegree[w] -= 1
                if indegree[w] == 0:
                    heapq.heappush(ready, (priority[w], position[w], w))
        binding = design.binding(SCENARIO)
        expected = {}
        for v in order:
            expected.setdefault(binding[v], []).append(v)
        assert {s: list(o) for s, o in design.scenarios[SCENARIO].items()} == expected


@pytest.mark.parametrize("name", EXIT_INSTANCES)
def test_own_binding_key_is_monotone(name: str) -> None:
    """With the other genes fixed, a larger key never gives a lower slot,
    and key 0 gives the first candidate."""
    problem, decoder, _ = instance(name)
    layout = decoder.layout
    start = layout.blocks["binding"].start
    rng = random.Random(f"monotone:{name}")
    for _ in range(60):
        genome = [rng.random() for _ in range(layout.size)]
        active = list(decoder.decode(genome).design.binding(SCENARIO))
        node = rng.choice(active)
        k = start + [n.name for n in layout.nodes].index(node)
        got = []
        for key in [i / 20 for i in range(21)]:
            genome[k] = key
            got.append(decoder.decode(genome).design.binding(SCENARIO)[node])
        assert got == sorted(got)
        genome[k] = 0.0
        assert got[0] == reference_bindings(problem, decoder, genome)[node]


@pytest.mark.parametrize("name", EXIT_INSTANCES)
def test_a_binding_gene_moves_only_nodes_of_its_group(name: str) -> None:
    """Locality without symmetry reduction: a node's candidates depend only
    on its group, so changing one binding gene moves no node outside the
    group of the node it belongs to (docs/design.md#genome-and-decoder)."""
    _, decoder, _ = instance(name)
    layout = decoder.layout
    start = layout.blocks["binding"].start
    rng = random.Random(f"locality:{name}")
    moved_inside = 0
    for _ in range(300):
        genome = [rng.random() for _ in range(layout.size)]
        before = decoder.decode(genome).design.binding(SCENARIO)
        i = rng.randrange(len(layout.nodes))
        genome[start + i] = rng.random()
        after = decoder.decode(genome).design.binding(SCENARIO)
        moved = {n for n in before if before[n] != after[n]}
        group = {n.name for n in layout.nodes if n.group == layout.nodes[i].group}
        assert moved <= group
        moved_inside += len(moved - {layout.nodes[i].name})
    assert moved_inside > 0          # relation partners do move


# ---------------------------------------------------------------------------
# Provisioning
# ---------------------------------------------------------------------------
def test_each_core_takes_the_cheaper_of_promotion_and_partitioning() -> None:
    problem, decoder, _ = instance("rasta_mixed")
    node = {n.name: n for n in decoder.layout.nodes}
    rng = random.Random("provisioning")
    kinds = set()
    for _ in range(300):
        design = decoder.decode([rng.random() for _ in range(decoder.layout.size)]).design
        binding = design.binding(SCENARIO)
        demands = [NodeDemand(n, s, node[n].required, node[n].baseline)
                   for n, s in binding.items()]
        patterns = {a: c.pattern for a, c in design.patterns.items()}
        total = costs(problem, design.cores, demands, patterns).total
        for slot, config in design.cores.items():
            here = [node[n] for n in binding if binding[n] == slot]
            assert config == provision(problem, slot, config.mode, here)
            assert config.sil == max(n.required for n in here)
            ct = problem.platform.slots[slot].core_type
            if len({n.required for n in here}) > 1:
                kinds.add(config.partitioned)
                if ct.partitionable:
                    flipped = dict(design.cores)
                    flipped[slot] = CoreConfig(config.mode, config.sil, not config.partitioned)
                    assert costs(problem, flipped, demands, patterns).total >= total
    assert kinds == {True, False}       # both choices occur


# ---------------------------------------------------------------------------
# Small problems built in memory (illustrative values)
# ---------------------------------------------------------------------------
def platform(types: list[tuple[str, tuple[str, ...], int, bool]], name: str = "p") -> Platform:
    """One card holding one core of each (model, modes, max_sil, partitionable)."""
    cts = tuple(CoreType(m, tuple(Mode(x, monetary=10) for x in modes), max_sil=sil,
                         partitionable=part, partition_cost=1) for m, modes, sil, part in types)
    card = FcrTemplate("card", 1, 100, tuple((ct, 1) for ct in cts))
    return Platform(name, (card,), (Fcr(0, "card#0", "card", 100),),
                    tuple(Slot(i, ct, 0, i) for i, ct in enumerate(cts)), cts)


def chain(*actors: str, cycle_tokens: int | None = None) -> SdfGraph:
    """Actors ``a -> b -> ...`` of task types ``t<a>``; with ``cycle_tokens``
    an edge from the last back to the first."""
    channels = [SdfChannel(f"{u}{v}", u, v) for u, v in zip(actors, actors[1:])]
    if cycle_tokens is not None:
        channels.append(SdfChannel(f"{actors[-1]}{actors[0]}", actors[-1], actors[0],
                                   initial_tokens=cycle_tokens))
    return SdfGraph("app", tuple(SdfActor(a, f"t{a}") for a in actors), tuple(channels))


COSTS = CostModel({"p": CostProfile("p", (100, 110, 200, 400, 800))}, "p", 100, {})


def test_forbidden_promotion_without_partitioning_is_a_violation() -> None:
    wcet = WcetTable({("tx", "c", "m"): 3, ("ty", "c", "m"): 2})
    safety = SafetySpec(allow_promotion=False, sil={"x": 2, "y": 0})
    problem = Problem("t", (chain("x", "y"),), platform([("c", ("m",), 4, False)]), wcet,
                      safety=safety, cost_model=COSTS)
    decoded = decode(problem, [0.5] * 4)
    assert decoded.violations == (Violation("promotion", "app.y", 1.0),)
    assert decoded.design.cores == {0: CoreConfig("m", 2)}
    assert decoded.design.scenarios[SCENARIO] == {0: ("app.x", "app.y")}
    # with partitioning offered, the core is partitioned and nothing is broken
    problem = Problem("t", (chain("x", "y"),), platform([("c", ("m",), 4, True)]), wcet,
                      safety=safety, cost_model=COSTS)
    decoded = decode(problem, [0.5] * 4)
    assert decoded.violations == ()
    assert decoded.design.cores == {0: CoreConfig("m", 2, partitioned=True)}


def test_lookahead_keeps_the_owner_where_its_checker_can_follow() -> None:
    """``same_cpu_doer_checker`` puts the checker on the owner's core, and the
    checker can run only on core type ``b``: every key of the owner's binding
    gene lands on the ``b`` core, although ``a`` can host the owner."""
    wcet = WcetTable({("tx", "a", "m"): 5, ("tx", "b", "m"): 5, ("checker_tx", "b", "m"): 2})
    problem = Problem("t", (SdfGraph("app", (SdfActor("x", "tx"),)),),
                      platform([("a", ("m",), 4, False), ("b", ("m",), 4, False)]), wcet,
                      safety=SafetySpec("systematic_sw", default_sil=2), cost_model=COSTS,
                      catalogue=load_catalogue(DATA / "patterns.yaml"))
    decoder = Decoder(problem)
    (gene,) = decoder.layout.patterns
    assert gene.options == (PatternChoice("same_cpu_doer_checker"),
                            PatternChoice("low_sil_diverse_doer_checker"))
    owner = [n.name for n in decoder.layout.nodes].index("app.x")
    for pattern, slot in ((0.25, 1), (0.75, 0)):    # DIVERSE: the checker on b, so x on a
        for key in (0.0, 0.3, 0.6, 1.0):
            genome = [pattern] + [0.5] * (decoder.layout.size - 1)
            genome[decoder.layout.blocks["binding"].start + owner] = key
            decoded = decoder.decode(genome)
            assert decoded.violations == ()
            assert decoded.design.binding(SCENARIO)["app.x"] == slot


def test_broken_relation_and_missing_wcet_are_violations() -> None:
    """``low_sil_doer_checker`` needs owner and checker on different cores;
    the checker runs only on core type ``b`` in mode ``fast``. With ``b`` in
    mode ``slow`` the checker has no candidate: it goes to ``b`` anyway,
    breaking DIFFERENT when the owner is there too."""
    wcet = WcetTable({("tx", "a", "m"): 5, ("tx", "b", "slow"): 5, ("tx", "b", "fast"): 4,
                      ("checker_tx", "b", "fast"): 2})
    problem = Problem("t", (SdfGraph("app", (SdfActor("x", "tx"),)),),
                      platform([("a", ("m",), 4, False), ("b", ("slow", "fast"), 4, False)]),
                      wcet, safety=SafetySpec(default_sil=2), cost_model=COSTS,
                      catalogue=load_catalogue(DATA / "patterns.yaml"))
    decoder = Decoder(problem)
    layout = decoder.layout
    assert layout.patterns == ()
    assert layout.fixed == {"app.x": PatternChoice("low_sil_doer_checker")}
    binding, mode = layout.blocks["binding"].start, layout.blocks["mode"].start
    genome = [0.5] * layout.size
    genome[mode] = 0.0                                          # b slow
    genome[binding] = 1.0                                       # owner on b
    decoded = decoder.decode(genome)
    assert decoded.violations == (Violation("placement", "app.x_c0", 1.0),
                                  Violation("wcet", "app.x_c0", 1.0))
    assert decoded.design.binding(SCENARIO) == {"app.x": 1, "app.x_c0": 1}
    genome[binding] = 0.0                                       # owner on a
    assert decoder.decode(genome).violations == (Violation("wcet", "app.x_c0", 1.0),)
    genome[mode] = 1.0                                          # b fast: all rules hold
    decoded = decoder.decode(genome)
    assert decoded.violations == ()
    assert decoded.design.binding(SCENARIO) == {"app.x": 0, "app.x_c0": 1}


def test_genomes_out_of_bounds_are_rejected() -> None:
    _, decoder, _ = instance("rasta_fm_both3")
    size = decoder.layout.size
    for bad, message in (([0.5] * (size - 1), "has 63 genes"),
                         ([0.5] * (size - 1) + [1.5], r"gene 63 \(mode\[27\]\) is 1.5"),
                         ([-0.1] + [0.5] * (size - 1), r"gene 0 \(pattern\[c_rasta"),
                         ([math.nan] + [0.5] * (size - 1), "nan"),
                         (7, "not int")):
        with pytest.raises(ValueError, match=message):
            decoder.decode(bad)


def test_problems_that_cannot_be_decoded_are_errors() -> None:
    wcet = WcetTable({("tx", "c", "m"): 3, ("ty", "c", "m"): 2})
    low = platform([("c", ("m",), 2, False)])
    with pytest.raises(InputError, match=r"node app.x .* SIL 3\) can be bound to no core slot"):
        Decoder(Problem("t", (chain("x", "y"),), low, wcet,
                        safety=SafetySpec(sil={"x": 3}), cost_model=COSTS))
    with pytest.raises(InputError, match="cycle of channels without initial tokens"):
        Decoder(Problem("t", (chain("x", "y", cycle_tokens=0),), low, wcet, cost_model=COSTS))
    Decoder(Problem("t", (chain("x", "y", cycle_tokens=1),), low, wcet, cost_model=COSTS))
    with pytest.raises(InputError, match="no cost model"):
        Decoder(Problem("t", (chain("x", "y"),), platform([("c", ("m",), 4, True)]), wcet,
                        safety=SafetySpec(sil={"x": 2})))


def test_priorities_order_independent_nodes_on_one_core() -> None:
    """``s`` feeds ``x``, ``y`` and ``z``, all on one core: after ``s`` they
    run in the order of their priority keys, ties in layout order."""
    graph = SdfGraph("app", tuple(SdfActor(a, f"t{a}") for a in "sxyz"),
                     tuple(SdfChannel(f"s{a}", "s", a) for a in "xyz"))
    wcet = WcetTable({(f"t{a}", "c", "m"): 1 for a in "sxyz"})
    decoder = Decoder(Problem("t", (graph,), platform([("c", ("m",), 4, False)]), wcet))
    prio = decoder.layout.blocks["priority"].start
    for keys, order in (((0.9, 0.3, 0.6, 0.1), "szxy"), ((0.0, 0.5, 0.5, 0.5), "sxyz"),
                        ((0.2, 0.9, 0.1, 0.5), "syzx")):
        genome = [0.5] * decoder.layout.size
        genome[prio:prio + 4] = keys
        assert decoder.decode(genome).design.scenarios[SCENARIO] == \
            {0: tuple(f"app.{a}" for a in order)}


# ---------------------------------------------------------------------------
# Import rule
# ---------------------------------------------------------------------------
def imported(package: str) -> set[str]:
    """The safesadf subpackages and top-level modules imported by a subpackage."""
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


def test_decode_and_evaluate_do_not_import_each_other() -> None:
    """model <- patterns <- decode, evaluate <- search (docs/architecture.md#import-rule)."""
    assert {"model", "patterns", "design"} <= imported("decode") <= \
        {"model", "patterns", "design", "decode"}
    assert {"model", "patterns", "design"} <= imported("evaluate") <= \
        {"model", "patterns", "design", "evaluate"}
