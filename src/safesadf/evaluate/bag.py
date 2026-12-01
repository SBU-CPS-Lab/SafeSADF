"""Binding-aware scenario graphs.

The throughput of an application graph alone does not depend on where its
actors run. To make the analysis see the mapping, each scenario graph is
extended with the schedule: on every core the actors bound to it form a cycle
in their static order, and the edge that closes the cycle carries one token,
the core's availability. A core then executes one actor at a time, in the
given order, and its period is at least the sum of the execution times on it.
See docs/design.md#binding-aware-scenario-graphs.

The core token has the same name in every scenario, so a core's availability
carries over a scenario switch. Tokens that a scenario does not use (a core
that is idle in that scenario, or a channel whose actors do not fire in it)
are parked: see docs/design.md#persistent-tokens-and-parking.

This module handles homogeneous scenario graphs (all rates 1), in which every
actor fires once per iteration. Multi-rate graphs are unfolded before this
point.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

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
    """A scenario of a mapped design.

    ``exec_time`` gives the actors that fire in this scenario and their
    execution times on the cores they are bound to. ``schedule`` gives, per
    core, the static order of the actors bound to it; every actor of the
    scenario appears in exactly one order.
    """
    name: str
    exec_time: Mapping[str, int]
    channels: Sequence[AppChannel]
    schedule: Mapping[str, Sequence[str]]


def _check_user_name(kind: str, name: str) -> None:
    # Names that start with '_' or contain '__' are reserved for the elements
    # generated below, so that they can never collide with an input name.
    check_name(kind, name)
    if name.startswith("_") or "__" in name:
        raise ModelError(f"{kind} name {name!r}: names starting with '_' or "
                         f"containing '__' are reserved")


def core_token(core: str) -> str:
    return f"core__{core}"


def _scenario_graph(ms: MappedScenario) -> tuple[dict[str, int], list[Channel]]:
    _check_user_name("scenario", ms.name)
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
        channels.append(Channel(ac.key, ac.src, ac.dst,
                                tokens=tuple(f"{ac.key}__t{k}" for k in range(ac.tokens))))

    placed: dict[str, str] = {}
    for core, order in ms.schedule.items():
        _check_user_name("core", core)
        for actor in order:
            if actor not in exec_time:
                raise ModelError(f"scenario {ms.name!r}: core {core!r} schedules "
                                 f"{actor!r}, which does not fire in this scenario")
            if actor in placed:
                raise ModelError(f"scenario {ms.name!r}: {actor!r} is scheduled on "
                                 f"{placed[actor]!r} and on {core!r}")
            placed[actor] = core
        if not order:
            continue
        # static order: a -> b -> ... -> z without tokens, z -> a with the core token
        for i, (a, b) in enumerate(zip(order, order[1:])):
            channels.append(Channel(f"so__{core}__{i}", a, b))
        channels.append(Channel(f"wrap__{core}", order[-1], order[0],
                                tokens=(core_token(core),)))
    unbound = [a for a in exec_time if a not in placed]
    if unbound:
        raise ModelError(f"scenario {ms.name!r}: actors {unbound} are not bound to a core")
    return exec_time, channels


def build(name: str,
          scenarios: Sequence[MappedScenario],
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
            actor = f"park__{t}"
            exec_time[actor] = 0
            channels.append(Channel(f"parked__{t}", actor, actor, tokens=(t,)))
        built.append(Scenario(sname, exec_time, tuple(channels)))

    states = tuple(State(s, s, tuple(transitions.get(s, ()))) for s in graphs)
    return FsmSadf(name=name, scenarios=tuple(built), states=states,
                   initial=initial, detector=detector)
