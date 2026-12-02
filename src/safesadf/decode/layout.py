"""The genome layout: what each gene of the fixed-length genome decides.

A genome is a vector of random keys, reals in [0, 1], in four blocks
(docs/design.md#genome-and-decoder):

``pattern``   one gene per actor with more than one admissible pattern; it
              picks the actor's pattern from the admissible ones, in
              catalogue order
``binding``   one gene per node of the unfolded superposed graph (every
              firing copy of every actor and of every component slot, active
              or not); it picks the node's core slot from the candidates the
              decoder offers when it places the node
``priority``  one gene per node, in the same order; the lower key goes first
              in list scheduling
``mode``      one gene per core slot whose type has more than one operating
              mode; it picks the mode of that slot

A gene ``k`` that picks from a list of ``n`` entries takes entry
``floor(k * n)``, the last one for ``k = 1`` (:func:`key_index`). The genes of
nodes that do not fire under the chosen patterns are not read.

The nodes are listed in the order in which the decoder places them:
applications in problem order, actors in the order of the application file,
and for each firing copy ``k`` of an actor, its copy ``k`` followed by copy
``k`` of each of its component slots. The nodes of one actor copy form a
*group*: placement relations hold between copy ``k`` of related nodes
(docs/design.md#guarded-superposition), so related nodes are placed one after
the other.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.model.hsdf import HsdfGraph, unfold
from safesadf.model.problem import Problem
from safesadf.patterns.superpose import Superposition

NO_PATTERN = "none"
BLOCKS = ("pattern", "binding", "priority", "mode")


def key_index(key: float, n: int) -> int:
    """The entry of a list of ``n`` that the random key ``key`` in [0, 1]
    picks: ``floor(key * n)``, and the last entry for ``key = 1``."""
    if n < 1:
        raise ValueError(f"a key picks from a list of at least one entry, not {n}")
    return min(int(key * n), n - 1)


@dataclass(frozen=True)
class PatternGene:
    """The pattern gene of an actor (``app.actor``) with more than one
    admissible pattern; ``options`` in catalogue order."""
    actor: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class NodeSlot:
    """A node of the unfolded superposed graph, with one binding and one
    priority gene.

    ``name`` is ``app.node``; ``node`` the node's name in the unfolded graph;
    ``parent`` the SDF node it is a copy of (an actor or a component slot);
    ``owner`` the application actor it belongs to (``app.actor``); ``copy``
    its copy index. ``key`` is its WCET-table key, ``task_type`` the task type
    that prices its development, ``required`` the SIL its owner requires and
    ``baseline`` its development cost at multiplier 100 (0 without a cost
    model). ``patterns`` is ``None`` for an actor, which always fires, and for
    a component slot the owner's patterns under which it fires. ``group``
    numbers the actor copy the node belongs to.
    """
    name: str
    app: str
    node: str
    parent: str
    owner: str
    copy: int
    key: str
    task_type: str
    required: int
    baseline: int
    patterns: frozenset[str] | None
    group: int

    def active(self, choice: Mapping[str, str]) -> bool:
        """Whether the node fires when the actors take ``choice``
        (``app.actor`` -> pattern)."""
        return self.patterns is None or choice[self.owner] in self.patterns


@dataclass(frozen=True)
class ModeGene:
    """The mode gene of a core slot whose type has several modes; ``modes``
    in the order of the platform file."""
    slot: int
    modes: tuple[str, ...]


@dataclass(frozen=True)
class Layout:
    """The genome layout of a problem (see the module docstring).

    ``fixed`` maps each actor without a pattern gene to its only pattern.
    ``graphs`` holds the unfolded superposed graph of each application.
    """
    patterns: tuple[PatternGene, ...]
    nodes: tuple[NodeSlot, ...]
    modes: tuple[ModeGene, ...]
    fixed: Mapping[str, str]
    graphs: Mapping[str, HsdfGraph] = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "patterns", tuple(self.patterns))
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "modes", tuple(self.modes))
        object.__setattr__(self, "fixed", MappingProxyType(dict(self.fixed)))
        object.__setattr__(self, "graphs", MappingProxyType(dict(self.graphs)))

    @property
    def blocks(self) -> Mapping[str, slice]:
        """The slice of the genome that each block occupies."""
        p, n, m = len(self.patterns), len(self.nodes), len(self.modes)
        return MappingProxyType({"pattern": slice(0, p), "binding": slice(p, p + n),
                                 "priority": slice(p + n, p + 2 * n),
                                 "mode": slice(p + 2 * n, p + 2 * n + m)})

    @property
    def size(self) -> int:
        return len(self.patterns) + 2 * len(self.nodes) + len(self.modes)

    @property
    def lower(self) -> tuple[float, ...]:
        """Lower bound of every gene (for pymoo's ``xl``)."""
        return (0.0,) * self.size

    @property
    def upper(self) -> tuple[float, ...]:
        """Upper bound of every gene (for pymoo's ``xu``)."""
        return (1.0,) * self.size

    @property
    def names(self) -> tuple[str, ...]:
        """A name per gene: ``pattern[app.actor]``, ``binding[app.node]``,
        ``priority[app.node]``, ``mode[<slot>]``."""
        return (tuple(f"pattern[{g.actor}]" for g in self.patterns)
                + tuple(f"binding[{n.name}]" for n in self.nodes)
                + tuple(f"priority[{n.name}]" for n in self.nodes)
                + tuple(f"mode[{g.slot}]" for g in self.modes))

    @property
    def actors(self) -> tuple[str, ...]:
        """Every actor (``app.actor``), in layout order."""
        out: dict[str, None] = {}
        for n in self.nodes:
            out.setdefault(n.owner, None)
        return tuple(out)


def build_layout(problem: Problem, superposition: Superposition | None = None) -> Layout:
    """The genome layout of ``problem``. ``superposition`` is the problem's
    superposition; it is required when the problem has a pattern catalogue
    and ignored otherwise."""
    problem.require_static("the genome decoder")
    if problem.catalogue is not None and superposition is None:
        raise ValueError("the problem has a pattern catalogue: pass its superposition")
    cost_model = problem.cost_model
    pattern_genes: list[PatternGene] = []
    fixed: dict[str, str] = {}
    nodes: list[NodeSlot] = []
    graphs: dict[str, HsdfGraph] = {}
    group = 0
    for g in problem.applications:
        app_sup = superposition.application(g.name) if problem.catalogue is not None else None
        h = unfold(app_sup.graph if app_sup is not None else g)
        graphs[g.name] = h
        copies: dict[str, list] = {}
        for n in sorted(h.nodes, key=lambda n: n.copy_index):
            copies.setdefault(n.parent, []).append(n)
        for a in g.actors:
            q = f"{g.name}.{a.name}"
            options = app_sup.applicable[a.name] if app_sup is not None else (NO_PATTERN,)
            if len(options) > 1:
                pattern_genes.append(PatternGene(q, tuple(options)))
            else:
                fixed[q] = options[0]
            slots = sorted((s for s in app_sup.slots.values() if s.owner == a.name),
                           key=lambda s: s.index) if app_sup is not None else []
            owner_key = problem.wcet_key(g.name, a.name)
            sil = problem.required_sil(g.name, a.name)
            members = [(a.name, owner_key, None)] + [(s.name, s.wcet_key, s.patterns)
                                                     for s in slots]
            for k in range(h.repetition[a.name]):
                for parent, key, patterns in members:
                    n = copies[parent][k]
                    nodes.append(NodeSlot(
                        name=f"{g.name}.{n.name}", app=g.name, node=n.name, parent=parent,
                        owner=q, copy=k, key=key, task_type=n.type, required=sil,
                        baseline=cost_model.baseline_cost(n.type) if cost_model is not None else 0,
                        patterns=None if patterns is None else frozenset(patterns),
                        group=group))
                group += 1
    modes = tuple(ModeGene(s.index, tuple(m.name for m in s.core_type.modes))
                  for s in problem.platform.slots if len(s.core_type.modes) > 1)
    return Layout(tuple(pattern_genes), tuple(nodes), modes, fixed, graphs)
