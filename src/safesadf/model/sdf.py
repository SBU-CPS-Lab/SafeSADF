"""Application graphs: SDF3 XML (``type="sdf"``) into immutable SDF graphs.

Derived from SafeDSE (``tools/sdf3.py``, BSD-3-Clause, see NOTICE). Differences:
the graph is immutable and validated on construction, every error names the
file and the element, and a port that a channel names must exist with the
right direction (SafeDSE assumed rate 1 for an unknown port).

The graphs are multi-rate. The benchmark files of the DeSyDe set are already
single-rate (``*.hsdf.xml``), but patterns are applied at SDF level and
unfolding follows (docs/design.md#reuse-from-safedse), so the general case is
read as it is written.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import gcd, lcm
from pathlib import Path

from ._xml import Reader
from .errors import InputError


@dataclass(frozen=True)
class SdfActor:
    """An actor. ``type`` keys the WCET table; ``exec_time`` is the nominal
    execution time of the graph file (0 when it gives none) and is not the
    WCET used for analysis."""
    name: str
    type: str
    exec_time: int = 0
    state_size: int = 0


@dataclass(frozen=True)
class SdfChannel:
    """A channel from ``src`` to ``dst``: ``prod`` tokens per firing of ``src``,
    ``cons`` per firing of ``dst``, ``initial_tokens`` at the start."""
    name: str
    src: str
    dst: str
    prod: int = 1
    cons: int = 1
    initial_tokens: int = 0
    token_size: int = 0


@dataclass(frozen=True)
class SdfGraph:
    name: str
    actors: tuple[SdfActor, ...]
    channels: tuple[SdfChannel, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "actors", tuple(self.actors))
        object.__setattr__(self, "channels", tuple(self.channels))
        names: set[str] = set()
        for a in self.actors:
            if a.name in names:
                raise InputError(f"graph {self.name!r} has two actors named {a.name!r}")
            names.add(a.name)
        channel_names: set[str] = set()
        for c in self.channels:
            if c.name in channel_names:
                raise InputError(f"graph {self.name!r} has two channels named {c.name!r}")
            channel_names.add(c.name)
            for end, actor in (("source", c.src), ("destination", c.dst)):
                if actor not in names:
                    raise InputError(f"channel {c.name!r}: the {end} actor {actor!r} "
                                     f"is not an actor of graph {self.name!r}")
            if c.prod < 1 or c.cons < 1:
                raise InputError(f"channel {c.name!r}: rates must be positive "
                                 f"(production {c.prod}, consumption {c.cons})")
            if c.initial_tokens < 0:
                raise InputError(f"channel {c.name!r}: initial tokens must not be negative")

    @property
    def actor_names(self) -> tuple[str, ...]:
        return tuple(a.name for a in self.actors)

    @property
    def sinks(self) -> tuple[str, ...]:
        """The actors without a channel to another actor (self-loops do not
        count): the outputs of the application, in actor order."""
        feeding = {c.src for c in self.channels if c.src != c.dst}
        return tuple(a.name for a in self.actors if a.name not in feeding)

    def actor(self, name: str) -> SdfActor:
        for a in self.actors:
            if a.name == name:
                return a
        raise KeyError(f"no actor named {name!r} in graph {self.name!r}")

    def repetition_vector(self) -> dict[str, int]:
        """The smallest positive integer solution ``q`` of the balance
        equations ``q[src] * prod == q[dst] * cons`` of every channel.

        Solved by propagation over the connected graph in exact rationals,
        then scaled by the least common multiple of the denominators; floats
        would lose exactness on realistic rate ratios.

        Raises :class:`InputError` naming the channel at which the graph is
        inconsistent, and when the graph is disconnected: each component would
        otherwise get an independent, arbitrary scale factor, so the input
        must be fixed instead.
        """
        if not self.actors:
            return {}
        adjacent: dict[str, list[tuple[str, Fraction, str]]] = {a.name: [] for a in self.actors}
        for c in self.channels:
            adjacent[c.src].append((c.dst, Fraction(c.prod, c.cons), c.name))
            adjacent[c.dst].append((c.src, Fraction(c.cons, c.prod), c.name))
        first = self.actors[0].name
        q: dict[str, Fraction] = {first: Fraction(1)}
        stack = [first]
        while stack:
            u = stack.pop()
            for v, ratio, channel in adjacent[u]:
                want = q[u] * ratio
                if v not in q:
                    q[v] = want
                    stack.append(v)
                elif q[v] != want:
                    raise InputError(
                        f"graph {self.name!r} is inconsistent at channel {channel!r}: "
                        f"{u} implies q[{v}]={want}, but a different path implies {q[v]}")
        unreached = [a.name for a in self.actors if a.name not in q]
        if unreached:
            raise InputError(
                f"graph {self.name!r} is disconnected; unreachable from {first!r}: "
                f"{unreached}. The repetition vector is defined only up to a scale factor "
                f"per component, so the input must connect them")
        scale = lcm(*(f.denominator for f in q.values()))
        integers = {a: int(f * scale) for a, f in q.items()}
        divisor = gcd(*integers.values())
        return {a.name: integers[a.name] // divisor for a in self.actors}


def parse_sdf(path: str | Path) -> SdfGraph:
    """Read the SDF graph of an SDF3 XML file.

    The application's name is the ``name`` of its ``applicationGraph``, else
    of its ``sdf`` element, else the file name without extension.
    """
    r = Reader(str(path), "sdf3")
    kind = r.root.get("type")
    if kind is not None and kind != "sdf":
        raise r.error(r.root, f"type={kind!r}: only graphs of type 'sdf' are read here")
    sdf = r.root.find(".//sdf")
    if sdf is None:
        raise InputError("no <sdf> element", path=r.path)
    app = r.root.find("applicationGraph")
    name = ((app.get("name") if app is not None else None) or sdf.get("name")
            or Path(r.path).stem)

    actors: dict[str, SdfActor] = {}
    ports: dict[tuple[str, str], tuple[str, int]] = {}      # (actor, port) -> (direction, rate)
    for el in sdf.findall("actor"):
        actor_name = r.text(el, "name")
        if actor_name in actors:
            raise r.error(el, "a second actor with this name")
        actors[actor_name] = SdfActor(actor_name, el.get("type") or actor_name)
        for p in el.findall("port"):
            port_name = r.text(p, "name")
            direction = r.text(p, "type")
            if direction not in ("in", "out"):
                raise r.error(p, f"type={direction!r}: a port is 'in' or 'out'")
            if (actor_name, port_name) in ports:
                raise r.error(p, f"actor {actor_name!r} has two ports with this name")
            ports[(actor_name, port_name)] = (direction, r.integer(p, "rate", minimum=1))

    channels: list[SdfChannel] = []
    for el in sdf.findall("channel"):
        src, dst = r.text(el, "srcActor"), r.text(el, "dstActor")
        rates = []
        for end, actor, attr, direction in (("source", src, "srcPort", "out"),
                                            ("destination", dst, "dstPort", "in")):
            if actor not in actors:
                raise r.error(el, f"the {end} actor {actor!r} is not defined in the graph")
            port = r.text(el, attr)
            if (actor, port) not in ports:
                raise r.error(el, f"{attr}={port!r}: actor {actor!r} has no such port")
            found, rate = ports[(actor, port)]
            if found != direction:
                raise r.error(el, f"{attr}={port!r} is an '{found}' port of {actor!r}, "
                                  f"but a channel's {end} needs an '{direction}' port")
            rates.append(rate)
        channels.append(SdfChannel(r.text(el, "name"), src, dst, prod=rates[0], cons=rates[1],
                                   initial_tokens=r.integer(el, "initialTokens", 0, minimum=0)))

    _read_properties(r, actors, channels)
    try:
        return SdfGraph(name, tuple(actors.values()), tuple(channels))
    except InputError as e:
        raise e.located(r.path, f"<sdf name={name!r}>") from None


def _read_properties(r: Reader, actors: dict[str, SdfActor], channels: list[SdfChannel]) -> None:
    """Fill execution time, state size and token size from ``sdfProperties``."""
    props = r.root.find(".//sdfProperties")
    if props is None:
        return
    for ap in props.findall("actorProperties"):
        name = r.text(ap, "actor")
        if name not in actors:
            raise r.error(ap, f"actor {name!r} is not defined in the graph")
        procs = ap.findall("processor")
        chosen = next((p for p in procs if p.get("default") == "true"), procs[0] if procs else None)
        if chosen is None:
            continue
        time = chosen.find("executionTime")
        size = chosen.find("memory/stateSize")
        actors[name] = SdfActor(
            name, actors[name].type,
            exec_time=r.integer(time, "time", 0, minimum=0) if time is not None else 0,
            state_size=r.integer(size, "max", 0, minimum=0) if size is not None else 0)
    by_name = {c.name: i for i, c in enumerate(channels)}
    for cp in props.findall("channelProperties"):
        name = r.text(cp, "channel")
        if name not in by_name:
            raise r.error(cp, f"channel {name!r} is not defined in the graph")
        token = cp.find("tokenSize")
        if token is not None:
            i = by_name[name]
            c = channels[i]
            channels[i] = SdfChannel(c.name, c.src, c.dst, c.prod, c.cons, c.initial_tokens,
                                     r.integer(token, "sz", 0, minimum=0))
