"""Recovery bindings (docs/design.md#recovery-bindings): the nodes of an actor
that a loss takes and no pattern covers continue on surviving cores.

Exit test: an actor without a pattern survives the loss of its card through
its recovery binding, with the times computed by hand below; and random
genomes on the problems of :data:`PROBLEMS`, with recovery genes and with the
fixed rule, decode to designs that pass the independent checker.
``SAFESADF_RECOVERY_GENOMES`` (default 60) sets the genomes per problem and
way of recovery, ``SAFESADF_TEST_WORKERS`` the number of processes (default:
one per CPU, at most 8); genome ``i`` depends on ``i`` alone.

The hand-computed example: ``Src`` and ``K`` on card 0, ``P`` on card 1, with
execution times 1, 1 and 10 (``data/recovery``). The loss of card 1 moves
``P`` to card 0. Its state size is 4, so the migration takes 5 + 2 * 4 = 13.

* Nominal period 12: ``K`` ends one iteration on card 0 before ``Src`` starts
  the next, and ``P`` runs between them.
* Takeover 1 + (10 + 13) + 1 = 25, post-fault 12, all on card 0.
* Latency 12 + 25 = 37: the output of the iteration of the fault is lost, and
  the next one comes a takeover iteration later instead of a period.

The other tests check the meaning of the recovery genes and of the fixed rule
by recomputing them, the evaluator against the checker, the records that fail
for changed designs, the input errors, and the search.

The execution times, state sizes and SILs of the graphs from SafeDSE are its
own; the migration delays here are illustrative, and so is every value of
``data/recovery`` and ``data/risk``.
"""
from __future__ import annotations

import itertools
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from pathlib import Path

import numpy as np
import pytest
import yaml

from randdesigns import ExactBackend
from safesadf.check.checker import Checker, check
from safesadf.check.inputs import CheckInputError, read_problem
from safesadf.check.maxplus import Deadlock
from safesadf.check.structure import relation_holds as related
from safesadf.cli import main
from safesadf.decode import Decoder, key_index
from safesadf.design import CoreConfig, Design, DesignMismatch, PatternChoice
from safesadf.evaluate.analysis import analyse
from safesadf.evaluate.sdf3_backend import Sdf3Backend
from safesadf.model import InputError, RecoverySpec, load_problem
from safesadf.patterns.modes import (UNRESTRICTED, compose, health_model, restricted_orders,
                                     scenario_orders)
from safesadf.patterns.superpose import superpose
from safesadf.search import Settings, run
from safesadf.search.exhaustive import enumerate_designs
from safesadf.search.operators import BlockMutation, crossover_units

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CHAIN = DATA / "recovery" / "chain.yaml"

GENOMES = int(os.environ.get("SAFESADF_RECOVERY_GENOMES", "60"))
WORKERS = int(os.environ.get("SAFESADF_TEST_WORKERS", min(8, os.process_cpu_count() or 1)))
EVALUATED = 10                                  # every how many genomes to evaluate
WAYS = ("genes", "rule")


# ---------------------------------------------------------------------------
# Problems
# ---------------------------------------------------------------------------
def variant(where: Path, base: Path, safety: str, **replaced: Path | None) -> Path:
    """The problem file ``base`` with another safety specification, and other
    files under the keys ``replaced`` (``None``: without the key)."""
    where.mkdir(parents=True, exist_ok=True)
    doc = yaml.safe_load(base.read_text())
    for key, value in doc.items():
        if key != "name":
            doc[key] = [str(base.parent / v) for v in value] if isinstance(value, list) \
                else str(base.parent / value)
    (where / "safety.xml").write_text(safety)
    doc["safety"] = str(where / "safety.xml")
    doc.update({k: str(v) for k, v in replaced.items()})
    for key in (k for k, v in replaced.items() if v is None):
        del doc[key]
    path = where / "problem.yaml"
    path.write_text(yaml.safe_dump(doc))
    return path


RISK = ('<risk coverage="0.9" beta="0.02" beta_detected="0.01" mission_time="87600" '
        'repair_time="8" proof_test_interval="8760"/>')


def specification(actors: str = "", unit: str = "fcr", default: str = 'sil="0"',
                  recovery: str = 'restart="5" transfer="0.7"', attributes: str = "",
                  risk: str = "") -> str:
    """A safety file in which every actor recovers."""
    return (f'<safety fault_model="random_hw" fault_unit="{unit}" {attributes}>'
            f'<default {default} loss="recover"/>{actors}<recovery {recovery}/>{risk}</safety>')


RASTA_SILS = ('<actor name="frontEnd" sil="3"/><actor name="compJah" sil="3"/>'
              '<actor name="backEnd" sil="2"/>')

PROBLEMS = {
    # no pattern: every loss is a recovery
    "chain": lambda d: CHAIN,
    # the duplex standby covers some losses of P, a recovery the others
    "protected": lambda d: variant(d, DATA / "risk" / "chain.yaml", specification(
        '<actor name="P" sil="2"/>', risk=RISK)),
    # two scenarios of the application, triple modular redundancy, two applications
    "case_study": lambda d: variant(d, DATA / "case_study" / "case_study.yaml", specification(
        '<actor name="Avoid" sil="3"/><actor name="Stab" sil="3"/><actor name="Nav" sil="1"/>',
        risk=RISK)),
    # patterns without modes, mixed SILs, cores that can be partitioned
    "rasta": lambda d: variant(d, DATA / "problems" / "rasta_patterns.yaml", specification(
        RASTA_SILS, default='sil="1"', attributes='cost_profile="myklebust2015"')),
    # promotion forbidden, no partitioning: a core holds nodes of one SIL
    "one_sil": lambda d: variant(d, DATA / "problems" / "rasta_noiso.yaml", specification(
        RASTA_SILS, default='sil="1"', attributes='allow_promotion="false"')),
    # several firing copies per actor
    "multirate": lambda d: variant(d, DATA / "problems" / "jpeg_r3_mixed.yaml",
                                   specification()),
    # the fault takes one core of a card
    "cores": lambda d: variant(d, DATA / "problems" / "jpeg_r3_mixed.yaml",
                               specification(unit="core")),
}


@pytest.fixture(scope="module")
def problems(tmp_path_factory) -> dict[str, Path]:
    return {name: make(tmp_path_factory.mktemp(name)) for name, make in PROBLEMS.items()}


@cache
def instance(path: Path, way: str) -> tuple[Decoder, Checker]:
    return Decoder(load_problem(path), recovery=way), Checker(path)


def genome(name: str, size: int, i: int) -> list[float]:
    """Genome ``i``: all zeros, ones and halves, then uniform random ones."""
    if i < 3:
        return [(0.0, 1.0, 0.5)[i]] * size
    rng = random.Random(f"recovery:{name}:{i}")
    return [rng.random() for _ in range(size)]


# ---------------------------------------------------------------------------
# The hand-computed example
# ---------------------------------------------------------------------------
SRC, P, K = "chain.Src", "chain.P", "chain.K"
NONE = {a: PatternChoice("none") for a in (SRC, P, K)}


def example(problem, to: dict[str, int] | None = None, home: dict[str, int] | None = None
            ) -> Design:
    """``Src`` and ``K`` on slot 0, ``P`` on slot 1; the loss of a card moves
    its nodes to the other one, or to ``to``."""
    home = home or {SRC: 0, P: 1, K: 0}
    to = {SRC: 1, P: 0, K: 1, **(to or {})}
    h = compose(problem, NONE, home, recover=lambda loss: {c: to[c] for c in loss.copies})
    used = {*home.values(), *h.recovery.values()}
    return Design(NONE, {s: CoreConfig("default", 0) for s in sorted(used)},
                  scenario_orders(h, [SRC, P, K]), problem=problem.name)


@pytest.mark.parametrize("backend", [
    ExactBackend, pytest.param(Sdf3Backend, marks=pytest.mark.sdf3)])
def test_an_actor_without_a_pattern_survives_the_loss_of_its_card(tmp_path, backend) -> None:
    p = load_problem(CHAIN)
    d = example(p)
    assert d.scenarios["nominal"] == {0: (SRC, K), 1: (P,)}
    assert d.scenarios["takeover_f1"] == d.scenarios["post_f1"] == {0: (SRC, P, K)}
    analyser = backend()
    a = analyse(p, d, analyser)
    near = lambda x: pytest.approx(x, rel=max(analyser.rel_tol * 4, 1e-9))  # noqa: E731
    t = a.timing
    assert t.exec_time["takeover_f1"] == {SRC: 1, P: 10 + 13, K: 1}
    assert t.exec_time["post_f1"] == {SRC: 1, P: 10, K: 1}
    assert t.mode_periods("chain") == near({
        "nominal": 12, "takeover_f1": 25, "post_f1": 12,
        # Src and K move to card 1: 1 + 5 + 2 * 1 and 1 + 5 + 2 * 2
        "takeover_f0": 8 + 10 + 10, "post_f0": 12})
    # after the loss of card 0, Src need not wait for K on card 0 (1 less)
    assert t.latency("chain") == near({"f0": 12 + 28 - 1, "f1": 12 + 25})
    assert t.health.service("post_f1", "chain") == "operational"
    assert a.feasible

    d.save(tmp_path / "design.json")
    a.save(tmp_path / "evaluation.json")
    r = check(CHAIN, tmp_path / "design.json", tmp_path / "evaluation.json")
    assert r.ok, [x.detail for x in r.failed()]
    assert r.figures["mode_periods"]["chain"]["takeover_f1"] == 25
    assert r.figures["latency"]["chain"]["f1"] == 37
    assert [x.subject for x in r.records_of("recovery")] == ["loss of f0", "loss of f1"]


def test_a_card_that_only_takes_over_nodes_is_bought_and_can_fail(tmp_path) -> None:
    p = load_problem(CHAIN)
    shared, own = example(p), example(p, to={P: 2})
    h = health_model(p, own)
    assert [(u.name, sorted(u.members), sorted(u.guests)) for u in h.units] == [
        ("f0", [K, SRC], []), ("f1", [P], [K, SRC]), ("f2", [], [P])]
    assert h.service("post_f2", "chain") == "nominal"
    a, b = analyse(p, shared, ExactBackend()), analyse(p, own, ExactBackend())
    # one more card (10) with one more core (5); the development is the same
    assert b.costs.hardware == a.costs.hardware + 15
    assert b.costs.development == a.costs.development
    assert {s: u for s, (u, _) in b.memory.items()} == {0: 3, 1: 4 + 3, 2: 4}
    assert {s: u for s, (u, _) in a.memory.items()} == {0: 3 + 4, 1: 4 + 3}
    # an undetected failure of the empty card is latent, as that of a cold spare
    chain = b.risk.applications["chain"].chain
    assert ("nominal", "latent_f2") in chain.rates
    assert ("nominal", "unsafe") in chain.rates
    own.save(tmp_path / "design.json")
    b.save(tmp_path / "evaluation.json")
    assert check(CHAIN, tmp_path / "design.json", tmp_path / "evaluation.json").ok


def test_a_second_failure_hits_where_the_nodes_are_then() -> None:
    """After the loss of card 1, P runs on card 0; a failure of card 2, which
    then holds nothing, has no effect, and one of card 0 ends the service."""
    p = load_problem(CHAIN)
    d = example(p, to={SRC: 2, K: 2})
    rates = analyse(p, d, ExactBackend()).risk.applications["chain"].chain.rates
    after = {b: r for (a, b), r in rates.items() if a == "post_f1"}
    io, channel = 5e-7, 5e-6
    assert after["safe"] == pytest.approx(0.9 * io)
    assert after["unsafe"] == pytest.approx(0.1 * io)
    # after the loss of card 0, Src and K run on card 2 and P on card 1
    after = {b: r for (a, b), r in rates.items() if a == "post_f0"}
    assert after["safe"] == pytest.approx(0.9 * 2 * channel)


@pytest.mark.parametrize(("restart", "transfer", "state", "delay"), [
    (5, "2", 4, 13), (0, "0", 8, 0), (3, "0", 8, 3), (0, "0.1", 10, 1), (0, "0.1", 11, 2),
    (1, "0.7", 3, 4)])
def test_the_migration_delay_is_rounded_up_exactly(restart, transfer, state, delay) -> None:
    # 0.1 * 10 is 1 and not a little more, as it would be with binary fractions
    from fractions import Fraction

    from safesadf.check.inputs import Safety
    assert RecoverySpec(restart, Fraction(transfer)).delay(state) == delay
    assert Safety(migration=(restart, Fraction(transfer))).migration_time(state) == delay


# ---------------------------------------------------------------------------
# Exit test: random genomes
# ---------------------------------------------------------------------------
BOUNDED = ("period", "mode_period", "latency", "memory")


def judge(job: tuple[str, Path, str, int]) -> tuple[list[str], Counter]:
    """Decode genome ``i`` twice and check the design; every
    ``EVALUATED``-th design is evaluated too, unless the decoder broke a rule
    for it (the search does not evaluate such a design either), and the
    checker recomputes the figures. Returns what is wrong and what was seen."""
    name, path, way, i = job
    decoder, checker = instance(path, way)
    x = genome(name, decoder.layout.size, i)
    decoded = decoder.decode(x)
    design = decoded.design
    wrong, seen = [], Counter(designs=1)
    if decoder.decode(x).design.to_json() != design.to_json():
        wrong.append("a second decoding gives another design")
    with tempfile.TemporaryDirectory(prefix="safesadf-test-") as tmp:
        design.save(Path(tmp) / "design.json")
        evaluation = found = None
        if i % EVALUATED == 0 and not decoded.violations:
            evaluation = Path(tmp) / "evaluation.json"
            found = analyse(decoder.problem, design, ExactBackend(), decoder.superposition,
                            with_risk=decoder.problem.safety.risk is not None)
            found.save(evaluation)
        report = checker.check(Path(tmp) / "design.json", evaluation)
    broken = {r.kind for r in report.failed()
              if not (r.kind in BOUNDED and r.data.get("computed") is True)}
    if decoded.violations:
        # the decoder says which rule it could not keep, and the checker agrees
        seen["infeasible for the decoder"] += 1
        expected = {{"placement": "placement", "promotion": "sil", "wcet": "wcet"}[v.kind]
                    for v in decoded.violations}
        if not expected <= broken:
            wrong.append(f"the decoder reports {decoded.violations}, the checker {broken}")
        return [f"{name}, {way}, genome {i}: {w}" for w in wrong], seen
    if broken:
        wrong += [f"{r.kind} {r.subject}: {r.detail}" for r in report.failed()
                  if r.kind in broken]
    if found is not None:
        seen["evaluated"] += 1
        if found.feasible != report.ok:
            wrong.append(f"the evaluation finds {found.violations}, the checker "
                         f"{[r.detail for r in report.failed()]}")
    if not all(r.data.get("computed") is True for r in report.records_of("period")):
        wrong.append("no exact period")
    seen["within every bound"] += report.ok
    moves = [r for r in report.records_of("recovery")]
    seen["designs that recover"] += bool(moves)
    seen["moved nodes"] += sum(len(r.data["moved"]) for r in moves)
    home = {s for order in [design.scenarios[n] for n in design.scenarios
                            if n.startswith("nominal")] for s in order} | set(design.idle)
    seen["designs with a card for recovery only"] += bool(set(design.cores) - home)
    return [f"{name}, {way}, genome {i}: {w}" for w in wrong], seen


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("name", list(PROBLEMS))
def test_random_genomes_decode_to_designs_that_pass_the_checker(problems, name, way) -> None:
    jobs = [(name, problems[name], way, i) for i in range(GENOMES + 3)]
    seen: Counter = Counter()
    with ProcessPoolExecutor(WORKERS) as pool:
        for wrong, counts in pool.map(judge, jobs,
                                      chunksize=max(1, min(50, len(jobs) // (8 * WORKERS)))):
            if wrong:
                pool.shutdown(wait=False, cancel_futures=True)
            assert not wrong, wrong
            seen += counts
    print(f"{name}, {way}: {dict(seen)}")
    assert seen["designs"] == GENOMES + 3
    assert seen["designs that recover"] > 0
    if name in ("chain", "multirate", "cores"):         # nothing restricts the placement
        assert seen["infeasible for the decoder"] == 0
        assert seen["designs that recover"] == seen["designs"]


@pytest.mark.parametrize("way, i", [("genes", 1086), ("rule", 1480)])
def test_a_core_that_no_recovery_may_use_without_promotion_is_reported(problems, way, i) -> None:
    """Random genomes for which every core that can host the SIL 3 nodes after
    a loss already holds nodes of another SIL. Promotion is forbidden: the
    decoder reports it, the evaluator refuses the design and the checker
    rejects it."""
    decoder, checker = instance(problems["one_sil"], way)
    decoded = decoder.decode(genome("one_sil", decoder.layout.size, i))
    assert {v.kind for v in decoded.violations} == {"promotion"}
    assert {v.subject.split(" on loss of ")[0] for v in decoded.violations} == {
        "c_rasta.frontEnd", "c_rasta.compJah"}
    with pytest.raises(DesignMismatch, match="forbids promotion"):
        analyse(decoder.problem, decoded.design, ExactBackend(), decoder.superposition,
                with_risk=False)
    with tempfile.TemporaryDirectory(prefix="safesadf-test-") as tmp:
        decoded.design.save(Path(tmp) / "design.json")
        assert checker.check(Path(tmp) / "design.json").failed("sil")


# ---------------------------------------------------------------------------
# What the genes and the rule mean
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("name", ["chain", "multirate", "cores"])
def test_recovery_slots_follow_from_the_genome(problems, name, way) -> None:
    """Without patterns and with promotion allowed, the candidates of a lost
    node are the slots of the other units where the WCET table allows it."""
    decoder = Decoder(load_problem(problems[name]), recovery=way)
    p, layout = decoder.problem, decoder.layout
    slots = p.platform.slots
    unit = (lambda s: s) if name == "cores" else (lambda s: slots[s].fcr)
    names = [n.name for n in layout.nodes]
    assert layout.blocks["recovery"] == (slice(layout.size - len(names), layout.size)
                                         if way == "genes" else slice(layout.size, layout.size))
    for i in range(30):
        x = genome(name, layout.size, i)
        d = decoder.decode(x).design
        gene = dict(zip(names, x[layout.blocks["recovery"]]))
        modes = [s.core_type.modes[0].name for s in slots]
        for g, k in zip(layout.modes, x[layout.blocks["mode"]]):
            modes[g.slot] = g.modes[key_index(k, len(g.modes))]
        home = dict(d.binding("nominal"))
        assert sorted(home) == sorted(names)
        in_use = set(home.values())

        def time(n: str, s: int) -> int | None:
            return p.wcet.get(layout.nodes[names.index(n)].keys[0], slots[s].core_type.model,
                              modes[s])
        for u in sorted({unit(s) for s in home.values()}):
            now = {n: s for n, s in home.items() if unit(s) != u}
            for n in (n for n in names if unit(home[n]) == u):
                options = [s.index for s in slots
                           if unit(s.index) != u and time(n, s.index) is not None]
                if way == "genes":
                    now[n] = options[key_index(gene[n], len(options))]
                else:
                    now[n] = min(options, key=lambda s: (
                        s not in in_use, sum(time(m, t) for m, t in now.items() if t == s), s))
                in_use.add(now[n])
            tag = f"{'s' if name == 'cores' else 'f'}{u}"
            assert dict(d.binding(f"post_{tag}")) == now
            assert dict(d.binding(f"takeover_{tag}")) == now


def test_a_matching_pattern_reaction_takes_precedence(problems) -> None:
    """With the cold duplex standby, the loss of the primary alone starts the
    spare; nothing of P moves. Its neighbours without a pattern recover. No
    reaction covers the loss of the detector and the spare together: the
    detector moves, and the spare, which does not fire, does not."""
    p = load_problem(problems["protected"])
    patterns = {SRC: PatternChoice("none"), K: PatternChoice("none"),
                P: PatternChoice("duplex_standby", "cold")}
    slots = superpose(p).scenario("chain", None).slots
    spare, detector = (next(f"chain.{n}" for n, s in slots.items()
                            if s.roles.get("duplex_standby") == role)
                       for role in ("backup", "detector"))
    asked = {}

    def recover(loss):
        asked[loss.unit.name] = set(loss.copies)
        return {c: 3 for c in loss.copies}
    binding = {SRC: 0, K: 0, detector: 2, P: 1, spare: 2}
    h = compose(p, patterns, binding, recover=recover)
    assert asked == {"f0": {SRC, K}, "f2": {detector}}
    assert spare in h.scenario("takeover_f1").firing
    # the detector is lost with the primary: no reaction covers both
    h = compose(p, patterns, {**binding, detector: 1}, recover=recover)
    assert asked["f1"] == {P, detector}
    assert h.service("post_f1", "chain") == "operational"
    assert h.binding("post_f1")[P] == 3


def test_a_fail_safe_actor_on_the_card_stops_the_application(tmp_path) -> None:
    text = specification('<actor name="K" loss="fail_safe"/><actor name="Src" loss="drop"/>')
    p = load_problem(variant(tmp_path, CHAIN, text))
    asked = []

    def recover(loss):
        asked.append((loss.unit.name, loss.copies))
        return {c: 2 for c in loss.copies}
    h = compose(p, NONE, {SRC: 0, P: 0, K: 0}, recover=recover)
    assert h.names == ("nominal",) and not asked
    h = compose(p, NONE, {SRC: 0, P: 0, K: 1}, recover=recover)
    assert asked == [("f0", (P,))]                      # Src is dropped, P moves
    assert set(h.scenario("post_f0").firing) == {P, K}
    assert h.service("post_f0", "chain") == "degraded"


def test_nothing_changes_for_problems_without_recovery() -> None:
    p = load_problem(DATA / "risk" / "chain.yaml")
    assert not p.recovers
    genes, rule = Decoder(p), Decoder(p, recovery="rule")
    assert genes.layout.size == rule.layout.size
    assert genes.layout.blocks["recovery"] == slice(genes.layout.size, genes.layout.size)
    x = genome("none", genes.layout.size, 7)
    assert genes.decode(x).design.to_json() == rule.decode(x).design.to_json()


# ---------------------------------------------------------------------------
# Rules the decoder cannot keep, and input errors
# ---------------------------------------------------------------------------
def after_a_loss(problems, name: str, count: int):
    """The first ``count`` designs of a problem that break a rule only after a
    loss, with the broken rules as (node, unit)."""
    decoder, _ = instance(problems[name], "genes")
    for i in range(400):
        decoded = decoder.decode(genome(name, decoder.layout.size, i))
        late = [v.subject.split(" on loss of ") for v in decoded.violations]
        if late and all(len(x) == 2 for x in late):
            assert {v.kind for v in decoded.violations} == {"placement"}
            yield decoded.design, late
            count -= 1
            if not count:
                return
    raise AssertionError(f"too few genomes of {name} break a rule after a loss")


def test_a_relation_is_broken_only_when_no_placement_keeps_it(problems) -> None:
    """The patterns of ``rasta`` have no reaction to a loss, so each channel
    that a card takes must move; some of them spread their channels over all
    cards that carry SIL 3, and none is left. Brute force over the slots of
    the lost nodes of the actor finds no placement either."""
    decoder, checker = instance(problems["rasta"], "genes")
    p = checker.problem
    slots = p.platform.slots
    app = "c_rasta"
    for design, late in after_a_loss(problems, "rasta", 40):
        home = dict(design.binding("nominal"))
        choice = {a.rpartition(".")[2]: c.pattern for a, c in design.patterns.items()}
        active = checker.patterns.active(app, choice)
        key = {f"{app}.{f.name}": f.node.key for f in active.firings.values()}
        owner = {f"{app}.{f.name}": f.node.owner for f in active.firings.values()}
        mode = {s: c.mode for s, c in design.cores.items()}
        for node, unit in late:
            card = int(unit[1:])
            lost = [n for n in home if owner[n] == owner[node] and slots[home[n]].card == card]
            left = {n: s for n, s in home.items() if slots[s].card != card}
            pairs = [(f"{app}.{x.u}", f"{app}.{x.v}", x.relation) for x in active.pairs
                     if x.owner == owner[node]]
            options = [[s.index for s in slots if s.card != card
                        and s.core.max_sil >= p.safety.required(app, owner[n])
                        and any(p.wcet.time(key[n], s.core.model, m) is not None for m in
                                ([mode[s.index]] if s.index in mode else s.core.modes))]
                       for n in lost]
            for chosen in itertools.product(*options):
                at = {**left, **dict(zip(lost, chosen))}
                assert not all(related(r, slots[at[u]], slots[at[v]]) for u, v, r in pairs
                               if u in at and v in at)


def test_a_recovery_may_break_the_promotion_rule(tmp_path) -> None:
    """Two cards of one core, promotion forbidden, ``P`` at SIL 2 and the
    others at SIL 0: at home they have a card each, after a loss they do not."""
    platform = tmp_path / "platform.xml"
    platform.write_text((DATA / "risk" / "platform.xml").read_text().replace(
        'max_instances="3"', 'max_instances="1"'))
    path = variant(tmp_path / "p", CHAIN, specification(
        '<actor name="P" sil="2"/>', attributes='allow_promotion="false"'),
        platform=platform, patterns=None)
    for way in WAYS:
        decoder, checker = instance(path, way)
        for i in range(20):
            decoded = decoder.decode(genome("promotion", decoder.layout.size, i))
            assert {(v.kind, v.subject) for v in decoded.violations} == {
                ("promotion", f"{n} on loss of f{s}")
                for n, s in decoded.design.binding("nominal").items()}
            assert "sil" in {r.kind for r in check_design(path, decoded.design,
                                                          tmp_path).failed()}


@pytest.mark.parametrize(("safety", "message"), [
    ('<safety><default loss="recover"/></safety>', "<recovery"),
    ('<safety fault_unit="node"><default loss="recover"/>'
     '<recovery restart="1" transfer="1"/></safety>', "node"),
    ('<safety><actor name="P" loss="recover"/><recovery restart="1"/></safety>', "transfer"),
    ('<safety><actor name="P" loss="recover"/><recovery transfer="1"/></safety>', "restart"),
    ('<safety><default loss="recover"/><recovery restart="-1" transfer="1"/></safety>',
     "restart"),
    ('<safety><default loss="recover"/><recovery restart="1.5" transfer="1"/></safety>',
     "restart"),
    ('<safety><default loss="recover"/><recovery restart="1" transfer="inf"/></safety>',
     "transfer"),
    ('<safety><default loss="recover"/><recovery restart="1" transfer="-0.5"/></safety>',
     "transfer"),
    ('<safety><default loss="recover"/><recovery restart="1" transfer="1"/>'
     '<recovery restart="1" transfer="1"/></safety>', "second"),
])
def test_input_errors(tmp_path, safety, message) -> None:
    path = variant(tmp_path, CHAIN, safety)
    with pytest.raises(InputError, match=message) as e:
        load_problem(path)
    assert "safety.xml" in str(e.value)
    with pytest.raises(CheckInputError):
        read_problem(path)


def test_an_actor_that_only_one_card_can_host_cannot_recover(tmp_path) -> None:
    platform = tmp_path / "platform.xml"
    platform.write_text((DATA / "risk" / "platform.xml").read_text().replace(
        'max_instances="3"', 'max_instances="1"').replace(
        'model="core"', 'model="io_core"', 1))
    wcet = tmp_path / "WCETs.xml"
    text = (DATA / "risk" / "WCETs.xml").read_text().replace('processor="default"',
                                                             'processor="core"')
    wcet.write_text(text)
    path = variant(tmp_path / "p", CHAIN, specification(), platform=platform, wcet=wcet)
    with pytest.raises(InputError, match="chain.Src has loss='recover'.*only one card"):
        Decoder(load_problem(path))


def test_what_does_not_support_recovery_says_so() -> None:
    p = load_problem(CHAIN)
    with pytest.raises(InputError, match="does not list recovery bindings"):
        next(enumerate_designs(p))
    with pytest.raises(ValueError, match="recovery 'best'"):
        Decoder(p, recovery="best")
    with pytest.raises(ValueError, match="recovery 'best'"):
        Settings(recovery="best")
    with pytest.raises(ValueError, match="without a migration delay"):
        compose(p, NONE, {SRC: 0, P: 1, K: 0}, hypothesis=UNRESTRICTED,
                recover=lambda loss: {c: 2 for c in loss.copies})
    with pytest.raises(DesignMismatch, match="no recovery slots"):
        compose(p, NONE, {SRC: 0, P: 1, K: 0})
    with pytest.raises(DesignMismatch, match="not a surviving slot"):
        compose(p, NONE, {SRC: 0, P: 1, K: 0}, recover=lambda loss: {c: 1 for c in loss.copies})
    h = health_model(p, example(p))
    with pytest.raises(ValueError, match="one sequence of all copies"):
        restricted_orders(h, "post_f1", {0: [SRC, K], 1: [P]})


# ---------------------------------------------------------------------------
# The checker rejects what is wrong
# ---------------------------------------------------------------------------
def altered(d: Design, change) -> Design:
    doc = json.loads(d.to_json())
    change(doc)
    return Design.from_dict(doc)


def orders(doc: dict, scenarios: tuple[str, ...], per: dict[int, list[str]]) -> None:
    for s in scenarios:
        doc["scenarios"][s] = [{"slot": k, "order": v} for k, v in per.items()]


F1 = ("takeover_f1", "post_f1")


@pytest.mark.parametrize(("change", "kind", "error"), [
    # P stays on the lost card
    (lambda doc: orders(doc, F1, {0: [SRC, K], 1: [P]}), "recovery", DesignMismatch),
    # a healthy node moves too
    (lambda doc: orders(doc, F1, {0: [SRC, P], 2: [K]}), "recovery", DesignMismatch),
    # two slots for one loss
    (lambda doc: orders(doc, ("post_f1",), {0: [SRC, K], 2: [P]}), "recovery", DesignMismatch),
    # the order on the new slot contradicts the data dependencies
    (lambda doc: orders(doc, F1, {0: [P, SRC, K]}), "order", Deadlock),
    # the recovered node is missing
    (lambda doc: orders(doc, ("post_f1",), {0: [SRC, K]}), "recovery", DesignMismatch),
    (lambda doc: doc["scenarios"].pop("post_f1"), "scenarios", DesignMismatch),
])
def test_the_checker_rejects_wrong_moves(tmp_path, change, kind, error) -> None:
    p = load_problem(CHAIN)
    d = example(p, to={SRC: 2})                         # slot 2 is in use
    assert check_design(CHAIN, d, tmp_path).ok
    wrong = altered(d, change)
    report = check_design(CHAIN, wrong, tmp_path)
    assert kind in {r.kind for r in report.failed()}
    with pytest.raises(error):
        analyse(p, wrong, ExactBackend())


def check_design(problem: Path, d: Design, tmp: Path, evaluation: dict | None = None):
    d.save(tmp / "design.json")
    if evaluation is None:
        return check(problem, tmp / "design.json")
    (tmp / "evaluation.json").write_text(json.dumps(evaluation))
    return check(problem, tmp / "design.json", tmp / "evaluation.json")


def test_the_checker_rejects_wrong_figures(tmp_path) -> None:
    p = load_problem(CHAIN)
    d = example(p, to={P: 2})
    right = analyse(p, d, ExactBackend()).to_dict()
    assert check_design(CHAIN, d, tmp_path, right).ok

    def failing(change) -> set[str]:
        doc = json.loads(json.dumps(right))
        change(doc)
        return {r.kind for r in check_design(CHAIN, d, tmp_path, doc).failed()}

    # the migration delay is left out
    assert "wcet" in failing(lambda e: e["execution_times"]["takeover_f1"].update({P: 10}))
    # the state is counted on one of the two slots only
    assert failing(lambda e: e["memory"][2].update(used=0)) == {"memory"}
    # the card for recovery is not paid, or the node is developed twice
    assert failing(lambda e: e["costs"].update(hardware=e["costs"]["hardware"] - 15,
                                               total=e["costs"]["total"] - 15)) == {"cost"}
    assert failing(lambda e: e["costs"].update(development=e["costs"]["development"] + 100,
                                               total=e["costs"]["total"] + 100)) == {"cost"}
    assert failing(lambda e: e["latency"]["chain"].update(f1=24.0)) == {"latency"}
    assert failing(lambda e: e["risk"]["applications"]["chain"].update(
        pfh=e["risk"]["applications"]["chain"]["pfh"] * 1.001)) == {"risk"}


def test_the_checker_rejects_a_recovery_that_breaks_a_placement_relation(problems, tmp_path
                                                                         ) -> None:
    for design, late in after_a_loss(problems, "rasta", 10):
        failed = [r for r in check_design(problems["rasta"], design, tmp_path).failed()
                  if r.kind == "placement"]
        for node, unit in late:
            assert any(node in r.data["nodes"] and r.subject.endswith(f"after the loss of {unit}")
                       for r in failed)
        assert all("after the loss of" in r.subject for r in failed)


def test_a_node_is_developed_once_to_the_higher_sil(tmp_path) -> None:
    """``K`` at SIL 0 is on a core at SIL 0 and recovers on one at SIL 3, not
    partitioned: it is developed to SIL 3, once."""
    p = load_problem(CHAIN)
    d = example(p)
    high = Design(d.patterns, {0: CoreConfig("default", 0), 1: CoreConfig("default", 3)},
                  d.scenarios, problem=d.problem)
    c = analyse(p, high, ExactBackend()).costs
    m = p.cost_profile.multiplier
    base = {n.type: p.cost_model.baseline_cost(n.type) for n in p.applications[0].actors}
    # P is on slot 1 at home; Src and K recover there
    assert c.development == sum(base.values()) * m(3) // 100
    assert c.promotion == sum(base.values()) * (m(3) - m(0)) // 100
    assert check_design(CHAIN, high, tmp_path, analyse(p, high, ExactBackend()).to_dict()).ok


# ---------------------------------------------------------------------------
# Search and command line
# ---------------------------------------------------------------------------
def test_operators_of_the_recovery_block(problems) -> None:
    layout = instance(problems["protected"], "genes")[0].layout
    block = layout.blocks["recovery"]
    assert [n for n in layout.names if n.startswith("recovery[")] == \
        [f"recovery[{layout.nodes[i].name}]" for i in layout.recovery]
    owner = {block.start + k: layout.nodes[i].owner for k, i in enumerate(layout.recovery)}
    for unit in crossover_units(layout):
        mine = [k for k in unit if k in owner]
        assert len({owner[k] for k in mine}) <= 1
        if mine:                                        # all of the actor, with its binding
            assert len(mine) == sum(o == owner[mine[0]] for o in owner.values())
            assert layout.blocks["binding"].start + layout.recovery[mine[0] - block.start] in unit
    rng = np.random.default_rng(1)
    X = rng.random((4000, layout.size))
    still = {b: 0.0 for b in layout.blocks if b != "recovery"}
    Y = BlockMutation(layout, still, join=0.5)._do(None, X, random_state=rng)
    changed = Y != X
    assert not np.delete(changed, np.r_[block], axis=1).any()
    assert changed[:, block].sum(axis=1).mean() == pytest.approx(1.0, abs=0.1)
    rows, cols = np.nonzero(changed)
    copied = np.mean([Y[r, c] in np.delete(X[r, block], c - block.start)
                      for r, c in zip(rows, cols)])
    assert copied == pytest.approx(0.5, abs=0.05)


@pytest.mark.parametrize("way", WAYS)
def test_a_search_with_recovery(tmp_path, way) -> None:
    settings = Settings(evaluations=120, pop_size=20, seed=2, recovery=way,
                        objectives=("total_cost", "period", "pfh"))
    r = run(CHAIN, settings, out=tmp_path / "a", backend=ExactBackend)
    assert r.front and r.checked
    assert json.loads((tmp_path / "a" / "run.json").read_text())["settings"]["recovery"] == way
    again = run(CHAIN, Settings(**{**settings.__dict__, "workers": 2}), out=tmp_path / "b",
                backend=ExactBackend)
    assert [m.digest for m in again.front] == [m.digest for m in r.front]
    assert (tmp_path / "a" / "evaluations.csv").read_text() == \
        (tmp_path / "b" / "evaluations.csv").read_text()
    assert any(health_model(load_problem(CHAIN), m.design).moves for m in r.front)
    assert not math.isinf(r.best("pfh"))


@pytest.mark.sdf3
def test_the_command_line(tmp_path, capsys) -> None:
    out = tmp_path / "run"
    assert main(["search", str(CHAIN), "--out", str(out), "--evaluations", "40",
                 "--pop-size", "10", "--recovery", "rule"]) == 0
    assert "pass the checker" in capsys.readouterr().out
    example(load_problem(CHAIN)).save(tmp_path / "design.json")
    assert main(["analyse", str(CHAIN), str(tmp_path / "design.json"), "--check"]) == 0
    text = capsys.readouterr().out
    assert "recovery from loss of f1: chain.P slot 1 -> 0" in text
    assert "checker: pass" in text


def test_decoding_does_not_depend_on_the_process(problems) -> None:
    code = ("import sys; sys.path.insert(0, 'tests')\n"
            "from pathlib import Path\n"
            "from test_recovery import genome, instance\n"
            "from hashlib import sha256\n"
            "d, _ = instance(Path(sys.argv[1]), 'genes')\n"
            "print(sha256(''.join(d.decode(genome('case_study', d.layout.size, i)).design"
            ".to_json() for i in range(20)).encode()).hexdigest())\n")
    found = {subprocess.run([sys.executable, "-c", code, str(problems["case_study"])], cwd=ROOT,
                            env={**os.environ, "PYTHONHASHSEED": seed}, check=True,
                            capture_output=True, text=True).stdout for seed in ("1", "2")}
    assert len(found) == 1
