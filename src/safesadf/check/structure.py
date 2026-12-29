"""What fires under a pattern choice, worked out by the checker.

From the problem alone, this module derives:

* each actor's admissible patterns;
* the names of the component slots;
* the graph that a pattern choice makes active;
* that graph unfolded into firing copies;
* the placement relations between copies.

It follows the rules of docs/design.md (sections "Guarded superposition",
"Admissible patterns", "SDF to HSDF unfolding") and shares no code with
:mod:`safesadf.patterns` or :mod:`safesadf.evaluate`. Where an independent
formulation exists, it is used, so that agreement is evidence:

* The chosen patterns are applied directly to the application graph. There
  is no superposition followed by filtering of guards.
* The unfolding works from the consumer side. Each consumed token is traced
  back to its producer. The evaluator traces each produced token forward to
  its consumer.
* Placeability is a plain backtracking search over slots, without the
  evaluator's symmetry reduction.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from math import gcd, lcm

from .inputs import OWNER, OWNER_PLACEHOLDER, App, Pattern, Problem, ScenarioApp, Slot

NO_PATTERN = "none"


class StructureError(ValueError):
    """The inputs do not admit the structure a design needs."""


@dataclass(frozen=True)
class SdfNode:
    """A node of the active graph: an application actor (``role`` is
    ``owner``) or a component slot of ``owner``. ``key`` keys the WCET table,
    ``cost_type`` the cost model's baseline; ``state`` is the state size."""
    name: str
    owner: str
    role: str
    pattern: str
    key: str
    cost_type: str
    state: int


@dataclass(frozen=True)
class Edge:
    """A channel of the active graph (``prod``/``cons`` rates) or of the
    unfolded graph (both 1). ``name`` identifies its tokens across the
    scenarios of an application: an application channel by its name, a
    pattern's edge by its actor and roles."""
    src: str
    dst: str
    prod: int
    cons: int
    tokens: int
    name: str = ""


@dataclass(frozen=True)
class Pair:
    """Nodes ``u`` and ``v`` of the active graph must satisfy ``relation``."""
    u: str
    v: str
    relation: str
    owner: str
    pattern: str


@dataclass(frozen=True)
class Firing:
    """A firing copy: copy ``copy`` of the active-graph node ``node``."""
    name: str
    node: SdfNode
    copy: int


@dataclass(frozen=True)
class Active:
    """One application under a pattern choice, unfolded."""
    app: str
    nodes: Mapping[str, SdfNode]
    channels: tuple[Edge, ...]
    pairs: tuple[Pair, ...]
    repetition: Mapping[str, int]
    firings: Mapping[str, Firing]
    edges: tuple[Edge, ...]
    several: frozenset[str] = frozenset()

    def copy_name(self, node: str, k: int) -> str:
        return copy_name(node, k, self.repetition[node], self.several)


# ---------------------------------------------------------------------------
# Repetition vector and unfolding
# ---------------------------------------------------------------------------
def repetition(nodes: list[str], channels: list[Edge]) -> dict[str, int]:
    """The smallest positive solution of ``q[src]·prod = q[dst]·cons``; the
    graph must be connected and consistent."""
    links: dict[str, list[tuple[str, Fraction]]] = {n: [] for n in nodes}
    for c in channels:
        links[c.src].append((c.dst, Fraction(c.prod, c.cons)))
        links[c.dst].append((c.src, Fraction(c.cons, c.prod)))
    ratio = {nodes[0]: Fraction(1)}
    todo = [nodes[0]]
    while todo:
        u = todo.pop()
        for v, r in links[u]:
            if v not in ratio:
                ratio[v] = ratio[u] * r
                todo.append(v)
            elif ratio[v] != ratio[u] * r:
                raise StructureError(f"the graph is inconsistent at {u!r} -> {v!r}")
    if len(ratio) != len(nodes):
        raise StructureError(f"the graph is not connected: {sorted(set(nodes) - set(ratio))} "
                             f"cannot be reached from {nodes[0]!r}")
    scale = lcm(*(f.denominator for f in ratio.values()))
    whole = {n: int(f * scale) for n, f in ratio.items()}
    g = gcd(*whole.values())
    return {n: whole[n] // g for n in nodes}


def copy_name(node: str, k: int, q: int, several: frozenset[str] = frozenset()) -> str:
    """The name of copy ``k`` of a node that fires ``q`` times. The nodes in
    ``several`` fire more than once in some scenario of their application;
    their copies carry the index in every scenario."""
    return node if q == 1 and node not in several else f"{node}__{k}"


def unfold(channels: tuple[Edge, ...], q: Mapping[str, int],
           several: frozenset[str] = frozenset()) -> tuple[Edge, ...]:
    """The edges between firing copies, traced from the consumer.

    Copy ``j`` of the destination takes the stream positions
    ``s = j·cons .. j·cons + cons - 1`` of the channel. The first ``d``
    positions are the initial tokens. Position ``s`` holds the token that
    the source produces as its ``s - d``-th in the iteration ``δ`` before,
    where ``δ = -⌊(s - d) / T⌋`` and ``T`` tokens pass per iteration. That
    token comes from copy ``⌊((s - d) mod T) / prod⌋``, over an edge with
    ``δ`` initial tokens.
    """
    out: list[Edge] = []
    for c in channels:
        per_iteration = q[c.src] * c.prod
        for j in range(q[c.dst]):
            for i in range(c.cons):
                s = j * c.cons + i - c.tokens
                back = -(s // per_iteration)
                producer = (s % per_iteration) // c.prod
                out.append(Edge(copy_name(c.src, producer, q[c.src], several),
                                copy_name(c.dst, j, q[c.dst], several), 1, 1, back,
                                f"{c.name}/{j}.{i}"))
    return tuple(out)


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------
def relation_holds(relation: str, a: Slot, b: Slot) -> bool:
    """``SAME``: one slot; ``DIFFERENT``: two slots; ``DIFFERENT_FCR``: two
    cards; ``DIVERSE``: two core types."""
    if relation == "SAME":
        return a.index == b.index
    if relation == "DIFFERENT":
        return a.index != b.index
    if relation == "DIFFERENT_FCR":
        return a.card != b.card
    if relation == "DIVERSE":
        return a.core.model != b.core.model
    raise StructureError(f"unknown placement relation {relation!r}")


class Patterns:
    """Admissible patterns, slot layout and active graphs of a problem."""

    def __init__(self, problem: Problem) -> None:
        self.problem = problem
        self.faults = problem.safety.faults
        self._admissible: dict[tuple[str, str], tuple[str, ...]] = {}
        self._why: dict[tuple[str, str, str], str] = {}
        self._slots: dict[tuple[str, str], dict[tuple[str, str], int]] = {}
        self._several: dict[str, set[str]] = {}
        for app in problem.apps:
            self._several[app.name] = {actor for _, g in app.graphs
                                       for actor, n in _firings(g).items() if n > 1}
            names = {a.name for a in app.actors}
            for a in app.actors:
                ok = self._common(app, a.name)
                self._admissible[(app.name, a.name)] = ok
                self._slots[(app.name, a.name)] = self._layout(ok)
                for (pid, role), k in self._slots[(app.name, a.name)].items():
                    if slot_name(a.name, k) in names:
                        raise StructureError(f"application {app.name!r}: component slot "
                                             f"{slot_name(a.name, k)!r} collides with an actor")

    # ---- admissibility ---------------------------------------------------
    def admissible(self, app: str, actor: str) -> tuple[str, ...]:
        return self._admissible[(app, actor)]

    def why_not(self, app: str, actor: str, pid: str) -> str | None:
        """Why a pattern may not protect the actor, or ``None`` if it may."""
        if pid in self._admissible[(app, actor)]:
            return None
        return self._why.get((app, actor, pid), f"pattern {pid!r} is not in the catalogue")

    def _common(self, app: App | ScenarioApp, actor: str) -> tuple[str, ...]:
        """The patterns admissible in every scenario graph that holds the
        actor (docs/design.md#applications-with-scenarios)."""
        found = [set(self._decide(g, actor)) for _, g in app.graphs
                 if any(a.name == actor for a in g.actors)]
        both = set.intersection(*found)
        if self.problem.catalogue is None:
            return (NO_PATTERN,)
        return tuple(p.id for p in self.problem.catalogue if p.id in both)

    def _decide(self, app: App, actor: str) -> tuple[str, ...]:
        p = self.problem
        if p.catalogue is None:
            return (NO_PATTERN,)
        need = p.safety.required(app.name, actor)
        chosen = []
        for pat in p.catalogue:
            if need not in pat.sils:
                why = f"it achieves SIL {sorted(pat.sils)}, the actor requires SIL {need}"
            elif not self.faults <= pat.faults:
                why = (f"it covers {sorted(pat.faults)}, the fault model needs "
                       f"{sorted(self.faults)}")
            else:
                why = self._unplaceable(app, actor, pat, need)
            if why is None:
                chosen.append(pat.id)
            else:
                self._why.setdefault((app.name, actor, pat.id), why)
        return tuple(chosen)

    def role_keys(self, app: App, actor: str, pat: Pattern) -> dict[str, str]:
        owner_key = self.problem.wcet_key(app.actor(actor))
        return {OWNER: owner_key,
                **{r: t.replace(OWNER_PLACEHOLDER, owner_key) for r, t in pat.components}}

    def _unplaceable(self, app: App, actor: str, pat: Pattern, need: int) -> str | None:
        """``None`` when the roles can be placed on the platform: each on a
        slot whose type is certifiable to ``need`` and has a WCET entry for
        the role's key in some mode, and every applicable relation holding
        pairwise. Plain backtracking over all slots."""
        p = self.problem
        keys = self.role_keys(app, actor, pat)
        roles = list(pat.roles)
        candidates = {r: [s for s in p.platform.slots if s.core.max_sil >= need
                          and any(p.wcet.time(keys[r], s.core.model, m) is not None
                                  for m in s.core.modes)] for r in roles}
        pairs = [(pl.relation, x, y) for pl in pat.placement
                 if pl.fault is None or pl.fault in self.faults
                 for i, x in enumerate(pl.members) for y in pl.members[i + 1:]]
        placed: dict[str, Slot] = {}

        def place(i: int) -> bool:
            if i == len(roles):
                return True
            r = roles[i]
            for s in candidates[r]:
                here = {**placed, r: s}
                if all(relation_holds(rel, here[x], here[y]) for rel, x, y in pairs
                       if r in (x, y) and x in here and y in here):
                    placed[r] = s
                    if place(i + 1):
                        return True
                    del placed[r]
            return False

        if place(0):
            return None
        return f"its roles {roles} cannot be placed on the platform at SIL {need}"

    # ---- slots -----------------------------------------------------------
    def _layout(self, pids: tuple[str, ...]) -> dict[tuple[str, str], int]:
        """Slot of every (pattern, role): the admissible patterns in catalogue
        order, each component in the first slot of its ``wcet_type`` that the
        same pattern does not use yet, else a new slot."""
        types: list[str] = []
        where: dict[tuple[str, str], int] = {}
        for pid in pids:
            if self.problem.catalogue is None:
                continue
            taken: set[int] = set()
            for role, wcet_type in self.problem.pattern(pid).components:
                k = next((i for i, t in enumerate(types) if t == wcet_type and i not in taken), None)
                if k is None:
                    k = len(types)
                    types.append(wcet_type)
                taken.add(k)
                where[(pid, role)] = k
        return where

    def slot_names(self, app: str, actor: str) -> dict[str, dict[str, str]]:
        """Every component slot of the actor: name -> {pattern: role}."""
        out: dict[str, dict[str, str]] = {}
        for (pid, role), k in self._slots[(app, actor)].items():
            out.setdefault(slot_name(actor, k), {})[pid] = role
        return out

    def node(self, app: str, actor: str, pid: str, role: str) -> str:
        if role == OWNER:
            return actor
        return slot_name(actor, self._slots[(app, actor)][(pid, role)])

    # ---- active graph ----------------------------------------------------
    def active(self, app_name: str, choice: Mapping[str, str],
               scenario: str | None = None) -> Active:
        """The application with the chosen patterns applied, unfolded: for an
        application with scenarios, the graph of ``scenario``. ``choice``
        gives every actor an admissible pattern.

        A pattern adds its components, its edges, and a copy of every channel
        into the owner for each role in its ``input_fanout``. When the
        pattern's output comes from a voter, every channel that leaves the
        owner leaves the voter instead, fan-out copies included; only the
        pattern's own edges still leave the owner
        (docs/design.md#guarded-superposition)."""
        p = self.problem
        whole = p.app(app_name)
        app = whole.scenarios[scenario] if isinstance(whole, ScenarioApp) else whole
        nodes: dict[str, SdfNode] = {}
        for a in app.actors:
            nodes[a.name] = SdfNode(a.name, a.name, OWNER, choice[a.name], p.wcet_key(a), a.type,
                                    a.state)
        pats = {a.name: (p.pattern(choice[a.name]) if p.catalogue is not None else None)
                for a in app.actors}

        def producer(actor: str) -> str:
            pat = pats[actor]
            if pat is None or pat.output_from == OWNER:
                return actor
            return self.node(app.name, actor, pat.id, pat.output_from)

        def cname(i: int, c) -> str:
            return c.name or f"ch{i}"

        channels = [Edge(producer(c.src), c.dst, c.prod, c.cons, c.tokens, cname(i, c))
                    for i, c in enumerate(app.channels)]
        pairs: list[Pair] = []
        for a in app.actors:
            pat = pats[a.name]
            if pat is None:
                continue
            keys = self.role_keys(app, a.name, pat)
            for role, _ in pat.components:
                n = self.node(app.name, a.name, pat.id, role)
                nodes[n] = SdfNode(n, a.name, role, pat.id, keys[role], keys[role], a.state)
            for src, dst, tokens in pat.edges:
                channels.append(Edge(self.node(app.name, a.name, pat.id, src),
                                     self.node(app.name, a.name, pat.id, dst), 1, 1, tokens,
                                     f"{a.name}:{src}>{dst}"))
            for role in pat.fanout:
                for i, c in enumerate(app.channels):
                    if c.dst == a.name:
                        channels.append(Edge(producer(c.src),
                                             self.node(app.name, a.name, pat.id, role),
                                             c.prod, c.cons, c.tokens, f"{cname(i, c)}>{role}"))
            for pl in pat.placement:
                if pl.fault is not None and pl.fault not in self.faults:
                    continue
                for i, x in enumerate(pl.members):
                    for y in pl.members[i + 1:]:
                        pairs.append(Pair(self.node(app.name, a.name, pat.id, x),
                                          self.node(app.name, a.name, pat.id, y),
                                          pl.relation, a.name, pat.id))
        q = repetition(list(nodes), channels)
        # a component fires as often as its owner, in every scenario
        several = frozenset(n for n, node in nodes.items()
                            if node.owner in self._several[app.name])
        names = [(copy_name(n, k, q[n], several), node, k)
                 for n, node in nodes.items() for k in range(q[n])]
        return Active(app.name, nodes, tuple(channels), tuple(pairs), q,
                      {name: Firing(name, node, k) for name, node, k in names},
                      unfold(tuple(channels), q, several), several)


def _firings(g: App) -> dict[str, int]:
    """How often every actor of an application graph fires per iteration."""
    return repetition([a.name for a in g.actors],
                      [Edge(c.src, c.dst, c.prod, c.cons, c.tokens, c.name) for c in g.channels])


def slot_name(actor: str, k: int) -> str:
    """Component slot ``k`` of an actor (docs/design.md#names-of-pattern-components)."""
    return f"{actor}_c{k}"
