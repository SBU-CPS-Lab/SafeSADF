"""FSM-SADF models: scenario graphs, scenarios and the scenario state machine.

This is the form in which a mapped design reaches an analysis back end. It
follows the FSM-SADF model of computation as implemented in SDF3: each
scenario has its own dataflow graph and execution times, and a finite state
machine (FSM) over scenarios states which scenario sequences are allowed.

Initial tokens carry names. A token with the same name in two scenarios is the
same physical token: it keeps its production time when the system moves from
one scenario to the next. This is how a core's availability, or a value kept
by a pattern, carries over a scenario switch. See
docs/design.md#persistent-tokens-and-parking.

The model is validated on construction, so that a malformed model fails here
with a message instead of inside the analysis tool.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from collections.abc import Mapping

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ModelError(ValueError):
    """An FSM-SADF model that breaks a structural rule."""


def check_name(kind: str, name: str) -> None:
    """Names are restricted to identifiers so that every tool accepts them."""
    if not isinstance(name, str) or not NAME.match(name):
        raise ModelError(f"invalid {kind} name {name!r}: use letters, digits and '_', "
                         f"not starting with a digit")


@dataclass(frozen=True)
class Channel:
    """A channel of a scenario graph.

    ``tokens`` names the channel's initial tokens; their number is the initial
    token count. ``prod`` and ``cons`` are the production and consumption rates.
    """
    name: str
    src: str
    dst: str
    tokens: tuple[str, ...] = ()
    prod: int = 1
    cons: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "tokens", tuple(self.tokens))


@dataclass(frozen=True)
class Scenario:
    """One scenario: its graph and the execution time of each of its actors.

    The keys of ``exec_time`` are the actors of the scenario graph.
    """
    name: str
    exec_time: Mapping[str, int]
    channels: tuple[Channel, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "exec_time", MappingProxyType(dict(self.exec_time)))
        object.__setattr__(self, "channels", tuple(self.channels))

    @property
    def actors(self) -> tuple[str, ...]:
        return tuple(self.exec_time)

    def persistent_tokens(self) -> frozenset[str]:
        return frozenset(t for c in self.channels for t in c.tokens)

    def validate(self) -> None:
        check_name("scenario", self.name)
        if not self.exec_time:
            raise ModelError(f"scenario {self.name!r} has no actors")
        for actor, t in self.exec_time.items():
            check_name("actor", actor)
            if not isinstance(t, int) or isinstance(t, bool) or t < 0:
                raise ModelError(f"scenario {self.name!r}: execution time of {actor!r} "
                                 f"must be a non-negative integer, got {t!r}")
        seen_channels: set[str] = set()
        seen_tokens: set[str] = set()
        for c in self.channels:
            check_name("channel", c.name)
            if c.name in seen_channels:
                raise ModelError(f"scenario {self.name!r}: duplicate channel {c.name!r}")
            seen_channels.add(c.name)
            for end in (c.src, c.dst):
                if end not in self.exec_time:
                    raise ModelError(f"scenario {self.name!r}: channel {c.name!r} refers "
                                     f"to unknown actor {end!r}")
            if c.prod < 1 or c.cons < 1:
                raise ModelError(f"scenario {self.name!r}: channel {c.name!r} needs "
                                 f"positive rates")
            for t in c.tokens:
                check_name("token", t)
                if t in seen_tokens:
                    raise ModelError(f"scenario {self.name!r}: token {t!r} appears twice")
                seen_tokens.add(t)


@dataclass(frozen=True)
class State:
    """A state of the scenario FSM: the scenario it executes and its successors."""
    name: str
    scenario: str
    successors: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "successors", tuple(self.successors))


@dataclass(frozen=True)
class FsmSadf:
    """A complete FSM-SADF model.

    ``detector`` optionally names the actor whose result selects the next
    scenario. The analysis does not use it; it documents the model.
    """
    name: str
    scenarios: tuple[Scenario, ...]
    states: tuple[State, ...]
    initial: str
    detector: str | None = None
    _by_name: Mapping[str, Scenario] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "scenarios", tuple(self.scenarios))
        object.__setattr__(self, "states", tuple(self.states))
        object.__setattr__(self, "_by_name",
                           MappingProxyType({s.name: s for s in self.scenarios}))
        self.validate()

    def scenario(self, name: str) -> Scenario:
        try:
            return self._by_name[name]
        except KeyError:
            raise KeyError(f"model {self.name!r} has no scenario {name!r}") from None

    def isolated(self, scenario: str) -> FsmSadf:
        """The model restricted to one scenario that repeats forever.

        Its throughput is the throughput of that scenario alone; its inverse is
        the scenario's period.
        """
        s = self.scenario(scenario)
        detector = self.detector if self.detector in s.exec_time else None
        return FsmSadf(name=f"{self.name}__{scenario}", scenarios=(s,),
                       states=(State("q", scenario, ("q",)),), initial="q",
                       detector=detector)

    def validate(self) -> None:
        check_name("model", self.name)
        if not self.scenarios:
            raise ModelError(f"model {self.name!r} has no scenarios")
        if len(self._by_name) != len(self.scenarios):
            raise ModelError(f"model {self.name!r} has duplicate scenario names")
        for s in self.scenarios:
            s.validate()

        states = {q.name: q for q in self.states}
        if len(states) != len(self.states):
            raise ModelError(f"model {self.name!r} has duplicate state names")
        if self.initial not in states:
            raise ModelError(f"model {self.name!r}: initial state {self.initial!r} "
                             f"is not a state")
        for q in self.states:
            check_name("state", q.name)
            if q.scenario not in self._by_name:
                raise ModelError(f"state {q.name!r} refers to unknown scenario "
                                 f"{q.scenario!r}")
            if not q.successors:
                raise ModelError(f"state {q.name!r} has no successor; every state "
                                 f"needs one so that scenario sequences are infinite")
            for d in q.successors:
                if d not in states:
                    raise ModelError(f"state {q.name!r} has unknown successor {d!r}")
        unused = set(self._by_name) - {q.scenario for q in self.states}
        if unused:
            raise ModelError(f"model {self.name!r}: scenarios {sorted(unused)} are "
                             f"not executed by any state")

        # Every state must be reachable from the initial one: an unreachable
        # state is a modelling mistake, and SDF3 reports a deadlock of its
        # scenario although no allowed sequence executes it
        # (docs/design.md#analysis-kernel).
        reached = {self.initial}
        stack = [self.initial]
        while stack:
            for d in states[stack.pop()].successors:
                if d not in reached:
                    reached.add(d)
                    stack.append(d)
        unreachable = [q.name for q in self.states if q.name not in reached]
        if unreachable:
            raise ModelError(f"model {self.name!r}: states {unreachable} cannot be "
                             f"reached from the initial state {self.initial!r}")

        # A scenario must end with exactly the persistent tokens with which the
        # next one starts; SDF3 rejects the model otherwise.
        for q in self.states:
            here = self._by_name[q.scenario].persistent_tokens()
            for d in q.successors:
                there = self._by_name[states[d].scenario].persistent_tokens()
                if here != there:
                    raise ModelError(
                        f"transition {q.name!r} -> {d!r}: scenario {q.scenario!r} holds "
                        f"tokens {sorted(here)} but scenario {states[d].scenario!r} holds "
                        f"{sorted(there)}; park the missing tokens "
                        f"(docs/design.md#persistent-tokens-and-parking)")

        if self.detector is not None:
            check_name("actor", self.detector)
            if not any(self.detector in s.exec_time for s in self.scenarios):
                raise ModelError(f"detector {self.detector!r} is not an actor of any "
                                 f"scenario")
