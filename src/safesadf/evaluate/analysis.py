"""The analysis of one design with health scenarios: per-mode timing,
takeover latency, cost, memory and risk.

See docs/design.md#analysis-of-a-design. :func:`analyse` combines
:func:`~safesadf.evaluate.timing.mode_timing`, the cost terms of
:mod:`~safesadf.evaluate.cost` and :func:`~safesadf.evaluate.risk.risk`; it
is what ``safesadf analyse`` reports. The costs and the memory are those of
the nodes it binds, idle ones included (docs/design.md#idle-nodes), priced as
in the static case. A node that recovers on another slot after a loss counts
on both slots (docs/design.md#costs-and-memory-of-a-recovery):

* a node's development cost uses the largest baseline of its task type over
  the graphs that hold it (an actor of an application with scenarios may
  have a type per scenario), and the higher of the SILs that its slots
  implement it at;
* a slot's memory is the sum of the largest state size of each node bound to
  it in some scenario.

:meth:`Analysis.to_dict` is the evaluation file
(docs/inputs.md#evaluation-file) with the keys ``mode_periods`` and
``latency``, and ``risk`` when the risk figure was computed, which the
independent checker compares with its own figures.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from safesadf.design import Design, Violation, split_node
from safesadf.evaluate.backend import AnalysisBackend
from safesadf.evaluate.cost import Costs, NodeDemand, costs
from safesadf.evaluate.evaluator import EVALUATION_FORMAT, EVALUATION_VERSION
from safesadf.evaluate.risk import AppRisk, Risk, risk
from safesadf.evaluate.timing import ModeTiming, mode_timing, state_sizes
from safesadf.model.hsdf import HsdfGraph
from safesadf.model.problem import Problem
from safesadf.patterns.modes import HealthModel
from safesadf.patterns.superpose import Superposition

__all__ = ["Analysis", "analyse"]


@dataclass(frozen=True)
class Analysis:
    """The figures of a design with health scenarios.

    ``costs`` is ``None`` when the problem has no cost model, ``risk`` when
    it was not asked for; ``memory`` maps every used slot to (memory needed,
    memory of the core type); ``violations`` are the timing violations and
    those of memory.
    """
    problem: str
    timing: ModeTiming
    costs: Costs | None
    memory: Mapping[int, tuple[int, int]]
    violations: tuple[Violation, ...]
    risk: Risk | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(self, "memory", MappingProxyType(dict(self.memory)))
        object.__setattr__(self, "violations", tuple(self.violations))

    @property
    def worst_period(self) -> float:
        """The largest guaranteed period over the applications."""
        return max(g.guaranteed_period for g in self.timing.groups)

    @property
    def feasible(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict:
        """The evaluation file as plain data (docs/inputs.md#evaluation-file)."""
        t = self.timing
        apps = [a for g in t.groups for a in g.applications]
        doc: dict = {"format": EVALUATION_FORMAT, "version": EVALUATION_VERSION,
                     "problem": self.problem,
                     "period": {a: t.period(a) for a in sorted(apps)}}
        if self.costs is not None:
            c = self.costs
            doc["costs"] = {"hardware": c.hardware, "development": c.development,
                            "partitioning": c.partitioning, "patterns": c.patterns,
                            "promotion": c.promotion, "total": c.total}
        doc["memory"] = [{"slot": s, "used": u, "capacity": cap}
                         for s, (u, cap) in sorted(self.memory.items())]
        doc["execution_times"] = {s: dict(sorted(x.items()))
                                  for s, x in sorted(t.exec_time.items())}
        doc["mode_periods"] = {a: t.mode_periods(a) for a in sorted(apps)}
        doc["latency"] = {a: t.latency(a) for a in sorted(apps) if t.latency(a)}
        doc["latency_reference"] = {a: t.latency_reference(a) for a in sorted(apps)
                                    if t.latency(a)}
        if self.risk is not None:
            r = self.risk
            doc["risk"] = {"pfh": r.pfh, "mission_time": r.mission_time,
                           "applications": {a: {"pfh": x.pfh, "unsafe": x.unsafe, "safe": x.safe,
                                                **_service(x),
                                                **({} if x.safety_related
                                                   else {"safety_related": False})}
                                            for a, x in r.applications.items()}}
        return doc

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def save(self, path: str | Path) -> None:
        """Write the evaluation file."""
        Path(path).write_text(self.to_json())


def analyse(problem: Problem, design: Design, backend: AnalysisBackend | None = None,
            superposition: Superposition | None = None, latency: bool = True,
            with_risk: bool = True) -> Analysis:
    """Per-mode timing, takeover latency (unless ``latency`` is false),
    costs, memory and, if ``with_risk``, the risk figure of a design with
    health scenarios (one scenario is a static design).

    Raises :class:`~safesadf.design.DesignMismatch` when the design does not
    fit the problem, :class:`~safesadf.model.errors.InputError` when the risk
    figure lacks a parameter, and the back end's exceptions when the
    analysis fails.
    """
    if backend is None:
        from safesadf.evaluate.sdf3_backend import Sdf3Backend
        backend = Sdf3Backend()
    timing = mode_timing(problem, design, backend, superposition, latency=latency)
    health = timing.health
    bound = [*health.home.items(), *health.recovery.items()]

    state = state_sizes(health)
    memory = {s: [0, problem.platform.slots[s].core_type.mem] for s in design.cores}
    for node, slot in bound:
        memory[slot][0] += state[node]
    violations = list(timing.violations)
    for s, (used, cap) in sorted(memory.items()):
        if used > cap:
            violations.append(Violation("memory", f"slot {s}", used - cap))

    found_costs = None
    if problem.cost_model is not None:
        demands = []
        baseline = _baselines(problem, health)
        parent = {copy: node for node, copies in health.copies.items() for copy in copies}
        for node, slot in bound:
            app = split_node(node)[0]
            owner = health.roles[parent[node]].actor
            demands.append(NodeDemand(node, slot, problem.required_sil(app, split_node(owner)[1]),
                                      baseline[node]))
        found_costs = costs(problem, design.cores, demands,
                            {a: pc.pattern for a, pc in design.patterns.items()})
    found_risk = risk(problem, design, timing, backend, superposition) if with_risk else None
    return Analysis(problem.name, timing, found_costs,
                    {s: (u, c) for s, (u, c) in memory.items()}, tuple(violations), found_risk)


def _service(x: AppRisk) -> dict:
    """The service measure of an application, if it was asked for."""
    if x.service is None:
        return {}
    s = x.service
    return {"service": {"operational": s.operational, "degraded": s.degraded,
                        "stop_rate": s.stop_rate}}


def _baselines(problem: Problem, health: HealthModel) -> dict[str, int]:
    """Per firing copy (``app.copy``), the largest development baseline over
    the graphs that hold it."""
    baseline: dict[str, int] = {}
    for app, graphs in health.graphs.items():
        for g in ([graphs] if isinstance(graphs, HsdfGraph) else graphs.values()):
            for n in g.nodes:
                copy = f"{app}.{n.name}"
                baseline[copy] = max(baseline.get(copy, 0),
                                     problem.cost_model.baseline_cost(n.type))
    return baseline
