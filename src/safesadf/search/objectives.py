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
from safesadf.evaluate.evaluator import Evaluation
from safesadf.model.problem import Problem

__all__ = ["CONSTRAINTS", "DEFAULT_OBJECTIVES", "METRICS", "Outcome", "constraint_vector",
           "digest", "metric_names"]

#: Metrics that can be objectives, by name: the evaluation and the design
#: give the value; all are minimised.
METRICS: dict[str, Callable[[Evaluation, Design], float]] = {
    "total_cost": lambda ev, d: float(ev.costs.total),
    "period": lambda ev, d: float(ev.worst_period),
    "hardware_cost": lambda ev, d: float(ev.costs.hardware),
    "development_cost": lambda ev, d: float(ev.costs.development),
    "promotion_cost": lambda ev, d: float(ev.costs.promotion),
    "cores": lambda ev, d: float(len(d.used_slots())),
}

DEFAULT_OBJECTIVES = ("total_cost", "period")

#: The kinds of violation, in the order of the constraint vector: the
#: decoder's broken rules, then the evaluation's bounds.
CONSTRAINTS = ("placement", "promotion", "wcet", "period", "memory")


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


def digest(design: Design) -> str:
    """A hash of the design's canonical JSON form: equal for equal designs."""
    return hashlib.sha256(design.to_json().encode()).hexdigest()


def constraint_vector(problem: Problem, violations: Sequence[Violation],
                      evaluation: Evaluation | None) -> tuple[float, ...]:
    """One entry per kind of :data:`CONSTRAINTS`; 0 when nothing of that kind
    is broken, otherwise positive:

    - placement, promotion, wcet: the decoder's amounts (rules broken);
    - period: the sum over applications of the excess over the bound,
      relative to the bound;
    - memory: the sum over cores of the excess over the capacity, relative
      to the capacity.
    """
    out = dict.fromkeys(CONSTRAINTS, 0.0)
    for v in violations:
        if v.kind not in ("placement", "promotion", "wcet"):
            raise ValueError(f"unexpected decoder violation {v}")
        out[v.kind] += float(v.amount)
    if evaluation is not None:
        for v in evaluation.violations:
            if v.kind == "period":
                out["period"] += float(v.amount) / problem.period_bound(v.subject)
            elif v.kind == "memory":
                slot = int(v.subject.removeprefix("slot "))
                out["memory"] += float(v.amount) / evaluation.memory[slot][1]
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
