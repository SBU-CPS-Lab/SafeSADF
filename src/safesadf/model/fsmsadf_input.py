"""FSM-SADF input: SDF3's ``type="fsmsadf"`` files.

Two uses (docs/inputs.md#applications-with-scenarios):

* :func:`read_fsmsadf` reads a whole SDF3 FSM-SADF file, as SDF3 writes and
  reads it: scenario graphs, default and per-scenario actor properties
  (execution time of the default processor, state size, port rates),
  persistent token names and the scenario state machine. Its
  :meth:`FsmSadfFile.to_model` is the analysis model of the file: written
  back with :func:`safesadf.evaluate.sdf3_xml.to_xml`, SDF3 gives the same
  throughput as on the original.
* :func:`parse_scenario_app` reads an application with scenarios of its own
  for a problem (:class:`ScenarioApplication`): one SDF graph per scenario and
  the state machine over the scenarios. Execution times come from the
  problem's WCET table, as for SDF applications, so the file's actor
  properties are not used there.

The default XML namespace of SDF3 (``uri:sdf3``) is accepted and ignored.
Weakly consistent graphs (``finalTokens``, ``persistentFinalTokenNames``,
``repetitions``) are not read.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ._xml import Reader
from .errors import InputError
from .fsmsadf import Channel, FsmSadf, ModelError, Scenario, State
from .sdf import SdfActor, SdfChannel, SdfGraph

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


# --------------------------------------------------------------------------
# The file as SDF3 reads it
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class FileActor:
    """An actor of one scenario: its type in the scenario graph, its
    execution time (the default processor's; ``None`` when the file gives
    none) and its state size."""
    name: str
    type: str
    exec_time: int | None
    state_size: int = 0


@dataclass(frozen=True)
class FileChannel:
    """A channel of one scenario with the rates of that scenario. ``tokens``
    are the persistent token names; ``free`` counts the other initial tokens."""
    name: str
    src: str
    dst: str
    prod: int
    cons: int
    tokens: tuple[str, ...] = ()
    free: int = 0
    token_size: int = 0

    @property
    def initial_tokens(self) -> int:
        return len(self.tokens) + self.free


@dataclass(frozen=True)
class FileScenario:
    """A scenario: its graph's name, its actors and its channels."""
    name: str
    graph: str
    actors: tuple[FileActor, ...]
    channels: tuple[FileChannel, ...]


@dataclass(frozen=True)
class FsmSadfFile:
    """An SDF3 FSM-SADF file. ``states`` maps every FSM state to its scenario
    and its successors, in file order."""
    name: str
    scenarios: tuple[FileScenario, ...]
    states: Mapping[str, tuple[str, tuple[str, ...]]]
    initial: str
    path: str = "<memory>"

    def __post_init__(self) -> None:
        object.__setattr__(self, "scenarios", tuple(self.scenarios))
        object.__setattr__(self, "states", MappingProxyType(dict(self.states)))

    def scenario(self, name: str) -> FileScenario:
        for s in self.scenarios:
            if s.name == name:
                return s
        raise KeyError(f"{self.path}: no scenario {name!r}")

    def to_model(self) -> FsmSadf:
        """The analysis model of the file: every actor with its execution
        time, every channel with its rates and tokens, the state machine.
        Raises :class:`InputError` when an actor has no execution time or the
        model breaks a rule of FSM-SADF models."""
        scenarios = []
        for s in self.scenarios:
            missing = [a.name for a in s.actors if a.exec_time is None]
            if missing:
                raise InputError(f"scenario {s.name!r}: no execution time for actors {missing} "
                                 f"(neither in the scenario's nor in the default properties)",
                                 path=self.path)
            scenarios.append(Scenario(
                s.name, {a.name: a.exec_time for a in s.actors},
                tuple(Channel(c.name, c.src, c.dst, c.tokens, c.prod, c.cons, c.free)
                      for c in s.channels)))
        try:
            return FsmSadf(self.name, tuple(scenarios),
                           tuple(State(q, sc, succ) for q, (sc, succ) in self.states.items()),
                           self.initial)
        except ModelError as e:
            raise InputError(str(e), path=self.path) from None


def read_fsmsadf(path: str | Path) -> FsmSadfFile:
    """Read an SDF3 file of ``type="fsmsadf"``.

    Raises :class:`InputError` naming the file and the element at fault.
    """
    r = _reader(path)
    app = r.root.find("applicationGraph")
    if app is None:
        raise InputError("no <applicationGraph> element", path=r.path)
    name = app.get("name") or Path(r.path).stem
    graphs_el = app.find("fsmsadf")
    if graphs_el is None:
        raise r.error(app, "no <fsmsadf> element with the scenario graphs")

    graphs: dict[str, _Graph] = {}
    for g in graphs_el.findall("scenariograph"):
        gname = r.text(g, "name")
        if gname in graphs:
            raise r.error(g, "a second scenario graph with this name")
        graphs[gname] = _read_graph(r, g)
    if not graphs:
        raise r.error(graphs_el, "no <scenariograph>")

    props = app.find("fsmsadfProperties")
    if props is None:
        raise r.error(app, "no <fsmsadfProperties> element with the scenarios")
    default = _read_properties(r, props.find("defaultProperties"), None)
    scenarios_el = props.find("scenarios")
    if scenarios_el is None or not scenarios_el.findall("scenario"):
        raise r.error(props, "no <scenarios> with a <scenario>")
    scenarios: list[FileScenario] = []
    seen: set[str] = set()
    for s in scenarios_el.findall("scenario"):
        sname = r.text(s, "name")
        if sname in seen:
            raise r.error(s, "a second scenario with this name")
        seen.add(sname)
        gname = r.text(s, "graph")
        if gname not in graphs:
            raise r.error(s, f"graph={gname!r} is not a <scenariograph> of the file")
        own = _read_properties(r, s, graphs[gname])
        scenarios.append(graphs[gname].scenario(r, s, sname, gname, default, own))

    fsm = app.find("fsm")
    if fsm is None:
        raise r.error(app, "no <fsm> element")
    initial = r.text(fsm, "initialstate")
    states: dict[str, tuple[str, tuple[str, ...]]] = {}
    for q in fsm.findall("state"):
        qname = r.text(q, "name")
        if qname in states:
            raise r.error(q, "a second state with this name")
        scenario = r.text(q, "scenario")
        if scenario not in seen:
            raise r.error(q, f"scenario={scenario!r} is not a scenario of the file")
        succ = tuple(r.text(t, "destination") for t in q.findall("transition"))
        states[qname] = (scenario, succ)
    if not states:
        raise r.error(fsm, "no <state>")
    for qname, (_, succ) in states.items():
        for d in succ:
            if d not in states:
                raise InputError(f"state {qname!r} has a transition to {d!r}, which is not a "
                                 f"state", path=r.path, where="<fsm>")
    if initial not in states:
        raise r.error(fsm, f"initialstate={initial!r} is not a state")
    return FsmSadfFile(name, tuple(scenarios), states, initial, r.path)


# --------------------------------------------------------------------------
# Applications with scenarios
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ScenarioApplication:
    """An application with scenarios of its own (docs/design.md#applications-with-scenarios).

    ``graphs`` maps every scenario, in file order, to its SDF graph (named
    after the application). ``successors`` is the state machine over the
    scenarios: each state of the file executes one scenario and is named by
    it. ``initial`` is the scenario of the initial state.
    """
    name: str
    graphs: Mapping[str, SdfGraph]
    successors: Mapping[str, tuple[str, ...]]
    initial: str
    _actors: tuple[SdfActor, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "graphs", MappingProxyType(dict(self.graphs)))
        object.__setattr__(self, "successors", MappingProxyType(
            {s: tuple(d) for s, d in self.successors.items()}))
        if not self.graphs:
            raise InputError(f"application {self.name!r} has no scenario")
        if set(self.successors) != set(self.graphs):
            raise InputError(f"application {self.name!r}: the state machine covers scenarios "
                             f"{sorted(self.successors)}, the graphs {sorted(self.graphs)}")
        if self.initial not in self.graphs:
            raise InputError(f"application {self.name!r}: initial scenario {self.initial!r} "
                             f"has no graph")
        actors: dict[str, SdfActor] = {}
        for g in self.graphs.values():
            for a in g.actors:
                actors.setdefault(a.name, a)
        object.__setattr__(self, "_actors", tuple(actors.values()))

    @property
    def scenarios(self) -> tuple[str, ...]:
        return tuple(self.graphs)

    @property
    def actors(self) -> tuple[SdfActor, ...]:
        """Every actor of some scenario, at its first occurrence."""
        return self._actors

    @property
    def actor_names(self) -> tuple[str, ...]:
        return tuple(a.name for a in self._actors)

    def actor(self, name: str) -> SdfActor:
        for a in self._actors:
            if a.name == name:
                return a
        raise KeyError(f"no actor named {name!r} in application {self.name!r}")

    def graph(self, scenario: str) -> SdfGraph:
        try:
            return self.graphs[scenario]
        except KeyError:
            raise KeyError(f"application {self.name!r} has no scenario {scenario!r}; have "
                           f"{list(self.graphs)}") from None


def parse_scenario_app(path: str | Path) -> ScenarioApplication:
    """Read an application with scenarios from an SDF3 FSM-SADF file.

    Beyond :func:`read_fsmsadf`: each state executes a different scenario
    and each scenario is executed by a state; scenario names are identifiers
    without ``__``; a channel that several scenarios share has the same
    initial tokens in each; every scenario graph is consistent and
    connected; actors of the same name have the same state size.
    """
    f = read_fsmsadf(path)
    by_scenario: dict[str, str] = {}
    for q, (s, _) in f.states.items():
        if s in by_scenario:
            raise InputError(f"states {by_scenario[s]!r} and {q!r} both execute scenario {s!r}; "
                             f"an application input names its states by their scenarios, so "
                             f"each scenario has one state", path=f.path, where="<fsm>")
        by_scenario[s] = q
    unused = [s.name for s in f.scenarios if s.name not in by_scenario]
    if unused:
        raise InputError(f"scenarios {unused} are executed by no state", path=f.path,
                         where="<fsm>")
    if not _NAME.match(f.name) or "__" in f.name:
        raise InputError(f"application name {f.name!r} must be an identifier without '__'",
                         path=f.path, where="<applicationGraph>")
    for s in f.scenarios:
        if not _NAME.match(s.name) or "__" in s.name:
            raise InputError(f"scenario name {s.name!r} must be an identifier without '__' "
                             f"(it becomes part of the names of combined scenarios)",
                             path=f.path, where=f"<scenario name={s.name!r}>")

    tokens: dict[str, tuple[int, str]] = {}
    sizes: dict[str, tuple[int, str]] = {}
    graphs: dict[str, SdfGraph] = {}
    for s in f.scenarios:
        for c in s.channels:
            seen = tokens.setdefault(c.name, (c.initial_tokens, s.name))
            if seen[0] != c.initial_tokens:
                raise InputError(
                    f"channel {c.name!r} has {seen[0]} initial tokens in scenario {seen[1]!r} "
                    f"and {c.initial_tokens} in {s.name!r}; a channel keeps its initial tokens "
                    f"in every scenario", path=f.path, where=f"<scenario name={s.name!r}>")
        for a in s.actors:
            seen_size = sizes.setdefault(a.name, (a.state_size, s.name))
            if seen_size[0] != a.state_size:
                raise InputError(
                    f"actor {a.name!r} has state size {seen_size[0]} in scenario "
                    f"{seen_size[1]!r} and {a.state_size} in {s.name!r}",
                    path=f.path, where=f"<scenario name={s.name!r}>")
        try:
            g = SdfGraph(f.name,
                         tuple(SdfActor(a.name, a.type, a.exec_time or 0, a.state_size)
                               for a in s.actors),
                         tuple(SdfChannel(c.name, c.src, c.dst, c.prod, c.cons,
                                          c.initial_tokens, c.token_size) for c in s.channels))
            g.repetition_vector()
        except InputError as e:
            raise InputError(e.message, path=f.path, where=f"<scenario name={s.name!r}>") from None
        graphs[s.name] = g
    successors = {s: tuple(f.states[d][0] for d in f.states[q][1])
                  for s, q in by_scenario.items()}
    initial = f.states[f.initial][0]
    reached = {initial}
    stack = [initial]
    while stack:
        for d in successors[stack.pop()]:
            if d not in reached:
                reached.add(d)
                stack.append(d)
    unreachable = [s for s in graphs if s not in reached]
    if unreachable:
        raise InputError(f"scenarios {unreachable} cannot be reached from the initial state",
                         path=f.path, where="<fsm>")
    return ScenarioApplication(f.name, graphs, successors, initial)


def is_fsmsadf(path: str | Path) -> bool:
    """Whether an SDF3 file has ``type="fsmsadf"`` (read errors are left to
    the parser that reads the file)."""
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return False
    return root.get("type") == "fsmsadf"


# --------------------------------------------------------------------------
# Internals
# --------------------------------------------------------------------------
def _reader(path: str | Path) -> Reader:
    r = Reader(str(path))
    for el in r.root.iter():
        if isinstance(el.tag, str) and el.tag.startswith("{"):
            el.tag = el.tag.split("}", 1)[1]
    if r.root.tag != "sdf3":
        raise InputError(f"the root element is <{r.root.tag}>, expected <sdf3>", path=r.path)
    kind = r.root.get("type")
    if kind != "fsmsadf":
        raise r.error(r.root, f"type={kind!r}: an FSM-SADF file has type 'fsmsadf'")
    return r


@dataclass
class _Props:
    """Properties of a scope (the default or one scenario): per actor the
    execution time and state size, per (actor, port) a rate, per channel a
    token size."""
    time: dict[str, int] = field(default_factory=dict)
    size: dict[str, int] = field(default_factory=dict)
    rate: dict[tuple[str, str], int] = field(default_factory=dict)
    token: dict[str, int] = field(default_factory=dict)


def _read_properties(r: Reader, el: ET.Element | None, graph: _Graph | None) -> _Props:
    props = _Props()
    if el is None:
        return props
    seen: set[str] = set()
    for ap in el.findall("actorProperties"):
        actor = r.text(ap, "actor")
        if actor in seen:
            raise r.error(ap, "a second <actorProperties> for this actor")
        seen.add(actor)
        if graph is not None and actor not in graph.actors:
            raise r.error(ap, f"actor {actor!r} is not in the scenario's graph")
        if "repetitions" in ap.attrib:
            raise r.error(ap, "repetitions: weakly consistent graphs are not read")
        procs = ap.findall("processor")
        chosen = next((p for p in procs if p.get("default") == "true"),
                      procs[0] if procs else None)
        if chosen is not None:
            t = chosen.find("executionTime")
            if t is not None:
                props.time[actor] = r.integer(t, "time", minimum=0)
            s = chosen.find("memory/stateSize")
            if s is not None:
                props.size[actor] = r.integer(s, "max", minimum=0)
        for p in ap.findall("port"):
            port = r.text(p, "name")
            if graph is not None and (actor, port) not in graph.ports:
                raise r.error(p, f"actor {actor!r} has no port {port!r} in the scenario's graph")
            props.rate[(actor, port)] = r.integer(p, "rate", minimum=1)
    for cp in el.findall("channelProperties"):
        name = r.text(cp, "channel")
        t = cp.find("tokenSize")
        if t is not None:
            props.token[name] = r.integer(t, "sz", 0, minimum=0)
    return props


@dataclass
class _Graph:
    """A scenario graph as written: actor types, ports with default rates,
    channels with their ports and tokens."""
    actors: dict[str, str]
    ports: dict[tuple[str, str], tuple[str, int]]
    channels: list[tuple[ET.Element, str, str, str, str, str, int, tuple[str, ...]]]

    def scenario(self, r: Reader, el: ET.Element, name: str, graph: str, default: _Props,
                 own: _Props) -> FileScenario:
        def rate(actor: str, port: str) -> int:
            key = (actor, port)
            if key in own.rate:
                return own.rate[key]
            if key in default.rate:
                return default.rate[key]
            return self.ports[key][1]

        actors = tuple(FileActor(a, t, own.time.get(a, default.time.get(a)),
                                 own.size.get(a, default.size.get(a, 0)))
                       for a, t in self.actors.items())
        channels = tuple(
            FileChannel(cname, src, dst, rate(src, sport), rate(dst, dport), names,
                        initial - len(names), own.token.get(cname, default.token.get(cname, 0)))
            for _, cname, src, sport, dst, dport, initial, names in self.channels)
        return FileScenario(name, graph, actors, channels)


def _read_graph(r: Reader, g: ET.Element) -> _Graph:
    actors: dict[str, str] = {}
    ports: dict[tuple[str, str], tuple[str, int]] = {}
    for a in g.findall("actor"):
        name = r.text(a, "name")
        if name in actors:
            raise r.error(a, "a second actor with this name")
        actors[name] = a.get("type") or name
        for p in a.findall("port"):
            port = r.text(p, "name")
            direction = r.text(p, "type")
            if direction not in ("in", "out"):
                raise r.error(p, f"type={direction!r}: a port is 'in' or 'out'")
            if (name, port) in ports:
                raise r.error(p, f"actor {name!r} has two ports with this name")
            ports[(name, port)] = (direction, r.integer(p, "rate", minimum=1))
    channels = []
    names: set[str] = set()
    for c in g.findall("channel"):
        cname = r.text(c, "name")
        if cname in names:
            raise r.error(c, "a second channel with this name")
        names.add(cname)
        for attr in ("finalTokens", "persistentFinalTokenNames"):
            if attr in c.attrib:
                raise r.error(c, f"{attr}: weakly consistent graphs are not read")
        ends = []
        for end, actor_attr, port_attr, direction in (("source", "srcActor", "srcPort", "out"),
                                                      ("destination", "dstActor", "dstPort",
                                                       "in")):
            actor, port = r.text(c, actor_attr), r.text(c, port_attr)
            if actor not in actors:
                raise r.error(c, f"the {end} actor {actor!r} is not an actor of the graph")
            if (actor, port) not in ports:
                raise r.error(c, f"{port_attr}={port!r}: actor {actor!r} has no such port")
            if ports[(actor, port)][0] != direction:
                raise r.error(c, f"{port_attr}={port!r} is an '{ports[(actor, port)][0]}' port "
                                 f"of {actor!r}, but a channel's {end} needs an "
                                 f"'{direction}' port")
            ends.extend((actor, port))
        initial = r.integer(c, "initialTokens", 0, minimum=0)
        raw = c.get("persistentTokenNames")
        if raw is None and initial:
            raise r.error(c, "initial tokens without 'persistentTokenNames' (SDF3 requires the "
                             "attribute; write persistentTokenNames=\"\" if none persists)")
        tokens = tuple(t.strip() for t in (raw or "").split(",") if t.strip())
        if len(tokens) > initial:
            raise r.error(c, f"{len(tokens)} persistent token names for {initial} initial "
                             f"tokens")
        channels.append((c, cname, ends[0], ends[1], ends[2], ends[3], initial, tokens))
    if not actors:
        raise r.error(g, "a scenario graph without actors")
    return _Graph(actors, ports, channels)
