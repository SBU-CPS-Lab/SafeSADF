"""The decoder: from a genome to a design (docs/design.md#genome-and-decoder).

Decoding a genome (:mod:`safesadf.decode.layout`) takes seven steps:

1. **Patterns.** Each pattern gene picks its actor's pattern and variant; the
   component slots of the chosen patterns are placed, the others are not.
2. **Modes.** Each mode gene picks the operating mode of its core slot.
3. **Placement.** The firing nodes are placed one by one in layout order.
   Each binding gene picks from the *candidates* of its node: the core slots,
   in slot order, whose type can be certified to the node's SIL and has, in
   the slot's mode, a WCET entry for every key with which the node fires in
   some mode of the chosen variant, on which the placement relations with the
   partners placed before hold, and, when the safety specification forbids
   promotion, which hold only nodes of the node's SIL or can be partitioned. A
   candidate is kept only if the later members of
   the node's group (its actor copy) can still be placed after it. Slots that
   are interchangeable (same type on identical cards) are separate
   candidates.
4. **Recovery**, when an actor recovers on another core after a loss. For the
   loss of each fault unit, in the order of the units, the lost nodes that
   must continue are placed as in step 3, on the slots that the loss leaves;
   the other nodes stay (docs/design.md#recovery-genes). The recovery gene of
   a node picks from its candidates; without recovery genes a fixed rule
   does (docs/design.md#fixed-recovery-rule).
5. **Static orders.** List scheduling over the dependencies without initial
   tokens: of the nodes whose predecessors are scheduled, the one with the
   lowest priority key (then the lowest layout index) comes next. The order
   of a core is this order restricted to the nodes on the core, before and
   after a recovery, so the orders cannot deadlock. Applications with
   scenarios of their own get one schedule per combination of their scenarios,
   over the nodes and dependencies of the graphs of that combination, with the
   same priority genes (docs/design.md#static-orders-per-combination).
6. **Provisioning.** Each used core is provisioned by
   :func:`safesadf.decode.provision.provision` for the nodes that run on it
   before or after a recovery: SIL promotion or partitioning, whichever is
   cheaper. The cores to buy are the used ones.
7. **Health scenarios**, when the problem's patterns have modes
   (:attr:`~safesadf.model.problem.Problem.modal`). The composition of the
   chosen patterns' modes under the binding (:mod:`safesadf.patterns.modes`)
   gives the health scenarios; the order of a core in each of them is its
   order of step 5, for the scenario's combination, restricted to the nodes
   that fire. A node that fires in none of them is recorded as idle
   (docs/design.md#idle-nodes).

Steps 3 and 4 describe the constraint handling ``decoder``. Two others exist
to compare against it (docs/design.md#other-constraint-handling): with
``repair`` a binding or recovery gene picks among all slots, a slot that is no
candidate is replaced by the nearest candidate, and the genome so repaired is
returned; with ``penalty`` the node stays on the slot picked and every rule it
breaks is a violation. With a symmetry reduction, unused slots that are
interchangeable count as one
(docs/design.md#interchangeable-core-slots).

When a node has no candidate, the decoder relaxes its rules and binds it
anyway, at home as in a recovery, and reports what it broke as a
:class:`~safesadf.design.Violation`:
``placement`` (amount: the relations broken), ``promotion`` or ``wcet``. The
SIL ceiling of a core type is never relaxed, so only ``penalty`` reports
``sil``. A design with violations is
infeasible (docs/design.md#violations-of-the-decoder).

Decoding is deterministic: the same genome gives the same design, in any
process.
"""
from __future__ import annotations

import heapq
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from types import MappingProxyType

from safesadf.decode.layout import (CONSTRAINT_HANDLING, SYMMETRY_CHOICES, Layout, NodeSlot,
                                    build_layout, key_index)
from safesadf.decode.provision import provision
from safesadf.design import CoreConfig, Design, PatternChoice, Violation, split_node
from safesadf.model.catalogue import OWNER
from safesadf.model.errors import InputError
from safesadf.model.platform import Slot
from safesadf.model.problem import Problem
from safesadf.model.safety import RECOVER
from safesadf.patterns.modes import (BaseOrder, HealthModel, HealthScenario, Loss, Recover,
                                     compose, fault_units, restricted_orders)
from safesadf.patterns.superpose import (Guard, Superposition, mode_keys, relation_holds,
                                         superpose)

SCENARIO = "nominal"
"""The name of the only health scenario of a static design."""

Combination = tuple[tuple[str, str], ...]
"""A combination of application scenarios: ``(application, scenario)`` for
every application with scenarios of its own, in problem order; ``()`` when the
problem has none."""

BaseOrders = Mapping[Combination, BaseOrder]
"""Per combination of application scenarios, the static order of every used
slot, or one sequence for all slots, over all nodes of the chosen patterns,
whether they fire in the nominal mode or not."""


def combination(scenario: HealthScenario) -> Combination:
    """The combination of application scenarios of a combined scenario."""
    return tuple(scenario.app_scenarios.items())


@dataclass(frozen=True)
class Decoded:
    """The design a genome decodes to, and the rules the decoder had to break
    to build it (empty for every genome whose nodes all had candidates).
    ``genome`` is set with the constraint handling ``repair`` only: the genome
    whose binding and recovery genes pick the slots of the design."""
    design: Design
    violations: tuple[Violation, ...] = ()
    genome: tuple[float, ...] | None = None


@dataclass(frozen=True)
class _Relation:
    partner: int                    # layout index of the other node
    relation: str
    owner: str                      # app.actor whose pattern imposes it
    patterns: frozenset[str]


@dataclass(frozen=True)
class _Dependency:
    src: int
    dst: int
    guard: Guard


class Decoder:
    """Decodes genomes of one problem; the superposition, the layout and the
    tables the decoder needs are computed once.

    Raises :class:`~safesadf.model.errors.InputError` when the problem cannot
    be decoded at all: a node that no core slot can host at its SIL, or that
    must recover but has all its core slots on one fault unit, a cycle of
    dependencies without initial tokens, or a choice between promotion and
    partitioning without a cost model to price it.

    ``recovery`` selects how recovery slots are found: ``genes`` or ``rule``
    (docs/design.md#recovery-genes). It has no effect when no actor recovers.
    ``constraint_handling`` is one of
    :data:`~safesadf.decode.layout.CONSTRAINT_HANDLING`, ``symmetry`` one of
    :data:`~safesadf.decode.layout.SYMMETRY_CHOICES`, and ``always_firing``
    forces the variants without a standby role.
    """

    def __init__(self, problem: Problem, superposition: Superposition | None = None,
                 recovery: str = "genes", constraint_handling: str = "decoder",
                 symmetry: str = "none", always_firing: bool = False) -> None:
        if constraint_handling not in CONSTRAINT_HANDLING:
            raise ValueError(f"constraint handling {constraint_handling!r} is not one of "
                             f"{list(CONSTRAINT_HANDLING)}")
        if symmetry not in SYMMETRY_CHOICES:
            raise ValueError(f"symmetry {symmetry!r} is not one of {list(SYMMETRY_CHOICES)}")
        self.problem = problem
        sup = None
        if problem.catalogue is not None:
            sup = superposition if superposition is not None else superpose(problem)
        self.superposition = sup
        self.recovery = recovery
        self.constraint_handling = constraint_handling
        self.symmetry = symmetry
        self.layout: Layout = build_layout(problem, sup, recovery, always_firing)
        self._names = self.layout.names
        nodes = self.layout.nodes
        slots = problem.platform.slots
        index = {n.name: i for i, n in enumerate(nodes)}
        self._node = {n.name: n for n in nodes}
        self._index = index

        # (core type, mode) pairs on which each node may run, per allele of its
        # owner: SIL ceiling and an entry for every WCET key the node may use
        self._hosts: list[dict[PatternChoice, frozenset[tuple[str, str]]]] = []
        alleles = self.layout.alleles()

        def hosting(n: NodeSlot, keys: frozenset[str]) -> frozenset[tuple[str, str]]:
            return frozenset((ct.model, m.name) for ct in problem.platform.core_types
                             if ct.max_sil >= n.required for m in ct.modes
                             if all(problem.wcet.get(k, ct.model, m.name) is not None
                                    for k in keys))

        for n in nodes:
            hosts = hosting(n, frozenset(n.keys))
            if not any((s.core_type.model, m.name) in hosts
                       for s in slots for m in s.core_type.modes):
                keys = tuple(dict.fromkeys(n.keys))
                named, it = (f"key {keys[0]!r}", "it") if len(keys) == 1 else \
                    (f"keys {', '.join(map(repr, keys))}", "each of them in one mode")
                raise InputError(f"node {n.name} (WCET {named}, SIL {n.required}) can be "
                                 f"bound to no core slot of platform {problem.platform.name!r}: "
                                 f"no core type that can be certified to SIL {n.required} has a "
                                 f"WCET entry for {it}")
            self._hosts.append({c: hosting(n, self._keys(n, c)) for c in alleles[n.owner]
                                if n.patterns is None or c.pattern in n.patterns})
            if problem.loss_reaction(*split_node(n.owner)) == RECOVER:
                self._check_recoverable(n, self._hosts[-1])

        # placement relations between firing copies, both directions: those of
        # every scenario graph of an application, each once
        found: list[dict[_Relation, None]] = [{} for _ in nodes]
        if sup is not None:
            at = {(n.app, n.parent, n.copy): i for i, n in enumerate(nodes)}
            for app, s in self.layout.graphs:
                for cp in sup.scenario(app, s).copy_placements():
                    u, v = at[(app, cp.u, cp.copy)], at[(app, cp.v, cp.copy)]
                    owner = f"{app}.{cp.owner}"
                    found[u][_Relation(v, cp.relation, owner, cp.patterns)] = None
                    found[v][_Relation(u, cp.relation, owner, cp.patterns)] = None
        self._relations: list[list[_Relation]] = [list(r) for r in found]

        # dependencies without initial tokens of every graph, with the guard
        # of their channel
        self._dependencies: dict[tuple[str, str | None], list[_Dependency]] = {}
        for (app, s), h in self.layout.graphs.items():
            guards = sup.scenario(app, s) if sup is not None else None
            self._dependencies[(app, s)] = [
                _Dependency(index[f"{app}.{e.src}"], index[f"{app}.{e.dst}"],
                            guards.guard(e.channel) if guards is not None else Guard())
                for e in h.edges if e.tokens == 0]
            self._check_acyclic(app, s)

        groups: dict[int, list[int]] = {}
        for i, n in enumerate(nodes):
            groups.setdefault(n.group, []).append(i)
        self._groups = tuple(tuple(g) for g in groups.values())
        self._default_mode = tuple(s.core_type.modes[0].name for s in slots)
        if problem.modal and nodes:
            # names of fault units that collide are an input error, reported here
            # and not by some genome
            copies: dict[str, list[str]] = {}
            for n in nodes:
                copies.setdefault(f"{n.app}.{n.parent}", []).append(n.name)
            fault_units(problem, {n.name: 0 for n in nodes}, copies)

        safety = problem.safety
        profile = problem.cost_profile
        if (profile is None and safety.allow_promotion
                and any(ct.partitionable for ct in problem.platform.core_types)
                and len({n.required for n in nodes}) > 1):
            raise InputError("the problem has no cost model, so the decoder cannot choose "
                             "between SIL promotion and partitioning for cores that host nodes "
                             "of different SILs; add the key 'cost_model' to the problem file")

    # ---- construction -----------------------------------------------------
    def _keys(self, n: NodeSlot, allele: PatternChoice) -> frozenset[str]:
        """The WCET keys with which node ``n`` may fire under ``allele``, in
        any scenario of its application that has it."""
        if self.superposition is None:
            return frozenset(n.keys)
        actor = split_node(n.owner)[1]
        template = self.superposition.catalogue.pattern(allele.pattern)
        out: set[str] = set()
        for s in n.scenarios:
            slots = self.superposition.scenario(n.app, s).slots
            role = OWNER if n.patterns is None else slots[n.parent].roles[allele.pattern]
            out |= mode_keys(self.problem, n.app, actor, template, allele.variant, s)[role]
        return frozenset(out)

    def _check_recoverable(self, n: NodeSlot,
                           hosts: Mapping[PatternChoice, frozenset[tuple[str, str]]]) -> None:
        """A node that fires in the nominal mode and whose actor recovers needs
        core slots on two fault units at least: the loss of a unit that held
        all of them would leave it none."""
        for allele, found in hosts.items():
            if self.superposition is not None:
                variant = self.superposition.catalogue.pattern(allele.pattern).variant(
                    allele.variant)
                role = OWNER if n.patterns is None else self.superposition.scenario(
                    n.app, n.scenarios[0]).slots[n.parent].roles[allele.pattern]
                if not variant.nominal.state(role).fires:
                    continue
            units = {s.fcr if self.problem.safety.fault_unit == "fcr" else s.index
                     for s in self.problem.platform.slots
                     if any((s.core_type.model, m.name) in found for m in s.core_type.modes)}
            if len(units) < 2:
                what = "card" if self.problem.safety.fault_unit == "fcr" else "core"
                raise InputError(f"actor {n.owner} has loss={RECOVER!r}, but under pattern "
                                 f"{allele.pattern!r} ({allele.variant}) only one {what} of "
                                 f"platform {self.problem.platform.name!r} can host its node "
                                 f"{n.node!r}: no other one is left after the loss of that "
                                 f"{what}. Add WCET entries or core types, or state another "
                                 f"loss reaction")

    def _check_acyclic(self, app: str, scenario: str | None) -> None:
        """No static order can execute a graph with a cycle without tokens.
        Every scenario graph is checked on its own: the graphs of two
        scenarios may order the same nodes in opposite ways."""
        n = len(self.layout.nodes)
        succ: list[list[int]] = [[] for _ in range(n)]
        indegree = [0] * n
        for d in self._dependencies[(app, scenario)]:
            succ[d.src].append(d.dst)
            indegree[d.dst] += 1
        ready = [i for i in range(n) if indegree[i] == 0]
        seen = 0
        while ready:
            i = ready.pop()
            seen += 1
            for j in succ[i]:
                indegree[j] -= 1
                if indegree[j] == 0:
                    ready.append(j)
        if seen < n:
            stuck = [self.layout.nodes[i].name for i in range(n) if indegree[i] > 0]
            where = "" if scenario is None else f" of scenario {scenario!r}"
            raise InputError(f"application {app!r}: the superposed graph{where} has a cycle of "
                             f"channels without initial tokens through {stuck}: no static order "
                             f"can execute it")

    # ---- decoding ---------------------------------------------------------
    def genes(self, genome: Sequence[float]) -> list[float]:
        """The genome as floats, after checking its length and bounds."""
        try:
            size = len(genome)
        except TypeError:
            raise ValueError(f"a genome is a sequence of numbers, not {type(genome).__name__}") \
                from None
        if size != self.layout.size:
            raise ValueError(f"the genome has {size} genes; the layout of problem "
                             f"{self.problem.name!r} has {self.layout.size}")
        x = [float(v) for v in genome]
        for k, v in enumerate(x):
            if not 0.0 <= v <= 1.0:                     # also rejects NaN
                raise ValueError(f"gene {k} ({self._names[k]}) is {v!r}; genes lie in [0, 1]")
        return x

    def decode(self, genome: Sequence[float]) -> Decoded:
        """The design that ``genome`` decodes to (see the module docstring).

        Raises :class:`ValueError` for a genome of the wrong length or with a
        gene outside [0, 1]; never fails on a genome within bounds.
        """
        x = self.genes(genome)
        layout = self.layout
        blocks = layout.blocks
        nodes = layout.nodes

        # 1. patterns and variants
        alleles = dict(layout.fixed)
        for g, k in zip(layout.patterns, x[blocks["pattern"]]):
            alleles[g.actor] = g.options[key_index(k, len(g.options))]
        active = self.active(alleles)

        # 2. modes
        mode = list(self._default_mode)
        for g, k in zip(layout.modes, x[blocks["mode"]]):
            mode[g.slot] = g.modes[key_index(k, len(g.modes))]

        # 3. placement
        placing = self.placement(alleles, mode)
        binding = x[blocks["binding"]]
        repaired = list(x)
        violations: list[Violation] = []
        for group in self._groups:
            members = [i for i in group if active[i]]
            for pos, i in enumerate(members):
                slot, broken, repaired[blocks["binding"].start + i] = self._bind(
                    placing, i, members[pos + 1:], binding[i])
                violations.extend(broken)
                placing.place(i, slot)

        # 4. and 5. recovery, then the static orders by list scheduling, per
        # combination of the application scenarios, which the health scenarios
        # list
        priority = x[blocks["priority"]]
        health = None
        combinations: list[Combination] = [()]
        if self.problem.modal:
            genes = dict(zip(layout.recovery, x[blocks["recovery"]]))
            health = self.health(alleles, {nodes[i].name: s for i, s in placing.placed.items()},
                                 lambda loss: self._recover(loss, placing, genes, violations,
                                                            repaired))
            combinations = list(dict.fromkeys(combination(s) for s in health.scenarios))
        orders: dict[Combination, BaseOrder] = {
            c: self.schedule(alleles, active, priority, dict(c)) for c in combinations}
        if health is None:
            per: dict[int, list[str]] = {}
            for name in orders[()]:
                per.setdefault(placing.placed[self._index[name]], []).append(name)
            orders = {(): per}

        # 6. and 7. provisioning, orders of the health scenarios
        return Decoded(self.assemble(alleles, mode, orders, health), tuple(violations),
                       tuple(repaired) if self.constraint_handling == "repair" else None)

    def _bind(self, placing: _Placement, i: int, rest: Sequence[int], key: float
              ) -> tuple[int, list[Violation], float]:
        """The slot of node ``i`` by its gene ``key``, the rules that binding
        it there breaks, and the key that the gene has afterwards (another one
        only after a repair). ``rest`` are the later members of its group."""
        if self.constraint_handling == "decoder":
            def pick(slots: Sequence[int]) -> int:
                return slots[key_index(key, len(slots))]
        else:
            every = placing.open                        # the gene picks among all slots
            at = key_index(key, len(every))
            wanted = every[at]
            if self.constraint_handling == "penalty":
                slot = placing.representative(wanted)
                return slot, placing.broken(i, slot), key

            def pick(slots: Sequence[int]) -> int:
                # the slot picked or one like it, else the nearest, then the lower
                return min(slots, key=lambda s: (not placing.alike(s, wanted),
                                                 abs(every.index(s) - at), s))
        candidates = placing.candidates(i, rest)
        if candidates:
            slot, broken = pick(candidates), []
        else:
            slot, broken = placing.relaxed(i, pick)
        if self.constraint_handling == "repair" and slot != every[at]:
            key = (every.index(slot) + 0.5) / len(every)
        return slot, broken, key

    def _recover(self, loss: Loss, placing: _Placement, genes: Mapping[int, float],
                 violations: list[Violation], repaired: list[float]) -> dict[str, int]:
        """The new slots of the nodes that the loss of a unit moves
        (docs/design.md#recovery-genes), placed group by group as at home.
        The broken rules are added to ``violations``, and repaired recovery
        genes are written to the genome ``repaired``."""
        after = placing.without(loss.closed)
        moving = {self._index[c] for c in loss.copies}
        load: dict[int, int] = {}
        if self.recovery == "rule":
            for name, keys in loss.firing.items():
                slot = after.placed.get(self._index[name])
                if slot is not None:
                    load[slot] = load.get(slot, 0) + after.time(keys, slot)

        def fixed(slots: Sequence[int]) -> int:
            # a core in use, then the least loaded, then the first
            return min(slots, key=lambda s: (not after.sils[s], load.get(s, 0), s))

        for group in self._groups:
            members = [i for i in group if i in moving]
            for pos, i in enumerate(members):
                keys = loss.firing[self.layout.nodes[i].name]
                if self.recovery == "rule":             # no gene: nothing to repair or punish
                    candidates = after.candidates(i, members[pos + 1:])
                    if candidates:
                        slot, broken = fixed(candidates), []
                    else:
                        slot, broken = after.relaxed(i, fixed)
                else:
                    gene = self.layout.blocks["recovery"].start + self.layout.recovery.index(i)
                    slot, broken, repaired[gene] = self._bind(after, i, members[pos + 1:],
                                                              genes[i])
                violations.extend(Violation(v.kind, f"{v.subject} on loss of {loss.unit.name}",
                                            v.amount) for v in broken)
                after.place(i, slot)
                load[slot] = load.get(slot, 0) + after.time(keys, slot)
        return {self.layout.nodes[i].name: after.placed[i] for i in moving}

    def schedule(self, alleles: Mapping[str, PatternChoice], active: Sequence[bool],
                 priority: Sequence[float], scenarios: Mapping[str, str]) -> list[str]:
        """One sequence of the nodes of the chosen patterns in the graphs that
        ``scenarios`` selects (a scenario per application that has its own),
        by list scheduling. It respects every dependency and does not depend
        on the binding, so the static orders that any binding takes from it
        cannot deadlock."""
        nodes = self.layout.nodes
        succ: list[list[int]] = [[] for _ in nodes]
        indegree = [0] * len(nodes)
        for src, dst in self.dependencies(alleles, active, scenarios):
            succ[src].append(dst)
            indegree[dst] += 1
        here = [i for i, n in enumerate(nodes)
                if active[i] and scenarios.get(n.app) in n.scenarios]
        ready = [(priority[i], i) for i in here if indegree[i] == 0]
        heapq.heapify(ready)
        order: list[str] = []
        while ready:
            _, i = heapq.heappop(ready)
            order.append(nodes[i].name)
            for j in succ[i]:
                indegree[j] -= 1
                if indegree[j] == 0:
                    heapq.heappush(ready, (priority[j], j))
        if len(order) != len(here):
            raise AssertionError("list scheduling left nodes unscheduled although the "
                                 "dependency graph was checked to be acyclic")
        return order

    # ---- the steps, shared with the exhaustive enumeration ------------------
    def active(self, alleles: Mapping[str, PatternChoice]) -> list[bool]:
        """Per node of the layout, whether the chosen patterns have it."""
        choice = {actor: c.pattern for actor, c in alleles.items()}
        return [n.active(choice) for n in self.layout.nodes]

    def placement(self, alleles: Mapping[str, PatternChoice], mode: Sequence[str]
                  ) -> _Placement:
        """An empty placement of the nodes of the chosen patterns; ``mode``
        gives the operating mode of every slot and is read, not copied."""
        active = self.active(alleles)
        hosts = [self._hosts[i][alleles[n.owner]] if active[i] else frozenset()
                 for i, n in enumerate(self.layout.nodes)]
        relations = [[(r.partner, r.relation) for r in self._relations[i]
                      if alleles[r.owner].pattern in r.patterns] if active[i] else []
                     for i in range(len(self.layout.nodes))]
        return _Placement(self.problem, self.layout.nodes, hosts, mode, relations,
                          self.symmetry)

    def dependencies(self, alleles: Mapping[str, PatternChoice], active: Sequence[bool],
                     scenarios: Mapping[str, str] = MappingProxyType({})
                     ) -> list[tuple[int, int]]:
        """The dependencies without initial tokens between the nodes of the
        chosen patterns, as pairs of layout indices, in the graphs that
        ``scenarios`` selects (a scenario per application that has its own)."""
        local: dict[str, dict[str, str]] = {a.name: {} for a in self.problem.applications}
        for actor, c in alleles.items():
            app, name = split_node(actor)
            local[app][name] = c.pattern
        return [(d.src, d.dst) for app in local
                for d in self._dependencies[(app, scenarios.get(app))]
                if active[d.src] and active[d.dst] and d.guard.holds(local[app])]

    def assemble(self, alleles: Mapping[str, PatternChoice], mode: Sequence[str],
                 orders: BaseOrders, health: HealthModel | None = None) -> Design:
        """The design with the chosen patterns, the mode of every slot and
        the static orders of the used ones, per combination of application
        scenarios: its cores are provisioned, and in a modal problem every
        scenario of ``health`` gets the orders of its combination, restricted
        to the nodes that fire in it. Orders given as one sequence are split
        by the bindings of ``health``."""
        problem = self.problem
        merged: dict[int, dict[str, None]] = {}         # the nodes on every used slot
        for per in orders.values():
            if not isinstance(per, Mapping):
                if health is None:
                    raise ValueError("one sequence for all slots needs the bindings of the "
                                     "health scenarios")
                split: dict[int, list[str]] = {}
                for name in per:
                    split.setdefault(health.home[name], []).append(name)
                per = split
            for slot, order in per.items():
                merged.setdefault(slot, {}).update(dict.fromkeys(order))
        bound = {slot: list(merged[slot]) for slot in sorted(merged)}
        guests: dict[int, list[str]] = {}               # the nodes that recover on a slot
        for name, slot in (health.recovery if health is not None else {}).items():
            guests.setdefault(slot, []).append(name)
        cores: dict[int, CoreConfig] = {}
        for slot in sorted({*bound, *guests}):
            demands = [self._node[name] for name in (*bound.get(slot, ()), *guests.get(slot, ()))]
            sils = {n.required for n in demands}
            core_type = problem.platform.slots[slot].core_type
            if max(sils) > core_type.max_sil or (len(sils) > 1 and not core_type.partitionable
                                                 and not problem.safety.allow_promotion):
                # only after a sil or promotion violation, which marks the design infeasible
                cores[slot] = CoreConfig(mode[slot], max(sils))
            else:
                cores[slot] = provision(problem, slot, mode[slot], demands)
        patterns = {actor: alleles[actor] for actor in self.layout.actors}
        if health is None:
            if problem.modal:
                raise ValueError("a modal problem needs the health scenarios of the design")
            return Design(patterns, cores, {SCENARIO: bound}, problem=problem.name)
        scenarios = {s.name: restricted_orders(health, s.name, orders[combination(s)])
                     for s in health.scenarios}
        fired = {n for per in scenarios.values() for order in per.values() for n in order}
        idle = {slot: rest for slot, names in bound.items()
                if (rest := [n for n in names if n not in fired])}
        return Design(patterns, cores, scenarios, problem=problem.name, idle=idle)

    def health(self, alleles: Mapping[str, PatternChoice], binding: Mapping[str, int],
               recover: Recover | None = None) -> HealthModel:
        """The health scenarios of the chosen patterns under ``binding`` (node
        name -> slot); ``recover`` places the nodes that a loss moves."""
        return compose(self.problem, alleles, binding, self.superposition, recover=recover)


def decode(problem: Problem, genome: Sequence[float],
           superposition: Superposition | None = None, recovery: str = "genes",
           **switches) -> Decoded:
    """Decode one genome. To decode many, build a :class:`Decoder` once.
    ``switches`` are its remaining keyword arguments."""
    return Decoder(problem, superposition, recovery, **switches).decode(genome)


class _Placement:
    """The bindings made so far while one genome is decoded. ``open`` are the
    slots that a node may go to; ``symmetry`` says which of the unused ones
    count as one."""

    def __init__(self, problem: Problem, nodes: Sequence[NodeSlot],
                 hosts: Sequence[frozenset[tuple[str, str]]], mode: Sequence[str],
                 relations: Sequence[Sequence[tuple[int, str]]],
                 symmetry: str = "none") -> None:
        self.symmetry = symmetry
        self.templates = {f.index: f.template for f in problem.platform.fcrs}
        self.slots: tuple[Slot, ...] = problem.platform.slots
        self.open: tuple[int, ...] = tuple(range(len(self.slots)))
        self.wcet = problem.wcet
        self.models = tuple(s.core_type.model for s in self.slots)
        self.nodes = nodes
        self.hosts = hosts
        self.mode = mode
        self.relations = relations
        self.allow_promotion = problem.safety.allow_promotion
        self.placed: dict[int, int] = {}                        # node -> slot
        self.sils: list[dict[int, int]] = [{} for _ in self.slots]   # slot -> SIL -> count

    def without(self, closed: frozenset[int]) -> _Placement:
        """The placement after the loss of the slots ``closed``: the nodes on
        them are not placed any more, and none may go there. The nodes that
        are placed next count for the promotion rule in this placement too,
        and in every other one made from it: a core is provisioned once, for
        all nodes that run on it before or after any loss."""
        after = copy(self)
        after.open = tuple(s for s in self.open if s not in closed)
        after.placed = {i: s for i, s in self.placed.items() if s not in closed}
        return after

    def time(self, keys: frozenset[str], slot: int) -> int:
        """The largest execution time over ``keys`` on a slot, in its mode; 0
        for a binding that the WCET table forbids."""
        return max((self.wcet.get(k, self.models[slot], self.mode[slot]) or 0 for k in keys),
                   default=0)

    def place(self, i: int, slot: int) -> None:
        self.placed[i] = slot
        sils = self.sils[slot]
        sil = self.nodes[i].required
        sils[sil] = sils.get(sil, 0) + 1

    def unplace(self, i: int) -> None:
        slot = self.placed.pop(i)
        sils = self.sils[slot]
        sil = self.nodes[i].required
        sils[sil] -= 1
        if not sils[sil]:
            del sils[sil]

    def hosts_node(self, i: int, slot: int) -> bool:
        """SIL ceiling and WCET entry in the slot's mode."""
        return (self.models[slot], self.mode[slot]) in self.hosts[i]

    def relations_broken(self, i: int, slot: int) -> int:
        here = self.slots[slot]
        return sum(1 for j, relation in self.relations[i]
                   if j in self.placed and not relation_holds(relation, here,
                                                              self.slots[self.placed[j]]))

    def promotion_broken(self, i: int, slot: int) -> bool:
        if self.allow_promotion or self.slots[slot].core_type.partitionable:
            return False
        sils = self.sils[slot]
        return bool(sils) and (len(sils) > 1 or self.nodes[i].required not in sils)

    def admits(self, i: int, slot: int) -> bool:
        if (self.models[slot], self.mode[slot]) not in self.hosts[i]:
            return False
        if not self.allow_promotion and self.promotion_broken(i, slot):
            return False
        here, placed = self.slots[slot], self.placed
        for j, relation in self.relations[i]:
            other = placed.get(j)
            if other is not None and not relation_holds(relation, here, self.slots[other]):
                return False
        return True

    def offered(self, slots: list[int]) -> list[int]:
        """``slots`` without the unused ones that are interchangeable with an
        earlier one of the list (docs/design.md#interchangeable-core-slots)."""
        if self.symmetry == "none":
            return slots
        cards = self._cards()
        seen: set[tuple] = set()
        out: list[int] = []
        for s in slots:
            if not self.sils[s]:
                kind = self._kind(s, cards)
                if kind in seen:
                    continue
                seen.add(kind)
            out.append(s)
        return out

    def alike(self, a: int, b: int) -> bool:
        """Whether two slots are one slot, or unused and interchangeable."""
        if a == b:
            return True
        if self.symmetry == "none" or self.sils[a] or self.sils[b]:
            return False
        cards = self._cards()
        return self._kind(a, cards) == self._kind(b, cards)

    def representative(self, slot: int) -> int:
        """The first open slot that is :meth:`alike` to ``slot``."""
        return next(s for s in self.open if self.alike(s, slot))

    def _cards(self) -> set[int]:
        """The cards that hold a node."""
        return {self.slots[s].fcr for s, sils in enumerate(self.sils) if sils}

    def _kind(self, slot: int, cards: set[int]) -> tuple:
        """What makes two unused slots interchangeable: core type and card,
        or, with ``template_type``, the template of an unused card. Their
        modes are not part of it: the mode genes decide those for any slot."""
        card: object = self.slots[slot].fcr
        if self.symmetry == "template_type" and card not in cards:
            card = self.templates[card]
        return (card, self.models[slot])

    def completion(self, rest: Sequence[int]) -> list[int] | None:
        """Slots for the nodes ``rest``, placed one after the other in slot
        order with backtracking, or ``None`` when they cannot be placed."""
        if not rest:
            return []
        i = rest[0]
        for slot in self.open:
            if self.admits(i, slot):
                self.place(i, slot)
                tail = self.completion(rest[1:])
                self.unplace(i)
                if tail is not None:
                    return [slot] + tail
        return None

    def still_valid(self, rest: Sequence[int], witness: Sequence[int]) -> bool:
        """Whether ``witness`` still places ``rest`` after a change of the
        bindings made before them."""
        done = []
        ok = True
        for i, slot in zip(rest, witness):
            if not self.admits(i, slot):
                ok = False
                break
            self.place(i, slot)
            done.append(i)
        for i in reversed(done):
            self.unplace(i)
        return ok

    def candidates(self, i: int, rest: Sequence[int]) -> list[int]:
        """The slots node ``i`` may go to, in slot order. If the later members
        ``rest`` of its group can still be placed after some of them, only
        those."""
        found = [slot for slot in self.open if self.admits(i, slot)]
        if found and rest:
            completable = []
            witness: list[int] | None = None
            for slot in found:
                self.place(i, slot)
                # a placement of rest found for an earlier candidate usually
                # still works; search only when it does not
                if witness is None or not self.still_valid(rest, witness):
                    witness = self.completion(rest)
                if witness is not None:
                    completable.append(slot)
                self.unplace(i)
            if completable:
                found = completable
        return self.offered(found)

    def relaxed(self, i: int, pick: Callable[[Sequence[int]], int]
                ) -> tuple[int, list[Violation]]:
        """A slot for a node without candidates, chosen by ``pick``, and the
        rules it breaks:
        first the placement relations and the promotion rule are dropped,
        then the WCET entry in the slot's mode. The SIL ceiling stays."""
        found = [slot for slot in self.open if self.hosts_node(i, slot)]
        if not found:
            found = [slot for slot in self.open
                     if any((self.models[slot], m.name) in self.hosts[i]
                            for m in self.slots[slot].core_type.modes)]
        slot = pick(self.offered(found))
        return slot, self.broken(i, slot)

    def broken(self, i: int, slot: int) -> list[Violation]:
        """The rules that node ``i`` breaks on ``slot``, given the nodes
        placed: the placement relations, the promotion rule, and the SIL
        ceiling of the core type or else a missing WCET entry in the mode."""
        n = self.nodes[i]
        broken: list[Violation] = []
        count = self.relations_broken(i, slot)
        if count:
            broken.append(Violation("placement", n.name, float(count)))
        if self.promotion_broken(i, slot):
            broken.append(Violation("promotion", n.name, 1.0))
        if not self.hosts_node(i, slot):
            kind = "sil" if self.slots[slot].core_type.max_sil < n.required else "wcet"
            broken.append(Violation(kind, n.name, 1.0))
        return broken
