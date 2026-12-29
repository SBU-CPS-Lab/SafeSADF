"""SDF to HSDF unfolding with provenance.

Derived from SafeDSE (``tools/hsdf.py``, BSD-3-Clause, see NOTICE): the
rewiring rule and the three unfolding checks. Differences: the result is
immutable and validated on construction, a node names its parent actor rather
than an index, nodes and edges get stable names, and no auto-concurrency
self-loops are added (docs/design.md#sdf-to-hsdf-unfolding).

An actor that fires ``q`` times per iteration becomes ``q`` nodes, its firing
copies, so that each copy can be bound and ordered on its own. Every node
keeps its provenance: ``parent`` (the SDF actor) and ``copy_index``
(0 to ``q - 1``).

The rewiring rule is the standard one. For a channel with production rate
``p``, consumption rate ``c`` and ``d`` initial tokens, let ``T = q[src] * p``
be the number of tokens it carries per iteration. Token ``k`` (``0 <= k < T``)
is produced by copy ``k // p`` of the source and consumed by copy
``((k + d) % T) // c`` of the destination; the HSDF edge that carries it has
``(k + d) // T`` initial tokens.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from .errors import InputError
from .sdf import SdfGraph


@dataclass(frozen=True)
class HsdfNode:
    """A firing copy of an SDF actor.

    ``type``, ``exec_time`` and ``state_size`` are those of the parent actor;
    ``exec_time`` is the nominal time of the graph file, not a WCET.
    """
    name: str
    parent: str
    copy_index: int
    type: str
    exec_time: int = 0
    state_size: int = 0


@dataclass(frozen=True)
class HsdfEdge:
    """A single-rate edge from node ``src`` to node ``dst`` with ``tokens``
    initial tokens.

    ``channel`` is the SDF channel it comes from and ``index`` the number
    ``k`` of the token of that channel it carries in an iteration.
    """
    name: str
    src: str
    dst: str
    tokens: int
    channel: str
    index: int
    token_size: int = 0


@dataclass(frozen=True)
class HsdfGraph:
    """An unfolded graph: every node fires once per iteration.

    ``repetition`` is the repetition vector of the SDF graph it was unfolded
    from: the number of copies of each parent actor.
    """
    name: str
    nodes: tuple[HsdfNode, ...]
    edges: tuple[HsdfEdge, ...]
    repetition: Mapping[str, int]
    _by_name: Mapping[str, HsdfNode] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "edges", tuple(self.edges))
        object.__setattr__(self, "repetition", MappingProxyType(dict(self.repetition)))
        by_name = {n.name: n for n in self.nodes}
        if len(by_name) != len(self.nodes):
            raise InputError(f"HSDF graph {self.name!r} has two nodes with the same name")
        object.__setattr__(self, "_by_name", MappingProxyType(by_name))
        copies: dict[str, set[int]] = {}
        for n in self.nodes:
            copies.setdefault(n.parent, set()).add(n.copy_index)
        if set(copies) != set(self.repetition):
            raise InputError(f"HSDF graph {self.name!r}: the parents of its nodes "
                             f"{sorted(copies)} differ from its repetition vector "
                             f"{sorted(self.repetition)}")
        for parent, indices in copies.items():
            if indices != set(range(self.repetition[parent])):
                raise InputError(f"HSDF graph {self.name!r}: actor {parent!r} fires "
                                 f"{self.repetition[parent]} times, but its copies are "
                                 f"{sorted(indices)}")
        edge_names: set[str] = set()
        for e in self.edges:
            if e.name in edge_names:
                raise InputError(f"HSDF graph {self.name!r} has two edges named {e.name!r}")
            edge_names.add(e.name)
            for end in (e.src, e.dst):
                if end not in by_name:
                    raise InputError(f"HSDF edge {e.name!r} refers to unknown node {end!r}")
            if e.tokens < 0:
                raise InputError(f"HSDF edge {e.name!r} has a negative token count")

    def node(self, name: str) -> HsdfNode:
        try:
            return self._by_name[name]
        except KeyError:
            raise KeyError(f"HSDF graph {self.name!r} has no node {name!r}") from None

    @property
    def node_names(self) -> tuple[str, ...]:
        return tuple(n.name for n in self.nodes)

    def copies(self, parent: str) -> tuple[HsdfNode, ...]:
        """The copies of an SDF actor, in the order of their copy index."""
        found = sorted((n for n in self.nodes if n.parent == parent),
                       key=lambda n: n.copy_index)
        if not found:
            raise KeyError(f"HSDF graph {self.name!r} has no copies of {parent!r}")
        return tuple(found)


def node_name(actor: str, copy_index: int, repetitions: int) -> str:
    """``actor`` when it fires once per iteration, else ``actor__<copy>``."""
    return actor if repetitions == 1 else f"{actor}__{copy_index}"


def indexed_actors(graphs: Iterable[SdfGraph]) -> frozenset[str]:
    """The actors that fire more than once per iteration in some of
    ``graphs``, the scenario graphs of one application. Their copies are named
    by index in every scenario, so that a copy keeps its name where the actor
    fires once (docs/design.md#sdf-to-hsdf-unfolding)."""
    return frozenset(a for g in graphs for a, n in g.repetition_vector().items() if n > 1)


def edge_name(channel: str, index: int, per_iteration: int) -> str:
    """``channel`` when it carries one token per iteration, else ``channel__<k>``."""
    return channel if per_iteration == 1 else f"{channel}__{index}"


def _check_unreserved(kind: str, name: str, graph: str) -> None:
    # Generated names use '__' as a separator and a leading '_' for elements
    # that the binding-aware graph adds; an input name of that form could
    # collide with them (docs/design.md#sdf-to-hsdf-unfolding).
    if name.startswith("_") or "__" in name:
        raise InputError(f"graph {graph!r}: {kind} name {name!r} starts with '_' or "
                         f"contains '__'; these are reserved for generated names")


def unfold(g: SdfGraph, indexed: Collection[str] = frozenset()) -> HsdfGraph:
    """Unfold an SDF graph into its HSDF graph with provenance.

    The copies of the actors in ``indexed`` are named ``actor__<copy>`` even
    when the actor fires once (:func:`indexed_actors`).

    Raises :class:`InputError` for an inconsistent or disconnected graph (from
    the repetition vector) and for names reserved for generated elements.
    A graph that is already single-rate unfolds to itself: the same node and
    edge names, one edge per channel with its initial tokens.
    """
    for a in g.actors:
        _check_unreserved("actor", a.name, g.name)
    for c in g.channels:
        _check_unreserved("channel", c.name, g.name)
    q = g.repetition_vector()

    def copy(actor: str, k: int) -> str:
        return f"{actor}__{k}" if actor in indexed else node_name(actor, k, q[actor])

    nodes = [HsdfNode(copy(a.name, k), a.name, k, a.type,
                      a.exec_time, a.state_size)
             for a in g.actors for k in range(q[a.name])]

    edges: list[HsdfEdge] = []
    for c in g.channels:
        total = q[c.src] * c.prod
        if total != q[c.dst] * c.cons:
            raise AssertionError(f"channel {c.name!r}: balance broken by the repetition "
                                 f"vector ({q[c.src]}*{c.prod} != {q[c.dst]}*{c.cons})")
        for k in range(total):
            src_copy = k // c.prod
            dst_copy = ((k + c.initial_tokens) % total) // c.cons
            edges.append(HsdfEdge(
                name=edge_name(c.name, k, total),
                src=copy(c.src, src_copy),
                dst=copy(c.dst, dst_copy),
                tokens=(k + c.initial_tokens) // total,
                channel=c.name, index=k, token_size=c.token_size))

    return HsdfGraph(name=g.name, nodes=tuple(nodes), edges=tuple(edges), repetition=q)


def check_unfolding(g: SdfGraph, h: HsdfGraph) -> list[str]:
    """The three properties of a correct unfolding; an empty list means all hold.

    1. The node count is the sum of the repetition vector.
    2. Every channel's initial tokens are distributed over its HSDF edges
       without loss or gain.
    3. Every channel has as many HSDF edges as it carries tokens per
       iteration.
    """
    problems: list[str] = []
    q = g.repetition_vector()
    if len(h.nodes) != sum(q.values()):
        problems.append(f"node count {len(h.nodes)} != sum of the repetition vector "
                        f"{sum(q.values())}")
    tokens: dict[str, int] = {}
    count: dict[str, int] = {}
    for e in h.edges:
        tokens[e.channel] = tokens.get(e.channel, 0) + e.tokens
        count[e.channel] = count.get(e.channel, 0) + 1
    for c in g.channels:
        if tokens.get(c.name, 0) != c.initial_tokens:
            problems.append(f"channel {c.name!r}: {c.initial_tokens} initial tokens in the "
                            f"SDF graph but {tokens.get(c.name, 0)} on its HSDF edges")
        expected = q[c.src] * c.prod
        if count.get(c.name, 0) != expected:
            problems.append(f"channel {c.name!r}: expected {expected} HSDF edges, got "
                            f"{count.get(c.name, 0)}")
    return problems
