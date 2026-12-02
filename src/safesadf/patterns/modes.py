"""Health scenarios: the modes of the chosen patterns, composed into the
scenarios of the whole system and their state machine.

See docs/design.md#health-scenarios-and-the-fault-hypothesis. A health
scenario is a system-wide combination of pattern modes. Under the single-fault
hypothesis at most one *fault unit* fails: by default a fault containment
region (card) of the platform, else one core or one node, as the safety
specification says (docs/design.md#fault-units). The loss of a unit takes
away every node that has a firing copy bound to it, so the health scenarios
depend on the binding.

For a lost unit, each actor whose pattern has roles on it reacts:

* with the pattern's reaction whose ``when_lost`` equals the set of its roles
  on the unit: the reaction's takeover mode for one iteration, if it has one,
  then its absorbing post-fault mode;
* without such a reaction (an actor without a pattern, or roles that no
  reaction covers) with its loss reaction from the safety specification
  (docs/design.md#loss-reactions): ``fail_safe`` stops its application, which
  stays in its safe state and has no scenario after the loss; ``drop`` turns
  the actor and all its roles off, and its consumers run on a default value.

The health scenarios are ``nominal``, and per fault unit whose loss leaves an
application running, ``takeover_<unit>`` (only when a reaction has a takeover
mode) and ``post_<unit>``. Their number grows linearly with the fault units.
The state machine is the fault hypothesis: under ``single_fault`` nominal
repeats or moves to a unit's first scenario, a takeover lasts one iteration
and the post-fault scenario is absorbing; ``unrestricted`` lets every health
scenario follow every other, the case without a fault hypothesis. The machine
is the synchronous product with each application's own state machine, which
for an SDF application has one state.

For the takeover latency (docs/design.md#takeover-latency) the composition
also records, per unit, the applications whose output in the iteration in
which the fault occurs is lost, and every application's output nodes. For the
risk figure (docs/design.md#risk-figure) it records the actor and the pattern
role that every node plays.
"""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.design import DEFAULT_VARIANT, Design, DesignMismatch, PatternChoice, split_node
from safesadf.model.catalogue import OFF, OWNER, LocalMode, PatternTemplate, Reaction
from safesadf.model.errors import InputError
from safesadf.model.hsdf import HsdfGraph, unfold
from safesadf.model.problem import Problem
from safesadf.patterns.superpose import Superposition, superpose

NOMINAL = "nominal"
TAKEOVER = "takeover"
POST = "post"
SINGLE_FAULT = "single_fault"
UNRESTRICTED = "unrestricted"
HYPOTHESES = (SINGLE_FAULT, UNRESTRICTED)
NO_PATTERN = "none"

SERVICES = ("nominal", "operational", "degraded", "fail_safe")
"""The service an application delivers in a scenario that is not a takeover,
from full to least: nominal operation, or the post-fault outcome of its
patterns' reactions (``degraded`` too for an actor dropped by its loss
reaction). The period bound of the application follows from it
(docs/design.md#per-mode-timing)."""

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")


# ---------------------------------------------------------------------------
# State machines and their product
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class StateMachine:
    """States with their successors; every state has one and the initial
    state is one of them."""
    transitions: Mapping[str, tuple[str, ...]]
    initial: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "transitions", MappingProxyType(
            {s: tuple(d) for s, d in self.transitions.items()}))
        if self.initial not in self.transitions:
            raise ValueError(f"initial state {self.initial!r} is not a state")
        for s, ds in self.transitions.items():
            if not ds:
                raise ValueError(f"state {s!r} has no successor")
            unknown = [d for d in ds if d not in self.transitions]
            if unknown:
                raise ValueError(f"state {s!r} has unknown successors {unknown}")

    @property
    def states(self) -> tuple[str, ...]:
        return tuple(self.transitions)


ONE_STATE = StateMachine({"default": ("default",)}, "default")
"""The state machine of an SDF application: one scenario, repeating."""


def product(machines: Sequence[StateMachine]
            ) -> tuple[StateMachine, dict[str, tuple[str, ...]]]:
    """The synchronous product of state machines.

    Scenario switches happen at iteration boundaries for all machines at
    once (docs/design.md#switching-at-iteration-boundaries), so in state
    ``(s1, ..., sn)`` every machine moves: to ``(t1, ..., tn)`` for every
    combination of successors ``ti`` of ``si``. Only the states reachable
    from the initial states are kept. A state is named by its components
    joined with ``_``, leaving out the machines with one state, so that the
    product with one-state machines keeps the names of the others. Returns
    the product and the components of each of its states.
    """
    if not machines:
        raise ValueError("the product of no state machine")
    shown = [i for i, m in enumerate(machines) if len(m.transitions) > 1] or [0]

    def name(state: tuple[str, ...]) -> str:
        return "_".join(state[i] for i in shown)

    start = tuple(m.initial for m in machines)
    parts: dict[str, tuple[str, ...]] = {name(start): start}
    transitions: dict[str, list[str]] = {}
    queue = deque([start])                     # breadth first: states keep their order
    while queue:
        state = queue.popleft()
        succ: list[tuple[str, ...]] = [()]
        for m, s in zip(machines, state):
            succ = [t + (d,) for t in succ for d in m.transitions[s]]
        transitions[name(state)] = []
        for t in succ:
            n = name(t)
            if parts.setdefault(n, t) != t:
                raise ValueError(f"product states {parts[n]} and {t} would both be named {n!r}")
            if n not in transitions[name(state)]:
                transitions[name(state)].append(n)
            if n not in transitions and t not in queue:
                queue.append(t)
    return StateMachine(transitions, name(start)), parts


# ---------------------------------------------------------------------------
# The composed model
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FaultUnit:
    """What one fault takes away. ``members`` are the nodes of the superposed
    graph (``app.node``: an actor or a component slot, with all its firing
    copies) that have a firing copy bound to the unit; ``slots`` are the core
    slots of the unit that hold them."""
    name: str
    members: frozenset[str]
    slots: frozenset[int]


@dataclass(frozen=True)
class NodeRole:
    """The actor (``app.actor``) whose pattern a node belongs to, the pattern
    and the role the node plays in it (``owner`` for the actor itself)."""
    actor: str
    pattern: str
    role: str


@dataclass(frozen=True)
class HealthScenario:
    """One health scenario.

    ``kind`` is ``nominal``, ``takeover`` (the one iteration in which patterns
    take over after the loss of ``unit``) or ``post`` (the absorbing scenario
    after that loss). ``firing`` maps every node that fires (``app.node`` of
    the superposed graph, standing for all its firing copies) to the WCET key
    of its execution time in this scenario. ``modes`` maps every application
    that runs to the service it delivers (:data:`SERVICES`, or ``takeover``);
    an application that has stopped is absent. ``lost`` (set on a unit's
    scenarios only) holds the running applications whose output in the
    iteration in which the unit fails is lost (docs/design.md#takeover-latency).
    """
    name: str
    kind: str
    unit: str | None
    firing: Mapping[str, str]
    modes: Mapping[str, str]
    lost: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "firing", MappingProxyType(dict(self.firing)))
        object.__setattr__(self, "modes", MappingProxyType(dict(self.modes)))
        object.__setattr__(self, "lost", frozenset(self.lost))


@dataclass(frozen=True)
class HealthModel:
    """The health scenarios of a design and their state machine.

    ``graphs`` maps every application, in problem order, to the unfolded
    graph of its chosen patterns (every role present); ``copies`` maps every
    node of those graphs (``app.node``) to its firing copies (``app.copy``).
    ``outputs`` maps every application to the nodes that produce its output:
    per sink actor of the application graph, the node of its pattern's
    ``output_from`` role (the actor itself without a pattern). ``roles`` maps
    every node (``app.node``) to the actor, pattern and role it plays.
    """
    scenarios: tuple[HealthScenario, ...]
    machine: StateMachine
    units: tuple[FaultUnit, ...]
    hypothesis: str
    graphs: Mapping[str, HsdfGraph]
    copies: Mapping[str, tuple[str, ...]]
    outputs: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    roles: Mapping[str, NodeRole] = field(default_factory=dict)
    _by_name: Mapping[str, HealthScenario] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "scenarios", tuple(self.scenarios))
        object.__setattr__(self, "units", tuple(self.units))
        object.__setattr__(self, "graphs", MappingProxyType(dict(self.graphs)))
        object.__setattr__(self, "copies", MappingProxyType(
            {n: tuple(c) for n, c in self.copies.items()}))
        object.__setattr__(self, "outputs", MappingProxyType(
            {a: tuple(n) for a, n in self.outputs.items()}))
        object.__setattr__(self, "roles", MappingProxyType(dict(self.roles)))
        object.__setattr__(self, "_by_name",
                           MappingProxyType({s.name: s for s in self.scenarios}))

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.scenarios)

    @property
    def transitions(self) -> Mapping[str, tuple[str, ...]]:
        return self.machine.transitions

    @property
    def initial(self) -> str:
        return self.machine.initial

    def scenario(self, name: str) -> HealthScenario:
        try:
            return self._by_name[name]
        except KeyError:
            raise KeyError(f"no health scenario {name!r}; have {list(self.names)}") from None

    def firing_copies(self, name: str) -> dict[str, str]:
        """Every firing copy (``app.copy``) of scenario ``name`` with its WCET key."""
        sc = self.scenario(name)
        return {c: key for node, key in sc.firing.items() for c in self.copies[node]}


@dataclass(frozen=True)
class _Actor:
    """An actor with its pattern: ``nodes`` and ``keys`` give, per role, the
    node of the superposed graph that plays it and its WCET key."""
    app: str
    name: str
    pattern: PatternTemplate | None
    variant: str
    owner_key: str
    nodes: Mapping[str, str]
    keys: Mapping[str, str]

    @property
    def qualified(self) -> str:
        return f"{self.app}.{self.name}"

    def nominal(self) -> LocalMode:
        if self.pattern is None:
            return LocalMode()
        return self.pattern.variant(self.variant).nominal

    def reactions(self) -> tuple[Reaction, ...]:
        if self.pattern is None:
            return ()
        return self.pattern.reactions_of(self.variant)

    def off(self) -> LocalMode:
        return LocalMode({role: OFF for role in self.nodes})

    @property
    def output_role(self) -> str:
        """The role that produces the actor's output."""
        return OWNER if self.pattern is None else self.pattern.output_from

    def keeps_output(self, reaction: Reaction, lost: frozenset[str]) -> bool:
        """Whether the output of the iteration in which the roles ``lost``
        fail is still correct under ``reaction`` (docs/design.md#takeover-latency):
        the reaction has no takeover iteration, the output role survives, and
        every role that fires after the loss already fired in the nominal mode
        with the same execution time, so the iteration of the fault has
        computed what the post-fault mode computes."""
        if reaction.transition is not None or self.output_role in lost:
            return False
        after = self.firing(reaction.post).items()
        return set(after) <= set(self.firing(self.nominal()).items())

    def firing(self, mode: LocalMode) -> dict[str, str]:
        """The nodes that fire in ``mode`` and their WCET keys."""
        out: dict[str, str] = {}
        for role, node in self.nodes.items():
            state = mode.state(role)
            if state.fires:
                out[f"{self.app}.{node}"] = state.wcet_key(self.owner_key) or self.keys[role]
        return out


@dataclass(frozen=True)
class _Reacting:
    """How an actor reacts to the loss of a unit: its mode in the unit's
    takeover iteration and after it, the outcome, and whether it needs a
    takeover iteration."""
    takeover: LocalMode
    post: LocalMode
    outcome: str
    has_transition: bool
    keeps_output: bool = False


def compose(problem: Problem, patterns: Mapping[str, PatternChoice],
            binding: Mapping[str, int], superposition: Superposition | None = None,
            hypothesis: str = SINGLE_FAULT) -> HealthModel:
    """The health scenarios and their state machine for a pattern choice and
    a binding.

    ``patterns`` maps every actor (``app.actor``) to its pattern and variant;
    ``binding`` maps firing copies (``app.copy`` of the unfolded graph of the
    chosen patterns) to core slots, and must hold every copy that fires in
    some health scenario. The fault unit and the loss reactions come from the
    problem's safety specification. Raises
    :class:`~safesadf.design.DesignMismatch` when the choice or the binding
    does not fit the problem.
    """
    if hypothesis not in HYPOTHESES:
        raise ValueError(f"hypothesis {hypothesis!r} is not one of {list(HYPOTHESES)}")
    actors, graphs, copies = _resolve(problem, patterns, superposition)
    known = {c for cs in copies.values() for c in cs}
    extra = sorted(set(binding) - known)
    if extra:
        raise DesignMismatch(f"{extra} are bound but are not nodes of the graph of the chosen "
                             f"patterns")
    units = fault_units(problem, binding, copies)
    apps = list(graphs)

    nominal: dict[str, str] = {}
    for a in actors:
        nominal.update(a.firing(a.nominal()))
    scenarios = [HealthScenario(NOMINAL, NOMINAL, None, nominal, {app: NOMINAL for app in apps})]
    first: list[str] = []
    after: dict[str, str] = {}
    for u in units:
        found = _unit_scenarios(problem, actors, apps, u)
        if found:
            scenarios.extend(found)
            first.append(found[0].name)
            if len(found) == 2:
                after[found[0].name] = found[1].name

    names = [s.name for s in scenarios]
    if hypothesis == SINGLE_FAULT:
        transitions = {NOMINAL: (NOMINAL, *first)}
        for s in scenarios[1:]:
            transitions[s.name] = (after.get(s.name, s.name),)
    else:
        transitions = {s: tuple(names) for s in names}
    health = StateMachine(transitions, NOMINAL)
    machine, parts = product([health, *(ONE_STATE for _ in problem.applications)])
    if any(name != parts[name][0] for name in machine.states):
        raise AssertionError("one-state application machines must keep the health names")

    outputs: dict[str, list[str]] = {app: [] for app in apps}
    roles: dict[str, NodeRole] = {}
    for a in actors:
        if a.name in problem.application(a.app).sinks:
            outputs[a.app].append(f"{a.app}.{a.nodes[a.output_role]}")
        pattern = NO_PATTERN if a.pattern is None else a.pattern.id
        for role, node in a.nodes.items():
            roles[f"{a.app}.{node}"] = NodeRole(a.qualified, pattern, role)
    model = HealthModel(tuple(s for s in scenarios if s.name in machine.transitions), machine,
                        units, hypothesis, graphs, copies,
                        {app: tuple(nodes) for app, nodes in outputs.items()}, roles)
    for s in model.scenarios:
        missing = sorted(c for c in model.firing_copies(s.name) if c not in binding)
        if missing:
            raise DesignMismatch(f"{missing} fire in health scenario {s.name!r} but are not bound")
    return model


def health_model(problem: Problem, design: Design, superposition: Superposition | None = None,
                 hypothesis: str = SINGLE_FAULT) -> HealthModel:
    """The health scenarios of a design (:func:`compose` with the design's
    binding).

    A node keeps its core slot in every health scenario that binds it:
    recovery bindings, which move nodes after a loss, are not supported yet,
    and a design with one raises :class:`~safesadf.design.DesignMismatch`.
    """
    binding: dict[str, int] = {}
    for name in sorted(design.scenarios):
        for node, slot in design.binding(name).items():
            if binding.setdefault(node, slot) != slot:
                raise DesignMismatch(f"{node} is bound to slot {binding[node]} in one health "
                                     f"scenario and to slot {slot} in {name!r}; a node keeps its "
                                     f"slot in every health scenario (no recovery bindings)")
    return compose(problem, design.patterns, binding, superposition, hypothesis)


def scenario_orders(model: HealthModel, base: Mapping[int, Sequence[str]]
                    ) -> dict[str, dict[int, tuple[str, ...]]]:
    """Static orders for every health scenario: per slot, the base order
    restricted to the copies that fire in the scenario.

    ``base`` binds and orders every copy that fires in some scenario. If the
    base orders and the graph's dependencies leave no cycle without tokens,
    neither do the restricted ones: a scenario keeps a subset of the nodes and
    of the edges among them, in the same relative order.
    """
    placed = {n for order in base.values() for n in order}
    out: dict[str, dict[int, tuple[str, ...]]] = {}
    for s in model.scenarios:
        fires = model.firing_copies(s.name)
        missing = sorted(set(fires) - placed)
        if missing:
            raise ValueError(f"{missing} fire in health scenario {s.name!r} but the base "
                             f"orders do not place them")
        orders = {slot: tuple(n for n in order if n in fires) for slot, order in base.items()}
        out[s.name] = {slot: order for slot, order in sorted(orders.items()) if order}
    return out


# ---------------------------------------------------------------------------
# Fault units
# ---------------------------------------------------------------------------
def fault_units(problem: Problem, binding: Mapping[str, int],
                copies: Mapping[str, Sequence[str]], granularity: str | None = None
                ) -> tuple[FaultUnit, ...]:
    """The fault units that a binding uses (docs/design.md#fault-units).

    ``granularity`` (default: the safety specification's ``fault_unit``):
    ``fcr``, a card of the platform, named ``f<index>``; ``core``, one core
    slot, ``s<index>``; ``node``, one node of the superposed graph with all
    its firing copies, ``<application>_<node>``. Units are ordered by index,
    node units in the order of the applications and their graphs.
    """
    granularity = granularity or problem.safety.fault_unit
    slots = problem.platform.slots
    node_of = {c: n for n, cs in copies.items() for c in cs}
    found: dict[object, tuple[set[str], set[int]]] = {}
    for copy, slot in binding.items():
        if not 0 <= slot < len(slots):
            raise DesignMismatch(f"{copy} is bound to slot {slot}, which does not exist: platform "
                                 f"{problem.platform.name!r} has slots 0 to {len(slots) - 1}")
        node = node_of[copy]
        if granularity == "fcr":
            key: object = slots[slot].fcr
        elif granularity == "core":
            key = slot
        elif granularity == "node":
            key = node
        else:
            raise ValueError(f"fault unit {granularity!r} is not one of fcr, core, node")
        members, used = found.setdefault(key, (set(), set()))
        members.add(node)
        used.add(slot)

    if granularity == "node":
        order = {n: i for i, n in enumerate(copies)}
        keys = sorted(found, key=lambda n: order[n])        # type: ignore[index]
    else:
        keys = sorted(found)                                # type: ignore[type-var]
    units: list[FaultUnit] = []
    taken: dict[str, object] = {}
    for key in keys:
        if granularity == "fcr":
            name = f"f{key}"
        elif granularity == "core":
            name = f"s{key}"
        else:
            app, node = split_node(key)                     # type: ignore[arg-type]
            name = f"{app}_{node}"
            if not _NAME.match(name) or "__" in name or name.endswith("_"):
                raise InputError(f"the fault unit of node {key!r} would be named {name!r}, which "
                                 f"is not an identifier without '__'; rename the application or "
                                 f"the actor")
            if name in taken:
                raise InputError(f"the fault units of nodes {taken[name]!r} and {key!r} would "
                                 f"both be named {name!r}; rename an application or an actor")
        taken[name] = key
        members, used = found[key]
        units.append(FaultUnit(name, frozenset(members), frozenset(used)))
    return tuple(units)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------
def _resolve(problem: Problem, patterns: Mapping[str, PatternChoice],
             superposition: Superposition | None
             ) -> tuple[list[_Actor], dict[str, HsdfGraph], dict[str, tuple[str, ...]]]:
    """The actors with their patterns, the unfolded graph of every
    application and the firing copies of every node."""
    choice: dict[str, dict[str, str]] = {g.name: {} for g in problem.applications}
    variants: dict[str, str] = {}
    for qualified, pc in patterns.items():
        app, actor = split_node(qualified)
        if app not in choice:
            raise DesignMismatch(f"{qualified}: the problem has no application {app!r}")
        choice[app][actor] = pc.pattern
        variants[qualified] = pc.variant
    for g in problem.applications:
        have, want = set(choice[g.name]), set(g.actor_names)
        if have != want:
            raise DesignMismatch(f"application {g.name!r}: the design chooses patterns for "
                                 f"{sorted(have)}, the application has actors {sorted(want)}")

    sup = None
    if problem.catalogue is not None:
        sup = superposition if superposition is not None else superpose(problem)
    actors: list[_Actor] = []
    graphs: dict[str, HsdfGraph] = {}
    copies: dict[str, tuple[str, ...]] = {}
    for g in problem.applications:
        if sup is None:
            if any(p != NO_PATTERN for p in choice[g.name].values()):
                raise DesignMismatch(f"application {g.name!r}: the problem has no pattern "
                                     f"catalogue, so every actor takes pattern {NO_PATTERN!r}")
            active, app_sup = g, None
        else:
            app_sup = sup.application(g.name)
            try:
                active = app_sup.active_graph(choice[g.name])
            except ValueError as e:
                raise DesignMismatch(str(e)) from None
        h = unfold(active)
        graphs[g.name] = h
        found: dict[str, list[str]] = {}
        for n in h.nodes:
            found.setdefault(f"{g.name}.{n.parent}", []).append(f"{g.name}.{n.name}")
        copies.update({n: tuple(cs) for n, cs in found.items()})

        for a in g.actors:
            qualified = f"{g.name}.{a.name}"
            variant = variants[qualified]
            owner_key = problem.wcet_key(g.name, a.name)
            nodes = {OWNER: a.name}
            keys = {OWNER: owner_key}
            template = None
            if sup is not None and app_sup is not None:
                template = sup.catalogue.pattern(choice[g.name][a.name])
                try:
                    template.variant(variant)
                except KeyError as e:
                    raise DesignMismatch(f"{qualified}: {e.args[0]}") from None
                for c in template.components:
                    nodes[c.role] = app_sup.node_of(a.name, template.id, c.role)
                    keys[c.role] = c.wcet_key(owner_key)
            elif variant != DEFAULT_VARIANT:
                raise DesignMismatch(f"{qualified}: variant {variant!r}; without a pattern "
                                     f"catalogue the only variant is {DEFAULT_VARIANT!r}")
            actors.append(_Actor(g.name, a.name, template, variant, owner_key, nodes, keys))
    return actors, graphs, copies


def _unit_scenarios(problem: Problem, actors: Sequence[_Actor], apps: Sequence[str],
                    unit: FaultUnit) -> list[HealthScenario]:
    """The takeover scenario (if any) and the post-fault scenario of a unit;
    none when the loss stops every application."""
    reacting: dict[str, _Reacting] = {}
    affected: set[str] = set()
    stopped: set[str] = set()
    for a in actors:
        lost = frozenset(r for r, node in a.nodes.items() if f"{a.app}.{node}" in unit.members)
        if not lost:
            continue
        affected.add(a.app)
        match = next((r for r in a.reactions() if frozenset(r.when_lost) == lost), None)
        if match is not None:
            reacting[a.qualified] = _Reacting(match.transition or match.post, match.post,
                                              match.outcome, match.transition is not None,
                                              a.keeps_output(match, lost))
        elif problem.loss_reaction(a.app, a.name) == "fail_safe":
            stopped.add(a.app)
        else:                                               # drop
            reacting[a.qualified] = _Reacting(a.off(), a.off(), "degraded", False)

    # An application loses the output of the iteration of the fault unless
    # every affected actor of it keeps its output (a drop never does).
    lost_output = {split_node(q)[0] for q, r in reacting.items() if not r.keeps_output}

    def scenario(name: str, kind: str, phase: str) -> HealthScenario:
        firing: dict[str, str] = {}
        modes: dict[str, str] = {}
        for app in apps:
            if app in stopped:
                continue
            mine = [a for a in actors if a.app == app]
            fires: dict[str, str] = {}
            for a in mine:
                r = reacting.get(a.qualified)
                mode = a.nominal() if r is None else getattr(r, phase)
                fires.update(a.firing(mode))
            if not fires:                                   # every node dropped
                continue
            firing.update(fires)
            mine_r = [reacting[a.qualified] for a in mine if a.qualified in reacting]
            if app not in affected:
                modes[app] = NOMINAL
            elif phase == "takeover" and any(r.has_transition for r in mine_r):
                modes[app] = TAKEOVER
            else:
                modes[app] = max((r.outcome for r in mine_r), key=SERVICES.index)
        return HealthScenario(name, kind, unit.name, firing, modes,
                              lost_output & set(modes))

    post = scenario(f"post_{unit.name}", POST, "post")
    if not post.modes:
        return []
    running = set(post.modes)
    if any(r.has_transition for q, r in reacting.items() if split_node(q)[0] in running):
        return [scenario(f"takeover_{unit.name}", TAKEOVER, "takeover"), post]
    return [post]
