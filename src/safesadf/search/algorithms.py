"""The algorithms of the search: NSGA-II, NSGA-III and SMS-EMOA of pymoo.

All three vary the genome with the same operators and remove duplicates the
same way; they differ in how parents and survivors are selected. Each handles
the constraint vector by constrained dominance. Where pymoo's defaults are not
reproducible or not defined for this problem, they are replaced
(docs/design.md#algorithms).
"""
from __future__ import annotations

import math

import numpy as np
from pymoo.algorithms.moo.nsga2 import NSGA2
from pymoo.algorithms.moo.nsga3 import NSGA3
from pymoo.algorithms.moo.sms import SMSEMOA
from pymoo.core.algorithm import Algorithm
from pymoo.operators.selection.tournament import TournamentSelection
from pymoo.util.ref_dirs import get_reference_directions

__all__ = ["ALGORITHMS", "build_algorithm", "partitions"]

#: The algorithms by the name a setting takes, with the name result files show.
ALGORITHMS = {"nsga2": "NSGA-II", "nsga3": "NSGA-III", "sms-emoa": "SMS-EMOA"}


def partitions(n_obj: int, pop_size: int) -> int:
    """The finest Das-Dennis partitioning with at most ``pop_size`` reference
    directions for ``n_obj`` objectives (at least 1)."""
    p = 1
    while math.comb(p + 1 + n_obj - 1, n_obj - 1) <= pop_size:
        p += 1
    return p


def _cv_then_random(pop, P, random_state=None, **kwargs):
    """NSGA-III's tournament: the smaller constraint violation wins; feasible
    designs and equal violations are drawn at random, from the run's
    generator."""
    winners = np.empty(P.shape[0], dtype=int)
    for i, (a, b) in enumerate(P):
        va, vb = float(pop[a].CV[0]), float(pop[b].CV[0])
        if va != vb:
            winners[i] = a if va < vb else b
        else:
            winners[i] = random_state.choice([a, b])
    return winners[:, None]


def build_algorithm(name: str, n_obj: int, pop_size: int, **operators) -> Algorithm:
    """The algorithm ``name`` of :data:`ALGORITHMS` with a population of
    ``pop_size``, breeding as many offspring per generation; ``operators`` are
    pymoo's ``sampling``, ``crossover``, ``mutation``,
    ``eliminate_duplicates`` and, optionally, ``repair``."""
    if name == "nsga2":
        return NSGA2(pop_size=pop_size, **operators)
    if name == "nsga3":
        directions = get_reference_directions("das-dennis", n_obj,
                                              n_partitions=partitions(n_obj, pop_size))
        return NSGA3(directions, pop_size=pop_size,
                     selection=TournamentSelection(func_comp=_cv_then_random), **operators)
    if name == "sms-emoa":
        # normalize=False lets the survival take ideal and nadir from the feasible
        # members that it ranks; True would take them from the whole population, in
        # which a design that was not evaluated has infinite objectives
        return SMSEMOA(pop_size=pop_size, normalize=False, **operators)
    raise ValueError(f"algorithm {name!r} is not one of {list(ALGORITHMS)}")
