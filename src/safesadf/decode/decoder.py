"""The decoder: from a genome to a design (docs/design.md#genome-and-decoder).

Decoding a genome (:mod:`safesadf.decode.layout`) takes six steps:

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
4. **Static orders.** List scheduling over the dependencies without initial
   tokens: of the nodes whose predecessors are scheduled, the one with the
   lowest priority key (then the lowest layout index) comes next. The order
   of a core is this order restricted to the core, so the orders cannot
   deadlock. Applications with scenarios of their own get one schedule per
   combination of their scenarios, over the nodes and dependencies of the
   graphs of that combination, with the same priority genes
   (docs/design.md#static-orders-per-combination).
5. **Provisioning.** Each used core is provisioned by
   :func:`safesadf.decode.provision.provision`: SIL promotion or
   partitioning, whichever is cheaper. The cores to buy are the used ones.
6. **Health scenarios**, when the problem's patterns have modes
   (:attr:`~safesadf.model.problem.Problem.modal`). The composition of the
   chosen patterns' modes under the binding (:mod:`safesadf.patterns.modes`)
   gives the health scenarios; the order of a core in each of them is its
   order of step 4, for the scenario's combination, restricted to the nodes
   that fire. A node that fires in none of them is recorded as idle
   (docs/design.md#idle-nodes).

When a node has no candidate, the decoder relaxes its rules and binds it
anyway, and reports what it broke as a :class:`~safesadf.design.Violation`:
``placement`` (amount: the relations broken), ``promotion`` or ``wcet``. The
SIL ceiling of a core type is never relaxed. A design with violations is
infeasible (docs/design.md#violations-of-the-decoder).

Decoding is deterministic: the same genome gives the same design, in any
process.
"""
from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from safesadf.decode.layout import Layout, NodeSlot, build_layout, key_index
from safesadf.decode.provision import provision
from safesadf.design import CoreConfig, Design, PatternChoice, Violation, split_node
from safesadf.model.catalogue import OWNER
from safesadf.model.errors import InputError
from safesadf.model.platform import Slot
from safesadf.model.problem import Problem
from safesadf.patterns.modes import (HealthModel, HealthScenario, compose, fault_units,
                                     restricted_orders)
from safesadf.patterns.superpose import (Guard, Superposition, mode_keys, relation_holds,
                                         superpose)

SCENARIO = "nominal"
"""The name of the only health scenario of a static design."""

Combination = tuple[tuple[str, str], ...]
"""A combination of application scenarios: ``(application, scenario)`` for
every application with scenarios of its own, in problem order; ``()`` when the
problem has none."""

BaseOrders = Mapping[Combination, Mapping[int, Sequence[str]]]
"""The static order of every used slot, per combination of application
scenarios, over all nodes of the chosen patterns, whether they fire in the
nominal mode or not."""


def combination(scenario: HealthScenario) -> Combination:
    """The combination of application scenarios of a combined scenario."""
    return tuple(scenario.app_scenarios.items())


@dataclass(frozen=True)
class Decoded:
    """The design a genome decodes to, and the rules the decoder had to break
    to build it (empty for every genome whose nodes all had candidates)."""
    design: Design
    violations: tuple[Violation, ...] = ()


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
    be decoded at all: a node that no core slot can host at its SIL, a cycle
    of dependencies without initial tokens, or a choice between promotion and
    partitioning without a cost model to price it.
    """

    def __init__(self, problem: Problem, superposition: Superposition | None = None) -> None:
        self.problem = problem
        sup = None
        if problem.catalogue is not None:
            sup = superposition if superposition is not None else superpose(problem)
        self.superposition = sup
        self.layout: Layout = build_layout(problem, sup)
        self._names = self.layout.names
        nodes = self.layout.nodes
        slots = problem.platform.slots
        index = {n.name: i for i, n in enumerate(nodes)}
        self._node = {n.name: n for n in nodes}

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
        violations: list[Violation] = []
        for group in self._groups:
            members = [i for i in group if active[i]]
            for pos, i in enumerate(members):
                candidates = placing.candidates(i, members[pos + 1:])
                if candidates:
                    slot = candidates[key_index(binding[i], len(candidates))]
                else:
                    slot, broken = placing.relaxed(i, binding[i])
                    violations.extend(broken)
                placing.place(i, slot)

        # 4. static orders by list scheduling, per combination of the
        # application scenarios, which the health scenarios list
        priority = x[blocks["priority"]]
        health = None
        combinations: list[Combination] = [()]
        if self.problem.modal:
            health = self.health(alleles, {nodes[i].name: s for i, s in placing.placed.items()})
            combinations = list(dict.fromkeys(combination(s) for s in health.scenarios))
        orders = {c: self.schedule(alleles, active, placing.placed, priority, dict(c))
                  for c in combinations}

        # 5. and 6. provisioning, orders of the health scenarios
        return Decoded(self.assemble(alleles, mode, orders, health), tuple(violations))

    def schedule(self, alleles: Mapping[str, PatternChoice], active: Sequence[bool],
                 placed: Mapping[int, int], priority: Sequence[float],
                 scenarios: Mapping[str, str]) -> dict[int, list[str]]:
        """The static order of every slot by list scheduling, over the nodes
        of the chosen patterns in the graphs that ``scenarios`` selects (a
        scenario per application that has its own)."""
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
        orders: dict[int, list[str]] = {}
        while ready:
            _, i = heapq.heappop(ready)
            orders.setdefault(placed[i], []).append(nodes[i].name)
            for j in succ[i]:
                indegree[j] -= 1
                if indegree[j] == 0:
                    heapq.heappush(ready, (priority[j], j))
        if sum(len(o) for o in orders.values()) != len(here):
            raise AssertionError("list scheduling left nodes unscheduled although the "
                                 "dependency graph was checked to be acyclic")
        return orders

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
        return _Placement(self.problem, self.layout.nodes, hosts, mode, relations)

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
        to the nodes that fire in it."""
        problem = self.problem
        merged: dict[int, dict[str, None]] = {}         # the nodes on every used slot
        for per in orders.values():
            for slot, order in per.items():
                merged.setdefault(slot, {}).update(dict.fromkeys(order))
        bound = {slot: list(merged[slot]) for slot in sorted(merged)}
        cores: dict[int, CoreConfig] = {}
        for slot, names in bound.items():
            demands = [self._node[name] for name in names]
            sils = {n.required for n in demands}
            if (len(sils) > 1 and not problem.safety.allow_promotion
                    and not problem.platform.slots[slot].core_type.partitionable):
                # only after a promotion violation, which marks the design infeasible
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

    def health(self, alleles: Mapping[str, PatternChoice], binding: Mapping[str, int]
               ) -> HealthModel:
        """The health scenarios of the chosen patterns under ``binding`` (node
        name -> slot)."""
        return compose(self.problem, alleles, binding, self.superposition)


def decode(problem: Problem, genome: Sequence[float],
           superposition: Superposition | None = None) -> Decoded:
    """Decode one genome. To decode many, build a :class:`Decoder` once."""
    return Decoder(problem, superposition).decode(genome)


class _Placement:
    """The bindings made so far while one genome is decoded."""

    def __init__(self, problem: Problem, nodes: Sequence[NodeSlot],
                 hosts: Sequence[frozenset[tuple[str, str]]], mode: Sequence[str],
                 relations: Sequence[Sequence[tuple[int, str]]]) -> None:
        self.slots: tuple[Slot, ...] = problem.platform.slots
        self.models = tuple(s.core_type.model for s in self.slots)
        self.nodes = nodes
        self.hosts = hosts
        self.mode = mode
        self.relations = relations
        self.allow_promotion = problem.safety.allow_promotion
        self.placed: dict[int, int] = {}                        # node -> slot
        self.sils: list[dict[int, int]] = [{} for _ in self.slots]   # slot -> SIL -> count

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

    def completion(self, rest: Sequence[int]) -> list[int] | None:
        """Slots for the nodes ``rest``, placed one after the other in slot
        order with backtracking, or ``None`` when they cannot be placed."""
        if not rest:
            return []
        i = rest[0]
        for slot in range(len(self.slots)):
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
        found = [slot for slot in range(len(self.slots)) if self.admits(i, slot)]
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
                return completable
        return found

    def relaxed(self, i: int, key: float) -> tuple[int, list[Violation]]:
        """A slot for a node without candidates, and the rules it breaks:
        first the placement relations and the promotion rule are dropped,
        then the WCET entry in the slot's mode. The SIL ceiling stays."""
        n = self.nodes[i]
        found = [slot for slot in range(len(self.slots)) if self.hosts_node(i, slot)]
        wcet_ok = bool(found)
        if not found:
            found = [slot for slot in range(len(self.slots))
                     if any((self.models[slot], m.name) in self.hosts[i]
                            for m in self.slots[slot].core_type.modes)]
        slot = found[key_index(key, len(found))]
        broken: list[Violation] = []
        count = self.relations_broken(i, slot)
        if count:
            broken.append(Violation("placement", n.name, float(count)))
        if self.promotion_broken(i, slot):
            broken.append(Violation("promotion", n.name, 1.0))
        if not wcet_ok:
            broken.append(Violation("wcet", n.name, 1.0))
        return slot, broken
