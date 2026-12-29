"""Quality of a front: hypervolume and IGD+ against a reference front.

Both are pymoo's indicators, taken on normalised objectives: the reference
front's least value of each objective maps to 0 and its largest to 1, so that
periods, costs and risk figures weigh the same. All fronts that are compared
must be measured against the same reference front
(docs/design.md#quality-indicators).
"""
from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np
from pymoo.indicators.hv import HV
from pymoo.indicators.igd_plus import IGDPlus

from safesadf.search.run import non_dominated

__all__ = ["MARGIN", "hypervolume", "igd_plus", "read_front", "reference_front"]

Point = tuple[float, ...]

#: How far beyond the reference front's largest values the hypervolume's
#: reference point lies, in normalised objectives.
MARGIN = 0.1


def read_front(run_dir: str | Path, evaluations: int | None = None
               ) -> tuple[tuple[str, ...], tuple[Point, ...]]:
    """The objective names of a run and the non-dominated feasible objective
    vectors among its first ``evaluations`` evaluations (``None``: all), from
    its ``evaluations.csv``. Evaluations are read one by one, so the budget
    may end within a generation."""
    with (Path(run_dir) / "evaluations.csv").open(newline="") as f:
        rows = csv.reader(f)
        header = next(rows)
        names = tuple(header[header.index("feasible") + 1:header.index("violation")])
        points = [tuple(float(x) for x in row[5:5 + len(names)]) for row in rows
                  if row[4] == "1" and (evaluations is None or int(row[0]) <= evaluations)]
    return names, reference_front([points])


def reference_front(fronts: Iterable[Sequence[Point]]) -> tuple[Point, ...]:
    """The non-dominated points of the union of ``fronts``, sorted."""
    points = [tuple(p) for front in fronts for p in front]
    return tuple(points[i] for i in non_dominated(points))


def _normalised(points: Sequence[Point], reference: Sequence[Point]
                ) -> tuple[np.ndarray, np.ndarray]:
    if not len(reference):
        raise ValueError("the reference front is empty")
    r = np.asarray(reference, dtype=float)
    p = np.asarray(points, dtype=float).reshape(len(points), r.shape[1])
    if not (np.isfinite(r).all() and np.isfinite(p).all()):
        raise ValueError("fronts hold finite objective values only")
    ideal = r.min(axis=0)
    scale = r.max(axis=0) - ideal
    # one value of an objective on the whole reference front: measure it relative
    # to that value
    scale = np.where(scale > 0, scale, np.where(ideal != 0, np.abs(ideal), 1.0))
    return (p - ideal) / scale, (r - ideal) / scale


def hypervolume(points: Sequence[Point], reference: Sequence[Point],
                margin: float = MARGIN) -> float:
    """The normalised volume that ``points`` dominate, up to the point
    ``1 + margin`` in every objective; larger is better, 0 for an empty
    front."""
    p, r = _normalised(points, reference)
    if not len(p):
        return 0.0
    return float(HV(ref_point=np.full(r.shape[1], 1.0 + margin))(p))


def igd_plus(points: Sequence[Point], reference: Sequence[Point]) -> float:
    """The mean distance by which ``points`` fall short of the reference
    front's points (IGD+); smaller is better, ``inf`` for an empty front."""
    p, r = _normalised(points, reference)
    if not len(p):
        return math.inf
    return float(IGDPlus(r)(p))
