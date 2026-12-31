"""The checker's own readers of the design file and the evaluation file.

Both are JSON (docs/inputs.md#design-file, docs/inputs.md#evaluation-file).
Reading is strict about form: unknown, missing and duplicate keys, a wrong
format name or version, booleans in place of numbers and the reverse are
errors. The structural rules of a design (a node bound once, every core entry
used, ...) are not reading errors: they are checked and recorded by the
checker, so that a broken design gets a record that says what is wrong.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

DESIGN_FORMAT = "safesadf-design"
EVALUATION_FORMAT = "safesadf-evaluation"
VERSION = 1
COST_TERMS = ("hardware", "development", "partitioning", "patterns", "promotion", "total")


class FileFormatError(ValueError):
    """A design or evaluation file that cannot be read."""


@dataclass(frozen=True)
class CoreChoice:
    mode: str
    sil: int
    partitioned: bool


@dataclass(frozen=True)
class DesignFile:
    """``patterns`` maps ``app.actor`` to (pattern, variant); ``scenarios``
    maps a health scenario to its (slot, order) entries in file order;
    ``idle`` holds the (slot, nodes) entries of the nodes that the file says
    fire in no scenario."""
    problem: str | None
    patterns: Mapping[str, tuple[str, str]]
    cores: Mapping[int, CoreChoice]
    scenarios: Mapping[str, tuple[tuple[int, tuple[str, ...]], ...]]
    idle: tuple[tuple[int, tuple[str, ...]], ...] = ()

    def __post_init__(self) -> None:
        for name in ("patterns", "cores", "scenarios"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))


@dataclass(frozen=True)
class RiskFigures:
    """The risk figure that the tool reports: the design's PFH, the mission
    time, and per application its PFH and the probabilities of ``unsafe``
    and ``safe`` at the mission time. ``service`` holds the service measure
    of the applications for which the file states one, ``unrelated`` the
    applications that it leaves out of the design's PFH."""
    pfh: float
    mission_time: float
    applications: Mapping[str, Mapping[str, float]]
    service: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    unrelated: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "applications", MappingProxyType(
            {a: MappingProxyType(dict(x)) for a, x in self.applications.items()}))
        object.__setattr__(self, "service", MappingProxyType(
            {a: MappingProxyType(dict(x)) for a, x in self.service.items()}))


@dataclass(frozen=True)
class EvaluationFile:
    """Figures that the tool reports for a design: ``period`` per
    application, the cost terms, ``memory`` per slot as (used, capacity),
    the execution time of every node per health scenario, and optionally the
    periods per mode, the latencies, the reference period of each
    application's latencies and the risk figure."""
    problem: str | None
    period: Mapping[str, float]
    costs: Mapping[str, int] | None
    memory: Mapping[int, tuple[int, int]]
    exec_time: Mapping[str, Mapping[str, int]]
    mode_periods: Mapping[str, Mapping[str, float]] | None = None
    latency: Mapping[str, Mapping[str, float]] | None = None
    risk: RiskFigures | None = None
    latency_reference: Mapping[str, float] | None = None

    def __post_init__(self) -> None:
        for name in ("period", "costs", "memory", "exec_time", "mode_periods", "latency",
                     "latency_reference"):
            if getattr(self, name) is not None:
                object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))


def _pairs(pairs: list[tuple[str, object]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise FileFormatError(f"key {k!r} appears twice in one object")
        out[k] = v
    return out


def _load(path: str | Path) -> object:
    try:
        return json.loads(Path(path).read_text(), object_pairs_hook=_pairs)
    except OSError as e:
        raise FileFormatError(f"cannot be read ({e})") from None
    except json.JSONDecodeError as e:
        raise FileFormatError(f"not valid JSON ({e})") from None


def _obj(where: str, x: object, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict:
    if not isinstance(x, dict):
        raise FileFormatError(f"{where} must be an object")
    extra = sorted(set(x) - set(required) - set(optional))
    if extra:
        raise FileFormatError(f"{where}: unknown key {extra[0]!r}")
    missing = [k for k in required if k not in x]
    if missing:
        raise FileFormatError(f"{where}: missing key {missing[0]!r}")
    return x


def _int(where: str, x: object, low: int = 0, high: int | None = None) -> int:
    if not isinstance(x, int) or isinstance(x, bool) or x < low or (high is not None and x > high):
        raise FileFormatError(f"{where}: {x!r} is not an integer from {low}"
                              + (f" to {high}" if high is not None else ""))
    return x


def _num(where: str, x: object, positive: bool = False, high: float | None = None) -> float:
    if not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or x < 0 \
            or (positive and x == 0) or (high is not None and x > high):
        raise FileFormatError(f"{where}: {x!r} is not a finite number "
                              + ("> 0" if positive else ">= 0")
                              + (f" and <= {high}" if high is not None else ""))
    return float(x)


def _str(where: str, x: object) -> str:
    if not isinstance(x, str) or not x or x != x.strip():
        raise FileFormatError(f"{where}: {x!r} is not a non-empty string")
    return x


def _head(doc: object, fmt: str, keys: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict:
    doc = _obj("the file", doc, ("format", "version", *keys), ("problem", *optional))
    if doc["format"] != fmt:
        raise FileFormatError(f"format {doc['format']!r} is not {fmt!r}")
    if not isinstance(doc["version"], int) or isinstance(doc["version"], bool) \
            or doc["version"] != VERSION:
        raise FileFormatError(f"version {doc['version']!r} is not {VERSION}")
    if "problem" in doc:
        _str("problem", doc["problem"])
    return doc


def read_design(path: str | Path) -> DesignFile:
    doc = _head(_load(path), DESIGN_FORMAT, ("patterns", "cores", "scenarios"), ("idle",))
    if not isinstance(doc["patterns"], dict):
        raise FileFormatError("patterns must be an object")
    patterns = {}
    for actor, c in doc["patterns"].items():
        c = _obj(f"patterns[{actor!r}]", c, ("pattern", "variant"))
        patterns[actor] = (_str(f"patterns[{actor!r}].pattern", c["pattern"]),
                           _str(f"patterns[{actor!r}].variant", c["variant"]))
    if not isinstance(doc["cores"], list):
        raise FileFormatError("cores must be a list")
    cores: dict[int, CoreChoice] = {}
    for i, c in enumerate(doc["cores"]):
        where = f"cores[{i}]"
        c = _obj(where, c, ("slot", "mode", "sil", "partitioned"))
        slot = _int(f"{where}.slot", c["slot"])
        if slot in cores:
            raise FileFormatError(f"{where}: slot {slot} is listed twice")
        if not isinstance(c["partitioned"], bool):
            raise FileFormatError(f"{where}.partitioned: {c['partitioned']!r} is not a boolean")
        cores[slot] = CoreChoice(_str(f"{where}.mode", c["mode"]), _int(f"{where}.sil", c["sil"], 0, 4),
                                 c["partitioned"])
    if not isinstance(doc["scenarios"], dict):
        raise FileFormatError("scenarios must be an object")
    scenarios = {}
    for name, entries in doc["scenarios"].items():
        if not isinstance(entries, list):
            raise FileFormatError(f"scenarios[{name!r}] must be a list")
        orders = []
        seen: set[int] = set()
        for i, e in enumerate(entries):
            where = f"scenarios[{name!r}][{i}]"
            e = _obj(where, e, ("slot", "order"))
            slot = _int(f"{where}.slot", e["slot"])
            if slot in seen:
                raise FileFormatError(f"{where}: slot {slot} has a second order")
            seen.add(slot)
            if not isinstance(e["order"], list) or not all(isinstance(n, str) for n in e["order"]):
                raise FileFormatError(f"{where}.order must be a list of node names")
            orders.append((slot, tuple(e["order"])))
        scenarios[name] = tuple(orders)
    if not isinstance(doc.get("idle", []), list):
        raise FileFormatError("idle must be a list")
    idle = []
    for i, e in enumerate(doc.get("idle", [])):
        where = f"idle[{i}]"
        e = _obj(where, e, ("slot", "nodes"))
        slot = _int(f"{where}.slot", e["slot"])
        if any(slot == s for s, _ in idle):
            raise FileFormatError(f"{where}: slot {slot} is listed twice")
        if not isinstance(e["nodes"], list) or not all(isinstance(n, str) for n in e["nodes"]):
            raise FileFormatError(f"{where}.nodes must be a list of node names")
        idle.append((slot, tuple(e["nodes"])))
    return DesignFile(doc.get("problem"), patterns, cores, scenarios, tuple(idle))


def read_evaluation(path: str | Path) -> EvaluationFile:
    doc = _head(_load(path), EVALUATION_FORMAT, ("period", "memory", "execution_times"),
                ("costs", "mode_periods", "latency", "latency_reference", "risk"))
    if not isinstance(doc["period"], dict):
        raise FileFormatError("period must be an object")
    period = {}
    for app, p in doc["period"].items():
        if not isinstance(p, (int, float)) or isinstance(p, bool) or not p > 0:
            raise FileFormatError(f"period[{app!r}]: {p!r} is not a positive number")
        period[app] = p
    costs = None
    if "costs" in doc:
        c = _obj("costs", doc["costs"], COST_TERMS)
        costs = {k: _int(f"costs.{k}", c[k]) for k in COST_TERMS}
    if not isinstance(doc["memory"], list):
        raise FileFormatError("memory must be a list")
    memory: dict[int, tuple[int, int]] = {}
    for i, m in enumerate(doc["memory"]):
        m = _obj(f"memory[{i}]", m, ("slot", "used", "capacity"))
        slot = _int(f"memory[{i}].slot", m["slot"])
        if slot in memory:
            raise FileFormatError(f"memory[{i}]: slot {slot} is listed twice")
        memory[slot] = (_int(f"memory[{i}].used", m["used"]),
                        _int(f"memory[{i}].capacity", m["capacity"]))
    if not isinstance(doc["execution_times"], dict):
        raise FileFormatError("execution_times must be an object")
    exec_time = {}
    for scenario, times in doc["execution_times"].items():
        if not isinstance(times, dict):
            raise FileFormatError(f"execution_times[{scenario!r}] must be an object")
        exec_time[scenario] = MappingProxyType(
            {n: _int(f"execution_times[{scenario!r}][{n!r}]", t) for n, t in times.items()})
    figures: dict[str, dict | None] = {}
    for key in ("mode_periods", "latency"):
        if key not in doc:
            figures[key] = None
            continue
        if not isinstance(doc[key], dict):
            raise FileFormatError(f"{key} must be an object")
        found = {}
        for app, per in doc[key].items():
            if not isinstance(per, dict):
                raise FileFormatError(f"{key}[{app!r}] must be an object")
            for k, v in per.items():
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                    raise FileFormatError(f"{key}[{app!r}][{k!r}]: {v!r} is not a number >= 0")
            found[app] = MappingProxyType(dict(per))
        figures[key] = found
    reference = None
    if "latency_reference" in doc:
        if not isinstance(doc["latency_reference"], dict):
            raise FileFormatError("latency_reference must be an object")
        reference = {a: _num(f"latency_reference[{a!r}]", v, positive=True)
                     for a, v in doc["latency_reference"].items()}
    risk = None
    if "risk" in doc:
        r = _obj("risk", doc["risk"], ("pfh", "mission_time", "applications"))
        if not isinstance(r["applications"], dict):
            raise FileFormatError("risk.applications must be an object")
        apps, service, unrelated = {}, {}, set()
        for app, x in r["applications"].items():
            where = f"risk.applications[{app!r}]"
            x = _obj(where, x, ("pfh", "unsafe", "safe"), ("service", "safety_related"))
            if not isinstance(x.get("safety_related", True), bool):
                raise FileFormatError(f"{where}.safety_related is not a boolean")
            if not x.get("safety_related", True):
                unrelated.add(app)
            if "service" in x:
                s = _obj(f"{where}.service", x["service"], ("operational", "degraded",
                                                            "stop_rate"))
                service[app] = {k: _num(f"{where}.service.{k}", v,
                                        high=None if k == "stop_rate" else 1 + 1e-9)
                                for k, v in s.items()}
            apps[app] = {"pfh": _num(f"{where}.pfh", x["pfh"]),
                         "unsafe": _num(f"{where}.unsafe", x["unsafe"], high=1),
                         "safe": _num(f"{where}.safe", x["safe"], high=1)}
        risk = RiskFigures(_num("risk.pfh", r["pfh"]),
                           _num("risk.mission_time", r["mission_time"], positive=True), apps,
                           service, frozenset(unrelated))
    return EvaluationFile(doc.get("problem"), period, costs, memory, exec_time,
                          figures["mode_periods"], figures["latency"], risk, reference)
