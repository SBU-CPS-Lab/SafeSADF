"""The checker's own readers of the input files.

The checker reads the problem file and every file it names without the
parsers of :mod:`safesadf.model`, so that a misreading there cannot be
repeated here (docs/design.md#independent-checker). The formats are those of
docs/inputs.md. Only what the checks use is kept, but every attribute that is
used is read strictly: a missing attribute, a number that is not whole and a
duplicated entry are errors that name the file and the element.

The readers do not repeat the well-formedness checks of the main parsers
(graph consistency aside, which the analysis needs); the checker checks
designs, not inputs.

An application file of ``type="fsmsadf"`` (an application with scenarios of
its own, docs/inputs.md#applications-with-scenarios) is read into a
:class:`ScenarioApp`: one :class:`App` per scenario, named after the
application, and the scenario state machine.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType

import yaml

DEFAULT = "default"
OWNER = "owner"
OWNER_PLACEHOLDER = "<owner>"
SILS = range(5)
FAULT_MODELS = {"random_hw": ("random_hw",), "systematic_sw": ("systematic_sw",),
                "both": ("random_hw", "systematic_sw")}
RELATIONS = ("SAME", "DIFFERENT", "DIFFERENT_FCR", "DIVERSE")


class CheckInputError(ValueError):
    """An input file that the checker cannot read."""

    def __init__(self, path: str, message: str, where: str | None = None) -> None:
        self.path, self.where, self.message = path, where, message
        super().__init__(": ".join(p for p in (path, where, message) if p))


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Actor:
    name: str
    type: str
    state: int


@dataclass(frozen=True)
class Channel:
    src: str
    dst: str
    prod: int
    cons: int
    tokens: int
    name: str = ""


@dataclass(frozen=True)
class App:
    name: str
    actors: tuple[Actor, ...]
    channels: tuple[Channel, ...]

    def actor(self, name: str) -> Actor:
        for a in self.actors:
            if a.name == name:
                return a
        raise KeyError(name)

    @property
    def graphs(self) -> tuple[tuple[str | None, App], ...]:
        """The graph of every scenario: ``None`` and the application itself."""
        return ((None, self),)

    @property
    def machine(self) -> None:
        return None


@dataclass(frozen=True)
class ScenarioApp:
    """An application with scenarios: ``scenarios`` maps each scenario, in
    file order, to its graph; ``successors`` and ``initial`` are its state
    machine over the scenarios."""
    name: str
    scenarios: Mapping[str, App]
    successors: Mapping[str, tuple[str, ...]]
    initial: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "scenarios", MappingProxyType(dict(self.scenarios)))
        object.__setattr__(self, "successors", MappingProxyType(dict(self.successors)))

    @property
    def actors(self) -> tuple[Actor, ...]:
        """Every actor of some scenario, at its first occurrence."""
        found: dict[str, Actor] = {}
        for g in self.scenarios.values():
            for a in g.actors:
                found.setdefault(a.name, a)
        return tuple(found.values())

    def actor(self, name: str) -> Actor:
        for a in self.actors:
            if a.name == name:
                return a
        raise KeyError(name)

    @property
    def graphs(self) -> tuple[tuple[str | None, App], ...]:
        return tuple(self.scenarios.items())

    @property
    def machine(self) -> tuple[Mapping[str, tuple[str, ...]], str]:
        return self.successors, self.initial

@dataclass(frozen=True)
class CoreType:
    """``modes`` maps a mode to the price of a core in it; ``rate`` is the
    dangerous failure rate of one core per hour and ``coverage`` the
    probability that such a failure is detected (``None``: not stated)."""
    model: str
    modes: Mapping[str, int]
    max_sil: int
    mem: int
    partitionable: bool
    partition_cost: int
    rate: Fraction | None = None
    coverage: Fraction | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "modes", MappingProxyType(dict(self.modes)))


@dataclass(frozen=True)
class Slot:
    """A candidate core: ``card`` indexes the candidate cards (fault
    containment regions), whose prices are ``Platform.cards``."""
    index: int
    core: CoreType
    card: int


@dataclass(frozen=True)
class Platform:
    """``cards`` holds the price, ``card_rates`` the dangerous failure rate per
    hour and ``card_coverages`` the coverage (``None``: not stated) of every
    candidate card."""
    name: str
    slots: tuple[Slot, ...]
    cards: tuple[int, ...]
    card_rates: tuple[Fraction | None, ...] = ()
    card_coverages: tuple[Fraction | None, ...] = ()


@dataclass(frozen=True)
class Wcet:
    entries: Mapping[tuple[str, str, str], int]
    tasks: frozenset[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", MappingProxyType(dict(self.entries)))
        object.__setattr__(self, "tasks", frozenset(k[0] for k in self.entries))

    def time(self, task: str, model: str, mode: str) -> int | None:
        """The entry for the core type, else for the core type ``default`` in
        the same mode; ``None`` forbids the binding."""
        found = self.entries.get((task, model, mode))
        return found if found is not None else self.entries.get((task, DEFAULT, mode))


@dataclass(frozen=True)
class Risk:
    """The parameters of the risk figure (``<risk>``), exact: the coverage,
    the common-cause factors of undetected and detected failures, the mission
    time, and the optional repair time and proof-test interval, in hours.
    The rest are its options (docs/design.md#risk-figure-options): the factor
    on the rate of a dormant unit and its coverage (``None``: the unit's
    own), the probability that a node fails to start, the share of the
    undetected failures that a proof test can find, whether a takeover onto a
    unit that failed silently is dangerous, and whether the service measure is
    asked for."""
    coverage: Fraction
    beta: Fraction
    beta_detected: Fraction
    mission: Fraction
    repair: Fraction | None = None
    interval: Fraction | None = None
    dormancy: Fraction = Fraction(1)
    dormant_coverage: Fraction | None = None
    startup: Fraction = Fraction(0)
    findable: Fraction = Fraction(1)
    spare_unsafe: bool = False
    service: bool = False


@dataclass(frozen=True)
class Safety:
    """``fault_unit`` is ``fcr``, ``core`` or ``node``; ``loss`` maps
    actors (``actor`` or ``app.actor``) to their loss reaction, ``fail_safe``,
    ``drop`` or ``recover``, with ``default_loss`` for the others; ``risk``
    holds the parameters of the risk figure, if the file states them.
    ``migration`` is the delay of a node that recovers on another core:
    (restart, time per unit of state size). ``no_safe_state`` holds the
    applications for which a stop is a dangerous failure, ``unrelated`` those
    without a safety function, ``outputs`` the safety-related outputs that an
    application declares, and ``described`` every application that the file
    has an entry for."""
    fault_model: str = "random_hw"
    profile: str | None = None
    promotion: bool = True
    default_sil: int = 0
    sil: Mapping[str, int] = field(default_factory=dict)
    fault_unit: str = "fcr"
    default_loss: str = "fail_safe"
    loss: Mapping[str, str] = field(default_factory=dict)
    risk: Risk | None = None
    migration: tuple[int, Fraction] | None = None
    no_safe_state: frozenset[str] = frozenset()
    described: frozenset[str] = frozenset()
    unrelated: frozenset[str] = frozenset()
    outputs: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", MappingProxyType(dict(self.outputs)))
        object.__setattr__(self, "sil", MappingProxyType(dict(self.sil)))
        object.__setattr__(self, "loss", MappingProxyType(dict(self.loss)))

    def loss_of(self, app: str, actor: str) -> str:
        return self.loss.get(f"{app}.{actor}", self.loss.get(actor, self.default_loss))

    def migration_time(self, state: int) -> int:
        """The delay of a moved node with this state size, rounded up."""
        restart, per_unit = self.migration
        whole, part = divmod(per_unit * state, 1)
        return restart + int(whole) + (part > 0)

    @property
    def faults(self) -> frozenset[str]:
        return frozenset(FAULT_MODELS[self.fault_model])

    def required(self, app: str, actor: str) -> int:
        """``app.actor`` takes precedence over ``actor``, which takes
        precedence over the default."""
        return self.sil.get(f"{app}.{actor}", self.sil.get(actor, self.default_sil))


@dataclass(frozen=True)
class CostModel:
    profiles: Mapping[str, tuple[int, ...]]
    default: str | None
    baseline_default: int
    baseline: Mapping[str, int]

    def __post_init__(self) -> None:
        object.__setattr__(self, "profiles", MappingProxyType(dict(self.profiles)))
        object.__setattr__(self, "baseline", MappingProxyType(dict(self.baseline)))

    def base(self, task: str) -> int:
        return self.baseline.get(task, self.baseline_default)


@dataclass(frozen=True)
class Placement:
    relation: str
    members: tuple[str, ...]
    fault: str | None


ON, OFF = "on", "off"
OUTCOMES = ("operational", "degraded", "fail_safe")

Mode = Mapping[str, str]
"""A mode: role -> ``on``, ``off`` or a WCET type (with ``<owner>``); a role
it does not name is ``on``."""


@dataclass(frozen=True)
class React:
    """A reaction of a template: the lost roles it answers, its takeover mode
    (``None``: none), its absorbing mode and its outcome."""
    lost: frozenset[str]
    transition: Mode | None
    post: Mode
    outcome: str


@dataclass(frozen=True)
class Pattern:
    """A catalogue record, as far as the checks need it. ``components``
    holds (role, wcet_type) in record order; ``edges`` (from, to, tokens).
    ``variants`` maps a variant to its nominal mode and its own reactions
    (``None``: the record's ``reactions``); a record without modes has the
    variant ``default`` in which every role is on. ``failure_mode`` is the
    record's ``failure_mode`` (``masking``, ``operational``, ...)."""
    id: str
    components: tuple[tuple[str, str], ...]
    edges: tuple[tuple[str, str, int], ...]
    fanout: tuple[str, ...]
    output_from: str
    placement: tuple[Placement, ...]
    sils: frozenset[int]
    faults: frozenset[str]
    recurring: int
    variants: Mapping[str, tuple[Mode, tuple[React, ...] | None]] = field(
        default_factory=lambda: {DEFAULT: ({}, None)})
    reactions: tuple[React, ...] = ()
    moded: bool = False
    failure_mode: str | None = None

    @property
    def roles(self) -> tuple[str, ...]:
        return (OWNER, *(r for r, _ in self.components))

    def reactions_of(self, variant: str) -> tuple[React, ...]:
        own = self.variants[variant][1]
        return self.reactions if own is None else own


@dataclass(frozen=True)
class Problem:
    """A problem as the checker reads it. ``bounds`` holds the period bound
    of every constrained application, ``mode_bounds`` its bound per service
    (``nominal``, ``operational``, ``degraded``, ``fail_safe``; absent:
    unconstrained) and ``pst`` its process safety time; ``costs`` and
    ``catalogue`` are ``None`` when the problem file names no such file."""
    name: str
    apps: tuple[App | ScenarioApp, ...]
    platform: Platform
    wcet: Wcet
    bounds: Mapping[str, int]
    safety: Safety
    costs: CostModel | None
    catalogue: tuple[Pattern, ...] | None
    mode_bounds: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    pst: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "bounds", MappingProxyType(dict(self.bounds)))
        object.__setattr__(self, "mode_bounds", MappingProxyType(
            {a: MappingProxyType(dict(b)) for a, b in self.mode_bounds.items()}))
        object.__setattr__(self, "pst", MappingProxyType(dict(self.pst)))

    @property
    def modal(self) -> bool:
        """Whether designs have health scenarios to compose: an application
        has scenarios, a template of the catalogue states modes, or an actor
        recovers."""
        return self.recovering or any(isinstance(a, ScenarioApp) for a in self.apps) or any(
            p.moded for p in self.catalogue or ())

    @property
    def recovering(self) -> bool:
        """Whether some actor's loss reaction is ``recover``."""
        return any(self.safety.loss_of(app.name, a.name) == "recover"
                   for app in self.apps for a in app.actors)

    def app(self, name: str) -> App:
        for a in self.apps:
            if a.name == name:
                return a
        raise KeyError(name)

    def pattern(self, pid: str) -> Pattern:
        for p in self.catalogue or ():
            if p.id == pid:
                return p
        raise KeyError(pid)

    def wcet_key(self, actor: Actor) -> str:
        """An actor's key in the WCET table: its name when the table has
        that key, else its type."""
        return actor.name if actor.name in self.wcet.tasks else actor.type


# ---------------------------------------------------------------------------
# XML access
# ---------------------------------------------------------------------------
_REQUIRED = object()


class _Xml:
    def __init__(self, path: str, root: str) -> None:
        self.path = path
        try:
            self.root = ET.parse(path).getroot()
        except (OSError, ET.ParseError) as e:
            raise CheckInputError(path, f"cannot be read as XML ({e})") from None
        if self.root.tag != root:
            raise CheckInputError(path, f"root element <{self.root.tag}>, expected <{root}>")

    def fail(self, el: ET.Element, message: str) -> CheckInputError:
        ident = next((f"{k}={el.attrib[k]!r}" for k in ("name", "model", "task_type", "actor",
                                                        "app_name", "level") if k in el.attrib),
                     "")
        return CheckInputError(self.path, message, f"<{el.tag}{' ' + ident if ident else ''}>")

    def closed(self, el: ET.Element, *attrs: str) -> None:
        """The element has no attribute besides ``attrs``."""
        others = sorted(set(el.attrib) - set(attrs))
        if others:
            raise self.fail(el, f"unknown attribute {others[0]!r}")

    def text(self, el: ET.Element, attr: str, default: object = _REQUIRED) -> str:
        if attr in el.attrib:
            return el.attrib[attr]
        if default is _REQUIRED:
            raise self.fail(el, f"missing attribute {attr!r}")
        return default  # type: ignore[return-value]

    def int(self, el: ET.Element, attr: str, default: object = _REQUIRED, low: int | None = None,
            high: int | None = None) -> int:
        if attr not in el.attrib:
            if default is _REQUIRED:
                raise self.fail(el, f"missing attribute {attr!r}")
            return default  # type: ignore[return-value]
        raw = el.attrib[attr]
        try:
            number = float(raw)
        except ValueError:
            raise self.fail(el, f"{attr}={raw!r} is not a number") from None
        if not number.is_integer():
            raise self.fail(el, f"{attr}={raw!r} is not a whole number")
        value = int(number)
        if (low is not None and value < low) or (high is not None and value > high):
            raise self.fail(el, f"{attr}={raw!r} is out of range")
        return value

    def number(self, el: ET.Element, attr: str, default: object = _REQUIRED,
               low: Fraction | int = 0, high: Fraction | int | None = None,
               positive: bool = False) -> Fraction:
        """A finite decimal number, exactly: ``5e-6`` is 1/200000."""
        if attr not in el.attrib:
            if default is _REQUIRED:
                raise self.fail(el, f"missing attribute {attr!r}")
            return default  # type: ignore[return-value]
        raw = el.attrib[attr]
        try:
            value = Fraction(raw.strip())
        except (ValueError, ZeroDivisionError):
            raise self.fail(el, f"{attr}={raw!r} is not a finite number") from None
        if value < low or (high is not None and value > high) or (positive and value == 0):
            raise self.fail(el, f"{attr}={raw!r} is out of range")
        return value

    def bool(self, el: ET.Element, attr: str, default: bool) -> bool:
        raw = el.attrib.get(attr)
        if raw is None:
            return default
        if raw.strip().lower() not in ("true", "false"):
            raise self.fail(el, f"{attr}={raw!r} is neither 'true' nor 'false'")
        return raw.strip().lower() == "true"


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------
def read_app(path: str) -> App | ScenarioApp:
    x = _Xml(path, "sdf3")
    kind = x.root.get("type")
    if kind == "fsmsadf":
        return _read_scenario_app(x)
    if kind is not None and kind != "sdf":
        raise CheckInputError(path, f"type={kind!r}: only SDF and FSM-SADF graphs are read")
    sdf = x.root.find(".//sdf")
    if sdf is None:
        raise CheckInputError(path, "no <sdf> element")
    graph = x.root.find("applicationGraph")
    name = ((graph.get("name") if graph is not None else None) or sdf.get("name")
            or Path(path).stem)
    types: dict[str, str] = {}
    rates: dict[tuple[str, str], tuple[str, int]] = {}
    for a in sdf.findall("actor"):
        n = x.text(a, "name")
        if n in types:
            raise x.fail(a, "a second actor of this name")
        types[n] = a.get("type") or n
        for p in a.findall("port"):
            key = (n, x.text(p, "name"))
            if key in rates:
                raise x.fail(p, "a second port of this name")
            rates[key] = (x.text(p, "type"), x.int(p, "rate", low=1))
    channels = []
    for c in sdf.findall("channel"):
        ends = []
        for actor_attr, port_attr, direction in (("srcActor", "srcPort", "out"),
                                                 ("dstActor", "dstPort", "in")):
            actor, port = x.text(c, actor_attr), x.text(c, port_attr)
            if (actor, port) not in rates or rates[(actor, port)][0] != direction:
                raise x.fail(c, f"{actor}.{port} is not an '{direction}' port")
            ends.append((actor, rates[(actor, port)][1]))
        channels.append(Channel(ends[0][0], ends[1][0], ends[0][1], ends[1][1],
                                x.int(c, "initialTokens", 0, low=0), c.get("name", "")))
    state = dict.fromkeys(types, 0)
    props = x.root.find(".//sdfProperties")
    for ap in (props.findall("actorProperties") if props is not None else ()):
        actor = x.text(ap, "actor")
        if actor not in types:
            raise x.fail(ap, "names no actor of the graph")
        procs = ap.findall("processor")
        chosen = next((p for p in procs if p.get("default") == "true"), procs[0] if procs else None)
        size = chosen.find("memory/stateSize") if chosen is not None else None
        if size is not None:
            state[actor] = x.int(size, "max", 0, low=0)
    if not types:
        raise CheckInputError(path, "the graph has no actor")
    return App(name, tuple(Actor(n, t, state[n]) for n, t in types.items()), tuple(channels))


def _read_scenario_app(x: _Xml) -> ScenarioApp:
    """An SDF3 FSM-SADF file as an application with scenarios: per scenario
    its graph, with the rates of the scenario (``<port>`` under its
    ``actorProperties``, else under the default properties, else on the
    graph) and the state size of the default processor; one state per
    scenario."""
    path = x.path
    for el in x.root.iter():
        if isinstance(el.tag, str) and el.tag.startswith("{"):
            el.tag = el.tag.split("}", 1)[1]
    graph_el = x.root.find("applicationGraph")
    if graph_el is None or graph_el.find("fsmsadf") is None:
        raise CheckInputError(path, "no <applicationGraph> with an <fsmsadf> element")
    name = graph_el.get("name") or Path(path).stem
    graphs: dict[str, ET.Element] = {}
    for g in graph_el.find("fsmsadf").findall("scenariograph"):
        gname = x.text(g, "name")
        if gname in graphs:
            raise x.fail(g, "a second scenario graph of this name")
        graphs[gname] = g
    props = graph_el.find("fsmsadfProperties")
    if props is None:
        raise CheckInputError(path, "no <fsmsadfProperties>")

    def properties(el: ET.Element | None) -> tuple[dict[str, int], dict[tuple[str, str], int]]:
        size: dict[str, int] = {}
        rate: dict[tuple[str, str], int] = {}
        for ap in (el.findall("actorProperties") if el is not None else ()):
            actor = x.text(ap, "actor")
            procs = ap.findall("processor")
            chosen = next((p for p in procs if p.get("default") == "true"),
                          procs[0] if procs else None)
            found = chosen.find("memory/stateSize") if chosen is not None else None
            if found is not None:
                size[actor] = x.int(found, "max", 0, low=0)
            for port in ap.findall("port"):
                rate[(actor, x.text(port, "name"))] = x.int(port, "rate", low=1)
        return size, rate

    base_size, base_rate = properties(props.find("defaultProperties"))
    scenarios: dict[str, App] = {}
    for sc in (props.find("scenarios").findall("scenario")
               if props.find("scenarios") is not None else ()):
        sname = x.text(sc, "name")
        g = graphs.get(x.text(sc, "graph"))
        if g is None or sname in scenarios:
            raise x.fail(sc, "names no scenario graph of the file, or a second time")
        size, rate = properties(sc)
        types: dict[str, str] = {}
        ports: dict[tuple[str, str], tuple[str, int]] = {}
        for a in g.findall("actor"):
            n = x.text(a, "name")
            if n in types:
                raise x.fail(a, "a second actor of this name")
            types[n] = a.get("type") or n
            for port in a.findall("port"):
                key = (n, x.text(port, "name"))
                r = rate.get(key, base_rate.get(key))
                ports[key] = (x.text(port, "type"), r if r is not None else x.int(port, "rate", low=1))
        channels = []
        for c in g.findall("channel"):
            if any(k in c.attrib for k in ("finalTokens", "persistentFinalTokenNames")):
                raise x.fail(c, "weakly consistent graphs are not read")
            ends = []
            for actor_attr, port_attr, direction in (("srcActor", "srcPort", "out"),
                                                     ("dstActor", "dstPort", "in")):
                actor, port = x.text(c, actor_attr), x.text(c, port_attr)
                if (actor, port) not in ports or ports[(actor, port)][0] != direction:
                    raise x.fail(c, f"{actor}.{port} is not an '{direction}' port")
                ends.append((actor, ports[(actor, port)][1]))
            channels.append(Channel(ends[0][0], ends[1][0], ends[0][1], ends[1][1],
                                    x.int(c, "initialTokens", 0, low=0), x.text(c, "name")))
        if not types:
            raise x.fail(g, "the graph has no actor")
        scenarios[sname] = App(name, tuple(Actor(n, t, size.get(n, base_size.get(n, 0)))
                                           for n, t in types.items()), tuple(channels))
    if not scenarios:
        raise CheckInputError(path, "no scenario")
    fsm = graph_el.find("fsm")
    if fsm is None:
        raise CheckInputError(path, "no <fsm>")
    state_of: dict[str, str] = {}
    targets: dict[str, list[str]] = {}
    for q in fsm.findall("state"):
        qname, sname = x.text(q, "name"), x.text(q, "scenario")
        if sname not in scenarios or sname in state_of.values() or qname in state_of:
            raise x.fail(q, "each scenario of the file needs exactly one state")
        state_of[qname] = sname
        targets[qname] = [x.text(t, "destination") for t in q.findall("transition")]
    if set(state_of.values()) != set(scenarios):
        raise CheckInputError(path, "each scenario of the file needs exactly one state")
    initial = x.text(fsm, "initialstate")
    if initial not in state_of or any(d not in state_of for ds in targets.values() for d in ds):
        raise CheckInputError(path, "the state machine names a state that does not exist")
    return ScenarioApp(name, scenarios,
                       {state_of[q]: tuple(state_of[d] for d in ds) for q, ds in targets.items()},
                       state_of[initial])


def read_platform(path: str) -> Platform:
    x = _Xml(path, "platform")
    seen: dict[str, CoreType] = {}

    def core(p: ET.Element) -> CoreType:
        modes: dict[str, int] = {}
        for m in p.findall("mode"):
            mode = x.text(m, "name")
            if mode in modes:
                raise x.fail(m, "a second mode of this name")
            modes[mode] = x.int(m, "monetary", 0, low=0)
        mem = x.int(p, "mem", 0, low=0) or max(
            (x.int(m, "mem", 0, low=0) for m in p.findall("mode")), default=0)
        ct = CoreType(x.text(p, "model"), modes or {DEFAULT: 0}, x.int(p, "max_sil", 4, 0, 4), mem,
                      x.bool(p, "partitionable", False), x.int(p, "partition_cost", 0, low=0),
                      x.number(p, "failure_rate", None), x.number(p, "coverage", None, high=1))
        if seen.setdefault(ct.model, ct) != ct:
            raise x.fail(p, "this model was declared before with other attributes")
        return ct

    slots: list[Slot] = []
    cards: list[int] = []
    rates: list[Fraction | None] = []
    coverages: list[Fraction | None] = []
    if x.root.find("fcr_template") is not None:
        for t in x.root.findall("fcr_template"):
            content = [(core(p), x.int(p, "count", 1, low=1)) for p in t.findall("processor")]
            price = x.int(t, "monetary", 0, low=0)
            rate = x.number(t, "failure_rate", None)
            coverage = x.number(t, "coverage", None, high=1)
            for _ in range(x.int(t, "max_instances", 1, low=1)):
                cards.append(price)
                rates.append(rate)
                coverages.append(coverage)
                for ct, count in content:
                    for _ in range(count):
                        slots.append(Slot(len(slots), ct, len(cards) - 1))
    else:
        # the flat dialect: every processor is a card of its own, which fails
        # at the processor's rate
        for p in x.root.findall("processor"):
            ct = core(p)
            for _ in range(x.int(p, "number", 1, low=1)):
                cards.append(0)
                rates.append(ct.rate)
                coverages.append(ct.coverage)
                slots.append(Slot(len(slots), ct, len(cards) - 1))
    if not slots:
        raise CheckInputError(path, "the platform has no core")
    return Platform(x.root.get("name", "platform"), tuple(slots), tuple(cards), tuple(rates),
                    tuple(coverages))


def read_wcet(path: str) -> Wcet:
    x = _Xml(path, "WCET_table")
    entries: dict[tuple[str, str, str], int] = {}
    for m in x.root.findall("mapping"):
        task = x.text(m, "task_type")
        for w in m.findall("wcet"):
            key = (task, x.text(w, "processor", DEFAULT), x.text(w, "mode", DEFAULT))
            if key in entries:
                raise x.fail(w, f"a second entry for {key}")
            entries[key] = x.int(w, "wcet", low=0)
    return Wcet(entries)


def read_bounds(path: str) -> dict[str, int]:
    return read_constraints(path)[0]


def read_constraints(path: str
                     ) -> tuple[dict[str, int], dict[str, dict[str, int]], dict[str, int]]:
    """The period bound per application, its bound per service and its
    process safety time. ``degraded_period`` and ``fail_safe_period``
    default to ``period``; ``-1`` leaves a bound out."""
    x = _Xml(path, "designConstraints")
    bounds: dict[str, int] = {}
    modes: dict[str, dict[str, int]] = {}
    pst: dict[str, int] = {}
    named: set[str] = set()
    for c in x.root.findall("constraint"):
        app = x.text(c, "app_name")
        if app in named:
            raise x.fail(c, "a second constraint for this application")
        named.add(app)
        values = {}
        for attr in ("period", "degraded_period", "fail_safe_period", "process_safety_time"):
            default = values.get("period", -1) if attr.endswith("_period") else -1
            values[attr] = x.int(c, attr, default, low=-1)
            if values[attr] == 0:
                raise x.fail(c, f"{attr} 0")
        if values["period"] > 0:
            bounds[app] = values["period"]
        service = {"nominal": values["period"], "operational": values["period"],
                   "degraded": values["degraded_period"], "fail_safe": values["fail_safe_period"]}
        modes[app] = {k: v for k, v in service.items() if v > 0}
        if values["process_safety_time"] > 0:
            pst[app] = values["process_safety_time"]
    return bounds, modes, pst


def read_safety(path: str) -> Safety:
    x = _Xml(path, "safety")
    fault_model = x.text(x.root, "fault_model", "random_hw")
    if fault_model not in FAULT_MODELS:
        raise x.fail(x.root, f"unknown fault model {fault_model!r}")
    unit = x.text(x.root, "fault_unit", "fcr")
    if unit not in ("fcr", "core", "node"):
        raise x.fail(x.root, f"unknown fault unit {unit!r}")
    default = x.root.find("default")

    def loss(el: ET.Element | None, fallback: str | None) -> str | None:
        if el is None or "loss" not in el.attrib:
            return fallback
        value = el.attrib["loss"]
        if value not in ("fail_safe", "drop", "recover"):
            raise x.fail(el, f"unknown loss reaction {value!r}")
        return value

    sil: dict[str, int] = {}
    losses: dict[str, str] = {}
    named: set[str] = set()
    for a in x.root.findall("actor"):
        name = x.text(a, "name")
        if name in named:
            raise x.fail(a, "a second entry for this actor")
        named.add(name)
        if "sil" in a.attrib:
            sil[name] = x.int(a, "sil", low=0, high=4)
        found = loss(a, None)
        if found is not None:
            losses[name] = found
    elements = x.root.findall("recovery")
    if len(elements) > 1:
        raise x.fail(elements[1], "a second <recovery> element")
    migration = (x.int(elements[0], "restart", low=0), x.number(elements[0], "transfer")) \
        if elements else None
    fallback = loss(default, "fail_safe") or "fail_safe"
    if "recover" in (fallback, *losses.values()):
        if migration is None:
            raise x.fail(x.root, "loss='recover' without a <recovery> element")
        if unit == "node":
            raise x.fail(x.root, "loss='recover' with fault unit 'node'")
    elements = x.root.findall("risk")
    if len(elements) > 1:
        raise x.fail(elements[1], "a second <risk> element")
    risk = None
    if elements:
        r = elements[0]
        x.closed(r, "coverage", "beta", "beta_detected", "mission_time", "repair_time",
                 "proof_test_interval", "dormancy", "dormant_coverage", "startup_failure",
                 "proof_test_coverage", "failed_spare", "service")
        spare = x.text(r, "failed_spare", "safe")
        if spare not in ("safe", "unsafe"):
            raise x.fail(r, f"failed_spare={spare!r} is neither 'safe' nor 'unsafe'")
        beta = x.number(r, "beta", high=1)
        risk = Risk(x.number(r, "coverage", high=1), beta, x.number(r, "beta_detected", beta, high=1),
                    x.number(r, "mission_time", positive=True),
                    x.number(r, "repair_time", None, positive=True),
                    x.number(r, "proof_test_interval", None, positive=True),
                    x.number(r, "dormancy", Fraction(1), high=1),
                    x.number(r, "dormant_coverage", None, high=1),
                    x.number(r, "startup_failure", Fraction(0), high=1),
                    x.number(r, "proof_test_coverage", Fraction(1), high=1),
                    spare == "unsafe", x.bool(r, "service", False))
    described: set[str] = set()
    restless: set[str] = set()
    unrelated: set[str] = set()
    declared: dict[str, frozenset[str]] = {}
    for a in x.root.findall("application"):
        x.closed(a, "name", "safe_state", "outputs", "safety_related")
        name = x.text(a, "name")
        if name in described:
            raise x.fail(a, "a second entry for this application")
        described.add(name)
        if not x.bool(a, "safe_state", True):
            restless.add(name)
        if not x.bool(a, "safety_related", True):
            unrelated.add(name)
        if "outputs" in a.attrib:
            declared[name] = frozenset(re.findall(r"[^\s,]+", a.attrib["outputs"]))
            if not declared[name]:
                raise x.fail(a, "names no output")
            if name in unrelated:
                raise x.fail(a, "safety-related outputs without a safety function")
    return Safety(fault_model, x.root.get("cost_profile"), x.bool(x.root, "allow_promotion", True),
                  x.int(default, "sil", 0, 0, 4) if default is not None else 0, sil,
                  unit, fallback, losses, risk, migration, frozenset(restless),
                  frozenset(described), frozenset(unrelated), declared)


def read_costs(path: str) -> CostModel:
    x = _Xml(path, "cost_model")
    profiles: dict[str, tuple[int, ...]] = {}
    default = None
    for p in x.root.findall("profile"):
        name = x.text(p, "name")
        levels: dict[int, int] = {}
        for s in p.findall("sil"):
            level = x.int(s, "level", low=0, high=4)
            if level in levels:
                raise x.fail(s, "a second multiplier for this level")
            levels[level] = x.int(s, "multiplier", low=0)
        if set(levels) != set(SILS) or name in profiles:
            raise x.fail(p, "needs one multiplier for each SIL 0 to 4 and a unique name")
        profiles[name] = tuple(levels[s] for s in SILS)
        if x.bool(p, "default", False):
            if default is not None:
                raise x.fail(p, "a second default profile")
            default = name
    base = x.root.find("baseline")
    baseline: dict[str, int] = {}
    for t in (base.findall("task") if base is not None else ()):
        baseline[x.text(t, "task_type")] = x.int(t, "cost", low=0)
    return CostModel(profiles, default,
                     x.int(base, "default", 100, low=0) if base is not None else 100, baseline)


_RECORD_KEYS = {"id", "components", "edges", "input_fanout", "output_from", "placement",
                "achieves_sil", "covers_faults", "failure_mode", "voter", "dev_cost_multiplier",
                "dev_cost_multiplier_diverse", "recurring_cost_units", "scenarios", "tactics",
                "sdf_compatible", "source", "description", "detector", "variants", "reactions"}


def read_catalogue(path: str) -> tuple[Pattern, ...]:
    try:
        doc = yaml.safe_load(Path(path).read_text())
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise CheckInputError(path, f"cannot be read as YAML ({e})") from None
    if not isinstance(doc, dict) or set(doc) != {"patterns"} or not isinstance(doc["patterns"], list):
        raise CheckInputError(path, "a catalogue is a mapping with the single key 'patterns'")
    patterns: list[Pattern] = []
    for i, rec in enumerate(doc["patterns"]):
        where = f"record {i}"

        def bad(message: str) -> CheckInputError:
            return CheckInputError(path, message, where)

        if not isinstance(rec, dict) or not isinstance(rec.get("id"), str):
            raise bad("a record is a mapping with a string 'id'")
        where = f"pattern {rec['id']!r}"
        unknown = sorted(set(map(str, rec)) - _RECORD_KEYS)
        if unknown:
            raise bad(f"unknown key {unknown[0]!r}")

        def items(key: str, kind: type) -> list:
            v = rec.get(key) or []
            if not isinstance(v, list) or not all(isinstance(e, kind) and not isinstance(e, bool)
                                                  for e in v):
                raise bad(f"{key!r} must be a list of {kind.__name__}")
            return v

        def whole(v: object, what: str) -> int:
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise bad(f"{what} must be a non-negative integer")
            return v

        components = []
        for c in items("components", dict):
            if not set(c) <= {"role", "wcet_type", "sil_offset"} or not isinstance(c.get("role"), str) \
                    or not isinstance(c.get("wcet_type", OWNER_PLACEHOLDER), str):
                raise bad(f"malformed component {c}")
            components.append((c["role"], c.get("wcet_type", OWNER_PLACEHOLDER)))
        edges = []
        for e in items("edges", dict):
            if not set(e) <= {"from", "to", "tokens"} or not isinstance(e.get("from"), str) \
                    or not isinstance(e.get("to"), str):
                raise bad(f"malformed edge {e}")
            edges.append((e["from"], e["to"], whole(e.get("tokens", 0), "edge tokens")))
        placement = []
        for pl in items("placement", dict):
            members = pl.get("members")
            if not set(pl) <= {"relation", "members", "for"} or pl.get("relation") not in RELATIONS \
                    or not isinstance(members, list) or not all(isinstance(m, str) for m in members):
                raise bad(f"malformed placement {pl}")
            placement.append(Placement(pl["relation"], tuple(members), pl.get("for")))
        output_from = rec.get("output_from", OWNER)
        if not isinstance(output_from, str):
            raise bad("'output_from' must be a role")
        roles = {OWNER, *(r for r, _ in components)}
        used = ({output_from} | {s for s, _, _ in edges} | {d for _, d, _ in edges}
                | set(items("input_fanout", str)) | {m for pl in placement for m in pl.members})
        if not used <= roles:
            raise bad(f"names roles {sorted(used - roles)} that it does not declare")
        def mode(m: object, what: str) -> dict[str, str]:
            if m is None:
                return {}
            if not isinstance(m, dict):
                raise bad(f"{what}: a mode is a mapping from roles to states")
            out: dict[str, str] = {}
            for role, state in m.items():
                if role not in roles:
                    raise bad(f"{what}: role {role!r} is not a role of the pattern")
                if state is True or state == ON:
                    out[role] = ON
                elif state is False or state == OFF:
                    out[role] = OFF
                elif isinstance(state, dict) and set(state) == {"wcet_type"} \
                        and isinstance(state["wcet_type"], str):
                    out[role] = state["wcet_type"]
                else:
                    raise bad(f"{what}: role {role!r} has state {state!r}, not on, off or "
                              f"{{wcet_type: K}}")
            return out

        def reactions(v: object, what: str) -> tuple[React, ...]:
            if not isinstance(v, list):
                raise bad(f"{what} must be a list")
            out = []
            for k, r in enumerate(v):
                where_r = f"{what}[{k}]"
                if not isinstance(r, dict) or not set(r) <= {"when_lost", "transition", "post",
                                                             "outcome"}:
                    raise bad(f"{where_r}: malformed reaction")
                lost = r.get("when_lost")
                if not isinstance(lost, list) or not lost or not all(x in roles for x in lost):
                    raise bad(f"{where_r}: 'when_lost' must be a non-empty list of roles")
                if r.get("outcome") not in OUTCOMES:
                    raise bad(f"{where_r}: outcome {r.get('outcome')!r}")
                transition = r.get("transition")
                out.append(React(frozenset(lost),
                                 None if transition is None else mode(transition, where_r),
                                 mode(r.get("post"), where_r), r["outcome"]))
            return tuple(out)

        failure_mode = rec.get("failure_mode")
        if failure_mode is not None and not isinstance(failure_mode, str):
            raise bad("'failure_mode' must be a string")
        moded = any(k in rec for k in ("detector", "variants", "reactions"))
        variants: dict[str, tuple[Mode, tuple[React, ...] | None]] = {}
        raw = rec.get("variants")
        if raw is None:
            variants[DEFAULT] = ({}, None)
        elif not isinstance(raw, dict) or not raw:
            raise bad("'variants' must be a non-empty mapping")
        else:
            for vid, v in raw.items():
                if not isinstance(vid, str) or not isinstance(v, dict) \
                        or not set(v) <= {"nominal", "reactions"}:
                    raise bad(f"malformed variant {vid!r}")
                variants[vid] = (mode(v.get("nominal"), f"variant {vid!r}"),
                                 reactions(v["reactions"], f"variant {vid!r} reactions")
                                 if "reactions" in v else None)
        patterns.append(Pattern(rec["id"], tuple(components), tuple(edges),
                                tuple(items("input_fanout", str)), output_from, tuple(placement),
                                frozenset(items("achieves_sil", int)),
                                frozenset(items("covers_faults", str)),
                                whole(rec.get("recurring_cost_units", 0), "recurring_cost_units"),
                                variants,
                                reactions(rec.get("reactions") or [], "reactions"), moded,
                                failure_mode))
    ids = [p.id for p in patterns]
    if not patterns or len(set(ids)) != len(ids):
        raise CheckInputError(path, "the catalogue needs at least one record and unique ids")
    return tuple(patterns)


_PROBLEM_KEYS = {"name", "applications", "platform", "wcet", "constraints", "safety",
                 "cost_model", "patterns"}


def read_problem(path: str | Path) -> Problem:
    """Read a problem file and every file it names; relative names are
    relative to the problem file."""
    path = str(path)
    try:
        spec = yaml.safe_load(Path(path).read_text())
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise CheckInputError(path, f"cannot be read as YAML ({e})") from None
    if not isinstance(spec, dict):
        raise CheckInputError(path, "a problem file is a mapping")
    unknown = sorted(set(spec) - _PROBLEM_KEYS)
    missing = sorted({"applications", "platform", "wcet"} - set(spec))
    if unknown or missing:
        raise CheckInputError(path, f"unknown keys {unknown}, missing keys {missing}")
    base = Path(path).parent

    def file(key: str, value: object) -> str:
        if not isinstance(value, str) or not value:
            raise CheckInputError(path, f"{key!r} must name a file")
        return str(base / value)

    names = spec["applications"]
    if not isinstance(names, list) or not names:
        raise CheckInputError(path, "'applications' must be a non-empty list of files")
    apps = tuple(read_app(file("applications", n)) for n in names)
    if len({a.name for a in apps}) != len(apps):
        raise CheckInputError(path, "two applications have the same name")
    name = spec.get("name", Path(path).stem)
    if not isinstance(name, str) or not name:
        raise CheckInputError(path, "'name' must be a string")
    bounds, mode_bounds, pst = (read_constraints(file("constraints", spec["constraints"]))
                                if "constraints" in spec else ({}, {}, {}))
    safety = read_safety(file("safety", spec["safety"])) if "safety" in spec else Safety()
    strangers = sorted(safety.described - {a.name for a in apps})
    if strangers:
        raise CheckInputError(str(base / spec["safety"]),
                              f"names applications {strangers}, which the problem does not have")
    for a in apps:
        missing = sorted(safety.outputs.get(a.name, frozenset()) - {x.name for x in a.actors})
        if missing:
            raise CheckInputError(str(base / spec["safety"]),
                                  f"application {a.name!r} has no actors {missing}")
    if all(a.name in safety.unrelated for a in apps):
        raise CheckInputError(str(base / spec["safety"]), "no application is safety-related")
    return Problem(
        mode_bounds=mode_bounds,
        pst=pst,
        name=name,
        apps=apps,
        platform=read_platform(file("platform", spec["platform"])),
        wcet=read_wcet(file("wcet", spec["wcet"])),
        bounds=bounds,
        safety=safety,
        costs=read_costs(file("cost_model", spec["cost_model"])) if "cost_model" in spec else None,
        catalogue=read_catalogue(file("patterns", spec["patterns"])) if "patterns" in spec else None)
