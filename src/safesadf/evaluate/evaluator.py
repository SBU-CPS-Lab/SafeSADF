"""The evaluator: what a design achieves, computed through an analysis back end.

:meth:`Evaluator.timing` analyses an FSM-SADF model: the guaranteed
throughput over all scenario sequences that the FSM allows, and the period of
each scenario when that scenario repeats on its own.

:meth:`Evaluator.evaluate` evaluates a static design (one health scenario)
against its problem: the period of every application, the cost terms
(:mod:`safesadf.evaluate.cost`), the memory of every used core, and the
constraint violations. Takeover latency and the risk figure, and designs with
several health scenarios, come with the composition of pattern modes.

Applications that share a core are analysed together: the static order of
the shared core ties their iterations, so they have one common period.
Applications on disjoint cores are analysed separately and have periods of
their own (docs/design.md#periods-of-several-applications).

An :class:`Evaluation` is written as the evaluation file
(docs/inputs.md#evaluation-file), which the independent checker compares with
its own figures.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from safesadf.design import DEFAULT_VARIANT, Design, split_node
from safesadf.evaluate.backend import AnalysisBackend
from safesadf.evaluate.bag import HsdfScenario, build, merge, qualify
from safesadf.evaluate.cost import Costs, DesignMismatch, NodeDemand, check_core, costs
from safesadf.evaluate.hsdf import HsdfGraph, unfold
from safesadf.model.fsmsadf import FsmSadf
from safesadf.model.problem import Problem
from safesadf.patterns.superpose import Superposition, superpose

__all__ = ["DesignMismatch", "Evaluation", "Evaluator", "GroupModel", "Timing", "Violation",
           "core_name"]

EVALUATION_FORMAT = "safesadf-evaluation"
EVALUATION_VERSION = 1


@dataclass(frozen=True)
class Timing:
    """Timing of an FSM-SADF model.

    ``throughput`` is guaranteed over every infinite scenario sequence the FSM
    allows, in iterations per time unit. ``period`` maps each scenario to the
    time per iteration when that scenario repeats on its own.
    """
    throughput: float
    period: Mapping[str, float]

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", MappingProxyType(dict(self.period)))

    @property
    def guaranteed_period(self) -> float:
        """Long-run time per iteration in the worst allowed scenario sequence."""
        return 1.0 / self.throughput


@dataclass(frozen=True)
class Violation:
    """A constraint the design breaks: ``kind`` is ``period`` (``subject`` is
    an application) or ``memory`` (``subject`` is ``slot <n>``); ``amount``
    is by how much the bound is exceeded."""
    kind: str
    subject: str
    amount: float


@dataclass(frozen=True)
class GroupModel:
    """The binding-aware model of applications that share cores.

    With one application the model uses the names of its unfolded graph;
    with several, the ``k``-th application's names are qualified by
    :func:`safesadf.evaluate.bag.qualify`. Core slot ``s`` is the core
    ``core_name(s)``.
    """
    applications: tuple[str, ...]
    model: FsmSadf


@dataclass(frozen=True)
class Evaluation:
    """The figures of a static design.

    ``period`` maps every application to the period of its group, ``groups``
    lists the applications analysed together, ``memory`` maps every used
    slot to (memory needed, memory of the core type). ``exec_time`` maps
    every health scenario to the execution time of each node on the core it
    is bound to; ``problem`` names the problem evaluated against.
    """
    period: Mapping[str, float]
    groups: tuple[tuple[str, ...], ...]
    costs: Costs
    memory: Mapping[int, tuple[int, int]]
    violations: tuple[Violation, ...]
    exec_time: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    problem: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", MappingProxyType(dict(self.period)))
        object.__setattr__(self, "memory", MappingProxyType(dict(self.memory)))
        object.__setattr__(self, "exec_time", MappingProxyType(
            {s: MappingProxyType(dict(t)) for s, t in self.exec_time.items()}))

    @property
    def worst_period(self) -> float:
        """The largest period over the applications."""
        return max(self.period.values())

    @property
    def objectives(self) -> tuple[float, float]:
        """(total cost, worst period), both to be minimised."""
        return (self.costs.total, self.worst_period)

    @property
    def feasible(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict:
        """The evaluation file as plain data (docs/inputs.md#evaluation-file):
        the figures that the checker compares with its own. Violations are
        left out; they follow from the figures and the problem's bounds."""
        doc: dict = {"format": EVALUATION_FORMAT, "version": EVALUATION_VERSION}
        if self.problem is not None:
            doc["problem"] = self.problem
        c = self.costs
        doc["period"] = {a: self.period[a] for a in sorted(self.period)}
        doc["costs"] = {"hardware": c.hardware, "development": c.development,
                        "partitioning": c.partitioning, "patterns": c.patterns,
                        "promotion": c.promotion, "total": c.total}
        doc["memory"] = [{"slot": s, "used": u, "capacity": cap}
                         for s, (u, cap) in sorted(self.memory.items())]
        doc["execution_times"] = {s: dict(sorted(t.items()))
                                  for s, t in sorted(self.exec_time.items())}
        return doc

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + "\n"

    def save(self, path: str | Path) -> None:
        """Write the evaluation file."""
        Path(path).write_text(self.to_json())


def core_name(slot: int) -> str:
    """The core of slot ``slot`` in the scenario graphs."""
    return f"c{slot}"


@dataclass(frozen=True)
class _Static:
    """A static design resolved against its problem."""
    scenario: str
    graphs: Mapping[str, HsdfGraph]               # application -> unfolded active graph
    exec_time: Mapping[str, int]                  # app.node -> WCET on its core
    demands: tuple[NodeDemand, ...]
    state: Mapping[str, int]                      # app.node -> state size
    patterns: Mapping[str, str]                   # app.actor -> pattern id


class Evaluator:
    """Computes the figures of a design with the given analysis back end.

    Without a back end it uses the SDF3 tools.
    """

    def __init__(self, backend: AnalysisBackend | None = None) -> None:
        if backend is None:
            from safesadf.evaluate.sdf3_backend import Sdf3Backend
            backend = Sdf3Backend()
        self.backend = backend
        self._superposed: tuple[Problem, Superposition] | None = None

    @property
    def rel_tol(self) -> float:
        """Relative error bound of the figures, inherited from the back end."""
        return self.backend.rel_tol

    # ---- models ----------------------------------------------------------
    def timing(self, model: FsmSadf) -> Timing:
        throughput = self.backend.throughput(model)
        period = {s.name: 1.0 / self.backend.throughput(model.isolated(s.name))
                  for s in model.scenarios}
        return Timing(throughput=throughput, period=period)

    # ---- static designs --------------------------------------------------
    def evaluate(self, problem: Problem, design: Design,
                 superposition: Superposition | None = None) -> Evaluation:
        """Period per application, costs, memory and violations of a static
        design. ``superposition`` is the problem's, if already computed.

        Raises :class:`DesignMismatch` when the design does not fit the
        problem, and the back end's exceptions (``Deadlock``, ...) when the
        analysis fails.
        """
        st = self._resolve(problem, design, superposition)
        period: dict[str, float] = {}
        groups = self._models(problem, design, st)
        for g in groups:
            p = 1.0 / self.backend.throughput(g.model)
            for app in g.applications:
                period[app] = p

        binding = design.binding(st.scenario)
        memory = {s: [0, problem.platform.slots[s].core_type.mem] for s in design.cores}
        for node, slot in binding.items():
            memory[slot][0] += st.state[node]

        violations = []
        for app in (g.name for g in problem.applications):
            bound = problem.period_bound(app)
            if bound is not None and period[app] > bound * (1 + self.rel_tol):
                violations.append(Violation("period", app, period[app] - bound))
        for s, (used, cap) in sorted(memory.items()):
            if used > cap:
                violations.append(Violation("memory", f"slot {s}", used - cap))

        return Evaluation(period=period,
                          groups=tuple(g.applications for g in groups),
                          costs=costs(problem, design.cores, st.demands, st.patterns),
                          memory={s: (u, c) for s, (u, c) in memory.items()},
                          violations=tuple(violations),
                          exec_time={st.scenario: st.exec_time},
                          problem=problem.name)

    def models(self, problem: Problem, design: Design,
               superposition: Superposition | None = None) -> tuple[GroupModel, ...]:
        """The binding-aware models that :meth:`evaluate` analyses, one per
        group of applications that share cores."""
        return self._models(problem, design, self._resolve(problem, design, superposition))

    # ---- internals -------------------------------------------------------
    def _superposition(self, problem: Problem) -> Superposition:
        if self._superposed is None or self._superposed[0] is not problem:
            self._superposed = (problem, superpose(problem))
        return self._superposed[1]

    def _resolve(self, problem: Problem, design: Design,
                 superposition: Superposition | None) -> _Static:
        if len(design.scenarios) != 1:
            raise DesignMismatch(f"the design has health scenarios {sorted(design.scenarios)}; "
                                 f"only static designs (one health scenario) can be evaluated "
                                 f"until pattern modes are composed")
        (scenario,) = design.scenarios
        apps = [g.name for g in problem.applications]

        choice: dict[str, dict[str, str]] = {a: {} for a in apps}
        for qualified, pc in design.patterns.items():
            app, actor = split_node(qualified)
            if app not in choice:
                raise DesignMismatch(f"{qualified}: the problem has no application {app!r}")
            if pc.variant != DEFAULT_VARIANT:
                raise DesignMismatch(f"{qualified}: variant {pc.variant!r}; static patterns "
                                     f"have only the variant {DEFAULT_VARIANT!r}")
            choice[app][actor] = pc.pattern
        for g in problem.applications:
            have, want = set(choice[g.name]), set(g.actor_names)
            if have != want:
                raise DesignMismatch(f"application {g.name!r}: the design chooses patterns for "
                                     f"{sorted(have)}, the application has actors {sorted(want)}")

        sup = None
        if problem.catalogue is not None:
            sup = superposition if superposition is not None else self._superposition(problem)

        binding = design.binding(scenario)
        cost_model = problem.cost_model
        graphs: dict[str, HsdfGraph] = {}
        exec_time: dict[str, int] = {}
        demands: list[NodeDemand] = []
        state: dict[str, int] = {}
        for g in problem.applications:
            if sup is None:
                if any(p != "none" for p in choice[g.name].values()):
                    raise DesignMismatch(f"application {g.name!r}: the problem has no pattern "
                                         f"catalogue, so every actor takes pattern 'none'")
                active, slots = g, {}
            else:
                app_sup = sup.application(g.name)
                try:
                    active = app_sup.active_graph(choice[g.name])
                except ValueError as e:
                    raise DesignMismatch(str(e)) from None
                slots = app_sup.slots
            h = unfold(active)
            graphs[g.name] = h
            for n in h.nodes:
                node = f"{g.name}.{n.name}"
                if node not in binding:
                    raise DesignMismatch(f"{node} fires under the chosen patterns but is not "
                                         f"bound in scenario {scenario!r}")
                slot = binding[node]
                component = slots.get(n.parent)
                owner = component.owner if component is not None else n.parent
                key = (component.wcet_key if component is not None
                       else problem.wcet_key(g.name, n.parent))
                config = design.cores[slot]
                ct = check_core(problem.platform, slot, config)
                wcet = problem.wcet.get(key, ct.model, config.mode)
                if wcet is None:
                    raise DesignMismatch(f"{node} is bound to slot {slot} ({ct.model}, mode "
                                         f"{config.mode!r}), where the WCET table has no entry "
                                         f"for {key!r}: the binding is forbidden")
                exec_time[node] = wcet
                state[node] = n.state_size
                demands.append(NodeDemand(
                    node, slot, problem.required_sil(g.name, owner),
                    cost_model.baseline_cost(n.type) if cost_model is not None else 0))
        extra = sorted(set(binding) - set(exec_time))
        if extra:
            raise DesignMismatch(f"scenario {scenario!r} binds {extra}, which do not fire under "
                                 f"the chosen patterns")
        patterns = {a: pc.pattern for a, pc in design.patterns.items()}
        return _Static(scenario, graphs, exec_time, tuple(demands), state, patterns)

    def _models(self, problem: Problem, design: Design, st: _Static) -> tuple[GroupModel, ...]:
        orders = design.scenarios[st.scenario]
        # applications that share a slot belong to one group (union-find)
        parent = {a: a for a in st.graphs}

        def find(a: str) -> str:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for order in orders.values():
            apps = sorted({split_node(n)[0] for n in order})
            for other in apps[1:]:
                parent[find(other)] = find(apps[0])
        members: dict[str, list[str]] = {}
        for app in st.graphs:                       # problem order
            members.setdefault(find(app), []).append(app)

        out = []
        for i, apps in enumerate(members.values()):
            if len(apps) == 1:
                graph = st.graphs[apps[0]]

                def local(node: str) -> str:
                    return split_node(node)[1]
            else:
                graph = merge(f"group{i}", [st.graphs[a] for a in apps])
                index = {a: k for k, a in enumerate(apps)}

                def local(node: str, index=index) -> str:
                    app, n = split_node(node)
                    return qualify(index[app], n)
            mine = set(apps)
            schedule = {core_name(slot): [local(n) for n in order]
                        for slot, order in sorted(orders.items())
                        if split_node(order[0])[0] in mine}
            exec_time = {local(n): t for n, t in st.exec_time.items()
                         if split_node(n)[0] in mine}
            scenario = HsdfScenario(st.scenario, graph, exec_time, schedule)
            model = build(f"group{i}", [scenario], {st.scenario: [st.scenario]}, st.scenario)
            out.append(GroupModel(tuple(apps), model))
        return tuple(out)
