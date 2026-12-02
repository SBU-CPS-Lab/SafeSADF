"""Binding-aware scenario graphs.

The throughput of an application graph alone does not depend on where its
actors run. To make the analysis see the mapping, each scenario graph is
extended with the schedule: on every core the nodes bound to it form a cycle
in their static order, and the edge that closes the cycle carries one token,
the core's availability. A core then executes one node at a time, in the
given order, and its period is at least the sum of the execution times on it.
See docs/design.md#binding-aware-scenario-graphs.

The core token has the same name in every scenario, so a core's availability
carries over a scenario switch. Tokens that a scenario does not use (a core
that is idle in that scenario, or a channel whose actors do not fire in it)
are parked: see docs/design.md#persistent-tokens-and-parking.

Scenario graphs are homogeneous: every node fires once per iteration. A
multi-rate application is unfolded first (:mod:`safesadf.model.hsdf`) and
its firing copies are bound and ordered one by one (:class:`HsdfScenario`).
A homogeneous graph can also be written down directly (:class:`MappedScenario`).

Names: application names never start with ``_`` and never contain ``__``.
Names derived from them (firing copies ``actor__k``, edges ``channel__k``,
tokens ``edge__t<j>``) never start with ``_``; the elements added here (core
tokens, static-order edges, parking actors) always do, so the two families
cannot collide. Applications that share cores are analysed in one graph
(:func:`merge`), with every name qualified by the application's position
(``A<k>_<name>``), which keeps the first property.

:func:`group_models` builds the models of a mapped design: one per group of
applications that share a core slot in some scenario, each with the scenarios
in which the group has nodes (docs/design.md#periods-of-several-applications).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.model.hsdf import HsdfEdge, HsdfGraph, HsdfNode
from safesadf.model.fsmsadf import Channel, FsmSadf, ModelError, Scenario, State, check_name


@dataclass(frozen=True)
class AppChannel:
    """An application channel with ``tokens`` initial tokens.

    Its name defaults to ``<src>__<dst>``; two channels between the same pair
    of actors need explicit names.
    """
    src: str
    dst: str
    tokens: int = 0
    name: str | None = None

    @property
    def key(self) -> str:
        return self.name if self.name is not None else f"{self.src}__{self.dst}"


@dataclass(frozen=True)
class MappedScenario:
    """A scenario of a mapped design whose graph is written down directly.

    The graph must be homogeneous. ``exec_time`` gives the actors that fire in
    this scenario and their execution times on the cores they are bound to.
    ``schedule`` gives, per core, the static order of the actors bound to it;
    every actor of the scenario appears in exactly one order.
    """
    name: str
    exec_time: Mapping[str, int]
    channels: Sequence[AppChannel]
    schedule: Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class HsdfScenario:
    """A scenario of a mapped design on an unfolded application graph.

    ``exec_time`` gives the nodes (firing copies) that fire in this scenario
    and their execution times on the cores they are bound to; either all
    copies of an actor fire or none. An edge of ``graph`` belongs to the
    scenario when both its nodes fire; the tokens of the other edges are
    parked. ``schedule`` gives, per core, the static order of the nodes bound
    to it; every node that fires appears in exactly one order.
    """
    name: str
    graph: HsdfGraph
    exec_time: Mapping[str, int]
    schedule: Mapping[str, Sequence[str]]


def _check_user_name(kind: str, name: str) -> None:
    # Names that start with '_' or contain '__' are reserved for generated
    # elements, so that they can never collide with an input name.
    check_name(kind, name)
    if name.startswith("_") or "__" in name:
        raise ModelError(f"{kind} name {name!r}: names starting with '_' or "
                         f"containing '__' are reserved")


def core_token(core: str) -> str:
    """The persistent token that stands for the availability of ``core``."""
    return f"_core__{core}"


def token_names(edge: str, tokens: int) -> tuple[str, ...]:
    """Names of the initial tokens of an application edge, head of the queue first.

    They depend on the edge alone, so the same edge holds the same tokens in
    every scenario; the name is the token's position in the queue.
    """
    return tuple(f"{edge}__t{j}" for j in range(tokens))


def qualify(index: int, name: str) -> str:
    """The name of element ``name`` of the ``index``-th graph in a merged graph.

    ``A<index>_<name>``: the index ends at the first ``_``, so the original
    name and its graph can be read back, and the result never starts with
    ``_``, so it stays apart from the generated names.
    """
    return f"A{index}_{name}"


def merge(name: str, graphs: Sequence[HsdfGraph]) -> HsdfGraph:
    """One unfolded graph holding several, with every name qualified.

    Applications that share a core are analysed in one model, because the
    core's static order ties their iterations together
    (docs/design.md#periods-of-several-applications). Their graphs may use
    the same names, so node ``n`` of the ``k``-th graph becomes
    ``qualify(k, n)``; the same holds for parents, edges and channels.
    """
    nodes = tuple(HsdfNode(qualify(k, n.name), qualify(k, n.parent), n.copy_index, n.type,
                           n.exec_time, n.state_size)
                  for k, g in enumerate(graphs) for n in g.nodes)
    edges = tuple(HsdfEdge(qualify(k, e.name), qualify(k, e.src), qualify(k, e.dst), e.tokens,
                           qualify(k, e.channel), e.index, e.token_size)
                  for k, g in enumerate(graphs) for e in g.edges)
    repetition = {qualify(k, a): q for k, g in enumerate(graphs) for a, q in g.repetition.items()}
    return HsdfGraph(name, nodes, edges, repetition)


def _mapped_channels(ms: MappedScenario) -> tuple[dict[str, int], list[Channel]]:
    exec_time = dict(ms.exec_time)
    for actor in exec_time:
        _check_user_name("actor", actor)
    channels: list[Channel] = []
    for ac in ms.channels:
        if ac.name is not None:
            _check_user_name("channel", ac.name)
        for end in (ac.src, ac.dst):
            if end not in exec_time:
                raise ModelError(f"scenario {ms.name!r}: channel {ac.key!r} refers to "
                                 f"{end!r}, which does not fire in this scenario")
        if ac.tokens < 0:
            raise ModelError(f"scenario {ms.name!r}: channel {ac.key!r} has a negative "
                             f"token count")
        channels.append(Channel(ac.key, ac.src, ac.dst, tokens=token_names(ac.key, ac.tokens)))
    return exec_time, channels


def _hsdf_channels(hs: HsdfScenario) -> tuple[dict[str, int], list[Channel]]:
    exec_time = dict(hs.exec_time)
    graph = hs.graph
    for node in exec_time:
        try:
            graph.node(node)
        except KeyError:
            raise ModelError(f"scenario {hs.name!r}: {node!r} is not a node of the "
                             f"unfolded graph {graph.name!r}") from None
    for parent in {graph.node(n).parent for n in exec_time}:
        missing = [c.name for c in graph.copies(parent) if c.name not in exec_time]
        if missing:
            raise ModelError(f"scenario {hs.name!r}: some copies of actor {parent!r} fire "
                             f"but {missing} do not; an actor fires all its copies or none")
    channels = [Channel(e.name, e.src, e.dst, tokens=token_names(e.name, e.tokens))
                for e in graph.edges if e.src in exec_time and e.dst in exec_time]
    return exec_time, channels


def _scenario_graph(ms: MappedScenario | HsdfScenario) -> tuple[dict[str, int], list[Channel]]:
    # Scenario names live apart from actor and channel names; '__' joins the
    # health mode and the application scenarios of a combined scenario.
    check_name("scenario", ms.name)
    if ms.name.startswith("_"):
        raise ModelError(f"scenario name {ms.name!r}: names starting with '_' are reserved")
    if isinstance(ms, HsdfScenario):
        exec_time, channels = _hsdf_channels(ms)
    else:
        exec_time, channels = _mapped_channels(ms)

    placed: dict[str, str] = {}
    for core, order in ms.schedule.items():
        _check_user_name("core", core)
        for node in order:
            if node not in exec_time:
                raise ModelError(f"scenario {ms.name!r}: core {core!r} schedules "
                                 f"{node!r}, which does not fire in this scenario")
            if node in placed:
                raise ModelError(f"scenario {ms.name!r}: {node!r} is scheduled on "
                                 f"{placed[node]!r} and on {core!r}")
            placed[node] = core
        if not order:
            continue
        # static order: a -> b -> ... -> z without tokens, z -> a with the core token
        for i, (a, b) in enumerate(zip(order, order[1:])):
            channels.append(Channel(f"_so__{core}__{i}", a, b))
        channels.append(Channel(f"_wrap__{core}", order[-1], order[0],
                                tokens=(core_token(core),)))
    unbound = [a for a in exec_time if a not in placed]
    if unbound:
        raise ModelError(f"scenario {ms.name!r}: {unbound} are not bound to a core")
    return exec_time, channels


def build(name: str,
          scenarios: Sequence[MappedScenario | HsdfScenario],
          transitions: Mapping[str, Sequence[str]],
          initial: str,
          detector: str | None = None) -> FsmSadf:
    """Build the binding-aware FSM-SADF model of a mapped design.

    ``transitions`` maps each scenario to the scenarios that may follow it; the
    FSM gets one state per scenario, named after it. ``initial`` is the first
    scenario.
    """
    graphs = {ms.name: _scenario_graph(ms) for ms in scenarios}
    if len(graphs) != len(scenarios):
        raise ModelError(f"model {name!r} has duplicate scenario names")

    # Every scenario must hold the same persistent tokens; a scenario that does
    # not use a token parks it on a zero-time self-loop.
    tokens: set[str] = set()
    for _, channels in graphs.values():
        tokens.update(t for c in channels for t in c.tokens)
    built = []
    for sname, (exec_time, channels) in graphs.items():
        present = {t for c in channels for t in c.tokens}
        for t in sorted(tokens - present):
            actor = f"_park__{t}"
            exec_time[actor] = 0
            channels.append(Channel(f"_parked__{t}", actor, actor, tokens=(t,)))
        built.append(Scenario(sname, exec_time, tuple(channels)))

    states = tuple(State(s, s, tuple(transitions.get(s, ()))) for s in graphs)
    return FsmSadf(name=name, scenarios=tuple(built), states=states,
                   initial=initial, detector=detector)


# ---------------------------------------------------------------------------
# Models of a mapped design, one per group of applications
# ---------------------------------------------------------------------------
def core_name(slot: int) -> str:
    """The core of slot ``slot`` in the scenario graphs."""
    return f"c{slot}"


@dataclass(frozen=True)
class GroupModel:
    """The binding-aware model of applications that share cores.

    With one application the model uses the names of its unfolded graph;
    with several, the ``k``-th application's names are qualified by
    :func:`qualify`. Core slot ``s`` is the core ``core_name(s)``.
    """
    applications: tuple[str, ...]
    model: FsmSadf


@dataclass(frozen=True)
class BoundScenario:
    """A scenario of a mapped design, with qualified node names
    (``<application>.<node>``): ``orders`` maps each core slot it uses to the
    static order of its nodes, ``exec_time`` each node that fires to its
    execution time on its core. ``graphs`` maps every application with
    scenarios of its own to its scenario in this one, which selects its graph
    (docs/design.md#applications-with-scenarios)."""
    name: str
    orders: Mapping[int, Sequence[str]]
    exec_time: Mapping[str, int]
    graphs: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "orders", MappingProxyType(
            {s: tuple(o) for s, o in self.orders.items()}))
        object.__setattr__(self, "exec_time", MappingProxyType(dict(self.exec_time)))
        object.__setattr__(self, "graphs", MappingProxyType(dict(self.graphs)))


def _app(node: str) -> str:
    return node.rpartition(".")[0]


def _local(node: str) -> str:
    return node.rpartition(".")[2]


def group_models(graphs: Mapping[str, HsdfGraph | Mapping[str, HsdfGraph]],
                 scenarios: Sequence[BoundScenario],
                 transitions: Mapping[str, Sequence[str]], initial: str
                 ) -> tuple[GroupModel, ...]:
    """The binding-aware models of a mapped design, one per group.

    ``graphs`` maps every application, in problem order, to its unfolded
    graph, or, for an application with scenarios of its own, to the unfolded
    graph of each of its scenarios; a bound scenario names the one it uses
    (:attr:`BoundScenario.graphs`). Applications that share a core slot in any scenario form a group
    (transitively); each group is analysed as a model of its own, which is
    exact because the tokens of two groups never meet
    (docs/design.md#periods-of-several-applications).

    A group's model has the scenarios in which some node of the group fires,
    and the state machine ``transitions`` restricted to them. A state left
    without a successor (the group's applications stop after it) is removed
    too: no infinite scenario sequence of the group passes through it.
    """
    parent = {a: a for a in graphs}

    def find(a: str) -> str:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for sc in scenarios:
        for order in sc.orders.values():
            apps = sorted({_app(n) for n in order})
            for other in apps[1:]:
                parent[find(other)] = find(apps[0])
    members: dict[str, list[str]] = {}
    for app in graphs:                              # problem order
        members.setdefault(find(app), []).append(app)

    def graph_of(app: str, sc: BoundScenario) -> HsdfGraph:
        g = graphs[app]
        if isinstance(g, HsdfGraph):
            return g
        if app not in sc.graphs:
            raise ModelError(f"scenario {sc.name!r} names no scenario of application {app!r}, "
                             f"which has scenarios of its own")
        return g[sc.graphs[app]]

    out = []
    for i, apps in enumerate(members.values()):
        mine = set(apps)
        merged: dict[tuple[int, ...], HsdfGraph] = {}
        if len(apps) == 1:
            def local(node: str) -> str:
                return _local(node)
        else:
            index = {a: k for k, a in enumerate(apps)}

            def local(node: str, index=index) -> str:
                return qualify(index[_app(node)], _local(node))
        built = []
        for sc in scenarios:
            exec_time = {local(n): t for n, t in sc.exec_time.items() if _app(n) in mine}
            if not exec_time:
                continue
            parts = [graph_of(a, sc) for a in apps]
            if len(apps) == 1:
                graph = parts[0]
            else:
                key = tuple(id(g) for g in parts)
                if key not in merged:
                    merged[key] = merge(f"group{i}", parts)
                graph = merged[key]
            schedule = {core_name(slot): [local(n) for n in order]
                        for slot, order in sorted(sc.orders.items())
                        if _app(order[0]) in mine}
            built.append(HsdfScenario(sc.name, graph, exec_time, schedule))
        kept = _live_states({sc.name for sc in built}, transitions, initial)
        built = [sc for sc in built if sc.name in kept]
        model = build(f"group{i}", built, {s: [d for d in transitions.get(s, ()) if d in kept]
                                           for s in kept}, initial)
        out.append(GroupModel(tuple(apps), model))
    return tuple(out)


def _live_states(present: set[str], transitions: Mapping[str, Sequence[str]],
                 initial: str) -> set[str]:
    """The states of ``present`` that lie on an infinite path from
    ``initial`` within ``present``: reachable, and not ending in a state
    without successors."""
    if initial not in present:
        raise ModelError(f"the initial scenario {initial!r} holds no node of the group")
    live = set(present)
    changed = True
    while changed:
        changed = False
        for s in sorted(live):
            if not any(d in live for d in transitions.get(s, ())):
                live.discard(s)
                changed = True
    if initial not in live:
        raise ModelError(f"no infinite scenario sequence starts at {initial!r}")
    reached = {initial}
    stack = [initial]
    while stack:
        for d in transitions.get(stack.pop(), ()):
            if d in live and d not in reached:
                reached.add(d)
                stack.append(d)
    return reached
