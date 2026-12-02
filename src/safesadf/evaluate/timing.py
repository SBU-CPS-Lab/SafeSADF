"""Per-mode timing of a design with health scenarios.

See docs/design.md#per-mode-timing. The health scenarios and their state
machine come from the composition of the chosen patterns' modes
(:mod:`safesadf.patterns.modes`). Every scenario of the design is checked
against the composition, its binding-aware graph is built as in the static
case, and the back end analyses one model per group of applications that
share cores:

* the guaranteed throughput of the group over every scenario sequence that
  the state machine allows;
* the period of every scenario of the group when it repeats on its own (the
  period of a mode).

An application's period in a mode is the period of its group in that
scenario. Modes are compared with the bound of the service the application
delivers in them (nominal, operational, degraded, fail_safe); a takeover
scenario lasts one iteration and has no period bound (its effect is a
question of latency).

The takeover latency (docs/design.md#takeover-latency) of an application on
the loss of a fault unit is the longest interval without a correct output
across the loss, measured against the nominal output schedule:

    mu + lat(nominal*, [lost,] [takeover_u,] post_u, end^omega) - lat(nominal^omega)

``lat`` is the back end's latency relative to the reference period ``mu``,
the group's nominal period; ``lost`` is the nominal iteration without the
application's output, present when the loss destroys the output of the
iteration in which it happens; ``end`` closes the sequence after the first
post-fault iteration. It is compared with the application's process safety
time. A takeover whose latency exceeds it leads to the unsafe state of the
risk figure (:mod:`~safesadf.evaluate.risk`).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from safesadf.design import Design, DesignMismatch, Violation
from safesadf.evaluate.backend import AnalysisBackend, ScenarioSequence
from safesadf.evaluate.bag import BoundScenario, GroupModel, group_models, qualify
from safesadf.evaluate.cost import check_core
from safesadf.model.fsmsadf import Channel, FsmSadf, Scenario, State
from safesadf.model.problem import Problem
from safesadf.patterns.modes import (NOMINAL, POST, SINGLE_FAULT, TAKEOVER, HealthModel,
                                     health_model)
from safesadf.patterns.superpose import Superposition

__all__ = ["GroupTiming", "Latency", "LatencyQuery", "ModeTiming", "checked_health",
           "latency_queries", "mode_models", "mode_timing"]

#: The actor that completes when an application's output of an iteration is
#: complete, and the scenarios that the latency analysis adds.
OUTPUT = "_out"
LOST = "lost"
END = "end"


@dataclass(frozen=True)
class GroupTiming:
    """The timing of a group of applications that share cores.

    ``throughput`` is guaranteed over every scenario sequence that the
    group's state machine allows; ``period`` maps each of the group's
    scenarios to its period when it repeats on its own.
    """
    applications: tuple[str, ...]
    throughput: float
    period: Mapping[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", MappingProxyType(dict(self.period)))

    @property
    def guaranteed_period(self) -> float:
        return 1.0 / self.throughput


@dataclass(frozen=True)
class Latency:
    """The takeover latency of an application on the loss of a fault unit
    (docs/design.md#takeover-latency).

    ``value`` is the longest interval without a correct output across the
    loss, ``reference + fault - nominal``: ``reference`` is the period of the
    nominal output schedule, ``nominal`` the latency of the nominal outputs
    and ``fault`` that of the outputs up to the first post-fault iteration,
    both relative to ``reference``. ``output_lost`` tells whether the
    iteration in which the unit fails loses the application's output.
    """
    application: str
    unit: str
    value: float
    reference: float
    nominal: float
    fault: float
    output_lost: bool
    sequence: ScenarioSequence


@dataclass(frozen=True)
class ModeTiming:
    """The per-mode timing of a design.

    ``health`` is the composed model, ``groups`` the timing per group of
    applications, ``exec_time`` the execution time of every firing copy per
    health scenario, ``violations`` the period bounds that a mode breaks and
    the process safety times that a takeover latency exceeds, ``latencies``
    the takeover latency of every application that runs after the loss of a
    unit and has an output there; ``with_latency`` is false when they were
    left out.
    """
    health: HealthModel
    groups: tuple[GroupTiming, ...]
    exec_time: Mapping[str, Mapping[str, int]]
    violations: tuple[Violation, ...]
    latencies: tuple[Latency, ...] = ()
    with_latency: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "groups", tuple(self.groups))
        object.__setattr__(self, "violations", tuple(self.violations))
        object.__setattr__(self, "latencies", tuple(self.latencies))
        object.__setattr__(self, "exec_time", MappingProxyType(
            {s: MappingProxyType(dict(t)) for s, t in self.exec_time.items()}))

    def group(self, app: str) -> GroupTiming:
        for g in self.groups:
            if app in g.applications:
                return g
        raise KeyError(f"no application {app!r}")

    def period(self, app: str) -> float:
        """The guaranteed period of an application: the long-run time per
        iteration in the worst scenario sequence of its group."""
        return self.group(app).guaranteed_period

    def mode_periods(self, app: str) -> dict[str, float]:
        """The period of an application in every health scenario in which it
        runs, takeovers included."""
        g = self.group(app)
        return {s.name: g.period[s.name] for s in self.health.scenarios
                if app in s.modes and s.name in g.period}

    def latency(self, app: str) -> dict[str, float]:
        """The takeover latency of an application per fault unit whose loss
        it survives with an output."""
        return {x.unit: x.value for x in self.latencies if x.application == app}

    def late(self, app: str) -> frozenset[str]:
        """The fault units on whose loss the takeover latency of an
        application exceeds its process safety time (its ``latency``
        violations)."""
        subjects = {v.subject for v in self.violations if v.kind == "latency"}
        return frozenset(x.unit for x in self.latencies
                         if x.application == app and _late(app, x.unit) in subjects)

    @property
    def feasible(self) -> bool:
        return not self.violations


@dataclass(frozen=True)
class LatencyQuery:
    """The latency analyses of one application of a group: ``model`` is the
    group's model with the application's output actor :data:`OUTPUT` and the
    scenarios :data:`LOST` and :data:`END` where needed; ``sequences`` maps
    each fault unit to the scenario sequence of its loss, and ``lost`` to
    whether that loss destroys the output of the iteration of the fault."""
    application: str
    model: FsmSadf
    sequences: Mapping[str, ScenarioSequence]
    lost: Mapping[str, bool]

    NOMINAL_SEQUENCE = ScenarioSequence(None, (), NOMINAL)


def mode_models(problem: Problem, design: Design, superposition: Superposition | None = None,
                hypothesis: str = SINGLE_FAULT) -> tuple[GroupModel, ...]:
    """The binding-aware models that :func:`mode_timing` analyses, one per
    group of applications that share cores."""
    return _models(problem, design, superposition, hypothesis)[1]


def mode_timing(problem: Problem, design: Design, backend: AnalysisBackend | None = None,
                superposition: Superposition | None = None,
                hypothesis: str = SINGLE_FAULT, latency: bool = True) -> ModeTiming:
    """Guaranteed throughput, period per mode, takeover latency per
    application and fault unit (unless ``latency`` is false), and the
    violations of the period bounds and process safety times of a design with
    health scenarios (one health scenario is the static case).

    Without a back end the SDF3 tools analyse the models. Raises
    :class:`~safesadf.design.DesignMismatch` when the design does not fit the
    problem or its health scenarios, and the back end's exceptions when the
    analysis fails.
    """
    if backend is None:
        from safesadf.evaluate.sdf3_backend import Sdf3Backend
        backend = Sdf3Backend()
    health, groups, exec_time = _models(problem, design, superposition, hypothesis)
    timings = []
    latencies: list[Latency] = []
    for g in groups:
        period = {s.name: 1.0 / backend.throughput(g.model.isolated(s.name))
                  for s in g.model.scenarios}
        timings.append(GroupTiming(g.applications, backend.throughput(g.model), period))
        if latency:
            latencies.extend(_latencies(health, g, period[NOMINAL], backend))
    timing = ModeTiming(health, tuple(timings), exec_time, ())
    violations: list[Violation] = []
    for s in health.scenarios:
        if s.kind == TAKEOVER:
            continue
        for app, service in s.modes.items():
            p = timing.group(app).period.get(s.name)
            bound = problem.period_bound(app, service)
            if p is None or bound is None or p <= bound * (1 + backend.rel_tol):
                continue
            if s.kind == NOMINAL:
                violations.append(Violation("period", app, p - bound))
            else:
                violations.append(Violation("mode_period", f"{app} in {s.name}", p - bound))
    for x in latencies:
        pst = problem.process_safety_time(x.application)
        if pst is not None and x.value > pst * (1 + backend.rel_tol):
            violations.append(Violation("latency", _late(x.application, x.unit), x.value - pst))
    return ModeTiming(health, tuple(timings), exec_time, tuple(violations), tuple(latencies),
                      latency)


def checked_health(problem: Problem, design: Design, superposition: Superposition | None = None,
                   hypothesis: str = SINGLE_FAULT) -> HealthModel:
    """The health model of a design after the checks of :func:`mode_timing`
    (the design names the composed scenarios, binds exactly the copies that
    fire in each, and every binding has a WCET entry), without building or
    analysing the models. Raises :class:`~safesadf.design.DesignMismatch`."""
    return _checked(problem, design, superposition, hypothesis)[0]


def latency_queries(health: HealthModel, group: GroupModel) -> tuple[LatencyQuery, ...]:
    """The latency analyses of a group's applications
    (docs/design.md#takeover-latency): one per application that runs, with an
    output, after the loss of some unit."""
    model = group.model
    present = {s.name for s in model.scenarios}
    out = []
    for k, app in enumerate(group.applications):
        def local(copy: str) -> str:
            name = copy.rpartition(".")[2]
            return name if len(group.applications) == 1 else qualify(k, name)
        outputs = [local(c) for n in health.outputs.get(app, ()) for c in health.copies[n]]
        if not outputs:
            continue
        sequences: dict[str, ScenarioSequence] = {}
        lost: dict[str, bool] = {}
        for u in health.units:
            post = f"{POST}_{u.name}"
            if post not in present or app not in health.scenario(post).modes:
                continue
            if not any(o in model.scenario(post).exec_time for o in outputs):
                continue                    # the application has no output after the loss
            takeover = f"{TAKEOVER}_{u.name}"
            lost[u.name] = app in health.scenario(post).lost
            then = ((LOST,) if lost[u.name] else ()) + \
                ((takeover,) if takeover in present else ()) + (post,)
            sequences[u.name] = ScenarioSequence(NOMINAL, then, END)
        if sequences:
            out.append(LatencyQuery(app, _latency_model(model, outputs, sequences),
                                    sequences, lost))
    return tuple(out)


def _latency_model(model: FsmSadf, outputs: Sequence[str],
                   sequences: Mapping[str, ScenarioSequence]) -> FsmSadf:
    """``model`` with the output actor and the scenarios that ``sequences``
    use, and a state machine that executes them all (the latency analysis
    reads only the sequences)."""
    scenarios: list[Scenario] = []
    for s in model.scenarios:
        fired = [o for o in outputs if o in s.exec_time]
        if fired:
            channels = [*s.channels,
                        *(Channel(f"{OUTPUT}__{i}", o, OUTPUT) for i, o in enumerate(fired))]
            s = Scenario(s.name, {**s.exec_time, OUTPUT: 0}, channels)
        scenarios.append(s)
    nominal = model.scenario(NOMINAL)
    first = {seq.then[0] for seq in sequences.values()}
    states = [State(NOMINAL, NOMINAL, (NOMINAL, *sorted(first)))]
    if LOST in first:
        scenarios.append(Scenario(LOST, nominal.exec_time, nominal.channels))
        states.append(State(LOST, LOST, tuple(sorted({seq.then[1] for seq in sequences.values()
                                                      if seq.then[0] == LOST}))))
    scenarios.append(Scenario(END, {a: 0 for a in nominal.exec_time}, nominal.channels))
    used = {NOMINAL, LOST}
    for seq in sequences.values():
        for a, b in zip(seq.then, seq.then[1:]):
            if a not in used:
                used.add(a)
                states.append(State(a, a, (b,)))
        last = seq.then[-1]
        if last not in used:
            used.add(last)
            states.append(State(last, last, (END,)))
    states.append(State(END, END, (END,)))
    keep = {q.scenario for q in states}
    return FsmSadf(f"{model.name}__latency", tuple(s for s in scenarios if s.name in keep),
                   tuple(states), NOMINAL)


def _latencies(health: HealthModel, group: GroupModel, nominal_period: float,
               backend: AnalysisBackend) -> list[Latency]:
    # The reference is the nominal period, raised by the back end's relative
    # error so that it is never below the exact one (the latency of a
    # repeated nominal iteration is not defined below it).
    reference = nominal_period * (1 + backend.rel_tol)
    found = []
    for q in latency_queries(health, group):
        nominal = backend.latency(q.model, LatencyQuery.NOMINAL_SEQUENCE, reference, OUTPUT)
        for unit, seq in q.sequences.items():
            fault = backend.latency(q.model, seq, reference, OUTPUT)
            found.append(Latency(q.application, unit, reference + fault - nominal, reference,
                                 nominal, fault, q.lost[unit], seq))
    return found


def _late(app: str, unit: str) -> str:
    """The subject of the violation of an application's process safety time
    on the loss of a unit."""
    return f"{app} on loss of {unit}"


def _models(problem: Problem, design: Design, superposition: Superposition | None,
            hypothesis: str
            ) -> tuple[HealthModel, tuple[GroupModel, ...], dict[str, dict[str, int]]]:
    health, bound, exec_time = _checked(problem, design, superposition, hypothesis)
    groups = group_models(health.graphs, bound, health.transitions, health.initial)
    return health, groups, exec_time


def _checked(problem: Problem, design: Design, superposition: Superposition | None,
             hypothesis: str
             ) -> tuple[HealthModel, list[BoundScenario], dict[str, dict[str, int]]]:
    health = health_model(problem, design, superposition, hypothesis)
    want, have = list(health.names), set(design.scenarios)
    if have != set(want):
        missing = [s for s in want if s not in have]
        extra = sorted(have - set(want))
        raise DesignMismatch(f"the design has health scenarios {sorted(have)}, the composition "
                             f"of its patterns gives {want}"
                             + (f"; missing {missing}" if missing else "")
                             + (f"; not composed {extra}" if extra else ""))
    bound: list[BoundScenario] = []
    exec_time: dict[str, dict[str, int]] = {}
    for s in health.scenarios:
        fires = health.firing_copies(s.name)
        binding = design.binding(s.name)
        missing = sorted(set(fires) - set(binding))
        if missing:
            raise DesignMismatch(f"health scenario {s.name!r}: {missing} fire but are not bound")
        extra = sorted(set(binding) - set(fires))
        if extra:
            raise DesignMismatch(f"health scenario {s.name!r} binds {extra}, which do not fire "
                                 f"in it")
        times: dict[str, int] = {}
        for copy, key in fires.items():
            slot = binding[copy]
            config = design.cores[slot]
            ct = check_core(problem.platform, slot, config)
            t = problem.wcet.get(key, ct.model, config.mode)
            if t is None:
                raise DesignMismatch(f"health scenario {s.name!r}: {copy} is bound to slot {slot} "
                                     f"({ct.model}, mode {config.mode!r}), where the WCET table "
                                     f"has no entry for {key!r}: the binding is forbidden")
            times[copy] = t
        exec_time[s.name] = times
        bound.append(BoundScenario(s.name, design.scenarios[s.name], times))
    return health, bound, exec_time
