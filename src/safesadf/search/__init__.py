"""Multi-objective evolutionary search with pymoo.

A genome of random keys is decoded (:mod:`safesadf.decode`) and the design
evaluated (:mod:`safesadf.evaluate`); NSGA-II with operators that respect the
genome's blocks (:mod:`~safesadf.search.operators`) minimises the chosen
objectives under constrained dominance. :func:`run` performs one seeded run,
reports the non-dominated feasible designs, has the independent checker
re-validate each of them and writes the result files. See
docs/design.md#search. :func:`exhaustive` evaluates every design of a tiny
problem and gives the exact front (docs/design.md#exhaustive-reference).
"""
from .exhaustive import (ExhaustiveMember, ExhaustiveResult, LimitExceeded, enumerate_designs,
                         exhaustive)
from .objectives import CONSTRAINTS, DEFAULT_OBJECTIVES, METRICS, Outcome
from .operators import BlockCrossover, BlockMutation, DesignDuplicates, crossover_units
from .problem import SearchProblem, Worker
from .run import FrontMember, RunResult, Settings, non_dominated, run

__all__ = [
    "BlockCrossover", "BlockMutation", "CONSTRAINTS", "DEFAULT_OBJECTIVES", "DesignDuplicates",
    "ExhaustiveMember", "ExhaustiveResult", "FrontMember", "LimitExceeded", "METRICS",
    "Outcome", "RunResult", "SearchProblem", "Settings", "Worker",
    "crossover_units", "enumerate_designs", "exhaustive", "non_dominated", "run",
]
