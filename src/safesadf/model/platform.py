"""Platforms: the catalogue of fault containment region (FCR) templates and
the flat list of candidate core slots that it expands to.

Derived from SafeDSE (``tools/platform.py``, BSD-3-Clause, see NOTICE). The
designer declares FCR *templates* - things one physically buys, whose cores
share power, clock and substrate and therefore fail together - with a bound on
how many of each may be instantiated. Reading expands them into a flat tuple
of candidate core slots; the search decides which cards to buy and which
cores to populate. Not carried over: the symmetry classes of the slots, which
serve the constraint-programming model of SafeDSE.

Two dialects are read (docs/inputs.md#reused-and-added):

``<fcr_template name max_instances monetary><processor model count max_sil mem .../>``
    the SafeDSE form;
``<processor model number><mode .../></processor>``
    the flat DeSyDe form. It has no notion of fault containment, so every
    processor becomes its own single-core FCR: the conservative reading, which
    never asserts an independence that the input did not claim
    (docs/design.md#platform-and-fault-containment).

SafeSADF adds an optional ``failure_rate`` (dangerous failures per hour) to
``<fcr_template>``, the rate of one card, and to ``<processor>``, the rate of
one core; the risk figure takes the rate of its fault unit from them
(docs/design.md#risk-figure). In the flat dialect a processor's rate is also
the rate of its single-core FCR.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from ._xml import Reader
from .errors import InputError

MAX_SIL = 4


@dataclass(frozen=True)
class Mode:
    """An operating mode of a core type: execution-time factor (``cycle``,
    used to scale nominal times), power, area and price per core."""
    name: str
    cycle: float = 1.0
    dyn_power: int = 0
    area: int = 0
    monetary: int = 0


@dataclass(frozen=True)
class CoreType:
    """A kind of core. ``max_sil`` is the highest SIL a core of this type can
    be certified to; ``partition_cost`` is the price per core of certified
    partitioning when the type is ``partitionable``. ``failure_rate`` is the
    rate of dangerous failures of one core per hour, ``None`` when the
    platform states none."""
    model: str
    modes: tuple[Mode, ...]
    max_sil: int = MAX_SIL
    mem: int = 0
    partitionable: bool = False
    partition_cost: int = 0
    failure_rate: float | None = None
    coverage: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "modes", tuple(self.modes))
        if not self.modes:
            raise InputError(f"core type {self.model!r} has no mode")
        if len({m.name for m in self.modes}) != len(self.modes):
            raise InputError(f"core type {self.model!r} has two modes with the same name")
        if not 0 <= self.max_sil <= MAX_SIL:
            raise InputError(f"core type {self.model!r}: max_sil must be 0 to {MAX_SIL}")
        for m in self.modes:
            if m.cycle <= 0:
                raise InputError(f"core type {self.model!r}: mode {m.name!r} has cycle factor "
                                 f"{m.cycle}, which must be positive")
        _check_rate(f"core type {self.model!r}", self.failure_rate, self.coverage)

    def mode(self, name: str) -> Mode:
        for m in self.modes:
            if m.name == name:
                return m
        raise KeyError(f"core type {self.model!r} has no mode {name!r}")


@dataclass(frozen=True)
class FcrTemplate:
    """A card: up to ``max_instances`` of it may be bought at ``monetary``
    each; one card holds ``cores`` = ((core type, count), ...).
    ``failure_rate`` is the rate of dangerous failures of one card per hour,
    ``None`` when the platform states none; ``coverage`` the probability that
    such a failure is detected, ``None`` when the card has no coverage of its
    own."""
    name: str
    max_instances: int
    monetary: int
    cores: tuple[tuple[CoreType, int], ...]
    failure_rate: float | None = None
    coverage: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "cores", tuple(self.cores))
        _check_rate(f"card {self.name!r}", self.failure_rate, self.coverage)


@dataclass(frozen=True)
class Fcr:
    """One candidate card (a fault containment region) of the expanded platform."""
    index: int
    name: str
    template: str
    monetary: int


@dataclass(frozen=True)
class Slot:
    """One candidate core of the expanded platform: ``fcr`` is the index of its
    card, ``within`` its position inside the card."""
    index: int
    core_type: CoreType
    fcr: int
    within: int


@dataclass(frozen=True)
class Bus:
    """Parameters of a TDMA bus. Read and not yet used: communication is
    ideal (docs/design.md#known-limitations)."""
    tdma_slots: int
    flit_size: int = 32
    cycle_length: int = 1


@dataclass(frozen=True)
class Platform:
    name: str
    templates: tuple[FcrTemplate, ...]
    fcrs: tuple[Fcr, ...]
    slots: tuple[Slot, ...]
    core_types: tuple[CoreType, ...]
    bus: Bus | None = None

    def core_type(self, model: str) -> CoreType:
        for t in self.core_types:
            if t.model == model:
                return t
        raise KeyError(f"platform {self.name!r} has no core type {model!r}")

    def slots_of(self, fcr: int) -> tuple[Slot, ...]:
        return tuple(s for s in self.slots if s.fcr == fcr)

    def template(self, name: str) -> FcrTemplate:
        for t in self.templates:
            if t.name == name:
                return t
        raise KeyError(f"platform {self.name!r} has no card template {name!r}")


def parse_platform(path: str | Path) -> Platform:
    r = Reader(str(path), "platform")
    types: dict[str, CoreType] = {}
    try:
        if r.root.find("fcr_template") is not None:
            platform = _expand(r.root.get("name", "platform"), _read_templates(r, types),
                               types, _read_bus(r))
        elif r.root.find("processor") is not None:
            platform = _expand_flat(r, types)
        else:
            raise r.error(r.root, "defines neither <fcr_template> nor <processor> elements")
    except InputError as e:
        raise e.located(r.path) from None
    return platform


def _core_type(r: Reader, p: ET.Element, types: dict[str, CoreType]) -> CoreType:
    """The core type of a ``<processor>``; a model that appears again must be
    declared identically."""
    model = r.text(p, "model")
    modes = tuple(
        Mode(r.text(m, "name"), r.number(m, "cycle", 1.0, minimum=0.0),
             r.integer(m, "dynPower", 0, minimum=0), r.integer(m, "area", 0, minimum=0),
             r.integer(m, "monetary", 0, minimum=0))
        for m in p.findall("mode")) or (Mode("default"),)
    # SafeDSE puts the memory on the <processor>, DeSyDe on each <mode>; the
    # largest value of the modes stands for the type.
    mem = r.integer(p, "mem", 0, minimum=0) or max(
        (r.integer(m, "mem", 0, minimum=0) for m in p.findall("mode")), default=0)
    try:
        ct = CoreType(
            model, modes,
            # An undeclared max_sil means that the description says nothing
            # about certifiability, not that the core is uncertifiable; a
            # default of 0 would make every SIL requirement unsatisfiable on
            # a platform in the DeSyDe dialect, which has no such attribute.
            max_sil=r.integer(p, "max_sil", MAX_SIL, minimum=0, maximum=MAX_SIL),
            mem=mem,
            partitionable=r.boolean(p, "partitionable", False),
            partition_cost=r.integer(p, "partition_cost", 0, minimum=0),
            failure_rate=_rate(r, p), coverage=_coverage(r, p))
    except InputError as e:
        raise e.located(r.path, f"<processor model={model!r}>") from None
    known = types.setdefault(model, ct)
    if known != ct:
        raise r.error(p, "this core model was declared before with other attributes or modes; "
                         "a model must be declared identically everywhere")
    return known


def _read_templates(r: Reader, types: dict[str, CoreType]) -> list[FcrTemplate]:
    templates = []
    for t in r.root.findall("fcr_template"):
        cores = tuple((_core_type(r, p, types), r.integer(p, "count", 1, minimum=1))
                      for p in t.findall("processor"))
        if not cores:
            raise r.error(t, "holds no <processor>")
        templates.append(FcrTemplate(r.text(t, "name"), r.integer(t, "max_instances", 1, minimum=1),
                                     r.integer(t, "monetary", 0, minimum=0), cores, _rate(r, t),
                                     _coverage(r, t)))
    names = [t.name for t in templates]
    if len(set(names)) != len(names):
        raise InputError("two <fcr_template> elements have the same name")
    return templates


def _read_bus(r: Reader) -> Bus | None:
    bus = r.root.find(".//TDMA_bus")
    if bus is None:
        return None
    mode = bus.find("mode")
    return Bus(r.integer(bus, "tdma_slots", 0, minimum=0), r.integer(bus, "flitSize", 32, minimum=1),
               r.integer(mode, "cycleLength", 1, minimum=1) if mode is not None else 1)


def _expand(name: str, templates: list[FcrTemplate], types: dict[str, CoreType],
            bus: Bus | None) -> Platform:
    """Instantiate every template ``max_instances`` times: one FCR per card
    and one slot per core."""
    fcrs: list[Fcr] = []
    slots: list[Slot] = []
    for t in templates:
        for instance in range(t.max_instances):
            fcr = Fcr(len(fcrs), f"{t.name}#{instance}", t.name, t.monetary)
            fcrs.append(fcr)
            within = 0
            for core_type, count in t.cores:
                for _ in range(count):
                    slots.append(Slot(len(slots), core_type, fcr.index, within))
                    within += 1
    return Platform(name, tuple(templates), tuple(fcrs), tuple(slots), tuple(types.values()), bus)


def _expand_flat(r: Reader, types: dict[str, CoreType]) -> Platform:
    """The DeSyDe dialect: a flat list of processors, one single-core FCR each,
    no card price (the price is the per-mode ``monetary`` of the core)."""
    fcrs: list[Fcr] = []
    slots: list[Slot] = []
    for p in r.root.findall("processor"):
        core_type = _core_type(r, p, types)
        for _ in range(r.integer(p, "number", 1, minimum=1)):
            fcr = Fcr(len(fcrs), f"{core_type.model}#{len(fcrs)}", core_type.model, 0)
            fcrs.append(fcr)
            slots.append(Slot(len(slots), core_type, fcr.index, 0))
    templates = tuple(
        FcrTemplate(model, sum(1 for s in slots if s.core_type is ct), 0, ((ct, 1),),
                    ct.failure_rate, ct.coverage)
        for model, ct in types.items())
    return Platform(r.root.get("name", "platform"), templates, tuple(fcrs), tuple(slots),
                    tuple(types.values()), _read_bus(r))


def _rate(r: Reader, el: ET.Element) -> float | None:
    """The optional ``failure_rate`` of an element: dangerous failures per hour."""
    if "failure_rate" not in el.attrib:
        return None
    return r.number(el, "failure_rate", minimum=0.0)


def _coverage(r: Reader, el: ET.Element) -> float | None:
    """The optional ``coverage`` of an element: the probability that its
    failure is detected."""
    return r.number(el, "coverage", None, minimum=0.0, maximum=1.0)


def _check_rate(what: str, rate: float | None, coverage: float | None) -> None:
    if rate is not None and not (0 <= rate < float("inf")):
        raise InputError(f"{what}: failure rate {rate} must be a finite number of at least 0 "
                         f"per hour")
    if coverage is not None and not 0 <= coverage <= 1:
        raise InputError(f"{what}: coverage {coverage} must lie between 0 and 1")
