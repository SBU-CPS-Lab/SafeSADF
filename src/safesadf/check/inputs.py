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
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class CoreType:
    """``modes`` maps a mode to the price of a core in it."""
    model: str
    modes: Mapping[str, int]
    max_sil: int
    mem: int
    partitionable: bool
    partition_cost: int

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
    name: str
    slots: tuple[Slot, ...]
    cards: tuple[int, ...]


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
class Safety:
    fault_model: str = "random_hw"
    profile: str | None = None
    promotion: bool = True
    default_sil: int = 0
    sil: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sil", MappingProxyType(dict(self.sil)))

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


@dataclass(frozen=True)
class Pattern:
    """A catalogue record, as far as the checks need it. ``components``
    holds (role, wcet_type) in record order; ``edges`` (from, to, tokens)."""
    id: str
    components: tuple[tuple[str, str], ...]
    edges: tuple[tuple[str, str, int], ...]
    fanout: tuple[str, ...]
    output_from: str
    placement: tuple[Placement, ...]
    sils: frozenset[int]
    faults: frozenset[str]
    recurring: int

    @property
    def roles(self) -> tuple[str, ...]:
        return (OWNER, *(r for r, _ in self.components))


@dataclass(frozen=True)
class Problem:
    """A problem as the checker reads it. ``bounds`` holds the period bound
    of every constrained application; ``costs`` and ``catalogue`` are
    ``None`` when the problem file names no such file."""
    name: str
    apps: tuple[App, ...]
    platform: Platform
    wcet: Wcet
    bounds: Mapping[str, int]
    safety: Safety
    costs: CostModel | None
    catalogue: tuple[Pattern, ...] | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "bounds", MappingProxyType(dict(self.bounds)))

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
def read_app(path: str) -> App:
    x = _Xml(path, "sdf3")
    kind = x.root.get("type")
    if kind is not None and kind != "sdf":
        raise CheckInputError(path, f"type={kind!r}: only SDF graphs are read")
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
                                x.int(c, "initialTokens", 0, low=0)))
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
                      x.bool(p, "partitionable", False), x.int(p, "partition_cost", 0, low=0))
        if seen.setdefault(ct.model, ct) != ct:
            raise x.fail(p, "this model was declared before with other attributes")
        return ct

    slots: list[Slot] = []
    cards: list[int] = []
    if x.root.find("fcr_template") is not None:
        for t in x.root.findall("fcr_template"):
            content = [(core(p), x.int(p, "count", 1, low=1)) for p in t.findall("processor")]
            price = x.int(t, "monetary", 0, low=0)
            for _ in range(x.int(t, "max_instances", 1, low=1)):
                cards.append(price)
                for ct, count in content:
                    for _ in range(count):
                        slots.append(Slot(len(slots), ct, len(cards) - 1))
    else:
        for p in x.root.findall("processor"):
            ct = core(p)
            for _ in range(x.int(p, "number", 1, low=1)):
                cards.append(0)
                slots.append(Slot(len(slots), ct, len(cards) - 1))
    if not slots:
        raise CheckInputError(path, "the platform has no core")
    return Platform(x.root.get("name", "platform"), tuple(slots), tuple(cards))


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
    x = _Xml(path, "designConstraints")
    bounds: dict[str, int] = {}
    named: set[str] = set()
    for c in x.root.findall("constraint"):
        app = x.text(c, "app_name")
        if app in named:
            raise x.fail(c, "a second constraint for this application")
        named.add(app)
        period = x.int(c, "period", -1, low=-1)
        if period > 0:
            bounds[app] = period
        elif period == 0:
            raise x.fail(c, "period 0")
    return bounds


def read_safety(path: str) -> Safety:
    x = _Xml(path, "safety")
    fault_model = x.text(x.root, "fault_model", "random_hw")
    if fault_model not in FAULT_MODELS:
        raise x.fail(x.root, f"unknown fault model {fault_model!r}")
    default = x.root.find("default")
    sil: dict[str, int] = {}
    for a in x.root.findall("actor"):
        name = x.text(a, "name")
        if name in sil:
            raise x.fail(a, "a second SIL for this actor")
        sil[name] = x.int(a, "sil", low=0, high=4)
    return Safety(fault_model, x.root.get("cost_profile"), x.bool(x.root, "allow_promotion", True),
                  x.int(default, "sil", 0, 0, 4) if default is not None else 0, sil)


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
                "sdf_compatible", "source", "description"}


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
        patterns.append(Pattern(rec["id"], tuple(components), tuple(edges),
                                tuple(items("input_fanout", str)), output_from, tuple(placement),
                                frozenset(items("achieves_sil", int)),
                                frozenset(items("covers_faults", str)),
                                whole(rec.get("recurring_cost_units", 0), "recurring_cost_units")))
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
    return Problem(
        name=name,
        apps=apps,
        platform=read_platform(file("platform", spec["platform"])),
        wcet=read_wcet(file("wcet", spec["wcet"])),
        bounds=read_bounds(file("constraints", spec["constraints"])) if "constraints" in spec else {},
        safety=read_safety(file("safety", spec["safety"])) if "safety" in spec else Safety(),
        costs=read_costs(file("cost_model", spec["cost_model"])) if "cost_model" in spec else None,
        catalogue=read_catalogue(file("patterns", spec["patterns"])) if "patterns" in spec else None)
