"""Seeded random models for property tests.

Graphs are consistent, connected and live; bindings are random; static orders
are random topological orders of the dependencies without tokens, so they
cannot deadlock. All execution times are illustrative.

``to_plain`` converts an :class:`FsmSadf` into the plain-data input of the
exact analysis in :mod:`safesadf.check.maxplus`.
"""
from __future__ import annotations

import random
from math import gcd

from safesadf.evaluate.bag import HsdfScenario, build, token_names
from safesadf.model.hsdf import HsdfGraph, unfold
from safesadf.model.fsmsadf import Channel, FsmSadf, Scenario, State
from safesadf.model.sdf import SdfActor, SdfChannel, SdfGraph


def to_plain(model: FsmSadf) -> dict:
    """The model as plain data for :mod:`safesadf.check.maxplus`."""
    return {
        "scenarios": {
            s.name: {
                "actors": dict(s.exec_time),
                "channels": [{"name": c.name, "src": c.src, "dst": c.dst, "prod": c.prod,
                              "cons": c.cons, "tokens": list(c.tokens), "free": c.free}
                             for c in s.channels],
            } for s in model.scenarios},
        "states": {q.name: {"scenario": q.scenario, "next": list(q.successors)}
                   for q in model.states},
        "initial": model.initial,
    }


# --------------------------------------------------------------------------
# Graphs
# --------------------------------------------------------------------------
def _has_zero_token_cycle(h: HsdfGraph) -> bool:
    succ: dict[str, list[str]] = {n: [] for n in h.node_names}
    indegree = dict.fromkeys(h.node_names, 0)
    for e in h.edges:
        if e.tokens == 0:
            succ[e.src].append(e.dst)
            indegree[e.dst] += 1
    ready = [n for n, d in indegree.items() if d == 0]
    seen = 0
    while ready:
        n = ready.pop()
        seen += 1
        for m in succ[n]:
            indegree[m] -= 1
            if indegree[m] == 0:
                ready.append(m)
    return seen != len(indegree)


def random_sdf(rng: random.Random, max_actors: int = 5) -> SdfGraph:
    """A consistent, connected and live multi-rate graph.

    Actors ``a0 .. a<n-1>``; forward channels (to a higher index) carry no
    tokens, backward channels and self-loops carry a random number. A
    backward channel from the last actor to ``a0``, an ancestor of every
    actor, makes sure there is a cycle. If the unfolded graph has a cycle
    without tokens, the backward channels get one iteration's worth of tokens.
    """
    n = rng.randint(2, max_actors)
    names = [f"a{i}" for i in range(n)]
    q = {a: rng.choice((1, 1, 2, 3)) for a in names}
    spec: list[tuple[str, str, int, int, int, bool]] = []    # src, dst, prod, cons, tokens, back

    def rates(u: str, v: str) -> tuple[int, int]:
        g, m = gcd(q[u], q[v]), rng.choice((1, 1, 2))
        return m * q[v] // g, m * q[u] // g

    def add(u: str, v: str, back: bool) -> None:
        p, c = rates(u, v)
        per_iteration = q[u] * p
        tokens = rng.randint(c if u == v else 0, 2 * per_iteration) if back else 0
        spec.append((u, v, p, c, tokens, back))

    for i in range(1, n):
        add(names[rng.randrange(i)], names[i], back=False)
    for _ in range(rng.randint(0, n - 1)):
        i, j = sorted(rng.sample(range(n), 2))
        add(names[i], names[j], back=False)
    add(names[-1], names[0], back=True)
    for _ in range(rng.randint(0, 2)):
        i, j = sorted(rng.sample(range(n), 2))
        add(names[j], names[i], back=True)
    if rng.random() < 0.3:
        a = rng.choice(names)
        add(a, a, back=True)

    def graph(items) -> SdfGraph:
        return SdfGraph("g", tuple(SdfActor(a, a) for a in names),
                        tuple(SdfChannel(f"ch{k}", u, v, p, c, d)
                              for k, (u, v, p, c, d, _) in enumerate(items)))

    g = graph(spec)
    if _has_zero_token_cycle(unfold(g)):
        reps = g.repetition_vector()
        spec = [(u, v, p, c, max(d, reps[u] * p) if back else d, back)
                for u, v, p, c, d, back in spec]
        g = graph(spec)
        assert not _has_zero_token_cycle(unfold(g))
    return g


def random_order(h: HsdfGraph, active: set[str], rng: random.Random) -> list[str]:
    """A random topological order of the active nodes over the edges without
    tokens."""
    succ: dict[str, list[str]] = {n: [] for n in active}
    indegree = dict.fromkeys(active, 0)
    for e in h.edges:
        if e.tokens == 0 and e.src in active and e.dst in active:
            succ[e.src].append(e.dst)
            indegree[e.dst] += 1
    ready = sorted(n for n in active if indegree[n] == 0)
    order: list[str] = []
    while ready:
        n = ready.pop(rng.randrange(len(ready)))
        order.append(n)
        for m in succ[n]:
            indegree[m] -= 1
            if indegree[m] == 0:
                ready.append(m)
    assert len(order) == len(active), "the graph has a cycle without tokens"
    return order


# --------------------------------------------------------------------------
# Mapped models
# --------------------------------------------------------------------------
def _mapped(rng: random.Random, name: str, h: HsdfGraph, actors: list[str],
            cores: list[str], order: list[str] | None = None,
            binding: dict[str, str] | None = None) -> HsdfScenario:
    active = {n.name for n in h.nodes if n.parent in actors}
    exec_time = {n: rng.randint(1, 9) for n in sorted(active)}
    binding = binding or {n: rng.choice(cores) for n in sorted(active)}
    order = order or random_order(h, active, rng)
    schedule = {c: [n for n in order if binding[n] == c] for c in cores}
    return HsdfScenario(name, h, exec_time, {c: o for c, o in schedule.items() if o})


def _random_transitions(rng: random.Random, states: list[str]) -> dict[str, list[str]]:
    transitions = {s: rng.sample(states, rng.randint(1, len(states))) for s in states}
    while True:
        reached, stack = {states[0]}, [states[0]]
        while stack:
            for d in transitions[stack.pop()]:
                if d not in reached:
                    reached.add(d)
                    stack.append(d)
        missing = [s for s in states if s not in reached]
        if not missing:
            return transitions
        transitions[rng.choice(sorted(reached))].append(missing[0])


def random_instance(seed: int, scenarios: int) -> FsmSadf:
    """A random mapped model with one or three scenarios.

    With three: ``s0`` runs every actor, ``s1`` leaves one actor out (its
    tokens are parked), ``s2`` leaves out a core that ``s0`` uses (its token
    is parked); bindings, orders and execution times differ per scenario, and
    the transitions are random with every state reachable from ``s0``.
    """
    rng = random.Random(seed)
    g = random_sdf(rng)
    h = unfold(g)
    actors = list(g.actor_names)
    if scenarios == 1:
        cores = [f"c{i}" for i in range(rng.randint(1, 4))]
        return build(f"r{seed}", [_mapped(rng, "s0", h, actors, cores)],
                     {"s0": ["s0"]}, initial="s0")
    assert scenarios == 3
    cores = [f"c{i}" for i in range(rng.randint(2, 4))]
    s0 = _mapped(rng, "s0", h, actors, cores)
    dropped = rng.choice(actors)
    s1 = _mapped(rng, "s1", h, [a for a in actors if a != dropped], cores)
    idle = rng.choice(sorted(s0.schedule))
    s2 = _mapped(rng, "s2", h, actors, [c for c in cores if c != idle])
    names = ["s0", "s1", "s2"]
    return build(f"r{seed}", [s0, s1, s2], _random_transitions(rng, names), initial="s0")


def deadlocked_instance(seed: int) -> FsmSadf:
    """A one-scenario model whose static order contradicts a dependency without
    tokens: the destination of such an edge runs before its source on the
    same core."""
    rng = random.Random(seed)
    g = random_sdf(rng)
    h = unfold(g)
    zero = [e for e in h.edges if e.tokens == 0 and e.src != e.dst]
    edge = rng.choice(zero)
    cores = [f"c{i}" for i in range(rng.randint(1, 3))]
    active = set(h.node_names)
    binding = {n: rng.choice(cores) for n in sorted(active)}
    binding[edge.dst] = binding[edge.src]
    order = random_order(h, active, rng)
    order.remove(edge.dst)
    order.insert(0, edge.dst)
    scenario = _mapped(rng, "s0", h, list(g.actor_names), cores, order=order, binding=binding)
    return build(f"d{seed}", [scenario], {"s0": ["s0"]}, initial="s0")


def unbound_models(seed: int) -> tuple[FsmSadf, FsmSadf]:
    """One random graph without binding, as a multi-rate scenario and as its
    unfolded single-rate scenario. Every copy of an actor has the actor's
    execution time; the two must have the same throughput."""
    rng = random.Random(seed)
    g = random_sdf(rng)
    h = unfold(g)
    times = {a: rng.randint(1, 9) for a in g.actor_names}
    sdf = Scenario("s", times, tuple(
        Channel(c.name, c.src, c.dst, token_names(c.name, c.initial_tokens), c.prod, c.cons)
        for c in g.channels))
    hsdf = Scenario("s", {n.name: times[n.parent] for n in h.nodes}, tuple(
        Channel(e.name, e.src, e.dst, token_names(e.name, e.tokens)) for e in h.edges))
    state = (State("q", "s", ("q",)),)
    return (FsmSadf(f"sdf{seed}", (sdf,), state, "q"),
            FsmSadf(f"hsdf{seed}", (hsdf,), state, "q"))
