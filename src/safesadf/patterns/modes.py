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
  the actor and all its roles off, and its consumers run on a default value;
  ``recover`` moves its lost firing copies to surviving cores, where they
  continue in the nominal mode after one takeover iteration that carries the
  migration delay (docs/design.md#recovery-bindings).

The health scenarios are ``nominal``, and per fault unit whose loss leaves an
application running, ``takeover_<unit>`` (only when a reaction has a takeover
mode) and ``post_<unit>``. Their number grows linearly with the fault units.
The state machine is the fault hypothesis: under ``single_fault`` nominal
repeats or moves to a unit's first scenario, a takeover lasts one iteration
and the post-fault scenario is absorbing; ``unrestricted`` lets every health
scenario follow every other, the case without a fault hypothesis. The machine
is the synchronous product with each application's own state machine, which
for an SDF application has one state. An application with scenarios of its
own (docs/design.md#applications-with-scenarios) makes every health scenario
a family of combined scenarios, one per state of the product, named
``<health>__<application scenario>``; in each, the nodes of the application
that fire are those of the health scenario within the graph of the
application's scenario, with the WCET keys of that scenario.

For the takeover latency (docs/design.md#takeover-latency) the composition
also records, per unit, the applications whose output in the iteration in
which the fault occurs is lost, and every application's output nodes. For the
risk figure (docs/design.md#risk-figure) it records the actor and the pattern
role that every node plays.
"""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.design import DEFAULT_VARIANT, Design, DesignMismatch, PatternChoice, split_node
from safesadf.model.catalogue import OFF, OWNER, LocalMode, PatternTemplate, Reaction
from safesadf.model.errors import InputError
from safesadf.model.fsmsadf_input import ScenarioApplication
from safesadf.model.hsdf import HsdfGraph, indexed_actors, unfold
from safesadf.model.problem import Problem
from safesadf.model.safety import RECOVER
from safesadf.model.sdf import SdfGraph
from safesadf.patterns.superpose import AppSuperposition, Superposition, superpose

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


SEPARATOR = "__"
"""Joins the components of a product state. Fault-unit names exclude it and
so do the scenario names of applications, so the names cannot collide."""

ONE_STATE = StateMachine({"default": ("default",)}, "default")
"""The state machine of an SDF application: one scenario, repeating."""


def product(machines: Sequence[StateMachine], named: Sequence[int] | None = None
            ) -> tuple[StateMachine, dict[str, tuple[str, ...]]]:
    """The synchronous product of state machines.

    Scenario switches happen at iteration boundaries for all machines at
    once (docs/design.md#switching-at-iteration-boundaries), so in state
    ``(s1, ..., sn)`` every machine moves: to ``(t1, ..., tn)`` for every
    combination of successors ``ti`` of ``si``. Only the states reachable
    from the initial states are kept. A state is named by its components in
    the machines ``named`` (indices), joined with ``__``; by default those
    with more than one state, so that the product with one-state machines
    keeps the names of the others. Returns the product and the components of
    each of its states.
    """
    if not machines:
        raise ValueError("the product of no state machine")
    shown = [i for i, m in enumerate(machines) if len(m.transitions) > 1] or [0] \
        if named is None else list(named)

    def name(state: tuple[str, ...]) -> str:
        return SEPARATOR.join(state[i] for i in shown)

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
    copies) that have a firing copy bound to the unit; ``guests`` those that
    have one there only after they recovered from the loss of another unit
    (docs/design.md#recovery-bindings); ``slots`` are the core slots of the
    unit that hold either."""
    name: str
    members: frozenset[str]
    slots: frozenset[int]
    guests: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Loss:
    """What a recovery has to place after the loss of ``unit``: ``copies``
    (``app.copy``), none of them on the slots ``closed``, which are all the
    slots that the fault takes. ``firing`` maps every copy that fires after
    the recovery, moved or not, to the WCET keys it takes (one per scenario of
    its application that has it)."""
    unit: FaultUnit
    closed: frozenset[int]
    copies: tuple[str, ...]
    firing: Mapping[str, frozenset[str]]


Recover = Callable[[Loss], Mapping[str, int]]
"""Gives the new slot of every copy of a :class:`Loss`."""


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

    ``health`` is the health mode (``nominal``, ``takeover_<unit>``,
    ``post_<unit>``), which is also the name unless an application has
    scenarios of its own; ``app_scenarios`` maps each such application to its
    scenario in this one.
    """
    name: str
    kind: str
    unit: str | None
    firing: Mapping[str, str]
    modes: Mapping[str, str]
    lost: frozenset[str] = frozenset()
    health: str = ""
    app_scenarios: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "firing", MappingProxyType(dict(self.firing)))
        object.__setattr__(self, "modes", MappingProxyType(dict(self.modes)))
        object.__setattr__(self, "lost", frozenset(self.lost))
        object.__setattr__(self, "health", self.health or self.name)
        object.__setattr__(self, "app_scenarios", MappingProxyType(dict(self.app_scenarios)))


@dataclass(frozen=True)
class HealthModel:
    """The health scenarios of a design and their state machine.

    ``graphs`` maps every application, in problem order, to the unfolded
    graph of its chosen patterns (every role present), or, for an application
    with scenarios, to that graph per scenario; ``copies`` maps every node of
    those graphs (``app.node``) to its firing copies (``app.copy``; for an
    application with scenarios, those of every scenario, and per scenario in
    ``scenario_copies``). ``outputs`` maps every application to the nodes that
    produce its output: per sink actor of the application graph, or per
    declared safety-related output (docs/design.md#safety-related-outputs),
    the node of its pattern's ``output_from`` role (the actor itself without a
    pattern);
    for an application with scenarios, those of every scenario, and per
    scenario in ``scenario_outputs``. ``roles`` maps every node (``app.node``)
    to the actor, pattern and role it plays. ``home`` is the binding before a
    fault (``app.copy`` -> slot) and ``moves`` maps every unit whose loss
    moves copies to their new slots (docs/design.md#recovery-bindings).
    """
    scenarios: tuple[HealthScenario, ...]
    machine: StateMachine
    units: tuple[FaultUnit, ...]
    hypothesis: str
    graphs: Mapping[str, HsdfGraph | Mapping[str, HsdfGraph]]
    copies: Mapping[str, tuple[str, ...]]
    outputs: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    roles: Mapping[str, NodeRole] = field(default_factory=dict)
    scenario_copies: Mapping[str, Mapping[str, Mapping[str, tuple[str, ...]]]] = \
        field(default_factory=dict)
    scenario_outputs: Mapping[str, Mapping[str, tuple[str, ...]]] = field(default_factory=dict)
    home: Mapping[str, int] = field(default_factory=dict)
    moves: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    _by_name: Mapping[str, HealthScenario] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "scenarios", tuple(self.scenarios))
        object.__setattr__(self, "units", tuple(self.units))
        object.__setattr__(self, "graphs", MappingProxyType(
            {a: g if isinstance(g, HsdfGraph) else MappingProxyType(dict(g))
             for a, g in self.graphs.items()}))
        object.__setattr__(self, "copies", MappingProxyType(
            {n: tuple(c) for n, c in self.copies.items()}))
        object.__setattr__(self, "outputs", MappingProxyType(
            {a: tuple(n) for a, n in self.outputs.items()}))
        object.__setattr__(self, "roles", MappingProxyType(dict(self.roles)))
        object.__setattr__(self, "scenario_copies", MappingProxyType(
            {a: MappingProxyType({s: MappingProxyType({n: tuple(c) for n, c in m.items()})
                                  for s, m in per.items()})
             for a, per in self.scenario_copies.items()}))
        object.__setattr__(self, "scenario_outputs", MappingProxyType(
            {a: MappingProxyType({s: tuple(n) for s, n in per.items()})
             for a, per in self.scenario_outputs.items()}))
        object.__setattr__(self, "home", MappingProxyType(dict(self.home)))
        object.__setattr__(self, "moves", MappingProxyType(
            {u: MappingProxyType(dict(m)) for u, m in self.moves.items() if m}))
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

    def node_copies(self, node: str, name: str) -> tuple[str, ...]:
        """The firing copies of a node (``app.node``) in scenario ``name``."""
        app = split_node(node)[0]
        per = self.scenario_copies.get(app)
        if per is None:
            return self.copies[node]
        return per[self.scenario(name).app_scenarios[app]].get(node, ())

    def firing_copies(self, name: str) -> dict[str, str]:
        """Every firing copy (``app.copy``) of scenario ``name`` with its WCET key."""
        sc = self.scenario(name)
        return {c: key for node, key in sc.firing.items() for c in self.node_copies(node, name)}

    def moved(self, name: str) -> Mapping[str, int]:
        """The copies that run on another slot than before the fault in
        scenario ``name``, with that slot."""
        unit = self.scenario(name).unit
        return {} if unit is None else self.moves.get(unit, {})

    def binding(self, name: str) -> dict[str, int]:
        """The slot of every copy that fires in scenario ``name``."""
        moved = self.moved(name)
        return {c: moved[c] if c in moved else self.home[c] for c in self.firing_copies(name)}

    @property
    def recovery(self) -> dict[str, int]:
        """The recovery slot of every copy that has one. A copy has at most
        one: it is on one unit, and only the loss of that unit moves it."""
        return {c: s for moved in self.moves.values() for c, s in moved.items()}

    def held(self, health: str, unit: FaultUnit) -> frozenset[str]:
        """The nodes that fire on ``unit`` in a health mode: its members that
        fire there, and the nodes that the mode's recovery moved to it."""
        scenarios = self.in_mode(health)
        fires = {n for s in scenarios for n in s.firing}
        moved = self.moves.get(scenarios[0].unit or "", {}) if scenarios else {}
        if not moved:
            return unit.members & fires
        return frozenset(n for n in fires if any(
            (moved[c] if c in moved else self.home.get(c)) in unit.slots
            for c in self.copies[n]))

    def output_nodes(self, app: str, name: str) -> tuple[str, ...]:
        """The output nodes of an application in scenario ``name``."""
        per = self.scenario_outputs.get(app)
        if per is None:
            return self.outputs.get(app, ())
        return per[self.scenario(name).app_scenarios[app]]

    @property
    def health_modes(self) -> tuple[str, ...]:
        """The health modes (``nominal``, ``takeover_<u>``, ``post_<u>``) in
        the order of the scenarios."""
        return tuple(dict.fromkeys(s.health for s in self.scenarios))

    def in_mode(self, health: str) -> tuple[HealthScenario, ...]:
        """The scenarios of a health mode: one, or one per combination of the
        scenarios of the applications that have their own."""
        return tuple(s for s in self.scenarios if s.health == health)

    def mode_firing(self, health: str, app: str) -> frozenset[str]:
        """The nodes of an application that fire in some scenario of a health
        mode."""
        return frozenset(n for s in self.in_mode(health) for n in s.firing
                         if split_node(n)[0] == app)

    def service(self, health: str, app: str) -> str | None:
        """The service of an application in a health mode; ``None`` when it
        has stopped there or the mode does not exist."""
        for s in self.in_mode(health):
            return s.modes.get(app)
        return None


@dataclass(frozen=True)
class _Actor:
    """An actor with its pattern: ``nodes`` gives, per role, the node of the
    superposed graph that plays it; ``keys`` gives, per scenario of the
    application whose graph holds the actor (``None`` for an SDF
    application), the WCET key of every role."""
    app: str
    name: str
    pattern: PatternTemplate | None
    variant: str
    nodes: Mapping[str, str]
    keys: Mapping[str | None, Mapping[str, str]]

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
        computed what the post-fault mode computes. With scenarios of the
        application, this must hold in each of them."""
        if reaction.transition is not None or self.output_role in lost:
            return False
        return all(set(self.firing(reaction.post, s).items())
                   <= set(self.firing(self.nominal(), s).items()) for s in self.keys)

    def firing(self, mode: LocalMode, scenario: str | None = None) -> dict[str, str]:
        """The nodes that fire in ``mode`` and their WCET keys, in a scenario
        of the application (none when its graph lacks the actor)."""
        keys = self.keys.get(scenario)
        if keys is None:
            return {}
        out: dict[str, str] = {}
        for role, node in self.nodes.items():
            state = mode.state(role)
            if state.fires:
                out[f"{self.app}.{node}"] = state.wcet_key(keys[OWNER]) or keys[role]
        return out

    def fires_somewhere(self, mode: LocalMode) -> bool:
        return any(self.firing(mode, s) for s in self.keys)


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


@dataclass(frozen=True)
class _Health:
    """A health mode before the product with the applications' machines:
    the local mode of every actor of a running application, the service of
    every running application, and the applications that lose the output of
    the iteration of the fault."""
    name: str
    kind: str
    unit: str | None
    local: Mapping[str, LocalMode]
    modes: Mapping[str, str]
    lost: frozenset[str] = frozenset()


def compose(problem: Problem, patterns: Mapping[str, PatternChoice],
            binding: Mapping[str, int], superposition: Superposition | None = None,
            hypothesis: str = SINGLE_FAULT, recover: Recover | None = None) -> HealthModel:
    """The health scenarios and their state machine for a pattern choice and
    a binding.

    ``patterns`` maps every actor (``app.actor``) to its pattern and variant;
    ``binding`` maps firing copies (``app.copy`` of the unfolded graph of the
    chosen patterns, of any scenario of an application with scenarios) to
    core slots, and must hold every copy that fires in some health scenario.
    The fault unit and the loss reactions come from the problem's safety
    specification. ``recover`` gives the new slots of the copies that a loss
    moves; it is called once per unit whose loss moves some, in the order of
    the units, and is needed only then. Raises
    :class:`~safesadf.design.DesignMismatch` when the choice, the binding or a
    recovery slot does not fit the problem.
    """
    if hypothesis not in HYPOTHESES:
        raise ValueError(f"hypothesis {hypothesis!r} is not one of {list(HYPOTHESES)}")
    r = _resolve(problem, patterns, superposition)
    known = {c for cs in r.copies.values() for c in cs}
    extra = sorted(set(binding) - known)
    if extra:
        raise DesignMismatch(f"{extra} are bound but are not nodes of the graph of the chosen "
                             f"patterns")
    apps = [a.name for a in problem.applications]
    actors = r.actors
    vital = frozenset(f"{app}.{a}" for app in apps for a in problem.safety_actors(app))
    reactions: dict[str, _UnitLoss] = {}
    moves: dict[str, Mapping[str, int]] = {}
    for u in fault_units(problem, binding, r.copies):
        reactions[u.name] = _unit_loss(problem, r, binding, u, recover)
        if reactions[u.name].moves:
            moves[u.name] = reactions[u.name].moves
    if moves and hypothesis != SINGLE_FAULT:
        raise ValueError(f"recovery bindings need the hypothesis {SINGLE_FAULT!r}: under "
                         f"{hypothesis!r} the nodes would move back without a migration delay")
    # a unit that holds nodes only after a recovery is a fault unit as well
    units = fault_units(problem, binding, r.copies,
                        guests={c: s for m in moves.values() for c, s in m.items()})

    healths = [_Health(NOMINAL, NOMINAL, None, {a.qualified: a.nominal() for a in actors},
                       {app: NOMINAL for app in apps})]
    first: list[str] = []
    after: dict[str, str] = {}
    for u in units:
        found = _unit_scenarios(actors, apps, u, reactions.get(u.name, _UnitLoss()), vital)
        if found:
            healths.extend(found)
            first.append(found[0].name)
            if len(found) == 2:
                after[found[0].name] = found[1].name

    names = [h.name for h in healths]
    if hypothesis == SINGLE_FAULT:
        transitions = {NOMINAL: (NOMINAL, *first)}
        for h in healths[1:]:
            transitions[h.name] = (after.get(h.name, h.name),)
    else:
        transitions = {h: tuple(names) for h in names}
    health_machine = StateMachine(transitions, NOMINAL)
    app_machines = [r.machines.get(app, ONE_STATE) for app in apps]
    # the health mode and the scenario of every application that has its own
    # name a scenario, whatever the number of states of their machines
    machine, parts = product([health_machine, *app_machines],
                             [0, *(i for i, app in enumerate(apps, 1) if app in r.machines)])

    by_health = {h.name: (i, h) for i, h in enumerate(healths)}
    scenario_index = {app: {sc: i for i, sc in enumerate(m.transitions)}
                      for app, m in r.machines.items()}

    def order(name: str) -> tuple:
        h, *rest = parts[name]
        return (by_health[h][0], *(scenario_index[app][x] for app, x in zip(apps, rest)
                                   if app in scenario_index))

    scenarios: list[HealthScenario] = []
    for name in sorted(machine.states, key=order):
        h_name, *rest = parts[name]
        h = by_health[h_name][1]
        chosen = {app: x for app, x in zip(apps, rest) if app in r.machines}
        firing: dict[str, str] = {}
        for a in actors:
            if a.app in h.modes:
                firing.update(a.firing(h.local[a.qualified], chosen.get(a.app)))
        scenarios.append(HealthScenario(name, h.kind, h.unit, firing, h.modes, h.lost,
                                        h.name, chosen))

    outputs: dict[str, list[str]] = {app: [] for app in apps}
    scenario_outputs: dict[str, dict[str, list[str]]] = {app: {sc: [] for sc in m.transitions}
                                                         for app, m in r.machines.items()}
    roles: dict[str, NodeRole] = {}
    for a in actors:
        node = f"{a.app}.{a.nodes[a.output_role]}"
        for sc in a.keys:
            if a.name in r.outputs[(a.app, sc)]:
                if node not in outputs[a.app]:
                    outputs[a.app].append(node)
                if sc is not None:
                    scenario_outputs[a.app][sc].append(node)
        pattern = NO_PATTERN if a.pattern is None else a.pattern.id
        for role, n in a.nodes.items():
            roles[f"{a.app}.{n}"] = NodeRole(a.qualified, pattern, role)
    model = HealthModel(tuple(scenarios), machine, units, hypothesis, r.graphs, r.copies,
                        {app: tuple(nodes) for app, nodes in outputs.items()}, roles,
                        r.scenario_copies, scenario_outputs, binding, moves)
    for sc in model.scenarios:
        missing = sorted(c for c in model.firing_copies(sc.name) if c not in binding)
        if missing:
            raise DesignMismatch(f"{missing} fire in health scenario {sc.name!r} but are not "
                                 f"bound")
    return model


def health_model(problem: Problem, design: Design, superposition: Superposition | None = None,
                 hypothesis: str = SINGLE_FAULT) -> HealthModel:
    """The health scenarios of a design (:func:`compose` with the design's
    bindings, idle nodes included).

    A node keeps its core slot in every health scenario, except that a node
    on a lost unit whose actor recovers is bound to a surviving slot in the
    scenarios of that unit (docs/design.md#recovery-bindings). A design that
    moves another node, or not all of these, raises
    :class:`~safesadf.design.DesignMismatch`.
    """
    home: dict[str, int] = design.idle_binding
    moved: dict[str, dict[str, int]] = {}               # unit -> copy -> slot
    # the nominal scenarios first: they give the slot before the fault
    for name in sorted(design.scenarios, key=lambda n: (_health_of(n) != NOMINAL, n)):
        kind, _, unit = _health_of(name).partition("_")
        for node, slot in design.binding(name).items():
            if home.setdefault(node, slot) == slot:
                continue
            if not problem.recovers or kind not in (TAKEOVER, POST):
                raise DesignMismatch(f"{node} is bound to slot {home[node]} in one health "
                                     f"scenario and to slot {slot} in {name!r}; a node keeps its "
                                     f"slot in every health scenario unless it recovers from the "
                                     f"loss of its unit")
            if moved.setdefault(unit, {}).setdefault(node, slot) != slot:
                raise DesignMismatch(f"after the loss of {unit}, {node} is bound to slot "
                                     f"{moved[unit][node]} and to slot {slot}")

    def recover(loss: Loss) -> dict[str, int]:
        found = moved.pop(loss.unit.name, {})
        missing = [c for c in loss.copies if c not in found]
        if missing:
            raise DesignMismatch(f"{missing} are lost with {loss.unit.name} and recover, but the "
                                 f"design gives them no other slot")
        extra = sorted(set(found) - set(loss.copies))
        if extra:
            raise DesignMismatch(f"{extra} change their slot after the loss of "
                                 f"{loss.unit.name}, which does not move them")
        return found

    model = compose(problem, design.patterns, home, superposition, hypothesis, recover)
    if moved:
        unit, found = next(iter(moved.items()))
        raise DesignMismatch(f"{sorted(found)} change their slot after the loss of {unit}, which "
                             f"moves no node")
    return model


def _health_of(scenario: str) -> str:
    """The health mode in the name of a scenario."""
    return scenario.partition(SEPARATOR)[0]


BaseOrder = Mapping[int, Sequence[str]] | Sequence[str]
"""The orders that those of the scenarios are taken from: one per slot, or one
sequence of all copies, which every scenario splits by its own binding."""


def scenario_orders(model: HealthModel, base: BaseOrder
                    ) -> dict[str, dict[int, tuple[str, ...]]]:
    """Static orders for every health scenario: per slot, the base order
    restricted to the copies that fire in the scenario.

    ``base`` binds and orders every copy that fires in some scenario. When a
    recovery moves copies, it is one sequence of all copies: orders per slot
    do not say where a moved copy comes among those of its new slot. If the
    base orders and the graph's dependencies leave no cycle without tokens,
    neither do the restricted ones: a scenario keeps a subset of the nodes and
    of the edges among them, in the same relative order. With applications
    that have scenarios of their own, ``base`` must respect the dependencies
    of all their graphs; the decoder makes one base order per combination of
    their scenarios instead (docs/design.md#static-orders-per-combination).
    """
    return {s.name: restricted_orders(model, s.name, base) for s in model.scenarios}


def restricted_orders(model: HealthModel, scenario: str, base: BaseOrder
                      ) -> dict[int, tuple[str, ...]]:
    """The base order of every slot restricted to the copies that fire in one
    scenario; slots on which none fires are left out."""
    fires = model.firing_copies(scenario)
    per_slot = isinstance(base, Mapping)
    missing = sorted(set(fires).difference(*base.values()) if per_slot
                     else set(fires).difference(base))
    if missing:
        raise ValueError(f"{missing} fire in health scenario {scenario!r} but the base "
                         f"orders do not place them")
    if not per_slot:
        binding = model.binding(scenario)
        split: dict[int, list[str]] = {}
        for n in base:
            if n in binding:
                split.setdefault(binding[n], []).append(n)
        return {slot: tuple(order) for slot, order in sorted(split.items())}
    if model.moved(scenario):
        raise ValueError(f"health scenario {scenario!r} moves copies to other slots: its orders "
                         f"follow from one sequence of all copies, not from orders per slot")
    orders = {slot: tuple(n for n in order if n in fires) for slot, order in base.items()}
    return {slot: order for slot, order in sorted(orders.items()) if order}


# ---------------------------------------------------------------------------
# Fault units
# ---------------------------------------------------------------------------
def fault_units(problem: Problem, binding: Mapping[str, int],
                copies: Mapping[str, Sequence[str]], granularity: str | None = None,
                guests: Mapping[str, int] = MappingProxyType({})) -> tuple[FaultUnit, ...]:
    """The fault units that a binding uses (docs/design.md#fault-units).

    ``granularity`` (default: the safety specification's ``fault_unit``):
    ``fcr``, a card of the platform, named ``f<index>``; ``core``, one core
    slot, ``s<index>``; ``node``, one node of the superposed graph with all
    its firing copies, ``<application>_<node>``. Units are ordered by index,
    node units in the order of the applications and their graphs. ``guests``
    holds the recovery slot of every copy that has one: a card or core that
    only such copies use is a unit too, with guests and no members.
    """
    granularity = granularity or problem.safety.fault_unit
    slots = problem.platform.slots
    node_of = {c: n for n, cs in copies.items() for c in cs}
    found: dict[object, tuple[set[str], set[int], set[str]]] = {}
    for guest, (copy, slot) in ((g, b) for g, m in ((False, binding), (True, guests))
                                for b in m.items()):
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
        members, used, arriving = found.setdefault(key, (set(), set(), set()))
        (arriving if guest else members).add(node)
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
        members, used, arriving = found[key]
        units.append(FaultUnit(name, frozenset(members), frozenset(used),
                               frozenset(arriving - members)))
    return tuple(units)


def closed_slots(problem: Problem, unit: FaultUnit) -> frozenset[int]:
    """Every core slot that the loss of a unit takes, used or not: those of
    its card, or the one slot of a ``core`` unit. A ``node`` unit takes none."""
    if problem.safety.fault_unit == "node":
        return frozenset()
    if problem.safety.fault_unit == "core":
        return unit.slots
    slots = problem.platform.slots
    cards = {slots[s].fcr for s in unit.slots}
    return frozenset(s.index for s in slots if s.fcr in cards)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------
@dataclass
class _Resolved:
    """The actors with their patterns, the unfolded graphs (per scenario for
    an application with scenarios), the firing copies of every node (of every
    scenario, and per scenario), the actors that produce the output of every
    graph (its sinks, unless others are declared) and the state
    machines of the applications with scenarios."""
    actors: list[_Actor]
    graphs: dict[str, HsdfGraph | dict[str, HsdfGraph]]
    copies: dict[str, tuple[str, ...]]
    scenario_copies: dict[str, dict[str, dict[str, tuple[str, ...]]]]
    outputs: dict[tuple[str, str | None], tuple[str, ...]]
    machines: dict[str, StateMachine]


def _resolve(problem: Problem, patterns: Mapping[str, PatternChoice],
             superposition: Superposition | None) -> _Resolved:
    choice: dict[str, dict[str, str]] = {a.name: {} for a in problem.applications}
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
    r = _Resolved([], {}, {}, {}, {}, {})
    for application in problem.applications:
        app = application.name
        with_scenarios = isinstance(application, ScenarioApplication)
        if with_scenarios:
            r.machines[app] = StateMachine(application.successors, application.initial)
            r.graphs[app] = {}
            r.scenario_copies[app] = {}
        keys: dict[str, dict[str | None, dict[str, str]]] = {}
        nodes: dict[str, dict[str, str]] = {}
        templates: dict[str, PatternTemplate | None] = {}
        active_of: dict[str | None, tuple[SdfGraph, AppSuperposition | None]] = {}
        for scenario, g in problem.graphs(app):
            local_choice = {a.name: choice[app][a.name] for a in g.actors}
            if sup is None:
                if any(p != NO_PATTERN for p in local_choice.values()):
                    raise DesignMismatch(f"application {app!r}: the problem has no pattern "
                                         f"catalogue, so every actor takes pattern "
                                         f"{NO_PATTERN!r}")
                active, app_sup = g, None
            else:
                app_sup = sup.scenario(app, scenario)
                try:
                    active = app_sup.active_graph(local_choice)
                except ValueError as e:
                    raise DesignMismatch(str(e)) from None
            active_of[scenario] = active, app_sup
        indexed = indexed_actors(active for active, _ in active_of.values())
        for scenario, g in problem.graphs(app):
            active, app_sup = active_of[scenario]
            h = unfold(active, indexed)
            found: dict[str, list[str]] = {}
            for n in h.nodes:
                found.setdefault(f"{app}.{n.parent}", []).append(f"{app}.{n.name}")
            if with_scenarios:
                r.graphs[app][scenario] = h                    # type: ignore[index]
                r.scenario_copies[app][scenario] = {n: tuple(cs) for n, cs in found.items()}
            else:
                r.graphs[app] = h
            for n, cs in found.items():
                merged = list(r.copies.get(n, ()))
                merged.extend(c for c in cs if c not in merged)
                r.copies[n] = tuple(merged)
            r.outputs[(app, scenario)] = problem.output_actors(app, scenario)

            for a in g.actors:
                qualified = f"{app}.{a.name}"
                variant = variants[qualified]
                owner_key = problem.wcet_key(app, a.name, scenario)
                role_nodes = {OWNER: a.name}
                role_keys = {OWNER: owner_key}
                template = None
                if sup is not None and app_sup is not None:
                    template = sup.catalogue.pattern(choice[app][a.name])
                    try:
                        template.variant(variant)
                    except KeyError as e:
                        raise DesignMismatch(f"{qualified}: {e.args[0]}") from None
                    for c in template.components:
                        role_nodes[c.role] = app_sup.node_of(a.name, template.id, c.role)
                        role_keys[c.role] = c.wcet_key(owner_key)
                elif variant != DEFAULT_VARIANT:
                    raise DesignMismatch(f"{qualified}: variant {variant!r}; without a pattern "
                                         f"catalogue the only variant is {DEFAULT_VARIANT!r}")
                if nodes.setdefault(a.name, role_nodes) != role_nodes:
                    raise AssertionError(f"{qualified}: the nodes of its roles differ between "
                                         f"scenarios")
                templates[a.name] = template
                keys.setdefault(a.name, {})[scenario] = role_keys
        for a in application.actors:
            r.actors.append(_Actor(app, a.name, templates[a.name], variants[f"{app}.{a.name}"],
                                   nodes[a.name], keys[a.name]))
    return r


@dataclass(frozen=True)
class _UnitLoss:
    """What the loss of a unit does: the reaction of every actor that loses
    roles and continues or is dropped, the applications that lose something,
    those that stop, and the new slots of the copies that recover."""
    reacting: Mapping[str, _Reacting] = field(default_factory=dict)
    affected: frozenset[str] = frozenset()
    stopped: frozenset[str] = frozenset()
    moves: Mapping[str, int] = field(default_factory=dict)


def _unit_loss(problem: Problem, r: _Resolved, binding: Mapping[str, int], unit: FaultUnit,
               recover: Recover | None) -> _UnitLoss:
    """The reactions to the loss of a unit, with the recovery slots that
    ``recover`` gives to the copies that must move."""
    reacting: dict[str, _Reacting] = {}
    affected: set[str] = set()
    stopped: set[str] = set()
    moving: list[str] = []
    closed: frozenset[int] = frozenset()
    for a in r.actors:
        lost = frozenset(role for role, node in a.nodes.items()
                         if f"{a.app}.{node}" in unit.members)
        if not lost:
            continue
        affected.add(a.app)
        match = next((x for x in a.reactions() if frozenset(x.when_lost) == lost), None)
        if match is not None:
            reacting[a.qualified] = _Reacting(match.transition or match.post, match.post,
                                              match.outcome, match.transition is not None,
                                              a.keeps_output(match, lost))
            continue
        reaction = problem.loss_reaction(a.app, a.name)
        if reaction == "fail_safe":
            stopped.add(a.app)
        elif reaction == RECOVER:
            # the lost copies that fire in the nominal mode move, and the actor
            # continues in that mode; a lost cold spare has nothing to do in it
            mode = a.nominal()
            closed = closed_slots(problem, unit)
            here = [c for role, node in a.nodes.items()
                    if role in lost and mode.state(role).fires
                    for c in r.copies[f"{a.app}.{node}"] if binding.get(c) in closed]
            moving += here
            reacting[a.qualified] = _Reacting(mode, mode, "operational", bool(here), not here)
        else:                                               # drop
            reacting[a.qualified] = _Reacting(a.off(), a.off(), "degraded", False)

    moves: dict[str, int] = {}
    copies = tuple(c for c in moving if split_node(c)[0] not in stopped)
    if copies:
        if recover is None:
            raise DesignMismatch(f"the loss of {unit.name} moves {sorted(copies)}, but no "
                                 f"recovery slots are given")
        firing: dict[str, set[str]] = {}
        for a in r.actors:
            if a.app in stopped:
                continue
            local = reacting[a.qualified].post if a.qualified in reacting else a.nominal()
            for scenario in a.keys:
                per = r.copies if scenario is None else r.scenario_copies[a.app][scenario]
                for node, key in a.firing(local, scenario).items():
                    for c in per[node]:
                        firing.setdefault(c, set()).add(key)
        given = recover(Loss(unit, closed, copies, {c: frozenset(k) for c, k in firing.items()}))
        for c in copies:
            slot = given[c]
            if not 0 <= slot < len(problem.platform.slots) or slot in closed:
                raise DesignMismatch(f"{c} recovers from the loss of {unit.name} on slot {slot}, "
                                     f"which is not a surviving slot of the platform")
            moves[c] = slot
    return _UnitLoss(reacting, frozenset(affected), frozenset(stopped), moves)


def _unit_scenarios(actors: Sequence[_Actor], apps: Sequence[str], unit: FaultUnit,
                    loss: _UnitLoss, vital: frozenset[str]) -> list[_Health]:
    """The takeover mode (if any) and the post-fault mode of a unit; none
    when the loss stops every application. ``vital`` holds the actors that an
    application's output depends on."""
    reacting, affected, stopped = loss.reacting, loss.affected, loss.stopped

    # An application loses the output of the iteration of the fault unless
    # every affected actor that the output depends on keeps its own (a drop
    # never does).
    lost_output = {split_node(q)[0] for q, r in reacting.items()
                   if q in vital and not r.keeps_output}

    def mode(name: str, kind: str, phase: str) -> _Health:
        local: dict[str, LocalMode] = {}
        modes: dict[str, str] = {}
        for app in apps:
            if app in stopped:
                continue
            mine = [a for a in actors if a.app == app]
            here: dict[str, LocalMode] = {}
            for a in mine:
                r = reacting.get(a.qualified)
                here[a.qualified] = a.nominal() if r is None else getattr(r, phase)
            if not any(a.fires_somewhere(here[a.qualified]) for a in mine):
                continue                                    # every node dropped
            local.update(here)
            mine_r = [reacting[a.qualified] for a in mine if a.qualified in reacting]
            if app not in affected:
                modes[app] = NOMINAL
            elif phase == "takeover" and any(r.has_transition for r in mine_r):
                modes[app] = TAKEOVER
            else:
                modes[app] = max((r.outcome for r in mine_r), key=SERVICES.index)
        return _Health(name, kind, unit.name, local, modes, frozenset(lost_output & set(modes)))

    post = mode(f"post_{unit.name}", POST, "post")
    if not post.modes:
        return []
    running = set(post.modes)
    if any(r.has_transition for q, r in reacting.items() if split_node(q)[0] in running):
        return [mode(f"takeover_{unit.name}", TAKEOVER, "takeover"), post]
    return [post]
