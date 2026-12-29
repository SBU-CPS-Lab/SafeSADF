"""The genome layout: what each gene of the fixed-length genome decides.

A genome is a vector of random keys, reals in [0, 1], in five blocks
(docs/design.md#genome-and-decoder):

``pattern``   one gene per actor with more than one *allele*, an admissible
              pattern with one of its variants (hot, warm or cold standby);
              it picks the actor's allele, in catalogue order and, within a
              pattern, in the order of its variants
``binding``   one gene per node of the unfolded superposed graph (every
              firing copy of every actor and of every component slot, active
              or not; for an application with scenarios of its own, of the
              union of its scenarios' graphs); it picks the node's core slot
              from the candidates the decoder offers when it places the node
``priority``  one gene per node, in the same order; the lower key goes first
              in list scheduling
``mode``      one gene per core slot whose type has more than one operating
              mode; it picks the mode of that slot
``recovery``  one gene per node whose actor recovers on another core after a
              loss (docs/design.md#recovery-genes); it picks the node's new
              slot from the candidates that survive the loss of the node's
              own fault unit. The block is empty when no actor recovers, and
              when the recovery slots follow from the fixed rule

A gene ``k`` that picks from a list of ``n`` entries takes entry
``floor(k * n)``, the last one for ``k = 1`` (:func:`key_index`). The genes of
nodes that do not fire under the chosen patterns are not read, nor are the
recovery genes of nodes that no loss moves.

The nodes are listed in the order in which the decoder places them:
applications in problem order, actors in the order of the application file,
and for each firing copy ``k`` of an actor, its copy ``k`` followed by copy
``k`` of each of its component slots. The nodes of one actor copy form a
*group*: placement relations hold between copy ``k`` of related nodes
(docs/design.md#guarded-superposition), so related nodes are placed one after
the other.

An application with scenarios of its own has one set of genes for all its
scenarios (docs/design.md#genome-of-an-application-with-scenarios): an actor
has one pattern gene, and copy ``k`` one binding and one priority gene for
every scenario in which it fires. The copies run up to the largest number of
firings over the scenarios.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.design import DEFAULT_VARIANT, PatternChoice, split_node
from safesadf.model.catalogue import OWNER
from safesadf.model.errors import InputError
from safesadf.model.hsdf import HsdfGraph, HsdfNode, indexed_actors, unfold
from safesadf.model.problem import Problem
from safesadf.model.safety import RECOVER
from safesadf.patterns.superpose import Superposition, placement_obstacle

NO_PATTERN = "none"
BLOCKS = ("pattern", "binding", "priority", "mode", "recovery")
RECOVERY_CHOICES = ("genes", "rule")
"""How the decoder finds recovery slots: from the recovery genes, or by a
fixed rule without genes (docs/design.md#fixed-recovery-rule)."""
CONSTRAINT_HANDLING = ("decoder", "repair", "penalty")
"""How the rules on bindings are handled: the gene picks among the slots that
keep them; a gene that picks another slot is moved to the nearest of those; or
the gene picks any slot and the broken rules are counted
(docs/design.md#other-constraint-handling)."""
SYMMETRY_CHOICES = ("none", "card_type", "template_type")
"""Which unused core slots count as one candidate: none; those of one type on
one card; also those on unused cards of one template
(docs/design.md#interchangeable-core-slots)."""


def key_index(key: float, n: int) -> int:
    """The entry of a list of ``n`` that the random key ``key`` in [0, 1]
    picks: ``floor(key * n)``, and the last entry for ``key = 1``."""
    if n < 1:
        raise ValueError(f"a key picks from a list of at least one entry, not {n}")
    return min(int(key * n), n - 1)


@dataclass(frozen=True)
class PatternGene:
    """The pattern gene of an actor (``app.actor``) with more than one allele;
    ``options`` are the alleles, in catalogue order and then in the order of
    the pattern's variants."""
    actor: str
    options: tuple[PatternChoice, ...]


@dataclass(frozen=True)
class NodeSlot:
    """A node of the unfolded superposed graph, with one binding and one
    priority gene.

    ``name`` is ``app.node``; ``node`` the node's name in the unfolded graph;
    ``parent`` the SDF node it is a copy of (an actor or a component slot);
    ``owner`` the application actor it belongs to (``app.actor``); ``copy``
    its copy index. ``required`` is the SIL its owner requires and
    ``baseline`` its development cost at multiplier 100 (0 without a cost
    model). ``patterns`` is ``None`` for an actor, which always fires, and for
    a component slot the owner's patterns under which it fires. ``group``
    numbers the actor copy the node belongs to.

    ``scenarios`` are the scenarios of the application in whose graph the
    node is: ``(None,)`` for an SDF application. ``keys`` are its WCET-table
    keys in them, one per scenario in that order; ``baseline`` is the largest
    over them.
    """
    name: str
    app: str
    node: str
    parent: str
    owner: str
    copy: int
    scenarios: tuple[str | None, ...]
    keys: tuple[str, ...]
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

    ``fixed`` maps each actor without a pattern gene to its only allele.
    ``graphs`` holds the unfolded superposed graph of each application and
    scenario (``None``: the only graph of an SDF application).
    ``notes`` has a line per variant left out because it cannot be placed.
    ``recovery`` holds the indices of the nodes with a recovery gene.
    """
    patterns: tuple[PatternGene, ...]
    nodes: tuple[NodeSlot, ...]
    modes: tuple[ModeGene, ...]
    fixed: Mapping[str, PatternChoice]
    graphs: Mapping[tuple[str, str | None], HsdfGraph] = field(repr=False, compare=False)
    notes: tuple[str, ...] = ()
    recovery: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "patterns", tuple(self.patterns))
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "modes", tuple(self.modes))
        object.__setattr__(self, "recovery", tuple(self.recovery))
        object.__setattr__(self, "fixed", MappingProxyType(dict(self.fixed)))
        object.__setattr__(self, "graphs", MappingProxyType(dict(self.graphs)))

    @property
    def blocks(self) -> Mapping[str, slice]:
        """The slice of the genome that each block occupies."""
        n = len(self.nodes)
        out, start = {}, 0
        for block, length in zip(BLOCKS, (len(self.patterns), n, n, len(self.modes),
                                          len(self.recovery)), strict=True):
            out[block] = slice(start, start + length)
            start += length
        return MappingProxyType(out)

    @property
    def size(self) -> int:
        return len(self.patterns) + 2 * len(self.nodes) + len(self.modes) + len(self.recovery)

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
        ``priority[app.node]``, ``mode[<slot>]``, ``recovery[app.node]``."""
        return (tuple(f"pattern[{g.actor}]" for g in self.patterns)
                + tuple(f"binding[{n.name}]" for n in self.nodes)
                + tuple(f"priority[{n.name}]" for n in self.nodes)
                + tuple(f"mode[{g.slot}]" for g in self.modes)
                + tuple(f"recovery[{self.nodes[i].name}]" for i in self.recovery))

    def alleles(self) -> dict[str, tuple[PatternChoice, ...]]:
        """The alleles of every actor, in layout order."""
        genes = {g.actor: g.options for g in self.patterns}
        return {a: genes[a] if a in genes else (self.fixed[a],) for a in self.actors}

    @property
    def actors(self) -> tuple[str, ...]:
        """Every actor (``app.actor``), in layout order."""
        out: dict[str, None] = {}
        for n in self.nodes:
            out.setdefault(n.owner, None)
        return tuple(out)


def _alleles(problem: Problem, sup: Superposition, app: str, actor: str,
             scenarios: tuple[str | None, ...], patterns: tuple[str, ...], always_firing: bool
             ) -> tuple[tuple[PatternChoice, ...], list[str]]:
    """The alleles of an actor: the variants of its admissible patterns that
    can be placed with every WCET key that their modes use in the
    ``scenarios`` that hold the actor, and a note per variant that cannot
    (docs/design.md#variants-of-a-pattern). With ``always_firing``, a pattern
    that has variants in which every role fires offers only those
    (docs/design.md#always-firing-baseline)."""
    shared = scenarios[0] if len(scenarios) == 1 else scenarios
    found: list[PatternChoice] = []
    notes: list[str] = []
    for pid in patterns:
        template = sup.catalogue.pattern(pid)
        variants = template.all_variants
        if always_firing:
            roles = (OWNER, *(c.role for c in template.components))
            variants = tuple(v for v in variants
                             if all(v.nominal.state(r).kind == "on" for r in roles)) or variants
        for v in variants:
            # admissible() has placed a template without modes in each scenario
            why = placement_obstacle(problem, app, actor, template, sup.faults, shared, v.id) \
                if template.has_modes or len(scenarios) > 1 else None
            if why is None:
                found.append(PatternChoice(pid, v.id))
            else:
                notes.append(f"actor {app}.{actor}: variant {v.id!r} of pattern {pid!r} "
                             f"excluded as unplaceable: {why}")
    if not found:
        raise InputError(f"actor {app}.{actor}: no variant of its admissible patterns can be "
                         f"placed on platform {problem.platform.name!r}. " + "; ".join(notes))
    return tuple(found), notes


def build_layout(problem: Problem, superposition: Superposition | None = None,
                 recovery: str = "genes", always_firing: bool = False) -> Layout:
    """The genome layout of ``problem``. ``superposition`` is the problem's
    superposition; it is required when the problem has a pattern catalogue
    and ignored otherwise. ``recovery`` is one of :data:`RECOVERY_CHOICES`.
    ``always_firing`` leaves out the variants with a standby role where the
    pattern has a variant without one."""
    if recovery not in RECOVERY_CHOICES:
        raise ValueError(f"recovery {recovery!r} is not one of {list(RECOVERY_CHOICES)}")
    if problem.catalogue is not None and superposition is None:
        raise ValueError("the problem has a pattern catalogue: pass its superposition")
    cost_model = problem.cost_model
    pattern_genes: list[PatternGene] = []
    fixed: dict[str, PatternChoice] = {}
    notes: list[str] = []
    nodes: list[NodeSlot] = []
    graphs: dict[tuple[str, str | None], HsdfGraph] = {}
    group = 0
    for application in problem.applications:
        app = application.name
        sups = {s: superposition.scenario(app, s) if problem.catalogue is not None else None
                for s, _ in problem.graphs(app)}
        whole = {s: g if sups[s] is None else sups[s].graph for s, g in problem.graphs(app)}
        indexed = indexed_actors(whole.values())
        copies: dict[tuple[str, int], dict[str | None, HsdfNode]] = {}
        for s, g in whole.items():
            h = graphs[(app, s)] = unfold(g, indexed)
            for n in h.nodes:
                copies.setdefault((n.parent, n.copy_index), {})[s] = n
        for a in application.actors:
            q = f"{app}.{a.name}"
            present = tuple(copies[(a.name, 0)])            # the scenarios that hold the actor
            app_sup = sups[present[0]]                      # slots are the same in each of them
            if app_sup is not None:
                options, left_out = _alleles(problem, superposition, app, a.name, present,
                                             app_sup.applicable[a.name], always_firing)
                notes += left_out
            else:
                options = (PatternChoice(NO_PATTERN, DEFAULT_VARIANT),)
            if len(options) > 1:
                pattern_genes.append(PatternGene(q, options))
            else:
                fixed[q] = options[0]
            slots = sorted((s for s in app_sup.slots.values() if s.owner == a.name),
                           key=lambda s: s.index) if app_sup is not None else []
            sil = problem.required_sil(app, a.name)
            members = [(a.name, None)] + [(s.name, frozenset(s.patterns)) for s in slots]
            for k in range(max(graphs[(app, s)].repetition[a.name] for s in present)):
                for parent, patterns in members:
                    found = copies[(parent, k)]
                    name = next(iter(found.values())).name
                    nodes.append(NodeSlot(
                        name=f"{app}.{name}", app=app, node=name, parent=parent, owner=q, copy=k,
                        scenarios=tuple(found),
                        keys=tuple(problem.wcet_key(app, a.name, s) if patterns is None
                                   else sups[s].slots[parent].wcet_key for s in found),
                        required=sil,
                        baseline=max(cost_model.baseline_cost(n.type) for n in found.values())
                        if cost_model is not None else 0,
                        patterns=patterns, group=group))
                group += 1
    modes = tuple(ModeGene(s.index, tuple(m.name for m in s.core_type.modes))
                  for s in problem.platform.slots if len(s.core_type.modes) > 1)
    moving = tuple(i for i, n in enumerate(nodes)
                   if problem.loss_reaction(*split_node(n.owner)) == RECOVER) \
        if recovery == "genes" else ()
    return Layout(tuple(pattern_genes), tuple(nodes), modes, fixed, graphs,
                  tuple(notes), moving)
