"""Seeded random designs that fit their problem, for property tests.

A small decoder for tests only. Each actor gets a random admissible pattern.
Each firing node goes to a random core slot of a random pool, where:

* the core type can be certified to the node's SIL;
* the WCET table has an entry for the node in the slot's mode, which is fixed
  when the slot is first used;
* the placement relations with the partners already bound hold, copy by copy.

Each core is provisioned by :func:`safesadf.decode.provision.provision`. The
static orders are subsequences of one random topological order of the
dependencies without tokens, so they cannot deadlock.

``ExactBackend`` analyses models with the exact max-plus analysis, so that
tests that compare the evaluator with the checker need no SDF3.
"""
from __future__ import annotations

import random
from fractions import Fraction

from randmodels import random_order, to_plain
from safesadf.check import maxplus as mp
from safesadf.decode.provision import provision
from safesadf.design import Design, PatternChoice
from safesadf.evaluate.cost import DesignMismatch, NodeDemand
from safesadf.model.hsdf import unfold
from safesadf.model.platform import Slot
from safesadf.model.problem import Problem
from safesadf.patterns.superpose import Superposition, superpose


class ExactBackend:
    """An analysis back end on the exact max-plus analysis (floats of exact values)."""
    rel_tol = 1e-12

    def throughput(self, model) -> float:
        return float(mp.throughput(to_plain(model)))

    def latency(self, model, sequence, period, output) -> float:
        seq = {"repeat": sequence.repeat, "then": list(sequence.then),
               "forever": sequence.forever}
        return float(mp.latency(to_plain(model), seq, Fraction(period), output))


class _Retry(Exception):
    pass


def _holds(relation: str, a: Slot, b: Slot) -> bool:
    return {"SAME": a.index == b.index, "DIFFERENT": a.index != b.index,
            "DIFFERENT_FCR": a.fcr != b.fcr}.get(relation, a.core_type.model != b.core_type.model)


def random_design(problem: Problem, rng: random.Random,
                  sup: Superposition | None = None, tries: int = 500) -> Design:
    """A random design that fits ``problem`` (see the module docstring)."""
    if problem.catalogue is not None and sup is None:
        sup = superpose(problem)
    for _ in range(tries):
        try:
            return _attempt(problem, sup, rng)
        except _Retry:
            continue
    raise AssertionError(f"no random design fits problem {problem.name!r}")


def _attempt(problem: Problem, sup: Superposition | None, rng: random.Random) -> Design:
    slots = problem.platform.slots
    choice: dict[str, dict[str, str]] = {}
    nodes: list[tuple[str, object, str, int, int]] = []     # name, hsdf node, key, sil, baseline
    pairs: list[tuple[str, str, str]] = []
    graphs = {}
    for g in problem.applications:
        if sup is None:
            choice[g.name] = {a: "none" for a in g.actor_names}
            h, comp = unfold(g), {}
        else:
            s = sup.application(g.name)
            choice[g.name] = {a: rng.choice(ps) for a, ps in s.applicable.items()}
            h, comp = unfold(s.active_graph(choice[g.name])), s.slots
            for cp in s.copy_placements():
                if choice[g.name][cp.owner] in cp.patterns:
                    pairs.append((f"{g.name}.{h.copies(cp.u)[cp.copy].name}",
                                  f"{g.name}.{h.copies(cp.v)[cp.copy].name}", cp.relation))
        graphs[g.name] = h
        for n in h.nodes:
            c = comp.get(n.parent)
            owner = c.owner if c is not None else n.parent
            key = c.wcet_key if c is not None else problem.wcet_key(g.name, n.parent)
            base = problem.cost_model.baseline_cost(n.type) if problem.cost_model else 0
            nodes.append((f"{g.name}.{n.name}", n, key, problem.required_sil(g.name, owner), base))

    # one pool of slots for all applications, or one pool each (so that some
    # designs keep applications on disjoint cores)
    shared = rng.random() < 0.5

    def sample() -> list[int]:
        return rng.sample(range(len(slots)), rng.randint(1, min(len(slots), 6)))

    common = sample()
    pools = {g.name: common if shared else sample() for g in problem.applications}
    mode: dict[int, str] = {}
    binding: dict[str, int] = {}
    order = list(nodes)
    rng.shuffle(order)
    for name, _, key, sil, _ in order:
        def fits(s: int) -> list[str]:
            ct = slots[s].core_type
            if ct.max_sil < sil:
                return []
            for u, v, rel in pairs:
                other = v if u == name else u if v == name else None
                if other in binding and not _holds(rel, slots[s], slots[binding[other]]):
                    return []
            modes = [mode[s]] if s in mode else [m.name for m in ct.modes]
            return [m for m in modes if problem.wcet.get(key, ct.model, m) is not None]

        cands = [(s, ms) for s in pools[name.rpartition(".")[0]] if (ms := fits(s))] \
            or [(s, ms) for s in range(len(slots)) if (ms := fits(s))]
        if not cands:
            raise _Retry
        s, ms = rng.choice(cands)
        mode.setdefault(s, rng.choice(ms))
        binding[name] = s

    cores = {}
    for s in sorted(set(binding.values())):
        demands = [NodeDemand(n, s, sil, base) for n, _, _, sil, base in nodes if binding[n] == s]
        try:
            cores[s] = provision(problem, s, mode[s], demands)
        except DesignMismatch:
            raise _Retry from None

    # one random topological order per application, interleaved at random
    queues = {a: [f"{a}.{n}" for n in random_order(h, set(h.node_names), rng)]
              for a, h in graphs.items()}
    merged: list[str] = []
    while any(queues.values()):
        a = rng.choice([a for a, q in queues.items() if q])
        merged.append(queues[a].pop(0))
    orders: dict[int, list[str]] = {}
    for n in merged:
        orders.setdefault(binding[n], []).append(n)
    patterns = {f"{a}.{x}": PatternChoice(p) for a, c in choice.items() for x, p in c.items()}
    return Design(patterns, cores, {"nominal": orders}, problem=problem.name)
