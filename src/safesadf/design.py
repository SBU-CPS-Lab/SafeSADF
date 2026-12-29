"""The explicit design: what the search decides and the checker re-validates.

A design records the decisions only (docs/design.md#design):

* per actor, the pattern that protects it and the pattern's variant;
* per core slot in use, its operating mode, the SIL it is provisioned to, and
  whether it runs certified partitioning;
* per health scenario, the static order of the nodes on every core slot used
  in that scenario. The binding of a node is the slot whose order holds it;
* the core slot of every *idle* node, one that fires in no health scenario
  (docs/design.md#idle-nodes), such as a cold spare whose takeover the loss
  reactions never reach. No order holds it, but it is developed, stored and
  placed like the others.

Everything that follows from these decisions is left out and recomputed by
whoever needs it: the binding as a map, the cards (fault containment regions)
to buy, the SIL each node is implemented at, execution times, and the
scenario state machine, which is the fault hypothesis and not a decision. A
stored copy of a derived quantity could disagree with its source.

Names. An actor or a node is named ``<application>.<node>``: the node is an
actor's firing copy (``actor`` or ``actor__k``) or a component that a pattern
adds. Node names never contain ``.``, so the name splits at its last ``.``.
Core slots are indices into the platform's expanded slot list
(``Problem.platform.slots``).

The JSON form (docs/inputs.md#design-file) is the interface between search and
checker; it carries a format name and a version. This module validates the
structure of a design. Whether it fits a problem (actors, slots, modes, SILs,
placement relations) is checked by the decoder and by the independent
checker, which reads the JSON with its own parser.

Two types that the decoder and the evaluator share live here as well:
:class:`DesignMismatch`, raised for a design that does not fit its problem,
and :class:`Violation`, a constraint that a design breaks.

This module imports nothing from the rest of the package.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

FORMAT = "safesadf-design"
FORMAT_VERSION = 1
DEFAULT_VARIANT = "default"
MAX_SIL = 4

_SCENARIO_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_REQUIRED_TOP_KEYS = ("format", "version", "patterns", "cores", "scenarios")
_OPTIONAL_TOP_KEYS = ("problem", "idle")


class DesignError(ValueError):
    """A design, or a design file, that breaks a structural rule."""


class DesignMismatch(ValueError):
    """A design that does not fit the problem it is decoded for or evaluated
    against: a slot or mode that does not exist, a forbidden binding, a SIL
    the core cannot carry. Such a design is malformed, not merely infeasible."""


@dataclass(frozen=True)
class Violation:
    """A constraint a design breaks, and by how much.

    The evaluator reports ``period`` (``subject`` is an application) and
    ``memory`` (``subject`` is ``slot <n>``), with the amount by which the
    bound is exceeded; the per-mode timing reports ``period`` for the nominal
    scenario and ``mode_period`` (``subject`` is ``<application> in
    <scenario>``) for the others (docs/design.md#per-mode-timing). The decoder reports ``placement``, ``promotion`` and
    ``wcet`` (``subject`` is a node, or ``<node> on loss of <unit>`` for its
    recovery slot) when it had to bind a node against one of its rules
    (docs/design.md#violations-of-the-decoder).
    """
    kind: str
    subject: str
    amount: float


def split_node(name: str) -> tuple[str, str]:
    """``(application, node)`` of a qualified node or actor name."""
    if not isinstance(name, str):
        raise DesignError(f"node name {name!r} is not a string")
    app, dot, node = name.rpartition(".")
    if not dot or not app or not node or any(ch.isspace() for ch in name):
        raise DesignError(f"node name {name!r} must have the form '<application>.<node>' "
                          f"without spaces")
    return app, node


def _is_int(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _text(what: str, x: object) -> str:
    if not isinstance(x, str) or not x or x != x.strip():
        raise DesignError(f"{what} must be a non-empty string without surrounding spaces, "
                          f"got {x!r}")
    return x


def _slot(what: str, x: object) -> int:
    if not _is_int(x) or x < 0:
        raise DesignError(f"{what}: a slot is a non-negative integer, got {x!r}")
    return x


@dataclass(frozen=True)
class PatternChoice:
    """The pattern that protects an actor, and its variant.

    An actor without protection has the pattern ``none``. A catalogue record
    without variants has one, named ``default``.
    """
    pattern: str
    variant: str = DEFAULT_VARIANT

    def __post_init__(self) -> None:
        _text("pattern", self.pattern)
        _text("variant", self.variant)


@dataclass(frozen=True)
class CoreConfig:
    """The configuration of a core slot in use.

    ``mode`` is an operating mode of the slot's core type; ``sil`` the SIL the
    core is provisioned to; ``partitioned`` whether it runs certified
    partitioning, so that nodes of different SILs may share it without
    promotion.
    """
    mode: str
    sil: int
    partitioned: bool = False

    def __post_init__(self) -> None:
        _text("mode", self.mode)
        if not _is_int(self.sil) or not 0 <= self.sil <= MAX_SIL:
            raise DesignError(f"sil must be an integer from 0 to {MAX_SIL}, got {self.sil!r}")
        if not isinstance(self.partitioned, bool):
            raise DesignError(f"partitioned must be true or false, got {self.partitioned!r}")


@dataclass(frozen=True)
class Design:
    """An explicit design (see the module docstring).

    ``patterns`` maps every actor to its :class:`PatternChoice`; ``cores``
    maps every slot in use to its :class:`CoreConfig`; ``scenarios`` maps
    every health scenario to the static order of each slot it uses. ``problem``
    names the problem the design was made for. ``idle`` maps a slot to the
    nodes bound to it that fire in no scenario; they are kept sorted, since
    their order means nothing.
    """
    patterns: Mapping[str, PatternChoice]
    cores: Mapping[int, CoreConfig]
    scenarios: Mapping[str, Mapping[int, Sequence[str]]]
    problem: str | None = None
    idle: Mapping[int, Sequence[str]] = field(default_factory=dict)
    _bindings: Mapping[str, Mapping[str, int]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        set_ = object.__setattr__
        set_(self, "patterns", MappingProxyType(dict(self.patterns)))
        set_(self, "cores", MappingProxyType(dict(self.cores)))
        set_(self, "scenarios", MappingProxyType({
            name: MappingProxyType({slot: tuple(order) for slot, order in orders.items()})
            for name, orders in dict(self.scenarios).items()}))
        set_(self, "idle", MappingProxyType(
            {slot: tuple(sorted(nodes)) for slot, nodes in dict(self.idle).items()}))
        set_(self, "_bindings", MappingProxyType(self._validate()))

    # ---- validation ------------------------------------------------------
    def _validate(self) -> dict[str, Mapping[str, int]]:
        if self.problem is not None:
            _text("problem", self.problem)
        if not self.patterns:
            raise DesignError("a design needs a pattern choice for at least one actor")
        apps: set[str] = set()
        for actor, choice in self.patterns.items():
            apps.add(split_node(actor)[0])
            if not isinstance(choice, PatternChoice):
                raise DesignError(f"patterns[{actor!r}] is not a PatternChoice")
        for slot, config in self.cores.items():
            _slot(f"cores[{slot!r}]", slot)
            if not isinstance(config, CoreConfig):
                raise DesignError(f"cores[{slot!r}] is not a CoreConfig")
        if not self.scenarios:
            raise DesignError("a design needs at least one health scenario")

        bindings: dict[str, Mapping[str, int]] = {}
        used: set[int] = set()
        for name, orders in self.scenarios.items():
            if not isinstance(name, str) or not _SCENARIO_NAME.match(name):
                raise DesignError(f"scenario name {name!r}: use letters, digits and '_', "
                                  f"not starting with a digit")
            if not orders:
                raise DesignError(f"scenario {name!r} binds no node")
            binding: dict[str, int] = {}
            for slot, order in orders.items():
                where = f"scenario {name!r}, slot {slot!r}"
                _slot(where, slot)
                if slot not in self.cores:
                    raise DesignError(f"{where}: the slot has no entry in cores")
                if not order:
                    raise DesignError(f"{where}: empty static order; leave the slot out")
                for node in order:
                    app = split_node(node)[0]
                    if app not in apps:
                        raise DesignError(f"{where}: node {node!r} belongs to application "
                                          f"{app!r}, which has no actor in patterns")
                    if node in binding:
                        raise DesignError(f"{where}: node {node!r} is already bound to "
                                          f"slot {binding[node]}; a node is bound once per "
                                          f"scenario")
                    binding[node] = slot
                used.add(slot)
            bindings[name] = MappingProxyType(binding)
        idle: dict[str, int] = {}
        for slot, nodes in self.idle.items():
            where = f"idle, slot {slot!r}"
            _slot(where, slot)
            if slot not in self.cores:
                raise DesignError(f"{where}: the slot has no entry in cores")
            if not nodes:
                raise DesignError(f"{where}: no node; leave the slot out")
            for node in nodes:
                app = split_node(node)[0]
                if app not in apps:
                    raise DesignError(f"{where}: node {node!r} belongs to application {app!r}, "
                                      f"which has no actor in patterns")
                if node in idle:
                    raise DesignError(f"{where}: node {node!r} is already bound to slot "
                                      f"{idle[node]}")
                fires = [name for name, b in bindings.items() if node in b]
                if fires:
                    raise DesignError(f"{where}: node {node!r} is in a static order of scenario "
                                      f"{fires[0]!r}, so it is not idle")
                idle[node] = slot
            used.add(slot)
        unused = sorted(set(self.cores) - used)
        if unused:
            raise DesignError(f"cores lists slots {unused}, which no scenario uses; a design "
                              f"configures only the cores it binds nodes to")
        return bindings

    # ---- derived quantities ---------------------------------------------
    def binding(self, scenario: str) -> Mapping[str, int]:
        """The slot of every node bound in ``scenario``."""
        try:
            return self._bindings[scenario]
        except KeyError:
            raise KeyError(f"the design has no scenario {scenario!r}; it has "
                           f"{sorted(self.scenarios)}") from None

    @property
    def idle_binding(self) -> dict[str, int]:
        """The slot of every idle node."""
        return {node: slot for slot, nodes in self.idle.items() for node in nodes}

    def used_slots(self) -> frozenset[int]:
        """The slots that hold a node: the cores to buy."""
        return frozenset(self.cores)

    # ---- JSON ------------------------------------------------------------
    def to_dict(self) -> dict:
        """The JSON document as plain data, in canonical order."""
        doc: dict = {"format": FORMAT, "version": FORMAT_VERSION}
        if self.problem is not None:
            doc["problem"] = self.problem
        doc["patterns"] = {a: {"pattern": c.pattern, "variant": c.variant}
                           for a, c in sorted(self.patterns.items())}
        doc["cores"] = [{"slot": s, "mode": c.mode, "sil": c.sil, "partitioned": c.partitioned}
                        for s, c in sorted(self.cores.items())]
        doc["scenarios"] = {name: [{"slot": s, "order": list(order)}
                                   for s, order in sorted(orders.items())]
                            for name, orders in sorted(self.scenarios.items())}
        if self.idle:
            doc["idle"] = [{"slot": s, "nodes": list(nodes)}
                           for s, nodes in sorted(self.idle.items())]
        return doc

    def to_json(self) -> str:
        """The canonical JSON text: the same design always gives the same text."""
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, doc: object) -> Design:
        return _from_dict(doc)

    @classmethod
    def from_json(cls, text: str) -> Design:
        try:
            doc = json.loads(text, object_pairs_hook=_no_duplicate_keys)
        except json.JSONDecodeError as e:
            raise DesignError(f"not valid JSON: {e}") from None
        return _from_dict(doc)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_json())

    @classmethod
    def load(cls, path: str | Path) -> Design:
        try:
            text = Path(path).read_text()
        except OSError as e:
            raise DesignError(f"{path}: cannot be read ({e})") from None
        try:
            return cls.from_json(text)
        except DesignError as e:
            raise DesignError(f"{path}: {e}") from None


# --------------------------------------------------------------------------
# Reading the JSON form strictly
# --------------------------------------------------------------------------
def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    doc: dict = {}
    for key, value in pairs:
        if key in doc:
            raise DesignError(f"key {key!r} appears twice in one object")
        doc[key] = value
    return doc


def _object(where: str, x: object, required: Sequence[str], optional: Sequence[str] = ()) -> dict:
    if not isinstance(x, dict):
        raise DesignError(f"{where} must be an object")
    unknown = sorted(set(x) - set(required) - set(optional))
    if unknown:
        raise DesignError(f"{where}: unknown key {unknown[0]!r}; the keys are "
                          f"{list(required) + list(optional)}")
    missing = [k for k in required if k not in x]
    if missing:
        raise DesignError(f"{where}: missing key {missing[0]!r}")
    return x


def _list(where: str, x: object) -> list:
    if not isinstance(x, list):
        raise DesignError(f"{where} must be a list")
    return x


def _from_dict(doc: object) -> Design:
    doc = _object("the design", doc, _REQUIRED_TOP_KEYS, _OPTIONAL_TOP_KEYS)
    if doc["format"] != FORMAT:
        raise DesignError(f"format {doc['format']!r} is not {FORMAT!r}")
    if not _is_int(doc["version"]) or doc["version"] != FORMAT_VERSION:
        raise DesignError(f"version {doc['version']!r} is not supported; this reader "
                          f"reads version {FORMAT_VERSION}")
    if "problem" in doc:
        _text("problem", doc["problem"])

    patterns_doc = doc["patterns"]
    if not isinstance(patterns_doc, dict):
        raise DesignError("patterns must be an object mapping actors to pattern choices")
    patterns = {}
    for actor, c in patterns_doc.items():
        c = _object(f"patterns[{actor!r}]", c, ("pattern", "variant"))
        try:
            patterns[actor] = PatternChoice(c["pattern"], c["variant"])
        except DesignError as e:
            raise DesignError(f"patterns[{actor!r}]: {e}") from None

    cores: dict[int, CoreConfig] = {}
    for i, c in enumerate(_list("cores", doc["cores"])):
        c = _object(f"cores[{i}]", c, ("slot", "mode", "sil", "partitioned"))
        slot = _slot(f"cores[{i}]", c["slot"])
        if slot in cores:
            raise DesignError(f"cores[{i}]: slot {slot} is listed twice")
        try:
            cores[slot] = CoreConfig(c["mode"], c["sil"], c["partitioned"])
        except DesignError as e:
            raise DesignError(f"cores[{i}] (slot {slot}): {e}") from None

    scenarios_doc = doc["scenarios"]
    if not isinstance(scenarios_doc, dict):
        raise DesignError("scenarios must be an object mapping scenario names to orders")
    scenarios: dict[str, dict[int, list[str]]] = {}
    for name, entries in scenarios_doc.items():
        orders: dict[int, list[str]] = {}
        for i, entry in enumerate(_list(f"scenarios[{name!r}]", entries)):
            where = f"scenarios[{name!r}][{i}]"
            entry = _object(where, entry, ("slot", "order"))
            slot = _slot(where, entry["slot"])
            if slot in orders:
                raise DesignError(f"{where}: slot {slot} has a second order")
            orders[slot] = _list(f"{where}.order", entry["order"])
        scenarios[name] = orders

    idle: dict[int, list[str]] = {}
    for i, entry in enumerate(_list("idle", doc.get("idle", []))):
        where = f"idle[{i}]"
        entry = _object(where, entry, ("slot", "nodes"))
        slot = _slot(where, entry["slot"])
        if slot in idle:
            raise DesignError(f"{where}: slot {slot} is listed twice")
        idle[slot] = _list(f"{where}.nodes", entry["nodes"])
        for node in idle[slot]:
            split_node(node)

    return Design(patterns, cores, scenarios, problem=doc.get("problem"), idle=idle)
