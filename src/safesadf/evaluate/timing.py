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

An application's period in a health mode is the guaranteed period of its
group's model restricted to the scenarios of that mode: one scenario, or,
when an application has scenarios of its own, the combinations of the mode
with them, following their state machines
(docs/design.md#applications-with-scenarios). Modes are compared with the
bound of the service the application delivers in them (nominal, operational,
degraded, fail_safe); a takeover lasts one iteration and has no period bound
(its effect is a question of latency); its period is the largest isolated
period of its scenarios.

The takeover latency (docs/design.md#takeover-latency) of an application on
the loss of a fault unit is the longest interval without a correct output
across the loss, measured against the nominal output schedule:

    mu + lat(nominal*, [lost,] [takeover_u,] post_u, end^omega) - lat(nominal^omega)

``lat`` is the back end's latency relative to the reference period ``mu``,
the group's nominal period; ``lost`` is the nominal iteration without the
application's output, present when the loss destroys the output of the
iteration in which it happens; ``end`` closes the sequence after the first
post-fault iteration. With applications that have scenarios of their own,
every step is the alternation of the combined scenarios of its health mode,
and ``mu`` is the guaranteed period of the nominal ones in any order. It is
compared with the application's process safety time. A takeover whose latency exceeds it leads to the unsafe state of the
risk figure (:mod:`~safesadf.evaluate.risk`).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from safesadf.design import Design, DesignMismatch, Violation
from safesadf.evaluate.backend import AnalysisBackend, ScenarioSequence
from safesadf.evaluate.bag import BoundScenario, GroupModel, group_models, qualify
from safesadf.evaluate.cost import check_core
from safesadf.model.fsmsadf import Channel, FsmSadf, Scenario, State
from safesadf.model.hsdf import HsdfGraph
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
    scenarios to its period when it repeats on its own; ``mode_period`` maps
    each health mode with a scenario of the group to its period (equal to
    ``period`` of its scenario when the mode has one).
    """
    applications: tuple[str, ...]
    throughput: float
    period: Mapping[str, float]
    mode_period: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", MappingProxyType(dict(self.period)))
        object.__setattr__(self, "mode_period", MappingProxyType(
            dict(self.mode_period) if self.mode_period else dict(self.period)))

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
        """The period of an application in every health mode in which it
        runs, takeovers included."""
        g = self.group(app)
        return {h: g.mode_period[h] for h in self.health.health_modes
                if self.health.service(h, app) is not None and h in g.mode_period}

    def latency(self, app: str) -> dict[str, float]:
        """The takeover latency of an application per fault unit whose loss
        it survives with an output."""
        return {x.unit: x.value for x in self.latencies if x.application == app}

    def latency_reference(self, app: str) -> float | None:
        """The period of the nominal output schedule against which the
        takeover latencies of an application are measured, ``None`` when it
        has none (docs/design.md#takeover-latency)."""
        refs = {x.reference for x in self.latencies if x.application == app}
        return max(refs) if refs else None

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
    whether that loss destroys the output of the iteration of the fault;
    ``nominal`` is the sequence of nominal iterations (its scenarios form the
    nominal region that sets the reference period)."""
    application: str
    model: FsmSadf
    sequences: Mapping[str, ScenarioSequence]
    lost: Mapping[str, bool]
    nominal: ScenarioSequence = ScenarioSequence(None, (), NOMINAL)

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
        modes = _mode_periods(health, g.model, period, backend)
        timings.append(GroupTiming(g.applications, backend.throughput(g.model), period, modes))
        if latency:
            latencies.extend(_latencies(health, g, period, backend))
    timing = ModeTiming(health, tuple(timings), exec_time, ())
    violations: list[Violation] = []
    for h in health.health_modes:
        first = health.in_mode(h)[0]
        if first.kind == TAKEOVER:
            continue
        for app, service in first.modes.items():
            p = timing.group(app).mode_period.get(h)
            bound = problem.period_bound(app, service)
            if p is None or bound is None or p <= bound * (1 + backend.rel_tol):
                continue
            if first.kind == NOMINAL:
                violations.append(Violation("period", app, p - bound))
            else:
                violations.append(Violation("mode_period", f"{app} in {h}", p - bound))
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


def _mode_periods(health: HealthModel, model: FsmSadf, period: Mapping[str, float],
                  backend: AnalysisBackend) -> dict[str, float]:
    """The period of every health mode with a scenario in ``model``: the
    isolated period of its scenario when it has one, else the guaranteed
    period of the region of its scenarios, or, when no infinite sequence
    stays in the region (a takeover), the largest isolated period."""
    present = {s.name for s in model.scenarios}
    out: dict[str, float] = {}
    for h in health.health_modes:
        names = [s.name for s in health.in_mode(h) if s.name in present]
        if not names:
            continue
        if len(names) == 1:
            out[h] = period[names[0]]
            continue
        regions = model.region(names)
        out[h] = (max(1.0 / backend.throughput(r) for r in regions) if regions
                  else max(period[n] for n in names))
    return out


def lost_name(nominal: str) -> str:
    """The name of the copy of nominal scenario ``nominal`` that loses the
    output (``lost``, or ``lost__<application scenarios>``)."""
    return LOST + nominal[len(NOMINAL):]


def _step(names: Sequence[str]) -> str | tuple[str, ...]:
    return names[0] if len(names) == 1 else tuple(names)


def latency_queries(health: HealthModel, group: GroupModel) -> tuple[LatencyQuery, ...]:
    """The latency analyses of a group's applications
    (docs/design.md#takeover-latency): one per application that runs, with an
    output, after the loss of some unit."""
    model = group.model
    present = [s.name for s in model.scenarios]
    out = []
    for k, app in enumerate(group.applications):
        def local(copy: str) -> str:
            name = copy.rpartition(".")[2]
            return name if len(group.applications) == 1 else qualify(k, name)
        outputs = {s: [local(c) for n in health.output_nodes(app, s)
                       for c in health.node_copies(n, s)] for s in present}
        if not any(outputs.values()):
            continue

        def in_mode(h: str) -> list[str]:
            return [s.name for s in health.in_mode(h) if s.name in outputs]
        nominal = in_mode(NOMINAL)
        sequences: dict[str, ScenarioSequence] = {}
        lost: dict[str, bool] = {}
        for u in health.units:
            post = in_mode(f"{POST}_{u.name}")
            if not post or health.service(f"{POST}_{u.name}", app) is None:
                continue
            if not any(o in model.scenario(s).exec_time for s in post for o in outputs[s]):
                continue                    # the application has no output after the loss
            takeover = in_mode(f"{TAKEOVER}_{u.name}")
            lost[u.name] = app in health.in_mode(f"{POST}_{u.name}")[0].lost
            then = ((_step([lost_name(n) for n in nominal]),) if lost[u.name] else ()) + \
                ((_step(takeover),) if takeover else ()) + (_step(post),)
            sequences[u.name] = ScenarioSequence(_step(nominal), then, END)
        if sequences:
            out.append(LatencyQuery(app, _latency_model(model, nominal, outputs, sequences),
                                    sequences, lost, ScenarioSequence(None, (), _step(nominal))))
    return tuple(out)


def _latency_model(model: FsmSadf, nominal: Sequence[str], outputs: Mapping[str, Sequence[str]],
                   sequences: Mapping[str, ScenarioSequence]) -> FsmSadf:
    """``model`` with the output actor and the scenarios that ``sequences``
    use, and a state machine that executes them all (the latency analysis
    reads only the sequences): the nominal scenarios follow each other, and
    each step of a sequence may follow any scenario of the step before."""
    scenarios: dict[str, Scenario] = {}
    for s in model.scenarios:
        fired = [o for o in outputs[s.name] if o in s.exec_time]
        if fired:
            channels = [*s.channels,
                        *(Channel(f"{OUTPUT}__{i}", o, OUTPUT) for i, o in enumerate(fired))]
            s = Scenario(s.name, {**s.exec_time, OUTPUT: 0}, channels)
        scenarios[s.name] = s
    succ: dict[str, list[str]] = {}

    def link(a: str, b: str) -> None:
        if b not in succ.setdefault(a, []):
            succ[a].append(b)
    for n in nominal:
        for m in nominal:
            link(n, m)
    for seq in sequences.values():
        steps = [list(nominal), *([x] if isinstance(x, str) else list(x) for x in seq.then)]
        for before, after in zip(steps, steps[1:]):
            for a in before:
                for b in after:
                    link(a, b)
        for a in steps[-1]:
            link(a, END)
    link(END, END)
    for n in nominal:
        lost = lost_name(n)
        if lost in succ:
            base = model.scenario(n)
            scenarios[lost] = Scenario(lost, base.exec_time, base.channels)
    first = model.scenario(nominal[0])
    scenarios[END] = Scenario(END, {a: 0 for a in first.exec_time}, first.channels)
    states = tuple(State(n, n, tuple(succ[n])) for n in scenarios if n in succ)
    keep = {q.scenario for q in states}
    return FsmSadf(f"{model.name}__latency", tuple(s for n, s in scenarios.items() if n in keep),
                   states, nominal[0])


def _latencies(health: HealthModel, group: GroupModel, period: Mapping[str, float],
               backend: AnalysisBackend) -> list[Latency]:
    found = []
    for q in latency_queries(health, group):
        # The reference is the guaranteed period of the nominal scenarios in
        # any order, raised by the back end's relative error so that it is
        # never below the exact one (the latency of repeated nominal
        # iterations is not defined below it).
        names = q.nominal.scenarios
        if len(names) == 1:
            mu = period[names[0]]
        else:
            mu = max(1.0 / backend.throughput(r)
                     for r in group.model.region(names, complete=True))
        reference = mu * (1 + backend.rel_tol)
        nominal = backend.latency(q.model, q.nominal, reference, OUTPUT)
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


def state_sizes(health: HealthModel) -> dict[str, int]:
    """Per firing copy (``app.copy``), the largest state size over the graphs
    that hold it."""
    state: dict[str, int] = {}
    for app, graphs in health.graphs.items():
        for g in ([graphs] if isinstance(graphs, HsdfGraph) else graphs.values()):
            for n in g.nodes:
                copy = f"{app}.{n.name}"
                state[copy] = max(state.get(copy, 0), n.state_size)
    return state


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
    delay: dict[str, int] = {}
    if health.moves:
        state = state_sizes(health)
        delay = {copy: problem.safety.recovery.delay(state[copy]) for copy in health.recovery}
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
        # a moved copy pays its migration delay in the takeover iteration
        migrating = health.moved(s.name) if s.kind == TAKEOVER else {}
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
            times[copy] = t + (delay[copy] if copy in migrating else 0)
        exec_time[s.name] = times
        bound.append(BoundScenario(s.name, design.scenarios[s.name], times, s.app_scenarios))
    return health, bound, exec_time
