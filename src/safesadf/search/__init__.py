"""Multi-objective evolutionary search with pymoo.

A genome of random keys is decoded (:mod:`safesadf.decode`) and the design
evaluated (:mod:`safesadf.evaluate`); NSGA-II with operators that respect the
genome's blocks (:mod:`~safesadf.search.operators`) minimises the chosen
objectives under constrained dominance. :func:`run` performs one seeded run,
reports the non-dominated feasible designs, has the independent checker
re-validate each of them and writes the result files. See
docs/design.md#search.
"""
from .objectives import CONSTRAINTS, DEFAULT_OBJECTIVES, METRICS, Outcome
from .operators import BlockCrossover, BlockMutation, DesignDuplicates, crossover_units
from .problem import SearchProblem, Worker
from .run import FrontMember, RunResult, Settings, non_dominated, run

__all__ = [
    "BlockCrossover", "BlockMutation", "CONSTRAINTS", "DEFAULT_OBJECTIVES", "DesignDuplicates",
    "FrontMember", "METRICS", "Outcome", "RunResult", "SearchProblem", "Settings", "Worker",
    "crossover_units", "non_dominated", "run",
]
