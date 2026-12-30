"""Objectives and constraint violations of a decoded and evaluated design.

The objectives are metrics of the evaluation, all minimised; the default pair
is total cost and the worst period over the applications. The constraints
form a vector of fixed length, one entry per kind of violation, each
normalised so that pymoo's constrained dominance can compare them
(docs/design.md#constraint-handling).
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from safesadf.design import Design, Violation
from safesadf.evaluate.analysis import Analysis
from safesadf.evaluate.evaluator import Evaluation
from safesadf.evaluate.risk import risk_obstacle
from safesadf.model.errors import InputError
from safesadf.model.problem import Problem

__all__ = ["CONSTRAINTS", "DEFAULT_OBJECTIVES", "METRICS", "Figures", "Outcome",
           "check_metrics", "constraint_vector", "digest", "metric_names"]

#: The figures of a design: an :class:`Evaluation` for a static design, an
#: :class:`Analysis` for one with health scenarios.
Figures = Evaluation | Analysis

#: Metrics that can be objectives, by name: the figures and the design give
#: the value; all are minimised. ``period`` is the worst guaranteed period
#: over the applications, ``pfh`` the risk figure (dangerous failures per hour).
METRICS: dict[str, Callable[[Figures, Design], float]] = {
    "total_cost": lambda ev, d: float(ev.costs.total),
    "period": lambda ev, d: float(ev.worst_period),
    "hardware_cost": lambda ev, d: float(ev.costs.hardware),
    "development_cost": lambda ev, d: float(ev.costs.development),
    "promotion_cost": lambda ev, d: float(ev.costs.promotion),
    "cores": lambda ev, d: float(len(d.used_slots())),
    "pfh": lambda ev, d: float(ev.risk.pfh),
}
_COSTS = ("total_cost", "hardware_cost", "development_cost", "promotion_cost")

DEFAULT_OBJECTIVES = ("total_cost", "period")

#: The kinds of violation, in the order of the constraint vector: the
#: decoder's broken rules, then the evaluation's bounds. ``mode_period`` and
#: ``latency`` only occur in designs with health scenarios; ``sil``, a broken
#: rule too, only with the constraint handling ``penalty``.
CONSTRAINTS = ("placement", "promotion", "wcet", "period", "memory", "mode_period", "latency",
               "sil")
_DECODER_RULES = ("placement", "promotion", "wcet", "sil")


def metric_names(names: Sequence[str]) -> tuple[str, ...]:
    """``names`` checked against :data:`METRICS`: at least one, no repeats."""
    names = tuple(names)
    if not names:
        raise ValueError("at least one objective is needed")
    unknown = [n for n in names if n not in METRICS]
    if unknown:
        raise ValueError(f"unknown objective(s) {unknown}; known: {sorted(METRICS)}")
    if len(set(names)) != len(names):
        raise ValueError(f"objective named twice in {list(names)}")
    return names


def check_metrics(problem: Problem, names: Sequence[str]) -> None:
    """Raise :class:`InputError` when ``problem`` lacks an input that one of
    the metrics ``names`` needs."""
    costs = [n for n in names if n in _COSTS]
    if costs and problem.cost_model is None:
        raise InputError(f"objective {costs[0]!r} needs a cost model; add the key 'cost_model' "
                         f"to the problem file")
    if "pfh" in names:
        why = risk_obstacle(problem)
        if why is not None:
            raise InputError(f"objective 'pfh': {why}")


def digest(design: Design) -> str:
    """A hash of the design's canonical JSON form: equal for equal designs."""
    return text_digest(design.to_json())


def text_digest(text: str) -> str:
    """:func:`digest` of a design given as its canonical JSON text."""
    return hashlib.sha256(text.encode()).hexdigest()


def constraint_vector(problem: Problem, violations: Sequence[Violation],
                      evaluation: Figures | None) -> tuple[float, ...]:
    """One entry per kind of :data:`CONSTRAINTS`; 0 when nothing of that kind
    is broken, otherwise positive:

    - placement, promotion, wcet, sil: the decoder's amounts (rules broken);
    - period: the sum over applications of the excess over the bound,
      relative to the bound;
    - memory: the sum over cores of the excess over the capacity, relative
      to the capacity;
    - mode_period: the sum over applications and post-fault modes of the
      excess over the bound of the service that the application delivers in
      the mode, relative to that bound;
    - latency: the sum over applications and fault units of the excess of the
      takeover latency over the process safety time, relative to it.
    """
    out = dict.fromkeys(CONSTRAINTS, 0.0)
    for v in violations:
        if v.kind not in _DECODER_RULES:
            raise ValueError(f"unexpected decoder violation {v}")
        out[v.kind] += float(v.amount)
    if evaluation is not None:
        for v in evaluation.violations:
            if v.kind == "period":
                out["period"] += float(v.amount) / problem.period_bound(v.subject)
            elif v.kind == "memory":
                slot = int(v.subject.removeprefix("slot "))
                out["memory"] += float(v.amount) / evaluation.memory[slot][1]
            elif v.kind == "mode_period":
                app, _, mode = v.subject.partition(" in ")
                bound = problem.period_bound(app, evaluation.timing.health.service(mode, app))
                out["mode_period"] += float(v.amount) / bound
            elif v.kind == "latency":
                app = v.subject.partition(" on loss of ")[0]
                out["latency"] += float(v.amount) / problem.process_safety_time(app)
            else:
                raise ValueError(f"unexpected violation of the evaluation {v}")
    return tuple(out[k] for k in CONSTRAINTS)


@dataclass(frozen=True)
class Outcome:
    """What the search learns about one design.

    ``objectives`` are ``inf`` when the design was not evaluated: a design
    with decoder violations is not analysed, since the evaluator rejects the
    rules the decoder broke (docs/design.md#violations-of-the-decoder).
    ``violations`` are those of the decoder and of the evaluation.
    """
    digest: str
    objectives: tuple[float, ...]
    constraints: tuple[float, ...]
    violations: tuple[Violation, ...]
    evaluated: bool

    @property
    def feasible(self) -> bool:
        return not any(self.constraints)

    @property
    def violation(self) -> float:
        """Total constraint violation, as pymoo sums it."""
        return sum(self.constraints)
