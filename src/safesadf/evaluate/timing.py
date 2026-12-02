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
question of latency). Takeover latency and the risk figure are not computed
here yet.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from safesadf.design import Design, DesignMismatch, Violation
from safesadf.evaluate.backend import AnalysisBackend
from safesadf.evaluate.bag import BoundScenario, GroupModel, group_models
from safesadf.evaluate.cost import check_core
from safesadf.model.problem import Problem
from safesadf.patterns.modes import NOMINAL, SINGLE_FAULT, TAKEOVER, HealthModel, health_model
from safesadf.patterns.superpose import Superposition

__all__ = ["GroupTiming", "ModeTiming", "mode_models", "mode_timing"]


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
class ModeTiming:
    """The per-mode timing of a design.

    ``health`` is the composed model, ``groups`` the timing per group of
    applications, ``exec_time`` the execution time of every firing copy per
    health scenario, ``violations`` the period bounds that a mode breaks.
    """
    health: HealthModel
    groups: tuple[GroupTiming, ...]
    exec_time: Mapping[str, Mapping[str, int]]
    violations: tuple[Violation, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "groups", tuple(self.groups))
        object.__setattr__(self, "violations", tuple(self.violations))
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

    @property
    def feasible(self) -> bool:
        return not self.violations


def mode_models(problem: Problem, design: Design, superposition: Superposition | None = None,
                hypothesis: str = SINGLE_FAULT) -> tuple[GroupModel, ...]:
    """The binding-aware models that :func:`mode_timing` analyses, one per
    group of applications that share cores."""
    return _models(problem, design, superposition, hypothesis)[1]


def mode_timing(problem: Problem, design: Design, backend: AnalysisBackend | None = None,
                superposition: Superposition | None = None,
                hypothesis: str = SINGLE_FAULT) -> ModeTiming:
    """Guaranteed throughput, period per mode and period-bound violations of
    a design with health scenarios (one health scenario is the static case).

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
    for g in groups:
        period = {s.name: 1.0 / backend.throughput(g.model.isolated(s.name))
                  for s in g.model.scenarios}
        timings.append(GroupTiming(g.applications, backend.throughput(g.model), period))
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
    return ModeTiming(health, tuple(timings), exec_time, tuple(violations))


def _models(problem: Problem, design: Design, superposition: Superposition | None,
            hypothesis: str
            ) -> tuple[HealthModel, tuple[GroupModel, ...], dict[str, dict[str, int]]]:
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
    groups = group_models(health.graphs, bound, health.transitions, health.initial)
    return health, groups, exec_time
